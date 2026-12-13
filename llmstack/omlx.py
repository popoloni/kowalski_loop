"""Explicit loopback oMLX contract, without owning its process or loading weights.

Discovery and asset inspection do not tokenize or generate. ``count_tokens``
requires the native /v1/tokenize contract and may cause oMLX to load a model;
call it only when an inference operation has already been authorized.
"""
from __future__ import annotations

import copy
import errno
import hashlib
import http.client
import json
import math
import os
from pathlib import Path
import socket
import stat
import time
import urllib.error
import urllib.parse
import urllib.request

from .m4.common import CompletedRejection, LocalError, NoRedirect
from .generation_policy import reasoning_policy, sampler_defaults, validate_sampling, SAMPLERS


TOKEN_COUNT_CONTRACT = 'tokenize-v1'
_METADATA_FILES = (
    'config.json', 'tokenizer_config.json', 'tokenizer.json', 'tokenizer.model',
    'special_tokens_map.json', 'generation_config.json', 'chat_template.jinja',
    'vocab.json', 'vocab.txt', 'merges.txt', 'added_tokens.json',
)


def _local_path(value, label):
    if not isinstance(value, str) or not value.strip() or '\x00' in value:
        raise LocalError('oMLX ' + label + ' must be an explicit local path.')
    path = Path(value).expanduser()
    if not path.is_absolute():
        raise LocalError('oMLX ' + label + ' must be normalized to an absolute local path.')
    return str(path.absolute())


def _host_path(value, label):
    # These strings belong to macOS. Container symlinks, ~ and cwd must never
    # resolve or reinterpret them before the host attests the exact paths.
    if (not isinstance(value, str) or not value.startswith('/') or '\x00' in value
            or any(part in ('.', '..') for part in value.split('/'))):
        raise LocalError('Host relay ' + label + ' must be an explicit absolute host path without dot segments.')
    return value


def validate_model(model):
    """Return a structural copy; do not access credentials, models or the network."""
    if not isinstance(model, dict) or model.get('type') != 'omlx':
        raise LocalError('Expected an oMLX model configuration.')
    if any(key in model for key in ('api_key', 'token', 'authorization')):
        raise LocalError('Store oMLX credentials only in api_key_file, never in model configuration.')
    result = copy.deepcopy(model)
    reasoning_policy(result)
    sampler_defaults(result)
    if 'text_only' in result and type(result['text_only']) is not bool:
        raise LocalError('oMLX text_only must be an explicit Boolean.')
    transport = result.get('transport', 'local')
    if transport not in ('local', 'host-relay-v1'):
        raise LocalError('Unsupported oMLX transport.')
    relay = transport == 'host-relay-v1'
    if result.get('ownership') != 'external':
        raise LocalError("oMLX requires ownership='external'; its service is never adopted or stopped.")
    url = result.get('base_url')
    if not isinstance(url, str) or any(c.isspace() or ord(c) < 32 for c in url):
        raise LocalError('oMLX base_url must be an explicit loopback HTTP /v1 endpoint.')
    try:
        parsed = urllib.parse.urlsplit(url)
        port = parsed.port
        hosts = {'host.docker.internal'} if relay else {'127.0.0.1', '::1', 'localhost'}
        if (parsed.scheme != 'http' or parsed.hostname not in hosts
                or parsed.username is not None or parsed.password is not None
                or parsed.query or parsed.fragment or parsed.path.rstrip('/') != '/v1'
                or (port is not None and not 1 <= port <= 65535)):
            raise ValueError('unsupported endpoint')
    except (ValueError, TypeError) as exc:
        raise LocalError('oMLX base_url must be an explicit loopback HTTP /v1 endpoint without credentials, query or fragment.') from exc
    # A literal address avoids DNS/proxy-dependent interpretation of localhost.
    host = 'host.docker.internal' if relay else ('[::1]' if parsed.hostname == '::1' else '127.0.0.1')
    result['base_url'] = 'http://' + host + (':' + str(port) if port is not None else '') + '/v1'
    name = result.get('api_model')
    if (not isinstance(name, str) or not name or name != name.strip()
            or len(name) > 512 or any(ord(c) < 32 or ord(c) == 127 for c in name)):
        raise LocalError('oMLX api_model must be an explicit nonempty model ID.')
    path_normalizer = _host_path if relay else _local_path
    result['target'] = path_normalizer(result.get('target'), 'target')
    result['tokenizer_path'] = path_normalizer(result.get('tokenizer_path', result['target']), 'tokenizer_path')
    auth = result.setdefault('auth', 'bearer')
    if relay and auth != 'bearer':
        raise LocalError('The host relay requires its own private bearer key file.')
    if auth not in {'bearer', 'none'}:
        raise LocalError("oMLX auth must be 'bearer' or an explicit 'none'.")
    if auth == 'bearer':
        result['api_key_file'] = _local_path(result.get('api_key_file'), 'api_key_file')
    elif result.get('api_key_file') is not None:
        raise LocalError("oMLX auth='none' cannot also specify api_key_file.")
    contract = result.setdefault('token_count_contract', TOKEN_COUNT_CONTRACT)
    if contract != TOKEN_COUNT_CONTRACT:
        raise LocalError('oMLX requires the native tokenize-v1 contract; approximate token counting is not supported.')
    return result


def _server_profile_matches(model, evidence):
    """Keep native labels; VLM/HF-cache support requires an explicit text-only opt-in."""
    pair = (evidence.get('model_type'), evidence.get('engine_type'))
    if model.get('text_only') is True:
        return evidence.get('source_type') in ('local', 'hf_cache') and pair in (('llm', 'batched'), ('vlm', 'vlm'))
    return evidence.get('source_type') == 'local' and pair == ('llm', 'batched')


def _metadata(directory):
    if not directory.is_dir():
        raise LocalError('oMLX local model/tokenizer directory does not exist. No download was attempted.')
    paths = [directory / name for name in _METADATA_FILES]
    templates = directory / 'chat_templates'
    if templates.is_dir():
        paths.extend(sorted(templates.glob('*.jinja')))
    result = {}
    for path in paths:
        if not path.is_file():
            continue
        try:
            size = path.stat().st_size
            if size > 64 * 1024 * 1024:
                raise LocalError('oMLX tokenizer metadata exceeds the inspection size limit.')
            digest = hashlib.sha256()
            with path.open('rb') as stream:
                while block := stream.read(1024 * 1024):
                    digest.update(block)
            result[str(path.relative_to(directory))] = {'sha256': digest.hexdigest(), 'bytes': size}
        except OSError as exc:
            raise LocalError('Cannot inspect oMLX local model/tokenizer metadata.') from exc
    return result


def inspect_model_assets(model):
    """Fingerprint local config/tokenizer/template files; never read model weights.

    This records local evidence, not proof that the external server uses those
    paths. Runtime identity and native token counting are checked separately.
    """
    model = validate_model(model)
    if model.get('transport') == 'host-relay-v1':
        return OMLXClient(model).attestation()['assets']
    target = Path(model['target'])
    tokenizer = Path(model['tokenizer_path'])
    model_metadata = _metadata(target)
    tokenizer_metadata = model_metadata if tokenizer == target else _metadata(tokenizer)
    if 'config.json' not in model_metadata:
        raise LocalError('oMLX local model requires config.json for provenance.')
    if not {'tokenizer.json', 'tokenizer.model', 'vocab.json', 'vocab.txt'} & tokenizer_metadata.keys():
        raise LocalError('oMLX local tokenizer assets are missing; no tokenizer was downloaded.')
    evidence = {'model_metadata': model_metadata, 'tokenizer_metadata': tokenizer_metadata}
    fingerprint = hashlib.sha256(json.dumps(evidence, sort_keys=True, separators=(',', ':')).encode()).hexdigest()
    return dict(evidence, target=str(target), tokenizer_path=str(tokenizer),
                asset_fingerprint_sha256=fingerprint,
                verification_scope='Local config/tokenizer/template content only; external server paths and weights are not attested.')


def _read_key(model):
    if model['auth'] == 'none':
        return None
    path = Path(model['api_key_file'])
    try:
        flags = os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0)
        fd = os.open(path, flags)
        with os.fdopen(fd, 'r', encoding='utf-8') as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
                raise LocalError('oMLX API key file must be a regular private file (mode 0600).')
            key = stream.read(8193).strip()
    except (OSError, UnicodeError) as exc:
        raise LocalError('Cannot read the private oMLX API key file.') from exc
    if not key or len(key) > 8192 or any(c.isspace() or not 33 <= ord(c) <= 126 for c in key):
        raise LocalError('Invalid oMLX API key file content.')
    return key


def _safe_request_diagnostics(value):
    """Copy only bounded transport evidence, including from custom requesters."""
    if not isinstance(value, dict):
        return {}
    result = {}
    enums = {
        'category': {'http_error', 'timeout', 'connection_refused', 'connection_reset',
                     'connection_closed', 'socket_failure', 'dns_failure', 'invalid_json',
                     'response_too_large', 'invalid_response', 'request_failure'},
        'origin': {'remote_http', 'local_transport', 'local_response', 'unknown'},
        # urllib.open combines DNS/connect and waiting for response headers.
        'stage': {'connect_or_headers', 'body', 'decode', 'validate', 'request'},
        'error_type': {'gaierror', 'TimeoutError', 'ConnectionRefusedError', 'ConnectionResetError',
                       'IncompleteRead', 'RemoteDisconnected', 'BrokenPipeError', 'OSError', 'HTTPException'},
    }
    for key, allowed in enums.items():
        item = value.get(key)
        if isinstance(item, str) and item in allowed:
            result[key] = item
    for key in ('elapsed_seconds', 'timeout_seconds'):
        item = value.get(key)
        if type(item) in (int, float) and 0 <= item <= 1_000_000_000 and math.isfinite(item):
            result[key] = round(item, 3)
    status = value.get('http_status')
    if type(status) is int and 100 <= status <= 599 and result.get('origin') == 'remote_http':
        result['http_status'] = status
    # Diagnostic only: a native rejection does not establish settled inference.
    if (result.get('category') == 'http_error' and result.get('origin') == 'remote_http'
            and result.get('http_status') == 400
            and value.get('native_error_code') == 'prefill_memory_exceeded'):
        result['native_error_code'] = 'prefill_memory_exceeded'
    code = value.get('errno')
    if type(code) is int and -65535 <= code <= 65535 and result.get('origin') == 'local_transport':
        result['errno'] = code
    return result


def _request_error(message, status, diagnostics):
    evidence = _safe_request_diagnostics(diagnostics)
    detail = ', '.join(key + '=' + str(value) for key, value in evidence.items())
    error = LocalError(message + (' [' + detail + ']' if detail else ''), status)
    error.request_diagnostics = evidence
    return error


def _transport_category(exc):
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    if isinstance(reason, socket.gaierror):
        return 'dns_failure'
    if isinstance(reason, TimeoutError) or getattr(reason, 'errno', None) == errno.ETIMEDOUT:
        return 'timeout'
    if isinstance(reason, ConnectionRefusedError) or getattr(reason, 'errno', None) == errno.ECONNREFUSED:
        return 'connection_refused'
    if isinstance(reason, ConnectionResetError) or getattr(reason, 'errno', None) == errno.ECONNRESET:
        return 'connection_reset'
    if isinstance(reason, (http.client.IncompleteRead, http.client.RemoteDisconnected, BrokenPipeError)):
        return 'connection_closed'
    return 'socket_failure'


def _transport_details(exc):
    reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
    result = {}
    # Literal labels only: never derive a class name or text from the exception.
    for cls, label in (
        (socket.gaierror, 'gaierror'), (TimeoutError, 'TimeoutError'),
        (ConnectionRefusedError, 'ConnectionRefusedError'), (ConnectionResetError, 'ConnectionResetError'),
        (http.client.IncompleteRead, 'IncompleteRead'), (http.client.RemoteDisconnected, 'RemoteDisconnected'),
        (BrokenPipeError, 'BrokenPipeError'), (OSError, 'OSError'), (http.client.HTTPException, 'HTTPException'),
    ):
        if isinstance(reason, cls):
            result['error_type'] = label
            break
    if isinstance(reason, OSError) and type(reason.errno) is int:
        result['errno'] = reason.errno
    return result


def _native_http_error_code(exc):
    """Extract one literal diagnostic; never retain remote messages or fields."""
    try:
        if exc.code != 400:
            return None
        body = exc.read(8193)
        if len(body) > 8192:
            return None
        value = json.loads(body, parse_constant=lambda _value: (_ for _ in ()).throw(ValueError()))
        if (isinstance(value, dict) and value.get('type') == 'error'
                and isinstance(value.get('error'), dict)
                and value['error'].get('omlx_code') == 'prefill_memory_exceeded'):
            return 'prefill_memory_exceeded'
    except (OSError, http.client.HTTPException, ValueError, TypeError, RecursionError):
        # A failed/malformed diagnostic read must not replace the HTTP failure.
        pass
    finally:
        exc.close()
    return None


def _request_json(url, payload=None, *, token=None, timeout=30):
    """No proxies, redirects, retries or remote error bodies in diagnostics."""
    headers = {'Content-Type': 'application/json'}
    if token is not None:
        headers['Authorization'] = 'Bearer ' + token
    data = None if payload is None else json.dumps(payload, allow_nan=False).encode()
    request = urllib.request.Request(url, data=data, headers=headers)
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), NoRedirect())
    started = time.monotonic()
    stage = 'connect_or_headers'

    def failure(message, status, category, origin, **extra):
        return _request_error(message, status, dict(category=category, origin=origin, stage=stage,
                              elapsed_seconds=max(0, time.monotonic() - started),
                              timeout_seconds=timeout, **extra))

    try:
        with opener.open(request, timeout=timeout) as response:
            stage = 'body'
            body = response.read(16 * 1024 * 1024 + 1)
            if len(body) > 16 * 1024 * 1024:
                raise failure('oMLX response exceeds 16 MiB.', 502, 'response_too_large', 'local_response')
            stage = 'decode'
            return json.loads(body)
    except urllib.error.HTTPError as exc:
        # Error bodies may echo credentials/prompts: do not log or interpolate them.
        status = exc.code if type(exc.code) is int and 100 <= exc.code <= 599 else 502
        native_error_code = _native_http_error_code(exc)
        raise failure('oMLX HTTP request failed (status ' + str(status) + ').', status,
                      'http_error', 'remote_http', http_status=status,
                      native_error_code=native_error_code) from None
    except (urllib.error.URLError, TimeoutError, OSError, http.client.HTTPException) as exc:
        reason = exc.reason if isinstance(exc, urllib.error.URLError) else exc
        if (isinstance(reason, http.client.HTTPException)
                and not isinstance(reason, (http.client.RemoteDisconnected, http.client.IncompleteRead))):
            # Invalid HTTP syntax/protocol is evidence of a bad response, not a
            # transient socket failure eligible for an observational GET retry.
            raise failure('oMLX returned an invalid HTTP response.', 502,
                          'invalid_response', 'local_response') from None
        raise failure('oMLX transport failed. Timeout is not cancellation; no native operation was retried.',
                      502, _transport_category(exc), 'local_transport', **_transport_details(exc)) from None
    except (json.JSONDecodeError, UnicodeError):
        raise failure('oMLX returned invalid JSON.', 502, 'invalid_json', 'local_response') from None


# oMLX error codes that mean a finished generation whose tool call could not be parsed (nothing was delivered).
COMPLETED_REJECTION_CODES = ('invalid_tool_call', 'incomplete_tool_call')


class OMLXClient:
    """Authenticated operations pinned to one model and the tokenize-v1 contract."""
    def __new__(cls, model, *, requester=None):
        if cls is OMLXClient and isinstance(model, dict) and model.get('transport') == 'host-relay-v1':
            from .omlx_relay import OMLXRelayClient
            return object.__new__(OMLXRelayClient)
        return object.__new__(cls)

    def __init__(self, model, *, requester=None):
        self.model = validate_model(model)
        self.base_url = self.model['base_url']
        self.api_model = self.model['api_model']
        self._requester = requester or _request_json

    def _call(self, url, payload=None, *, timeout=30):
        if isinstance(timeout, bool) or not isinstance(timeout, (int, float)) or not math.isfinite(timeout) or timeout <= 0:
            raise LocalError('oMLX timeout must be a positive finite number.')
        key = _read_key(self.model)
        started = time.monotonic()
        try:
            result = self._requester(url, payload, token=key, timeout=timeout)
        except LocalError as exc:
            # Also sanitize injected/custom transports which may echo auth headers.
            status = exc.status if type(exc.status) is int and 100 <= exc.status <= 599 else 502
            diagnostics = dict(category='request_failure', origin='unknown', stage='request',
                               elapsed_seconds=max(0, time.monotonic() - started), timeout_seconds=timeout)
            diagnostics.update(_safe_request_diagnostics(getattr(exc, 'request_diagnostics', None)))
            raise _request_error('oMLX request failed (status ' + str(status) + '). No native operation was retried.',
                                 status, diagnostics) from None
        if not isinstance(result, dict):
            raise _request_error('oMLX response must be a JSON object.', 502,
                                 dict(category='invalid_response', origin='local_response', stage='validate',
                                      elapsed_seconds=max(0, time.monotonic() - started), timeout_seconds=timeout))
        return result

    def request(self, path, payload=None, *, timeout=30):
        if path not in ('/models', '/models/status', '/chat/completions', '/tokenize'):
            raise LocalError('Unsupported oMLX API operation.')
        return self._call(self.base_url + path, payload, timeout=timeout)

    def health(self, *, timeout=10):
        return self._call(self.base_url[:-3] + '/health', timeout=timeout)

    def check_server_tools(self, *, timeout=10):
        """Require a healthy service with its external MCP manager absent.

        oMLX can add tools to client requests. Such additions would escape the
        gateway's advertised tool inventory, so their absence must be explicit.
        """
        health = self.health(timeout=timeout)
        if health.get('status') != 'healthy':
            raise LocalError('oMLX is not healthy; readiness is not established.', 503)
        if 'mcp' not in health or health['mcp'] is not None:
            raise LocalError('oMLX external MCP must be disabled with health.mcp=null; an absent or ambiguous field is not proof.', 503)
        return {'status': 'healthy', 'mcp': None, 'server_tools_disabled': True}

    def check_server_settings(self, *, timeout=10):
        """Read-only attestation of model path and prompt-affecting settings.

        The administrative inventory needs the server's main API key. Discovery
        alone cannot attest which local checkpoint or prompt transforms it uses.
        Exposed profiles are deliberately outside this adapter's narrow contract.
        """
        response = self._call(self.base_url[:-3] + '/admin/api/models', timeout=timeout)
        models = response.get('models')
        if not isinstance(models, list) or not all(isinstance(item, dict) for item in models):
            raise LocalError('oMLX administrative model inventory is unavailable or invalid.', 503)
        matches = []
        for item in models:
            settings = item.get('settings')
            alias = settings.get('model_alias') if isinstance(settings, dict) else None
            if item.get('id') == self.api_model or alias == self.api_model:
                matches.append(item)
        if len(matches) != 1:
            raise LocalError('oMLX api_model must uniquely match an administrative model ID or model_alias; exposed profiles are unsupported.', 503)
        item = matches[0]
        if (not isinstance(item.get('id'), str) or not item['id']
                or not _server_profile_matches(self.model, item)):
            raise LocalError('oMLX requires an attested local text model with the batched MLX engine; '
                             'native VLM/HF-cache models require explicit text_only=true and a supported native engine.', 503)
        if item.get('distributed') is not False:
            raise LocalError('oMLX distributed execution must be explicitly disabled; native model/engine labels alone do not attest a single local engine.', 503)
        path = item.get('model_path')
        if not isinstance(path, str) or not Path(path).is_absolute():
            raise LocalError('oMLX did not attest an absolute local model path.', 503)
        try:
            target = Path(self.model['target']).resolve(strict=True)
            tokenizer = Path(self.model['tokenizer_path']).resolve(strict=True)
            served = Path(path).resolve(strict=True)
        except (OSError, RuntimeError):
            raise LocalError('oMLX model/tokenizer paths cannot be verified locally.', 503) from None
        if not target.is_dir() or served != target or tokenizer != target:
            raise LocalError('oMLX served model and tokenizer paths must match the configured local target.', 503)
        settings = item.get('settings')
        required = {'model_alias', 'max_tool_result_tokens', 'guided_grammar_enabled',
                    'chat_template_kwargs', 'forced_ct_kwargs', 'enable_thinking',
                    'preserve_thinking', 'thinking_budget_enabled', 'external_engine', 'lora_adapter',
                    'specprefill_enabled'}
        if not isinstance(settings, dict) or not required.issubset(settings):
            raise LocalError('oMLX prompt-affecting settings are incomplete; exact admission cannot be established.', 503)
        trim = settings['max_tool_result_tokens']
        if trim is not None and (type(trim) not in (int, float) or trim != 0):
            raise LocalError('oMLX max_tool_result_tokens must be disabled (null or zero); hidden tool-result truncation is unsupported.', 503)
        if settings['guided_grammar_enabled'] is not False:
            raise LocalError('oMLX guided grammar must be explicitly disabled for the tokenize-v1 contract.', 503)
        if settings['thinking_budget_enabled'] is not False:
            raise LocalError('oMLX persisted thinking budget must be disabled; the common configuration supplies the request budget.', 503)
        if settings.get('force_sampling') is not False:
            raise LocalError('oMLX per-model force_sampling must be explicitly false so submitted samplers take precedence.', 503)
        if settings['specprefill_enabled'] is not False:
            raise LocalError('oMLX SpecPrefill must be explicitly disabled; generation-only sparse prefill is outside the tokenize-v1 contract.', 503)
        if settings['external_engine'] is not None or settings['lora_adapter'] is not None:
            raise LocalError('oMLX external engines and LoRA adapters are outside this local checkpoint contract.', 503)
        template = settings['chat_template_kwargs']
        forced = settings['forced_ct_kwargs']
        allowed = {'enable_thinking', 'preserve_thinking'}
        if template is None:
            template = {}
        if (not isinstance(template, dict) or set(template) - allowed
                or any(type(value) is not bool for value in template.values())):
            raise LocalError('oMLX chat template options outside the two explicit thinking controls are unsupported.', 503)
        if forced is None:
            forced = []
        if not isinstance(forced, list) or not all(isinstance(key, str) and key in allowed for key in forced):
            raise LocalError('oMLX forced chat-template options are unsupported or ambiguous.', 503)
        effective = dict(template)
        policy = reasoning_policy(self.model)
        for key in allowed:
            value = settings[key]
            if value is not None:
                if type(value) is not bool:
                    raise LocalError('oMLX thinking settings must be Boolean or null.', 503)
                effective[key] = value
            # The same explicit request value is used by tokenize and chat.
            if key not in forced:
                effective[key] = policy['enabled']
            if effective.get(key) is not policy['enabled']:
                raise LocalError('oMLX forces a conflicting thinking option or leaves it unknown; the configured request policy cannot be guaranteed.', 503)
        try:
            fingerprint = hashlib.sha256(json.dumps(settings, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()
        except (TypeError, ValueError):
            raise LocalError('oMLX settings cannot be fingerprinted as finite JSON.', 503) from None
        return {'model_id': item.get('id'), 'api_model': self.api_model,
                'model_path': str(served), 'tokenizer_path': str(tokenizer),
                'source_type': item['source_type'], 'model_type': item['model_type'], 'engine_type': item['engine_type'],
                'distributed': item['distributed'], 'specprefill_enabled': settings['specprefill_enabled'],
                **({'text_only': True} if self.model.get('text_only') is True else {}),
                'token_count_contract': TOKEN_COUNT_CONTRACT,
                'settings_fingerprint_sha256': fingerprint,
                'effective_chat_template_kwargs': effective,
                'reasoning_policy': policy, 'per_model_force_sampling': False,
                'tool_result_truncation_disabled': True,
                'verification_scope': 'Administrative model path and prompt settings; no model load or generation invoked.'}

    def models(self, *, timeout=10):
        result = self.request('/models', timeout=timeout)
        data = result.get('data')
        if not isinstance(data, list) or not all(isinstance(item, dict) for item in data):
            raise LocalError('oMLX returned an invalid model catalogue.', 502)
        return data

    def check_model(self, *, timeout=10):
        """GET discovery only. An advertised model is not generation readiness."""
        matches = [item for item in self.models(timeout=timeout) if item.get('id') == self.api_model]
        if len(matches) != 1:
            raise LocalError('The explicit oMLX api_model is not uniquely advertised. No default model was substituted.', 503)
        return matches[0]

    def check_contract(self, *, timeout=10):
        """GET schema only; never invoke tokenization during preflight."""
        schema = self._call(self.base_url[:-3] + '/openapi.json', timeout=timeout)
        paths = schema.get('paths')
        route = paths.get('/v1/tokenize') if isinstance(paths, dict) else None
        if not isinstance(route, dict) or not isinstance(route.get('post'), dict):
            raise LocalError('oMLX does not advertise /v1/tokenize. The exact tokenize-v1 contract is required; no approximate fallback is available.', 503)
        if reasoning_policy(self.model)['enabled']:
            schemas = schema.get('components', {}).get('schemas', {})
            required = {'ChatCompletionRequest': {'thinking_budget', 'chat_template_kwargs', 'messages'},
                        'TokenizeChatRequest': {'chat_template_kwargs', 'messages'},
                        'Message': {'reasoning_content'}}
            if any(not fields.issubset(schemas.get(name, {}).get('properties', {}))
                   for name, fields in required.items()):
                raise LocalError('oMLX schema does not attest thinking_budget and native reasoning history on the chat/tokenize routes.', 503)
        return {'token_count_contract': TOKEN_COUNT_CONTRACT, 'tokenize_endpoint': '/v1/tokenize',
                'reasoning_policy': reasoning_policy(self.model),
                'verification_scope': 'Advertised API schema only; no tokenizer, model load or generation invoked.'}

    def _check_request(self, payload, *, tokenize=False):
        if not isinstance(payload, dict) or payload.get('model') != self.api_model:
            raise LocalError('oMLX request model must match the configured api_model.')
        # Native tokenization receives a projection of the validated generation
        # request. Its schema has no output/sampler/budget fields; it must retain
        # exactly the same conversation and explicit template policy.
        if tokenize and set(payload) - {'model', 'messages', 'tools', 'chat_template_kwargs'}:
            raise LocalError('oMLX tokenize requests cannot include generation-only or unsupported fields.')
        if tokenize and (not isinstance(payload.get('messages'), list) or not payload['messages']):
            raise LocalError('oMLX tokenization requires nonempty messages.')
        if self.model.get('text_only') is True:
            allowed = {'model', 'messages', 'tools', 'tool_choice', 'chat_template_kwargs',
                       'stream', 'max_tokens', 'stop', 'thinking_budget', *SAMPLERS}
            if set(payload) - allowed:
                raise LocalError('oMLX text_only requests cannot include unsupported or multimedia input fields.')
            messages = payload.get('messages')
            if not isinstance(messages, list) or not messages:
                raise LocalError('oMLX text_only requests require nonempty text messages.')
            for message in messages:
                if (not isinstance(message, dict)
                        or set(message) - {'role', 'content', 'tool_calls', 'tool_call_id', 'name', 'reasoning_content'}
                        or message.get('role') not in ('system', 'user', 'assistant', 'tool')
                        or (message.get('content') is not None and not isinstance(message['content'], str))):
                    raise LocalError('oMLX text_only messages must contain text strings or null; multimedia and rich content parts are unsupported.')
        if payload.get('stream') not in (None, False):
            raise LocalError('The managed oMLX adapter supports buffered completions only.')
        if any(key in payload for key in ('reasoning_effort', 'response_format')):
            raise LocalError('oMLX reasoning/grammar overrides are outside the exact-tokenization contract.')
        policy = reasoning_policy(self.model, output_tokens=payload.get('max_tokens'))
        if policy['enabled'] and not tokenize:
            if type(payload.get('thinking_budget')) is not int or payload['thinking_budget'] != policy['budget_tokens']:
                raise LocalError('oMLX thinking_budget must match the configured bounded reasoning policy.')
        elif 'thinking_budget' in payload:
            raise LocalError('oMLX thinking_budget overrides are disabled in off mode.')
        for message in payload.get('messages', []):
            if isinstance(message, dict) and 'reasoning_content' in message:
                if (not policy['enabled'] or message.get('role') != 'assistant'
                        or not isinstance(message['reasoning_content'], str)):
                    raise LocalError('Only reasoning-enabled assistant history may contain string reasoning_content.')
        validate_sampling({key: payload[key] for key in SAMPLERS if key in payload})
        kwargs = payload.get('chat_template_kwargs')
        if kwargs != policy['chat_template_kwargs'] or any(type(v) is not bool for v in kwargs.values()):
            raise LocalError('oMLX requires explicit enable_thinking and preserve_thinking matching the configured policy for counting and generation.')
        if payload.get('tool_choice') == 'none' and payload.get('tools'):
            raise LocalError('Remove tools before oMLX counting and generation when tool_choice is none.')

    def chat(self, payload, *, timeout=300):
        self._check_request(payload)
        wire_payload = dict(payload)
        for key, value in sampler_defaults(self.model).items():
            wire_payload.setdefault(key, value)
        # The gateway checks required/named selections after generation. The
        # native tokenizer has auto semantics and cannot enforce tool_choice.
        wire_payload.pop('tool_choice', None)
        response = self.request('/chat/completions', wire_payload, timeout=timeout)
        error = response.get('error')
        if isinstance(error, dict) and 'choices' not in response:
            # oMLX's JSON keepalive has already sent HTTP 200, so a failure arrives as an error object in the body.
            code = error.get('code')
            if code in COMPLETED_REJECTION_CODES:
                raise CompletedRejection(f'oMLX completed the generation but rejected its own output ({code}); '
                                         'no tool call was delivered or executed.', 502)
            raise LocalError(f'oMLX returned an error object ({code or error.get("type") or "unclassified"}): '
                             f'{str(error.get("message", ""))[:300]}', 502)
        if response.get('model') != self.api_model:
            raise LocalError('oMLX response.model does not match the configured api_model.', 502)
        return response

    def count_tokens(self, payload, *, timeout=45):
        """Native exact tokens; may load weights. No Anthropic/estimated fallback."""
        self._check_request(payload)
        data = {key: copy.deepcopy(payload[key]) for key in ('model', 'messages', 'tools', 'chat_template_kwargs') if key in payload}
        if not isinstance(data.get('messages'), list) or not data['messages']:
            raise LocalError('oMLX tokenization requires nonempty messages.')
        try:
            response = self.request('/tokenize', data, timeout=timeout)
        except LocalError as exc:
            if exc.status in (404, 405):
                raise LocalError('oMLX /v1/tokenize is unavailable. Exact native tokenization is required; generation was not submitted.', 503) from None
            raise
        count, maximum, tokens = response.get('count'), response.get('max_model_len'), response.get('tokens')
        if (type(count) is not int or count < 1 or type(maximum) is not int or maximum < 1
                or not isinstance(tokens, list) or len(tokens) != count
                or any(type(token) is not int or token < 0 for token in tokens)):
            raise LocalError('oMLX returned an invalid exact-tokenization response.', 502)
        if 'model' in response and response['model'] != self.api_model:
            raise LocalError('oMLX tokenization model identity does not match api_model.', 502)
        return {'input_tokens': count, 'max_model_len': maximum,
                'method': 'omlx-native-tokenize-v1', 'counter_revision': TOKEN_COUNT_CONTRACT,
                'token_ids_sha256': hashlib.sha256(json.dumps(tokens, separators=(',', ':')).encode()).hexdigest()}
