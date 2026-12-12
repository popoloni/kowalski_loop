"""Capture the installed Claude CLI's actual tool advertisement without model inference.

The real Claude executable is pointed at a temporary authenticated loopback
responder, not Kowalski's model gateway. The responder returns fixed text only:
no tool_use blocks, tool arguments, file read/edit request or model request.
A temporary empty workspace and Claude config directory are used. This checks
CLI tool availability and request conversion, NOT tool execution, permissions, model ability or the
live interactive session. It never changes llmstack_config.json or readiness.
Managed organizational policy can still apply; this is not a telemetry audit.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import hmac
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import threading
from urllib.parse import urlsplit

from llmstack.managed_config import load_config
from llmstack.m4.claude import claude_command, claude_env
from llmstack.m4.common import LocalError, run_process, stamp, write_json
from llmstack.m4.protocol import (sse_events, anthropic_to_openai, message_shape,
    validate_native_message_layout, NativeCapabilityError)
from llmstack.m4.settings import get_key

SENTINEL = 'KOWALSKI_TOOLSET_CHECK_COMPLETE'
CONTROL_TOOLS = {'EndConversation'}
MAX_BODY = 2 * 1024 * 1024


def summarize_tools(tools: object) -> dict:
    """Retain names and schema hashes only, never descriptions or arguments."""
    if not isinstance(tools, list) or len(tools) > 64:
        raise ValueError('Expected an array of at most 64 tool definitions.')
    names, schemas = [], {}
    for tool in tools:
        if not isinstance(tool, dict):
            raise ValueError('A tool definition is not an object.')
        name = tool.get('name')
        if not isinstance(name, str) or not re.fullmatch(r'[A-Za-z0-9_.-]{1,128}', name):
            raise ValueError('Invalid or non-client tool name.')
        if name in names:
            raise ValueError('Duplicate tool name: ' + name)
        names.append(name)
        schema = tool.get('input_schema')
        if not isinstance(schema, dict):
            raise ValueError('Missing input schema for: ' + name)
        encoded = json.dumps(schema, sort_keys=True, separators=(',', ':'), allow_nan=False).encode()
        schemas[name] = hashlib.sha256(encoded).hexdigest()
    return {'advertised_tools': sorted(names), 'input_schema_sha256': schemas}


def tool_comparison(expected: list[str], captures: list[dict]) -> dict:
    if not captures:
        return {'passed': False, 'advertised_tools': [], 'missing_tools': sorted(expected),
                'unexpected_tools': [], 'reason': 'No Messages API tool advertisement was captured.'}
    all_names = sorted({n for item in captures for n in item['advertised_tools']})
    # A union could mask one request missing a required tool. Check EVERY request.
    missing = sorted({n for item in captures for n in set(expected) - set(item['advertised_tools'])})
    extra = sorted(set(all_names) - set(expected) - CONTROL_TOOLS)
    return {'passed': not missing and not extra, 'advertised_tools': all_names,
            'missing_tools': missing, 'unexpected_tools': extra,
            'control_tools_present': sorted(set(all_names) & CONTROL_TOOLS),
            'messages_captured': len(captures)}


def build_capture_server(token: str, model: str, *, backend=None, native_check=None):
    backend = backend or ('llamacpp_iq2' if model == 'qwen38-iq2s' else 'mlx_packed')
    class CaptureServer(ThreadingHTTPServer):
        daemon_threads = True
        allow_reuse_address = False

    class Handler(BaseHTTPRequestHandler):
        protocol_version = 'HTTP/1.1'

        def log_message(self, *_):
            pass

        def send(self, status, obj, kind='application/json'):
            data = obj if isinstance(obj, bytes) else json.dumps(obj).encode()
            self.send_response(status)
            self.send_header('Content-Type', kind)
            self.send_header('Content-Length', str(len(data)))
            self.send_header('Connection', 'close')
            self.end_headers()
            try:
                self.wfile.write(data)
            except (BrokenPipeError, ConnectionResetError):
                pass
            self.close_connection = True

        def authorized(self):
            host = self.headers.get('Host', '')
            expected_host = f'127.0.0.1:{self.server.server_port}'
            supplied = self.headers.get('Authorization', '')
            allowed = hmac.compare_digest(supplied, 'Bearer ' + token)
            allowed = allowed or hmac.compare_digest(self.headers.get('x-api-key', ''), token)
            if host != expected_host or self.headers.get('Origin') or not allowed:
                self.send(403, {'type': 'error', 'error': {'type': 'permission_error', 'message': 'Local diagnostic access only.'}})
                return False
            return True

        def do_GET(self):
            if not self.authorized():
                return
            if urlsplit(self.path).path == '/v1/models':
                self.send(200, {'data': [{'id': model, 'type': 'model', 'display_name': model}], 'has_more': False})
            else:
                self.send(404, {'error': 'Unsupported diagnostic endpoint.'})

        def do_POST(self):
            if not self.authorized():
                return
            path = urlsplit(self.path).path
            if path not in {'/v1/messages', '/v1/messages/count_tokens'}:
                self.send(404, {'error': 'Unsupported diagnostic endpoint.'})
                return
            try:
                if self.headers.get('Transfer-Encoding'):
                    raise ValueError('Chunked requests are not supported.')
                length = int(self.headers.get('Content-Length', '0'))
                if not 0 < length <= MAX_BODY:
                    raise ValueError('Request size outside the diagnostic limit.')
                self.connection.settimeout(10)
                body = json.loads(self.rfile.read(length))
                if not isinstance(body, dict):
                    raise ValueError('Request is not an object.')
                if body.get('model') != model:
                    raise ValueError('Diagnostic model identity mismatch.')
                with self.server.capture_lock:
                    if len(self.server.protocol_checks) >= 16:
                        raise ValueError('Diagnostic protocol-check limit reached.')
                shape = message_shape(body)
                try:
                    converted = anthropic_to_openai(body, alias=model, api_model=model)
                    validate_native_message_layout(converted, backend=backend)
                    native_count = native_check(converted) if native_check else None
                except NativeCapabilityError as exc:
                    with self.server.capture_lock:
                        self.server.protocol_checks.append({'endpoint': path, 'passed': False,
                            'capability_rejected': exc.capability, 'error': str(exc),
                            'request_shape': shape, 'model_inference': False})
                    # This is a capability handshake, not an accepted request.
                    # A later supported request MUST be observed for a passing test.
                    self.send(400, {'type': 'error', 'error': {
                        'type': 'invalid_request_error', 'message': str(exc)}})
                    return
                except LocalError as exc:
                    with self.server.capture_lock:
                        self.server.protocol_checks.append({'endpoint': path, 'passed': False,
                            'error': str(exc), 'request_shape': shape})
                    raise ValueError('Gateway conversion would reject this request: ' + str(exc)) from exc
                with self.server.capture_lock:
                    if len(self.server.protocol_checks) >= 16:
                        raise ValueError('Diagnostic protocol-check limit reached.')
                    self.server.protocol_checks.append({'endpoint': path, 'passed': True,
                        'request_shape': shape, 'native_roles': [m['role'] for m in converted['messages']],
                        'native_template_check': native_count})
                if path.endswith('/count_tokens'):
                    # Synthetic only; never sent to the live gateway or measurements.
                    self.send(200, {'input_tokens': native_count['input_tokens'] if native_count else 1})
                    return
                captured = summarize_tools(body.get('tools', []))
                with self.server.capture_lock:
                    if len(self.server.captures) >= 4:
                        raise ValueError('Diagnostic request limit reached.')
                    self.server.captures.append(captured)
            except (ValueError, TypeError, OSError) as exc:
                with self.server.capture_lock:
                    
                    if len(self.server.capture_errors) < 16:
                        self.server.capture_errors.append(str(exc))
                self.send(400, {'type': 'error', 'error': {'type': 'invalid_request_error', 'message': str(exc)}})
                return
            message = {'id': 'msg_toolset_diagnostic', 'type': 'message', 'role': 'assistant',
                       'model': model, 'content': [{'type': 'text', 'text': SENTINEL}],
                       'stop_reason': 'end_turn', 'stop_sequence': None,
                       'usage': {'input_tokens': 1, 'output_tokens': 1}}
            # The ONLY completion is fixed text. No tool request can be returned.
            if body.get('stream'):
                data = ''.join(f'event: {event}\ndata: {json.dumps(value)}\n\n'
                               for event, value in sse_events(message)).encode()
                self.send(200, data, 'text/event-stream')
            else:
                self.send(200, message)

    server = CaptureServer(('127.0.0.1', 0), Handler)
    server.captures = []
    server.protocol_checks = []
    server.capture_errors = []
    server.capture_lock = threading.Lock()
    return server


def protocol_checks_passed(checks: list[dict]) -> bool:
    """A supported completion must follow every explicit feature rejection.

    This cannot establish that the real client's reformulated text is semantically
    identical. We never save text. Report the actual shape/recovery, not a claim
    that any rejected request was accepted or its instructions removed by us.
    """
    supported = [i for i, c in enumerate(checks) if c.get('passed') and c.get('endpoint') == '/v1/messages']
    if not supported:
        return False
    for i, c in enumerate(checks):
        if c.get('passed'):
            continue
        if c.get('capability_rejected') not in {'mid_conversation_system', 'structured_outputs'}:
            return False
        if not any(j > i for j in supported):
            return False
    return True


def check_local_template(cfg, payload):
    """Use local tokenizer assets only; no server/model/checkpoint code is run."""
    model = cfg['models'][cfg['active_model']]
    if model['type'] != 'mlx_packed':
        raise LocalError('--native-template is Bonsai-only; llama.cpp needs its live tokenizer endpoint.')
    from llmstack.m4.common import offline_env
    cmd = [model['runtime_python'], '-I', str(Path(__file__).parents[1] / 'm4' / 'token_count.py')]
    data = {'model_path': model['target'], 'messages': payload['messages'],
            'tools': payload.get('tools'), 'chat_template_kwargs': {'enable_thinking': False},
            'compare_native': True}
    try:
        r = subprocess.run(cmd, input=json.dumps(data), text=True, capture_output=True,
                           timeout=45, env=offline_env())
        report = json.loads(r.stdout.strip().splitlines()[-1])
    except (OSError, ValueError, IndexError, subprocess.SubprocessError) as exc:
        raise LocalError('Local tokenizer diagnostic failed; inspect the configured runtime/assets.') from exc
    if r.returncode or report.get('native_tokens_match') is not True:
        error = report.get('error') or {}
        if error.get('code') == 'system_position':
            raise NativeCapabilityError('System message must be at the beginning. '
                'This model does not support mid-conversation system messages.', 'mid_conversation_system')
        raise LocalError('Local template check failed: ' + str(error.get('code', 'native_token_mismatch')))
    return {k: report.get(k) for k in ('input_tokens', 'native_input_tokens', 'native_tokens_match',
             'counter_revision', 'token_ids_sha256', 'transformers_version')}


def capture(cfg: dict, *, mode: str, timeout: float, native_template=False) -> dict:
    """Invoke the real CLI; test code may replace only the executable."""
    if mode not in {'safe', 'bare'}:
        raise ValueError('Invalid diagnostic mode.')
    with tempfile.TemporaryDirectory(prefix='kowalski-toolset-') as folder:
        root = Path(folder)
        workspace = root / 'empty-workspace'
        workspace.mkdir()
        local = copy.deepcopy(cfg)
        local['state_dir'] = str(root / 'state')
        local['claude_max_turns'] = 1
        local['_expected_session_id'] = 'toolset-diagnostic-not-a-live-session'
        token = get_key(local, create=True)
        native_check = None
        if native_template:
            native_check = lambda payload: check_local_template(local, payload)
        server = build_capture_server(token, cfg['active_model'],
            backend=cfg['models'][cfg['active_model']]['type'], native_check=native_check)
        local['gateway_port'] = server.server_port
        env = claude_env(local, cfg['active_model'])
        # Prevent child processes from reading an ambient user's CLI home config.
        env['HOME'] = str(root / 'home')
        Path(env['HOME']).mkdir()
        for k in ('CLAUDECODE', 'CLAUDE_CODE_SAFE_MODE'):
            env.pop(k, None)
        cmd = claude_command(local, cfg['active_model'], headless=True,
                             prompt='Reply with KOWALSKI_TOOLSET_CHECK_COMPLETE. Do not use any tools.')
        cmd[cmd.index('--permission-mode') + 1] = 'default'
        if mode == 'bare':
            cmd[cmd.index('--safe-mode')] = '--bare'
        # Version is checked without inheriting account/provider settings.
        try:
            version = subprocess.run([cmd[0], '--version'], env=env, cwd=workspace,
                                     text=True, capture_output=True, timeout=20)
            version_text = (version.stdout + version.stderr).strip()
            match = re.search(r'(\d+)\.(\d+)\.(\d+)', version_text)
            if version.returncode or not match or tuple(map(int, match.groups())) < (2, 1, 248):
                raise LocalError('Expected Claude Code >=2.1.248. Selected executable: ' + cmd[0] + '; version: ' + version_text[:200])
        except BaseException:
            server.server_close()
            raise
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        try:
            process = run_process(cmd, cwd=workspace, env=env, timeout=timeout,
                                  stdout_path=root/'stdout.txt', stderr_path=root/'stderr.txt')
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        comparison = tool_comparison(cfg['claude_tools'], server.captures)
        unexpected_workspace_entries = [f.name for f in workspace.iterdir()]
        errors = server.capture_errors
        protocol_passed = protocol_checks_passed(server.protocol_checks)
        passed = (comparison['passed'] and protocol_passed and process['returncode'] == 0
                  and not process['timed_out'] and not errors and not unexpected_workspace_entries)
        # Never publish CLI stdout, prompts, local credentials, or tool schemas.
        return {**comparison, 'passed': passed, 'mode': mode, 'claude_version': version_text,
                'claude_executable': cmd[0], 'configured_tools': cfg['claude_tools'],
                'command_options': [a for a in cmd[1:] if a.startswith('--')],
                'process_exit_code': process['returncode'], 'timed_out': process['timed_out'],
                'capture_errors': errors, 'protocol_checks': server.protocol_checks,
                'protocol_passed': protocol_passed,
                'native_template_checked': bool(native_template),
                'capability_negotiations': [c for c in server.protocol_checks if c.get('capability_rejected')],
                'workspace_unchanged': not unexpected_workspace_entries,
                'captures': server.captures, 'synthetic_text_only_responses': True,
                'model_loaded': False, 'tool_use_blocks_returned': 0,
                'note': 'Headless CLI tool advertisement and request conversion only; not a live interactive, model, permission or coding pass.'}


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config', type=Path, default=Path('llmstack_config.json'))
    p.add_argument('--native-template', action='store_true', help='Bonsai only: check captured requests against installed HF and MLX tokenizers; no weights/inference.')
    p.add_argument('--compare-bare', action='store_true', help='Also capture the old bare-mode tool inventory.')
    p.add_argument('--timeout', type=float, default=60, help='CLI timeout per mode (10..180 seconds).')
    p.add_argument('--out', type=Path, help='New JSON report file; existing files are never overwritten.')
    args = p.parse_args()
    try:
        if not 10 <= args.timeout <= 180:
            raise LocalError('Timeout must be between 10 and 180 seconds.')
        cfg = load_config(args.config)
        out = args.out or Path(cfg['log_dir']) / ('claude-toolset-' + stamp() + '.json')
        if out.exists() or out.is_symlink():
            raise LocalError('Report already exists; choose a new output name.')
        result = {'source': 'Installed Claude CLI against temporary synthetic loopback responder',
                  'revision': '2.7-capability-negotiation', 'config_path': cfg['_path'],
                  'config_sha256': cfg['_config_sha256'], 'configuration_changed': False,
                  'readiness_changed': False, 'model_inference': False}
        if args.compare_bare:
            result['before_bare'] = capture(cfg, mode='bare', timeout=args.timeout, native_template=args.native_template)
        result['after_safe'] = capture(cfg, mode='safe', timeout=args.timeout, native_template=args.native_template)
        result['passed'] = result['after_safe']['passed']
        write_json(out, result, exclusive=True)
        print(json.dumps(result, indent=2))
        print('Saved report:', out)
        print('Request format and tool advertisement only. The real startup probe and file-edit review are still required.')
        return 0 if result['passed'] else 1
    except (OSError, ValueError, LocalError, subprocess.SubprocessError) as exc:
        print('ERROR:', str(exc), file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
