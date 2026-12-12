"""Owned Headroom, direct HTTP forwarding, and verified post-compression guard.

The Headroom option named 'anthropic' means its direct/no-LiteLLM mode; our
requests still use OpenAI chat and its explicit LOCAL target. Cloud routing is
not selected by the API shape. No provider key, bypass, or second config file.
"""
from __future__ import annotations
import copy
import hashlib
import json
import os
from pathlib import Path
import re
import secrets
import shlex
import subprocess
import sys
import threading
import time
import psutil
from llmstack.m4.common import HeadroomCompressionError, LocalError, offline_env, request_json, stop_owned_process

REVISION = '2.10-headroom-local-route'


def headroom_python(executable: Path) -> str:
    """Keep the actual venv interpreter path; never resolve it to base Python."""
    try:
        first = executable.open('rb').readline(4096).decode('utf-8').strip()
    except (OSError, UnicodeError) as exc:
        raise LocalError('Cannot inspect configured Headroom entry point.') from exc
    if first.startswith('#!'):
        words = shlex.split(first[2:])
        if len(words) == 1 and Path(words[0]).is_absolute() and re.fullmatch(r'python(?:\d+(?:\.\d+)*)?', Path(words[0]).name):
            if Path(words[0]).is_file(): return words[0]
        # Test/development Python scripts; real pip entry points have absolute shebangs.
        if words == ['/usr/bin/env', 'python3'] and executable.suffix == '.py':
            return sys.executable
    sibling = executable.parent / 'python'
    if sibling.is_file() and 'headroom' in first.lower():
        return str(sibling)
    raise LocalError('Cannot identify Headroom\'s own Python interpreter from its entry point. '
                     'Use the existing headroom-env/bin/headroom console script; no environment is reinstalled.')


def route_environment(guard_port: int, token: str, base=None, *, proxy_token: str | None = None):
    env = offline_env() if base is None else dict(base)
    for key in list(env):
        if (key.startswith(('OPENAI_', 'ANTHROPIC_', 'HEADROOM_', 'LITELLM_', 'AWS_', 'AZURE_',
                            'GOOGLE_', 'VERTEX_', 'GEMINI_', 'OPENROUTER_', 'LANGFUSE_', 'OTEL_'))
                or key in ('PYTHONPATH', 'PYTHONHOME', 'VIRTUAL_ENV')
                or key.lower() in ('http_proxy', 'https_proxy', 'all_proxy')):
            env.pop(key, None)
    upstream = f'http://127.0.0.1:{guard_port}'
    env.update(OPENAI_TARGET_API_URL=upstream, ANTHROPIC_TARGET_API_URL=upstream,
               OPENAI_BASE_URL=upstream + '/v1', OPENAI_API_BASE=upstream + '/v1',
               OPENAI_API_KEY=token, HEADROOM_PROXY_TOKEN=proxy_token or secrets.token_hex(32),
               HEADROOM_HOST='127.0.0.1', HEADROOM_BACKEND='anthropic',
               HEADROOM_TELEMETRY='off', HEADROOM_BEACON='off', DO_NOT_TRACK='1', HEADROOM_OFFLINE='1', HEADROOM_DISABLE_KOMPRESS='1',
               HEADROOM_DISABLE_KOMPRESS_FALLBACK='1', HEADROOM_MAX_CONNECTIONS='4',
               HEADROOM_MAX_KEEPALIVE='2', HEADROOM_LOG_MESSAGES='false',
               HEADROOM_RETRY_MAX_ATTEMPTS='1', HEADROOM_WORKERS='1',
               HEADROOM_NO_SUBSCRIPTION_TRACKING='1', HEADROOM_MALLOC_TUNING='0',
               HEADROOM_NO_CCR_INJECT_TOOL='1', HEADROOM_NO_CCR_MARKER='1',
               _HEADROOM_MALLOC_TUNED='1', LITELLM_LOCAL_MODEL_COST_MAP='True',
               HF_HUB_OFFLINE='1', TRANSFORMERS_OFFLINE='1', HF_HUB_DISABLE_TELEMETRY='1',
               NO_PROXY='127.0.0.1,localhost,::1')
    return env


def _signature(response):
    """Preserve model output across Headroom; extra compression metrics may be added."""
    return hashlib.sha256(json.dumps({k: response.get(k) for k in ('id', 'model', 'choices')},
                         sort_keys=True, separators=(',', ':')).encode()).hexdigest()


def _tool_contract(payload):
    """Snapshot exact JSON tool definitions and choice, including field presence."""
    return json.dumps({key: payload[key] for key in ('tools', 'tool_choice') if key in payload},
                      sort_keys=True, separators=(',', ':'))


def _generation_contract(payload):
    """Compression may not rewrite sampler overrides or assistant reasoning.

    Store only a digest in the pending guard record. Exact reasoning text remains
    solely in the request/history and is never copied into telemetry.
    """
    from llmstack.generation_policy import SAMPLERS
    history = [{'index': i, 'role': message.get('role'), 'reasoning_content': message['reasoning_content']}
               for i, message in enumerate(payload.get('messages', []))
               if isinstance(message, dict) and 'reasoning_content' in message]
    value = {'sampling': {key: payload[key] for key in SAMPLERS if key in payload},
             'reasoning_history': history}
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()).hexdigest()


class HeadroomRoute:
    def __init__(self, cfg, engine, *, diagnostic_only=False):
        self.cfg = cfg; self.engine = engine; self.process = None; self.guard = None; self.log = None
        self.key = secrets.token_hex(32); self.proxy_key = secrets.token_hex(32); self.lock = threading.Lock(); self.private_lock = threading.Lock()
        self.pending = None; self.verified = False; self.details = {}; self.diagnostic_only = diagnostic_only

    def publish(self, **values):
        self.details.update(values)
        self.engine.update(headroom=copy.deepcopy(self.details))

    def start(self):
        from llmstack.m4.gateway import build_server
        from llmstack.m4.session import unused_port
        h = self.cfg['headroom']; exe = Path(h['executable'])
        if not exe.is_file(): raise LocalError('Configured Headroom executable is missing. No transparent bypass.')
        for port in (h['port'], h['guard_port']): unused_port(port)
        Path(self.cfg['log_dir']).mkdir(parents=True, exist_ok=True)
        bootstrap = Path(__file__).with_name('headroom_local_bootstrap.py')
        self.egress_log = Path(self.cfg['log_dir']) / f'headroom-{self.engine.session_id}-egress.jsonl'
        prefix = [headroom_python(exe), '-I', str(bootstrap), '--executable', str(exe),
                  '--guard-port', str(h['guard_port']), '--listen-port', str(h['port']),
                  '--event-file', str(self.egress_log), '--']
        env = route_environment(h['guard_port'], self.key, proxy_token=self.proxy_key)
        self.publish(enabled=True, phase='preflight', route_verified=False,
                     upstream_url=f"http://127.0.0.1:{h['guard_port']}",
                     forwarding_mode='direct-http-no-litellm',
                     headroom_backend_option='anthropic', port=h['port'], guard_port=h['guard_port'],
                     egress_policy='Python sockets + HTTPX restricted to the private local guard; not an OS sandbox',
                     egress_log=str(self.egress_log), learned_compressor_disabled=True,
                     ccr_tool_injection_disabled=True, ccr_retrieval_markers_disabled=True,
                     read_lifecycle_disabled=True)
        try:
            result = subprocess.run(prefix + ['proxy', '--help'], capture_output=True, text=True,
                                    timeout=45, env=env)
            text = result.stdout + result.stderr
            preflight_log = Path(self.cfg['log_dir']) / f'headroom-{self.engine.session_id}-preflight.log'
            preflight_log.write_text(text.replace(self.key, '[local-upstream-key]').replace(self.proxy_key, '[local-proxy-key]'))
            os.chmod(preflight_log, 0o600)
            self.publish(preflight_log=str(preflight_log))
            required = ['--host', '--port', '--no-telemetry', '--log-file', '--backend',
                        '--openai-api-url', '--no-cache', '--no-ccr-inject-tool',
                        '--no-ccr-marker', '--no-read-lifecycle'] + (['--code-aware'] if h.get('code_aware', True) else [])
            missing = [flag for flag in required if flag not in text]
            if result.returncode or missing:
                raise LocalError('Headroom routing preflight failed' + (': missing ' + ', '.join(missing) if missing else '')
                                 + '. Inspect the Headroom diagnostic; no cloud route or flag-dropping fallback is permitted.')
            self.guard = build_server(self.engine, private=True, port=h['guard_port'], token=self.key, route_guard=self)
            threading.Thread(target=self.guard.serve_forever, daemon=True).start()
            traffic = Path(self.cfg['log_dir']) / f'headroom-{self.engine.session_id}-traffic.jsonl'
            logpath = Path(self.cfg['log_dir']) / f'headroom-{self.engine.session_id}.log'
            self.log = logpath.open('w'); os.chmod(logpath, 0o600)
            cmd = prefix + ['proxy', '--host', '127.0.0.1', '--port', str(h['port']),
                            '--backend', 'anthropic', '--openai-api-url', self.details['upstream_url'],
                            '--no-cache', '--no-telemetry', '--no-ccr-inject-tool',
                            '--no-ccr-marker', '--no-read-lifecycle', '--log-file', str(traffic)]
            if h.get('code_aware', True): cmd.append('--code-aware')
            if '--retry-max-attempts' in text: cmd.extend(['--retry-max-attempts', '1'])
            self.process = subprocess.Popen(cmd, stdout=self.log, stderr=subprocess.STDOUT,
                                            env=env, start_new_session=True)
            self.publish(pid=self.process.pid, create_time=psutil.Process(self.process.pid).create_time(),
                         traffic_log=str(traffic), process_log=str(logpath), command=cmd, phase='loading')
            deadline = time.monotonic() + 60
            while time.monotonic() < deadline:
                if self.process.poll() is not None:
                    raise LocalError('Headroom exited during startup. Inspect ' + str(logpath) + '; no direct-route fallback.')
                try:
                    request_json(f"http://127.0.0.1:{h['port']}/health", token=self.key, headroom_proxy_token=self.proxy_key, timeout=2)
                    break
                except LocalError:
                    time.sleep(.25)
            else: raise LocalError('Headroom startup timed out; inspect ' + str(logpath))
            self._verify_route()
            self.publish(phase='ready', route_verified=True, verification_scope='synthetic chat reached private guard; no model inference')
            self.engine.emit('headroom_route_verified', upstream_url=self.details['upstream_url'],
                             native_inference=False, method='unpredictable one-shot guard reply')
        except BaseException as exc:
            self.engine.emit('headroom_route_error', stage='startup', error=self.safe_error(exc),
                             native_inference=False, http_status=getattr(exc, 'status', None))
            self.publish(phase='failed', route_verified=False, last_error=self.safe_error(exc))
            self.close()
            raise

    @staticmethod
    def safe_error(exc):
        if isinstance(exc, LocalError) and str(exc).startswith('Local HTTP'):
            return (f'Headroom returned HTTP {exc.status} before a verified local result. '
                    'Do not supply a cloud API key. Response body withheld because it may contain credentials; '
                    'inspect the private Headroom process log and egress diagnostic.')
        return str(exc).replace('\n', ' ')[:800]

    def _verify_route(self):
        nonce = secrets.token_hex(24)
        model = 'kowalski-route-check-' + nonce
        expected = 'local-guard-' + secrets.token_hex(24)
        payload = {'model': model, 'messages': [{'role': 'user', 'content': 'Local route check. No inference.'}],
                   'max_tokens': 1, 'stream': False}
        with self.private_lock:
            self.pending = {'kind': 'probe', 'model': model, 'receipt': expected, 'claimed': False, 'completed': False}
        try:
            response = request_json(f"http://127.0.0.1:{self.cfg['headroom']['port']}/v1/chat/completions",
                                    payload, token=self.key, headroom_proxy_token=self.proxy_key, timeout=30,
                                    reject_headroom_compression_failure=True)
            with self.private_lock:
                p = dict(self.pending)
            content = response.get('choices', [{}])[0].get('message', {}).get('content')
            if not p['claimed'] or not p['completed'] or content != expected or response.get('id') != expected:
                raise LocalError('Headroom local-route verification failed: private guard reply was not preserved. No inference submitted.')
            self.verified = True
        except (KeyError, TypeError, IndexError) as exc:
            raise LocalError('Headroom route check returned an invalid response. No inference submitted.') from exc
        except LocalError as exc:
            raise LocalError(self.safe_error(exc), 400) from None
        finally:
            with self.private_lock: self.pending = None

    def handle_private(self, body):
        """Admit at most one guard request per public call; block proxy-level retries."""
        with self.private_lock:
            p = self.pending
            if p is None or p['claimed']:
                raise LocalError('No unused Kowalski route admission. Proxy retries cannot resubmit inference.', 409)
            p['claimed'] = True
            if p['kind'] == 'probe':
                if body.get('model') != p['model'] or body.get('tools') or body.get('stream'):
                    raise LocalError('Route-check request was changed unexpectedly.', 400)
                response = {'id': p['receipt'], 'object': 'chat.completion', 'model': p['model'],
                            'choices': [{'index': 0, 'message': {'role': 'assistant', 'content': p['receipt']},
                                         'finish_reason': 'stop'}],
                            'usage': {'prompt_tokens': 0, 'completion_tokens': 0, 'total_tokens': 0}}
                p['completed'] = True
                return response
            if self.diagnostic_only:
                raise LocalError('Diagnostic guard never submits model inference.', 400)
        try:
            # Headroom's direct OpenAI path can rename max_tokens for OpenAI
            # compatibility. Restore the equivalent bounded local field, not a
            # larger output allowance or another model/tool inventory.
            body = copy.deepcopy(body)
            if 'max_completion_tokens' in body:
                value = body.pop('max_completion_tokens')
                if 'max_tokens' in body and body['max_tokens'] != value:
                    raise LocalError('Conflicting Headroom output-token fields.', 400)
                body['max_tokens'] = value
            if body.get('model') != p['model'] or body.get('max_tokens', self.cfg['output_tokens']) != p['output_limit']:
                raise LocalError('Headroom changed model identity or output-token budget.', 400)
            tools = body.get('tools') or []
            if (not isinstance(tools, list) or any(not isinstance(t, dict)
                    or not isinstance(t.get('function'), dict)
                    or not isinstance(t['function'].get('name'), str) for t in tools)):
                raise LocalError('Headroom returned malformed tool definitions.', 400)
            if _tool_contract(body) != p['tool_contract']:
                raise LocalError('Headroom changed tool definitions or tool_choice.', 400)
            if p.get('generation_contract') is not None and _generation_contract(body) != p['generation_contract']:
                raise LocalError('Headroom changed explicit sampling or assistant reasoning history; no inference submitted.', 400)
            response = self.engine.generate(body, internal_headroom=True)
            with self.private_lock:
                p['signature'] = _signature(response); p['completed'] = True
            return response
        except BaseException:
            with self.private_lock: p['completed'] = True; p['failed'] = True
            raise

    def call(self, payload):
        if not self.verified: raise LocalError('Headroom route is not verified. Stop and run the local route diagnostic.', 400)
        if not self.lock.acquire(False): raise LocalError('One Headroom request at a time.', 429)
        started = time.monotonic(); attempted = False
        try:
            self.engine.assert_current()
            self.engine.normalize(payload)
            with self.private_lock:
                self.pending = {'kind': 'inference', 'claimed': False, 'completed': False,
                                'model': payload['model'], 'output_limit': payload.get('max_tokens', self.cfg['output_tokens']),
                                'tool_contract': _tool_contract(payload),
                                'generation_contract': _generation_contract(payload)}
            attempted = True
            response = request_json(f"http://127.0.0.1:{self.cfg['headroom']['port']}/v1/chat/completions",
                                    payload, token=self.key, headroom_proxy_token=self.proxy_key,
                                    timeout=self.cfg['request_timeout_seconds'] + 30,
                                    reject_headroom_compression_failure=True)
            with self.private_lock: p = dict(self.pending)
            if not p['claimed'] or not p['completed'] or p.get('signature') != _signature(response):
                raise LocalError('Headroom response did not match this request\'s private-guard result. No cached/cloud substitute allowed.', 502)
            self.engine.emit('headroom_route', wall_seconds=time.monotonic() - started,
                             guard_reached=True, status='ok', scope='Headroom plus guarded native inference; not a compression-savings estimate')
            return response
        except LocalError as exc:
            with self.private_lock: p = dict(self.pending or {})
            safe = self.safe_error(exc)
            if attempted:
                self.engine.emit('headroom_route_error', error=safe, http_status=exc.status,
                                 guard_reached=bool(p.get('claimed')), native_result_recorded=bool(p.get('completed')))
                self.publish(last_error=safe)
                if not p.get('claimed'):
                    self.verified = False
                    self.engine.tool_gate_passed = False; self.engine.direct_text_gate_passed = False
                    self.publish(phase='failed', route_verified=False)
                    self.engine.update(phase='not_ready', last_error=safe, tool_gate_passed=False, direct_text_gate_passed=False)
                elif exc.status >= 500:
                    if isinstance(exc, HeadroomCompressionError):
                        self.verified = False
                        self.engine.direct_text_gate_passed = False
                        self.publish(phase='failed', route_verified=False)
                    self.engine.worker_failed('Headroom/native transport failed; no bypass or blind resubmission: ' + safe)
            raise LocalError(safe, exc.status) from None
        finally:
            with self.private_lock: self.pending = None
            self.lock.release()

    def close(self):
        self.verified = False
        if self.process: stop_owned_process(self.process)
        if self.guard:
            self.guard.shutdown(); self.guard.server_close(); self.guard = None
        if self.log: self.log.close(); self.log = None
