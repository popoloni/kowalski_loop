"""Host-only, authenticated oMLX observer and two-operation relay.

The Mac retains the model paths, Metal process identity and main oMLX key.
No model is started/stopped; GET attestation never tokenizes or generates.
RSS observations describe process trees, not physical Metal allocations or a
combined host/container RAM guarantee. Persistent uncertainty forbids reuse of
the same native process after an interrupted operation.
"""
from __future__ import annotations

import argparse
import copy
import fcntl
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import math
import os
from pathlib import Path
import platform
import stat
import sys
import threading
import time
import uuid

import psutil

from .m4.common import LocalError
from .omlx import OMLXClient, _read_key, _safe_request_diagnostics, inspect_model_assets, validate_model
from .omlx_runtime import listener_identity
from .workflows.resources import _root_process, _collect_psutil, _collect_ps_table, host_chip

PROTOCOL = 'omlx-host-relay-v1'
MAX_BODY = 16 * 1024 * 1024
NATIVE_LIMIT_BYTES = 55 * 2**30  # Explicit 50-GiB native RSS policy + 10%.
KEEPALIVE_IDLE_SECONDS = 5


class AuditLog:
    """Append sanitized timing records immediately; never HTTP content."""
    def __init__(self, path=None):
        self.lock = threading.Lock()
        self.fd = None
        if path is not None:
            self.fd = os.open(path, os.O_APPEND | os.O_CREAT | os.O_WRONLY
                              | getattr(os, 'O_NOFOLLOW', 0) | getattr(os, 'O_NONBLOCK', 0), 0o600)
            info = os.fstat(self.fd)
            if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
                os.close(self.fd)
                self.fd = None
                raise LocalError('The relay audit log must be a private regular file.')

    def __call__(self, record):
        line = json.dumps(record, sort_keys=True, allow_nan=False) + '\n'
        with self.lock:
            if self.fd is None:
                sys.stderr.write(line)
                sys.stderr.flush()
            else:
                remaining = line.encode()
                while remaining:
                    written = os.write(self.fd, remaining)
                    if not written: raise OSError('audit write incomplete')
                    remaining = remaining[written:]

    def close(self):
        with self.lock:
            if self.fd is not None:
                os.close(self.fd)
                self.fd = None


def _identity(value):
    if (not isinstance(value, dict) or type(value.get('pid')) is not int or value['pid'] <= 0
            or type(value.get('create_time')) not in (int, float)
            or not math.isfinite(value['create_time']) or value['create_time'] <= 0
            or value.get('namespace', 'macos-host') != 'macos-host'):
        raise LocalError('The Mac native process identity is unavailable.', 503)
    return {'pid': value['pid'], 'create_time': value['create_time'], 'namespace': 'macos-host'}


class HostMemory:
    """Use the existing RSS-tree collector and its macOS process-table fallback."""
    def __init__(self, model):
        self.model = model
        self.pid = os.getpid()
        self.born = psutil.Process(self.pid).create_time()
        self.chip = host_chip()

    @staticmethod
    def _tree(label, identity):
        process, error = _root_process(label, identity['pid'], identity['create_time'])
        if error or process is None:
            return {}, [error or label + ':root unavailable'], False
        observed, errors = _collect_psutil([(label, process)])
        fallback = False
        if errors or identity['pid'] not in observed:
            replacement, failures = _collect_ps_table([identity['pid']])
            if not failures and identity['pid'] in replacement:
                observed, errors, fallback = replacement, [], True
            else:
                errors += failures or [label + ':RSS unavailable']
        # A successful fallback must not hide a PID reused during collection.
        _, identity_error = _root_process(label, identity['pid'], identity['create_time'])
        if identity_error:
            errors.append(identity_error)
        return observed, errors, fallback

    def __call__(self, identity):
        native, errors, fallback = self._tree('external-backend', identity)
        observer, observer_errors, observer_fallback = self._tree(
            'manager', {'pid': self.pid, 'create_time': self.born})
        errors += observer_errors
        # Avoid double charging should a process happen to occur in both trees.
        observer = {pid: rss for pid, rss in observer.items() if pid not in native}
        total = available = swap = None
        try:
            vm = psutil.virtual_memory()
            total, available, swap = vm.total, vm.available, psutil.swap_memory().used
        except (psutil.Error, OSError):
            errors.append('host memory counters unavailable')
        payload = None
        try:
            payload = sum(path.stat().st_size for path in Path(self.model['target']).glob('*.safetensors') if path.is_file())
        except OSError:
            errors.append('weight payload size unavailable')
        return {
            'host_total_bytes': total, 'host_available_bytes': available, 'swap_used_bytes': swap,
            'native_rss_bytes': sum(native.values()) if identity['pid'] in native else None,
            'observer_rss_bytes': sum(observer.values()) if not observer_errors else None,
            'weight_payload_bytes': payload, 'host_platform': platform.platform(), 'host_chip': self.chip,
            'observation_complete': not errors, 'observation_errors': errors[:8],
            'observation_fallback_used': fallback or observer_fallback,
            'native_limit_nominal_gib': 50, 'native_limit_tolerance_percent': 10,
            'native_limit_effective_gib': 55, 'native_limit_bytes': NATIVE_LIMIT_BYTES,
            'scope': 'Mac native and observer process-tree RSS; container accounted separately; not total Metal or combined host/container capacity',
            'hard_os_limit': False, 'metal_allocation_bytes': None,
        }


class HostRelay:
    def __init__(self, model, relay_key, state_dir, *, client=None,
                 identity_reader=listener_identity, assets_reader=inspect_model_assets,
                 memory_reader=None, clock=time.time, timeout=900,
                 reconcile_idle_predecessor=False, audit=None):
        if isinstance(model, dict) and model.get('transport') == 'host-relay-v1':
            raise LocalError('The host relay requires a direct local oMLX model specification.')
        self.model = validate_model(model)
        if (not isinstance(relay_key, str) or len(relay_key) < 32 or len(relay_key) > 8192
                or any(not 33 <= ord(char) <= 126 for char in relay_key)):
            raise LocalError('Use a separate private relay key of at least 32 printable characters.')
        if type(timeout) not in (int, float) or not math.isfinite(timeout) or not 0 < timeout <= 900:
            raise LocalError('The host relay timeout must be positive and at most 900 seconds.')
        if client is None:
            native_key = _read_key(self.model)
            if native_key is not None and hmac.compare_digest(native_key, relay_key):
                raise LocalError('The relay key must differ from the host oMLX main API key.')
        self.key, self.timeout, self.clock = relay_key, timeout, clock
        self.client = client or OMLXClient(self.model)
        self.identity_reader, self.assets_reader = identity_reader, assets_reader
        self.memory_reader = memory_reader or HostMemory(self.model)
        self.epoch = str(uuid.uuid4())
        self.audit_sink = audit
        self.audit_context = threading.local()
        self.operation_lock, self.state_lock = threading.Lock(), threading.RLock()
        self.stopping = threading.Event()
        self.fault = None
        self.state_dir = Path(state_dir).absolute()
        if self.state_dir.is_symlink():
            raise LocalError('The relay state directory must not be a symlink.')
        self.state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        self.state_path = self.state_dir / 'relay-state.json'
        self.lock_fd = os.open(self.state_dir / 'relay.lock', os.O_CREAT | os.O_RDWR | getattr(os, 'O_NOFOLLOW', 0), 0o600)
        try:
            try:
                fcntl.flock(self.lock_fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise LocalError('Another observer owns this relay state directory.', 409) from None
            self.identity = _identity(self._phase('startup.identity', lambda: self.identity_reader(self.model)))
            previous = self._read_state()
            if (previous and previous['status'] in ('active', 'uncertain')
                    and _identity(previous['identity']) == self.identity):
                raise LocalError('The same oMLX process has an unfinished or uncertain prior operation. Deliberately restart oMLX before a new attachment; it has not been terminated.', 503)
            self.predecessor = None
            if (reconcile_idle_predecessor is True and previous
                    and previous['status'] == 'idle' and _identity(previous['identity']) == self.identity):
                # The older v1 state deliberately retained no operation ID. Its
                # durable idle transition still followed a complete response and
                # post-check. Preserve that evidence without inventing an ID.
                self.predecessor = {
                    'epoch': previous['epoch'], 'identity': copy.deepcopy(self.identity),
                    'status': 'idle', 'idle_persisted_at': previous['updated_at'],
                    'proof': 'durable-idle-before-epoch-rotation-v1',
                }
                for key in ('last_completed_operation_id', 'last_completed_at'):
                    if key in previous: self.predecessor[key] = previous[key]
            verification_started = time.monotonic()
            self.assets = self._phase('startup.assets', lambda: self.assets_reader(self.model))
            self.settings = self._phase('startup.settings', self.client.check_server_settings)
            self.contract_evidence = {
                'assets': copy.deepcopy(self.assets), 'settings': copy.deepcopy(self.settings),
                'contract': self._phase('startup.schema', self.client.check_contract),
                'health': self._phase('startup.health', self.client.check_server_tools),
                'model': self._phase('startup.model', self.client.check_model),
            }
            self.contract_verified_at = float(self.clock())
            self.contract_verification_timings = {'total_seconds': time.monotonic() - verification_started}
            self.state = {'protocol': PROTOCOL, 'epoch': self.epoch, 'identity': self.identity,
                          'status': 'idle', 'updated_at': float(self.clock()),
                          'predecessor': copy.deepcopy(self.predecessor)}
            self._persist()
            self._audit('relay.ready', state='idle')
        except BaseException:
            os.close(self.lock_fd)
            self.lock_fd = None
            raise

    @staticmethod
    def _error_type(exc):
        for kind in (LocalError, TimeoutError, BrokenPipeError, ConnectionResetError, OSError):
            if isinstance(exc, kind): return kind.__name__
        return 'unexpected'

    def _audit(self, event, **fields):
        if self.audit_sink is None: return
        record = {'schema': 'omlx-host-audit-v1', 'at': float(self.clock()),
                  'event': event, 'epoch': self.epoch, 'thread_id': threading.get_ident()}
        for key in ('request_id', 'operation_id', 'operation_stage', 'native_path'):
            value = getattr(self.audit_context, key, None)
            if value is not None: record[key] = value
        record.update(fields)
        try: self.audit_sink(record)
        except Exception:
            # Diagnostics cannot change native submission/uncertainty semantics.
            # No original exception text is safe to put in this fallback.
            try:
                sys.stderr.write('oMLX relay diagnostic audit unavailable.\n')
                sys.stderr.flush()
            except OSError:
                pass

    def _phase(self, phase, operation):
        started = time.monotonic()
        self._audit('phase.begin', phase=phase)
        status, error_type = 'ok', None
        diagnostic = {}
        try:
            return operation()
        except BaseException as exc:
            status, error_type = 'error', self._error_type(exc)
            if phase == 'native.request' and isinstance(exc, LocalError):
                code = _safe_request_diagnostics(getattr(exc, 'request_diagnostics', None)).get('native_error_code')
                if code is not None:
                    diagnostic['native_error_code'] = code
            if getattr(self.audit_context, 'error_phase', None) is None:
                self.audit_context.error_phase = phase
            raise
        finally:
            self._audit('phase.end', phase=phase, status=status, error_type=error_type,
                        elapsed_seconds=time.monotonic() - started, **diagnostic)

    def _read_state(self):
        try:
            fd = os.open(self.state_path, os.O_RDONLY | getattr(os, 'O_NOFOLLOW', 0))
        except FileNotFoundError:
            return None
        except OSError:
            raise LocalError('Cannot safely read the persistent relay state.', 503) from None
        try:
            with os.fdopen(fd, 'r') as stream:
                info = os.fstat(stream.fileno())
                if not stat.S_ISREG(info.st_mode) or info.st_mode & 0o077:
                    raise ValueError('not private regular state')
                value = json.loads(stream.read(65537))
            if (not isinstance(value, dict) or value.get('protocol') != PROTOCOL
                    or value.get('status') not in ('idle', 'active', 'uncertain')
                    or not isinstance(value.get('epoch'), str)
                    or str(uuid.UUID(value['epoch'])) != value['epoch']
                    or type(value.get('updated_at')) not in (int, float)
                    or not math.isfinite(value['updated_at']) or value['updated_at'] <= 0):
                raise ValueError('invalid state')
            _identity(value.get('identity'))
            return value
        except (OSError, ValueError, UnicodeError):
            raise LocalError('Persistent relay state is invalid; do not discard evidence of an unfinished request.', 503) from None

    def _persist(self):
        self.state['updated_at'] = float(self.clock())
        temporary = self.state_dir / ('.relay-' + uuid.uuid4().hex)
        try:
            fd = os.open(temporary, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            with os.fdopen(fd, 'w') as stream:
                json.dump(self.state, stream, allow_nan=False)
                stream.flush()
                os.fsync(stream.fileno())
            os.replace(temporary, self.state_path)
            directory_fd = os.open(self.state_dir, os.O_RDONLY)
            try: os.fsync(directory_fd)
            finally: os.close(directory_fd)
        finally:
            if temporary.exists(): temporary.unlink()

    def _uncertain(self, reason):
        with self.state_lock:
            self.fault = reason
            self.state['status'] = 'uncertain'
            self.state['error'] = reason
            self._phase('state.persist_uncertain', self._persist)

    def _verify_contract(self):
        """Full native discovery only at startup and operation boundaries.

        Native MLX prefill may occupy the service event loop. Budget polling
        must not await these HTTP endpoints while generation is in progress.
        """
        started = time.monotonic()
        timings = {}
        def measured(label, operation):
            before = time.monotonic()
            try: return self._phase('contract.' + label, operation)
            finally: timings[label + '_seconds'] = time.monotonic() - before
        if _identity(measured('identity_before', lambda: self.identity_reader(self.model))) != self.identity:
            raise LocalError('The pinned host oMLX process changed; deliberate reattachment is required.', 503)
        assets = measured('assets', lambda: self.assets_reader(self.model))
        settings = measured('settings', self.client.check_server_settings)
        if assets != self.assets or settings != self.settings:
            raise LocalError('Pinned model assets or oMLX settings changed; request admission or completion cannot be verified.', 503)
        contract = measured('schema', self.client.check_contract)
        health = measured('health', self.client.check_server_tools)
        model = measured('model', self.client.check_model)
        if _identity(measured('identity_after', lambda: self.identity_reader(self.model))) != self.identity:
            raise LocalError('The pinned host oMLX process changed during contract verification.', 503)
        with self.state_lock:
            self.contract_evidence = {'assets': assets, 'settings': settings,
                                      'model': model, 'contract': contract, 'health': health}
            self.contract_verified_at = float(self.clock())
            timings['total_seconds'] = time.monotonic() - started
            self.contract_verification_timings = timings

    def _observation(self, *, verify_contract=False):
        if verify_contract:
            self._verify_contract()
        started = time.monotonic()
        if _identity(self._phase('observation.identity', lambda: self.identity_reader(self.model))) != self.identity:
            raise LocalError('The pinned host oMLX process changed; deliberate reattachment is required.', 503)
        identity_done = time.monotonic()
        memory = self._phase('observation.memory', lambda: self.memory_reader(self.identity))
        memory_done = time.monotonic()
        with self.state_lock:
            evidence = copy.deepcopy(self.contract_evidence)
            verified_at = self.contract_verified_at
            verification_timings = copy.deepcopy(self.contract_verification_timings)
        return dict(evidence, protocol=PROTOCOL, epoch=self.epoch, sampled_at=float(self.clock()),
                    identity=copy.deepcopy(self.identity), memory=memory,
                    contract_verified_at=verified_at,
                    observation_timings={'identity_seconds': identity_done - started,
                                         'memory_seconds': memory_done - identity_done,
                                         'total_seconds': time.monotonic() - started},
                    contract_verification_timings=verification_timings,
                    contract_verification_scope='Pinned metadata verified at startup and before/after every native operation; sampled_at covers live identity and memory only.',
                    predecessor=copy.deepcopy(self.predecessor))

    def attestation(self):
        with self.state_lock:
            if self.fault or self.stopping.is_set() or self.state['status'] == 'uncertain':
                raise LocalError('Host relay state is uncertain or stopped; reattachment requires review.', 503)
        result = self._observation()
        with self.state_lock:
            if self.fault or self.stopping.is_set() or self.state['status'] == 'uncertain':
                raise LocalError('Host relay became uncertain during attestation.', 503)
            result['request_state'] = self.state['status']
            result['contract_verification_pending'] = self.state['status'] == 'active'
            result['accepting_requests'] = not self.fault and not self.stopping.is_set()
        return result

    @staticmethod
    def _check_memory(memory):
        if not isinstance(memory, dict) or memory.get('observation_complete') is not True:
            raise LocalError('Mac memory accounting is incomplete; no native request is admitted.', 503)
        native = memory.get('native_rss_bytes')
        if type(native) is not int or native < 0:
            raise LocalError('Mac native RSS is unavailable.', 503)
        if native > NATIVE_LIMIT_BYTES:
            raise LocalError('Mac native RSS exceeds 50 GiB plus the explicit 10% allowance. oMLX was not terminated.', 503)

    def request(self, envelope):
        if (not isinstance(envelope, dict) or set(envelope) != {'path', 'payload', 'epoch', 'identity'}
                or envelope.get('path') not in ('/tokenize', '/chat/completions')):
            raise LocalError('Only the two explicit native relay operations are allowed.', 400)
        if (envelope['epoch'] != self.epoch or _identity(envelope['identity']) != self.identity
                or envelope['identity'] != self.identity):
            raise LocalError('The relay epoch or pinned host identity changed; no request was submitted.', 409)
        self.client._check_request(envelope['payload'], tokenize=envelope['path'] == '/tokenize')
        if not self.operation_lock.acquire(blocking=False):
            raise LocalError('Only one native relay operation may be in flight.', 429)
        started = time.monotonic()
        self.audit_context.operation_id = str(uuid.uuid4())
        self.audit_context.native_path = envelope['path']
        self.audit_context.operation_stage = 'precheck'
        self.audit_context.error_phase = None
        self._audit('operation.begin')
        submitted = False
        operation_status = 'not_submitted'
        try:
            with self.state_lock:
                if self.fault or self.stopping.is_set() or self.state['status'] != 'idle':
                    raise LocalError('The relay has uncertain or stopped native state; no request is admitted.', 503)
            self._check_memory(self._observation(verify_contract=True)['memory'])
            with self.state_lock:
                if self.stopping.is_set():
                    raise LocalError('The host observer is stopping.', 503)
                self.state.update(status='active', operation_id=self.audit_context.operation_id, path=envelope['path'])
                self._phase('state.persist_active', self._persist)  # Durable before any native submission.
                submitted = True
            self.audit_context.operation_stage = 'native'
            self._audit('operation.submitted')
            response = self._phase('native.request', lambda: self.client.request(
                envelope['path'], copy.deepcopy(envelope['payload']), timeout=self.timeout))
            self.audit_context.operation_stage = 'postcheck'
            self._check_memory(self._observation(verify_contract=True)['memory'])
            with self.state_lock:
                if self.fault or self.stopping.is_set():
                    raise LocalError('The host observer became uncertain during the native operation.', 503)
                self.state.update(status='idle', last_completed_operation_id=self.state['operation_id'],
                                  last_completed_at=float(self.clock()), last_completed_path=envelope['path'])
                self.state.pop('operation_id', None)
                self.state.pop('path', None)
                self._phase('state.persist_idle', self._persist)
                operation_status = 'idle'
            return response
        except BaseException:
            if submitted:
                operation_status = 'uncertain'
                self._uncertain('Native relay operation did not finish with a verified response. No retry or server termination was attempted.')
            raise
        finally:
            self._audit('operation.end', status=operation_status,
                        error_phase=getattr(self.audit_context, 'error_phase', None),
                        elapsed_seconds=time.monotonic() - started)
            # Retain exclusive state-file ownership until an old handler has
            # finished every possible persist, including failure recovery.
            with self.state_lock:
                if self.stopping.is_set(): self._release_file_lock()
            self.operation_lock.release()

    def monitor(self):
        """Observe an active native operation without cancelling its HTTP request."""
        while not self.stopping.wait(.25):
            self.audit_context.error_phase = None
            try:
                if _identity(self._phase('monitor.identity', lambda: self.identity_reader(self.model))) != self.identity:
                    raise LocalError('The pinned oMLX process changed.', 503)
                self._check_memory(self._phase('monitor.memory', lambda: self.memory_reader(self.identity)))
            except Exception:
                with self.state_lock:
                    if self.state['status'] == 'active':
                        self._uncertain('Host identity or native RSS became unobservable/outside policy during the operation. oMLX was not terminated.')

    def close(self):
        self.stopping.set()
        with self.state_lock:
            if self.state['status'] == 'active':
                self._uncertain('Host relay stopped with an active native operation; disconnect is not cancellation.')
            if self.operation_lock.acquire(blocking=False):
                try: self._release_file_lock()
                finally: self.operation_lock.release()
            # An in-progress precheck/operation releases it in request.finally.
            # Process exit also releases flock without discarding durable state.

    def _release_file_lock(self):
        if self.lock_fd is not None:
            os.close(self.lock_fd)
            self.lock_fd = None


def build_server(relay, *, host='127.0.0.1', port=8766):
    if host != '127.0.0.1' or type(port) is not int or not 1024 <= port <= 65535:
        raise LocalError('The host relay binds only literal 127.0.0.1 and an explicit unprivileged port.')

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def setup(self):
            super().setup()
            # Bound idle persistent GET and POST handlers. This applies to socket I/O,
            # not to the wall duration of a native request on another socket.
            self.connection.settimeout(KEEPALIVE_IDLE_SECONDS)

        def log_message(self, *_args): pass  # Never log auth, prompts, or native bodies.

        def _send(self, status, body):
            keep_alive = (status == 200 and not self.close_connection
                          and (self.command, self.path) in (('GET', '/relay/attestation'),
                                                            ('POST', '/relay/request')))
            if not keep_alive: self.close_connection = True
            encoded = json.dumps(body, allow_nan=False).encode()
            self.send_response(status)
            self.send_header('Content-Type', 'application/json')
            self.send_header('Content-Length', str(len(encoded)))
            self.send_header('Cache-Control', 'no-store')
            self.send_header('Connection', 'keep-alive' if keep_alive else 'close')
            if keep_alive:
                self.send_header('Keep-Alive', 'timeout=' + str(KEEPALIVE_IDLE_SECONDS))
            self.end_headers()
            self.wfile.write(encoded)

        def _handle(self, post):
            self.close_connection = True
            started = time.monotonic()
            relay.audit_context.__dict__.clear()
            relay.audit_context.request_id = uuid.uuid4().hex
            route = ('attestation' if not post and self.path == '/relay/attestation'
                     else 'request' if post and self.path == '/relay/request' else 'unsupported')
            method = 'POST' if post else 'GET'
            phase, status, error_type, error_phase, write_error = 'authentication', None, None, None, None
            relay._audit('http.begin', method=method, route=route)
            try:
                headers = self.headers.get_all('Authorization', [])
                if len(headers) != 1 or not hmac.compare_digest(headers[0], 'Bearer ' + relay.key):
                    raise LocalError('Host relay authentication failed.', 401)
                if not post and self.path == '/relay/attestation':
                    phase = 'attestation'
                    result = relay.attestation()
                elif post and self.path == '/relay/request':
                    phase = 'body.length'
                    sizes = self.headers.get_all('Content-Length', [])
                    if 'Transfer-Encoding' in self.headers or len(sizes) != 1:
                        raise LocalError('A bounded Content-Length body is required.', 400)
                    if not sizes[0].isascii() or not sizes[0].isdecimal() or len(sizes[0]) > 12:
                        raise LocalError('Invalid Content-Length.', 400)
                    size = int(sizes[0])
                    if not 0 < size <= MAX_BODY:
                        raise LocalError('Relay request exceeds the permitted size.', 413)
                    self.connection.settimeout(10)
                    phase = 'body.read'
                    body = self.rfile.read(size)
                    if len(body) != size:
                        raise LocalError('Incomplete relay request body.', 400)
                    try:
                        phase = 'body.decode'
                        envelope = json.loads(body, parse_constant=lambda _value: (_ for _ in ()).throw(ValueError()))
                    except (ValueError, UnicodeError):
                        raise LocalError('Relay request must be finite JSON.', 400) from None
                    phase = 'request.dispatch'
                    result = relay.request(envelope)
                else:
                    phase = 'routing'
                    raise LocalError('Unsupported host relay route.', 404)
                if self.request_version == 'HTTP/1.1':
                    connection_tokens = {part.strip().lower()
                                         for value in self.headers.get_all('Connection', [])
                                         for part in value.split(',')}
                    lengths = self.headers.get_all('Content-Length', [])
                    body_absent = (not self.headers.get('Transfer-Encoding')
                                   and (not lengths or len(lengths) == 1 and lengths[0].strip() == '0'))
                    # We do not consume GET bodies; never reuse a stream with
                    # unread request bytes that could desynchronize framing.
                    # A successful POST consumed its exact bounded body and
                    # passed authentication plus relay admission above.
                    self.close_connection = 'close' in connection_tokens or (not post and not body_absent)
                    self.connection.settimeout(KEEPALIVE_IDLE_SECONDS)
                phase, status = 'response.write', 200
                self._send(200, result)
            except LocalError as exc:
                status, error_type = exc.status, relay._error_type(exc)
                error_phase = getattr(relay.audit_context, 'error_phase', None) or phase
                try: self._send(exc.status, {'error': {'message': str(exc), 'status': exc.status}})
                except (BrokenPipeError, ConnectionResetError, TimeoutError) as write_exc:
                    write_error = relay._error_type(write_exc)
            except (BrokenPipeError, ConnectionResetError, TimeoutError) as exc:
                self.close_connection = True
                error_type, error_phase = relay._error_type(exc), phase
                return
            except Exception as exc:
                status, error_type = 502, relay._error_type(exc)
                error_phase = getattr(relay.audit_context, 'error_phase', None) or phase
                try: self._send(502, {'error': {'message': 'Host relay operation failed; inspect its persistent state. No retry was attempted.', 'status': 502}})
                except (BrokenPipeError, ConnectionResetError, TimeoutError) as write_exc:
                    write_error = relay._error_type(write_exc)
            finally:
                relay._audit('http.end', method=method, route=route, http_status=status,
                             error_type=error_type, error_phase=error_phase,
                             response_write_error_type=write_error,
                             elapsed_seconds=time.monotonic() - started)
                relay.audit_context.__dict__.clear()

        def do_GET(self): self._handle(False)
        def do_POST(self): self._handle(True)

    server = ThreadingHTTPServer((host, port), Handler)
    server.daemon_threads = True
    return server


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--model-config', type=Path, required=True)
    parser.add_argument('--relay-key-file', type=Path, required=True)
    parser.add_argument('--state-dir', type=Path, required=True)
    parser.add_argument('--host', default='127.0.0.1')
    parser.add_argument('--port', type=int, default=8766)
    parser.add_argument('--audit-log', type=Path,
                        help='Append sanitized JSONL route/phase timings to a private file; defaults to stderr.')
    parser.add_argument('--reconcile-idle-predecessor', action='store_true',
                        help='Explicitly attest a durable idle predecessor for controller recovery; never clears active/uncertain state.')
    args = parser.parse_args(argv)
    relay = audit = None
    try:
        model = json.loads(args.model_config.read_text())
        key = _read_key({'auth': 'bearer', 'api_key_file': str(args.relay_key_file.absolute())})
        audit = AuditLog(args.audit_log)
        relay = HostRelay(model, key, args.state_dir,
                          reconcile_idle_predecessor=args.reconcile_idle_predecessor, audit=audit)
        with build_server(relay, host=args.host, port=args.port) as server:
            threading.Thread(target=relay.monitor, daemon=True).start()
            print('oMLX host relay ready on loopback; discovery only until an authenticated native request arrives.', flush=True)
            server.serve_forever(poll_interval=.2)
        return 0
    except KeyboardInterrupt:
        return 0
    except (LocalError, OSError, ValueError):
        print('oMLX host relay did not start or stopped with an error; no model was started/stopped.', flush=True)
        return 2
    finally:
        if relay is not None: relay.close()
        if audit is not None: audit.close()


if __name__ == '__main__':
    raise SystemExit(main())
