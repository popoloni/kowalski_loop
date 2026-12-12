"""Authenticated host observation and native request relay for a container.

Host process identities never enter the container's psutil namespace. GET
attestation is discovery/observation only; tokenize/chat retain native bodies,
admission semantics and the no-retry rule of OMLXClient.
"""
from __future__ import annotations
from .generation_policy import reasoning_policy

import copy
import hashlib
import http.client
import json
import math
import threading
import time
import urllib.error
import urllib.parse

from .m4.common import LocalError
from .omlx import (OMLXClient, TOKEN_COUNT_CONTRACT, _request_error, _safe_request_diagnostics,
                   _server_profile_matches, _transport_category, _transport_details)


PROTOCOL = 'omlx-host-relay-v1'
CAPACITY_SCOPE = 'split-host-container; total host workload not certified'


class _RelayConnection:
    """One serialized route-specific HTTP connection; never replay a request."""
    def __init__(self, base_url, *, method, path):
        endpoint = urllib.parse.urlsplit(base_url)
        self.host = endpoint.hostname
        self.port = endpoint.port or 80
        self.authority = endpoint.netloc
        self.method, self.path = method, path
        self.url = base_url[:-3] + path
        self._idle_deadline = 0
        self._connection = None
        self._lock = threading.Lock()

    def _discard(self):
        connection, self._connection = self._connection, None
        self._idle_deadline = 0
        if connection is not None:
            try:
                connection.close()
            except OSError:
                pass

    def close(self):
        with self._lock:
            self._discard()

    def __call__(self, url, payload=None, *, token=None, timeout=5):
        if (url != self.url or (self.method == 'GET' and payload is not None)
                or (self.method == 'POST' and not isinstance(payload, dict))):
            raise LocalError('Persistent transport only accepts its configured relay route and method.')
        started = time.monotonic()
        stage = 'request'

        def failure(message, category, origin, status=502, **extra):
            return _request_error(message, status, dict(category=category, origin=origin, stage=stage,
                                  elapsed_seconds=max(0, time.monotonic() - started),
                                  timeout_seconds=timeout, **extra))

        def remaining():
            value = timeout - (time.monotonic() - started)
            if value <= 0:
                raise TimeoutError()
            return value

        if not self._lock.acquire(timeout=timeout):
            raise failure('Host relay connection is busy. No native operation was retried.',
                          'timeout', 'local_transport')
        response = None
        try:
            body = None
            if self.method == 'POST':
                try:
                    body = json.dumps(payload, allow_nan=False).encode()
                except (TypeError, ValueError, RecursionError):
                    raise LocalError('Relay request must be finite JSON.', 400) from None
                if len(body) > 16 * 1024 * 1024:
                    raise LocalError('Relay request exceeds 16 MiB.', 413)
                # Retire an expired lease before this new request is sent.
                # This never reconnects or replays a request that failed.
                if self._connection is not None and time.monotonic() >= self._idle_deadline:
                    self._discard()
            stage = 'connect_or_headers'
            limit = remaining()
            if self._connection is None:
                self._connection = http.client.HTTPConnection(self.host, self.port, timeout=limit)
            connection = self._connection
            connection.timeout = limit
            if connection.sock is not None:
                connection.sock.settimeout(limit)
            # Authentication is refreshed for every request, including on a reused
            # socket. The connection never stores a cached bearer header.
            headers = {'Host': self.authority, 'Accept': 'application/json'}
            if token is not None:
                headers['Authorization'] = 'Bearer ' + token
            if body is not None:
                headers.update({'Content-Type': 'application/json', 'Content-Length': str(len(body))})
            connection.request(self.method, self.path, body=body, headers=headers)
            if connection.sock is not None:
                connection.sock.settimeout(remaining())
            response = connection.getresponse()
            headers_received_at = time.monotonic()
            status = response.status
            if type(status) is not int or not 100 <= status <= 599:
                raise failure('Host relay returned an invalid HTTP status.', 'invalid_response', 'local_response')
            if status != 200:
                raise failure('Host relay HTTP request failed. No native operation was retried.',
                              'http_error', 'remote_http', status=status, http_status=status)
            stage = 'body'
            size = response.getheader('Content-Length')
            if (not isinstance(size, str) or not size.isascii() or not size.isdecimal()
                    or len(size) > 12 or response.getheader('Transfer-Encoding') is not None):
                raise failure('Host relay requires an unambiguous Content-Length response.',
                              'invalid_response', 'local_response')
            expected = int(size)
            if expected > 16 * 1024 * 1024:
                raise failure('Host relay response exceeds 16 MiB.', 'response_too_large', 'local_response')
            if connection.sock is not None:
                connection.sock.settimeout(remaining())
            body = response.read(expected + 1)
            if len(body) < expected:
                raise http.client.IncompleteRead(body, expected - len(body))
            if len(body) != expected:
                raise failure('Host relay response length is invalid.', 'invalid_response', 'local_response')
            stage = 'decode'
            result = json.loads(body, parse_constant=lambda _value: (_ for _ in ()).throw(ValueError()))
            if not isinstance(result, dict):
                raise failure('Host relay response must be a JSON object.', 'invalid_response', 'local_response')
            connection_tokens = {part.strip().lower() for part in response.getheader('Connection', '').split(',')}
            if response.will_close or 'close' in connection_tokens:
                self._discard()
            elif self.method == 'POST':
                lease = response.getheader('Keep-Alive', '')
                # Our host advertises one timeout. Ambiguous/missing leases
                # disable reuse, without affecting this completed response.
                field, separator, value = lease.partition('=')
                try:
                    seconds = float(value) if field.strip().lower() == 'timeout' and separator else 0
                except ValueError:
                    seconds = 0
                if not math.isfinite(seconds) or seconds <= 0:
                    self._discard()
                else:
                    # Header receipt excludes native execution time, but does
                    # not extend the lease while a large body is read/decoded.
                    # An unexpectedly early peer close still fails without retry.
                    self._idle_deadline = headers_received_at + seconds - max(0.5, min(1.0, seconds / 5))
                    if time.monotonic() >= self._idle_deadline:
                        self._discard()
            return result
        except LocalError:
            self._discard()
            raise
        except (urllib.error.URLError, OSError, http.client.HTTPException) as exc:
            self._discard()
            reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
            if (isinstance(reason, http.client.HTTPException)
                    and not isinstance(reason, (http.client.RemoteDisconnected, http.client.IncompleteRead))):
                raise failure('Host relay returned an invalid HTTP response.', 'invalid_response', 'local_response') from None
            raise failure('Host relay transport failed. No native operation was retried.',
                          _transport_category(exc), 'local_transport', **_transport_details(exc)) from None
        except (ValueError, UnicodeError, RecursionError):
            self._discard()
            raise failure('Host relay returned invalid JSON.', 'invalid_json', 'local_response') from None
        finally:
            try:
                if response is not None:
                    response.close()
            except OSError:
                self._discard()
            finally:
                self._lock.release()


class _AttestationConnection(_RelayConnection):
    def __init__(self, base_url):
        super().__init__(base_url, method='GET', path='/relay/attestation')


class _RequestConnection(_RelayConnection):
    def __init__(self, base_url):
        super().__init__(base_url, method='POST', path='/relay/request')


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _digest(value):
    try:
        return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()
    except (TypeError, ValueError):
        raise LocalError('Host relay attestation is not finite JSON.', 503) from None


def validate_attestation(value, model, *, clock=None):
    """Validate authenticated evidence without accessing host filesystem/PIDs."""
    clock = time.time() if clock is None else clock
    if not isinstance(value, dict) or value.get('protocol') != PROTOCOL:
        raise LocalError('Unsupported or missing host relay attestation protocol.', 503)
    sampled = value.get('sampled_at')
    if not _number(sampled) or not -1 <= clock - sampled <= 10:
        raise LocalError('Host relay attestation is stale or has an invalid timestamp.', 503)
    verified = value.get('contract_verified_at')
    if (not _number(verified) or not 0 < verified <= sampled + 1
            or type(value.get('contract_verification_pending')) is not bool
            or not isinstance(value.get('contract_verification_scope'), str)
            or not value['contract_verification_scope']):
        raise LocalError('Host relay contract verification timestamp/scope is missing or invalid.', 503)
    # Metadata can age during a long operation. sampled_at certifies only live
    # identity/memory; the relay must verify the complete contract before and
    # after every native POST. Never relabel cached metadata as a fresh sample.
    epoch = value.get('epoch')
    identity = value.get('identity')
    if (not isinstance(epoch, str) or not epoch or len(epoch) > 128
            or not isinstance(identity, dict) or identity.get('namespace') != 'macos-host'
            or type(identity.get('pid')) is not int or identity['pid'] <= 0
            or not _number(identity.get('create_time')) or identity['create_time'] <= 0):
        raise LocalError('Host relay epoch/process identity is invalid.', 503)
    if value.get('uncertain') is True or value.get('generation_state_uncertain') is True:
        raise LocalError('Host relay reports an uncertain native request. Restart the external server deliberately; HTTP timeout is not cancellation.', 503)
    if value.get('request_state') not in ('idle', 'active') or value.get('accepting_requests') is not True:
        raise LocalError('Host relay request state is unavailable or closed; no native request is admitted.', 503)
    for key in ('assets', 'settings', 'model', 'contract', 'health', 'memory'):
        if not isinstance(value.get(key), dict):
            raise LocalError('Host relay attestation is missing required evidence: ' + key + '.', 503)
    assets, settings = value['assets'], value['settings']
    for evidence, keys in ((assets, ('target', 'tokenizer_path')), (settings, ('model_path', 'tokenizer_path'))):
        if evidence.get(keys[0]) != model['target'] or evidence.get(keys[1]) != model['tokenizer_path']:
            raise LocalError('Host relay checkpoint/tokenizer paths differ from the explicit host paths.', 503)
    for evidence, key in ((assets, 'asset_fingerprint_sha256'), (settings, 'settings_fingerprint_sha256')):
        digest = evidence.get(key)
        if not isinstance(digest, str) or len(digest) != 64 or any(c not in '0123456789abcdef' for c in digest):
            raise LocalError('Host relay fingerprint is unavailable.', 503)
    if (settings.get('api_model') != model['api_model']
            or not _server_profile_matches(model, settings)
            or (model.get('text_only') is True and settings.get('text_only') is not True)
            or settings.get('distributed') is not False or settings.get('specprefill_enabled') is not False
            or settings.get('token_count_contract') != TOKEN_COUNT_CONTRACT
            or settings.get('tool_result_truncation_disabled') is not True
            or settings.get('effective_chat_template_kwargs') != reasoning_policy(model)['chat_template_kwargs']
            or value['model'].get('id') != model['api_model']
            or value['health'].get('status') != 'healthy'
            or value['health'].get('server_tools_disabled') is not True
            or 'mcp' not in value['health'] or value['health']['mcp'] is not None):
        raise LocalError('Host relay evidence does not establish the native model/tool contract.', 503)
    contract = value['contract']
    if reasoning_policy(model)['enabled'] and (settings.get('reasoning_policy') != reasoning_policy(model)
                                               or contract.get('reasoning_policy') != reasoning_policy(model)):
        raise LocalError('Host relay reasoning policy differs from the controller configuration.', 503)
    if contract.get('token_count_contract') != TOKEN_COUNT_CONTRACT or contract.get('tokenize_endpoint') != '/v1/tokenize':
        raise LocalError('Host relay does not attest the native tokenize-v1 route.', 503)
    memory = value['memory']
    numeric = ('host_total_bytes', 'host_available_bytes', 'swap_used_bytes', 'native_rss_bytes',
               'observer_rss_bytes', 'weight_payload_bytes')
    if (memory.get('observation_complete') is not True
            or any(type(memory.get(k)) is not int or memory[k] < 0 for k in numeric)
            or memory['host_total_bytes'] <= 0 or memory['host_available_bytes'] > memory['host_total_bytes']
            or not isinstance(memory.get('host_platform'), str) or not memory['host_platform']
            or not isinstance(memory.get('host_chip'), str) or not memory['host_chip']):
        raise LocalError('Host relay memory observation is incomplete or invalid.', 503)
    return copy.deepcopy(value)


def assert_safe_remote_reattach(attestation, previous):
    """Do not erase a previous uncertain request to the same host process."""
    if attestation.get('request_state') in ('active', 'uncertain'):
        raise LocalError('Host relay already has an active or uncertain native request. Restart deliberately after inspection; HTTP timeout is not cancellation.', 503)
    if not isinstance(previous, dict) or previous.get('backend_ownership') != 'external':
        return
    if not (previous.get('generation_state_uncertain') or previous.get('in_flight')):
        return
    prior = previous.get('host_backend_identity')
    current = attestation['identity']
    if (not isinstance(prior, dict) or prior.get('namespace') != 'macos-host'
            or type(prior.get('pid')) is not int or prior['pid'] <= 0
            or not _number(prior.get('create_time')) or prior['create_time'] <= 0):
        raise LocalError('Previous uncertain external state lacks host identity; it cannot be reconciled automatically.', 503)
    same_process = (prior.get('namespace') == current['namespace'] and prior.get('pid') == current['pid']
                    and _number(prior.get('create_time')) and abs(prior['create_time'] - current['create_time']) < .01)
    if not same_process:
        return  # A deliberate native process restart still resolves the old identity.
    predecessor = attestation.get('predecessor')
    old_epoch = previous.get('relay_epoch')
    sampled = attestation.get('sampled_at')
    if (attestation.get('request_state') == 'idle' and attestation.get('accepting_requests') is True
            and isinstance(predecessor, dict)
            and isinstance(old_epoch, str) and bool(old_epoch)
            and isinstance(attestation.get('epoch'), str) and attestation['epoch'] != old_epoch
            and predecessor.get('epoch') == old_epoch
            and predecessor.get('identity') == prior == current
            and predecessor.get('status') == 'idle'
            and predecessor.get('proof') == 'durable-idle-before-epoch-rotation-v1'
            and _number(predecessor.get('idle_persisted_at'))
            and _number(sampled) and 0 < predecessor['idle_persisted_at'] <= sampled + 1):
        # This is an explicit relay restart with a durable idle predecessor,
        # never a clear-state command or an inference retry. Old queued clients
        # carry the old epoch and cannot pass the successor's admission check.
        return {'method': 'durable-idle-predecessor', 'previous_session_id': previous.get('session_id'),
                'previous_relay_epoch': old_epoch, 'relay_epoch': attestation['epoch'],
                'host_backend_identity': copy.deepcopy(current),
                'predecessor': copy.deepcopy(predecessor), 'native_restart_required': False}
    raise LocalError('Previous host request may still be running. Restart the external oMLX server deliberately unless an explicit relay restart attests its exact durable idle predecessor; HTTP timeout is not cancellation.', 503)


def observation_fields(attestation):
    """Keep the live sample and last complete contract check visibly distinct."""
    return {'host_relay_sampled_at': attestation['sampled_at'], 'host_memory': attestation['memory'],
            'host_contract_verified_at': attestation['contract_verified_at'],
            'host_contract_verification_pending': attestation['contract_verification_pending'],
            'host_contract_verification_scope': attestation['contract_verification_scope'],
            'observation_transport_recovery': copy.deepcopy(attestation.get('observation_transport_recovery'))}


class OMLXRelayClient(OMLXClient):
    def __init__(self, model, *, requester=None):
        super().__init__(model, requester=requester)
        self._pin = None
        self._pin_lock = threading.Lock()
        self.last_attestation = None
        self._observation_recovery_count = 0
        self._last_observation_recovery = None
        self._observation_connection = None
        self._request_connection = None
        if requester is None:
            self._observation_connection = _AttestationConnection(self.base_url)
            self._request_connection = _RequestConnection(self.base_url)
            self._requester = self._default_relay_request

    def _default_relay_request(self, url, payload=None, *, token=None, timeout=30):
        if url == self.base_url[:-3] + '/relay/attestation' and payload is None:
            return self._observation_connection(url, token=token, timeout=timeout)
        # A dedicated POST socket never shares observation retry/reuse state.
        return self._request_connection(url, payload, token=token, timeout=timeout)

    def close(self):
        if self._observation_connection is not None:
            self._observation_connection.close()
        if self._request_connection is not None:
            self._request_connection.close()

    def attestation(self, *, timeout=5):
        if not _number(timeout) or timeout <= 0:
            raise LocalError('Host relay observation timeout must be a positive finite number.')
        timeout = min(timeout, 5)
        first_failure = None
        for attempt in range(2):
            try:
                response = self._call(self.base_url[:-3] + '/relay/attestation', timeout=timeout)
                break
            except LocalError as exc:
                diagnostics = _safe_request_diagnostics(getattr(exc, 'request_diagnostics', None))
                retryable = (diagnostics.get('origin') == 'local_transport'
                             and diagnostics.get('category') in {
                                 'timeout', 'dns_failure', 'connection_refused', 'connection_reset',
                                 'connection_closed', 'socket_failure'})
                if attempt == 0 and retryable:
                    # This GET is read-only and cannot load, tokenize or generate.
                    # The independent host RSS monitor continues while we observe again.
                    first_failure = diagnostics
                    continue
                if attempt == 1:
                    status = 503 if exc.status == 409 else exc.status
                    error = _request_error('Host relay observation failed after one read-only GET retry. '
                                           'No native operation was retried.', status, diagnostics)
                    error.observation_transport_recovery = {
                        'attempts': 2, 'recovered': False, 'first_failure': first_failure,
                        'last_failure': diagnostics,
                    }
                    raise error from None
                if exc.status == 409:
                    raise LocalError('Host relay identity or request state conflicts; stop and inspect before restarting.', 503) from None
                raise
        # Invalid/malformed evidence and changes to the pinned identity are never
        # retryable, even if the GET that supplied them followed a transport retry.
        try:
            evidence = validate_attestation(response, self.model)
        except LocalError:
            if self._observation_connection is not None:
                self._observation_connection.close()
            raise
        pin = {k: copy.deepcopy(evidence[k]) for k in ('epoch', 'identity', 'assets', 'settings')}
        pin['predecessor'] = copy.deepcopy(evidence.get('predecessor'))
        with self._pin_lock:
            if self._pin is None:
                self._pin = pin
            elif _digest(self._pin) != _digest(pin):
                if self._observation_connection is not None:
                    self._observation_connection.close()
                raise LocalError('Host relay epoch, process, checkpoint or settings changed. Stop and restart deliberately.', 503)
            if first_failure is not None:
                self._observation_recovery_count += 1
                self._last_observation_recovery = {
                    'at': time.time(), 'attempts': 2, 'first_failure': first_failure,
                }
            evidence['observation_transport_recovery'] = {
                'count': self._observation_recovery_count,
                'last': copy.deepcopy(self._last_observation_recovery),
            }
            self.last_attestation = evidence
        return evidence

    def request(self, path, payload=None, *, timeout=30):
        if path in ('/models', '/models/status') and payload is None:
            return {'data': [self.attestation(timeout=min(timeout, 5))['model']]}
        if path not in ('/tokenize', '/chat/completions') or not isinstance(payload, dict):
            raise LocalError('Unsupported host relay operation.')
        if not _number(timeout) or not 0 < timeout <= 900:
            raise LocalError('Host relay request timeout must be positive and at most 900 seconds.')
        evidence = self.attestation()
        try:
            result = self._call(self.base_url[:-3] + '/relay/request',
                                {'path': path, 'payload': copy.deepcopy(payload),
                                 'epoch': evidence['epoch'], 'identity': evidence['identity']}, timeout=timeout)
        except LocalError as exc:
            if exc.status == 409:
                raise LocalError('Host relay rejected the pinned identity/request state. Stop; HTTP timeout is not cancellation.', 503) from None
            raise
        self.attestation()
        return result

    def check_server_tools(self, *, timeout=10):
        return self.attestation(timeout=min(timeout, 5))['health']

    def check_server_settings(self, *, timeout=10):
        return self.attestation(timeout=min(timeout, 5))['settings']

    def check_model(self, *, timeout=10):
        return self.attestation(timeout=min(timeout, 5))['model']

    def check_contract(self, *, timeout=10):
        return self.attestation(timeout=min(timeout, 5))['contract']

    def health(self, *, timeout=10):
        return self.attestation(timeout=min(timeout, 5))['health']
