"""Opt-in real Claude CLI, synthetic loopback only; no native model requests."""
import copy
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
import re
import shutil
import subprocess
import threading

import pytest

from llmstack.m4 import claude
from llmstack.m4.protocol import anthropic_to_openai, openai_to_anthropic, sse_events
from llmstack.managed_config import default_config, normalize
from llmstack.workflows.resources import policy64


@pytest.mark.skipif(os.environ.get('KOWALSKI_TEST_INSTALLED_CLAUDE') != '1',
                    reason='Explicit opt-in required for installed CLI synthetic loopback test.')
@pytest.mark.parametrize('alias', ['qwen36-35b-4bit-omlx', 'qwen4-35b-4bit-omlx'])
def test_installed_cli_bounded_thinking_and_tool_history_survive_on_off_on(tmp_path, monkeypatch, alias):
    executable = shutil.which('claude')
    assert executable, 'Opt-in test requires an installed Claude CLI.'
    version = subprocess.run([executable, '--version'], capture_output=True, text=True, timeout=15)
    match = re.search(r'(\d+)\.(\d+)\.(\d+)', version.stdout)
    assert match and tuple(map(int, match.groups())) >= (2, 1, 332)
    monkeypatch.setattr(claude, 'get_key', lambda _: 'synthetic-loopback-only-key')
    monkeypatch.setenv('CLAUDE_CODE_EXTRA_BODY', '{"top_p":0.01,"thinking":{"type":"adaptive"}}')
    previous_env = None
    for index, mode in enumerate(('on', 'off', 'on')):
        case = tmp_path / str(index)
        workspace = case / 'workspace'
        workspace.mkdir(parents=True)
        source = workspace / 'fixture.txt'
        source.write_text('SYNTHETIC_TOOL_RESULT\n')
        raw = default_config(lab=case / 'lab')
        raw.update(active_model=alias, thinking_mode=mode, thinking_budget_tokens=2048 if mode == 'on' else 0,
                   resources=policy64())
        raw['models'] = {alias: {'type': 'omlx', 'ownership': 'external', 'source': 'fixture',
                                'target': str(case / 'model'), 'api_model': 'synthetic-native',
                                'base_url': 'http://127.0.0.1:18080/v1', 'auth': 'none'}}
        raw['session'].update(context_profile='local-64g', context_tokens=49152, output_tokens=8192,
                              state_dir=str(case / 'state'))
        raw['claude'].update(max_turns=3, tools=['Read'])
        cfg = normalize(raw, case / 'llmstack_config.json')
        received, errors = [], []

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                if self.path.split('?')[0] != '/v1/messages':
                    self.send_error(404)
                    return
                try:
                    assert self.headers.get('Authorization') == 'Bearer synthetic-loopback-only-key'
                    request = json.loads(self.rfile.read(int(self.headers['Content-Length'])))
                    native = anthropic_to_openai(request, alias=alias, api_model='synthetic-native',
                                                 reasoning_enabled=mode == 'on',
                                                 thinking_budget_tokens=cfg['thinking_budget_tokens'])
                    assert request['max_tokens'] == 8192
                    assert 'top_p' not in request  # Inherited extra body did not survive.
                    expected = {'type': 'enabled', 'budget_tokens': 2048} if mode == 'on' else None
                    assert request.get('thinking') == expected
                    first = not received
                    if not first:
                        assert len(received) == 1, 'No client retry or extra model round is expected.'
                        assert any(m['role'] == 'tool' and 'SYNTHETIC_TOOL_RESULT' in m['content'] for m in native['messages'])
                        history = [m for m in native['messages'] if m['role'] == 'assistant']
                        assert len(history) == 1 and history[0]['tool_calls'][0]['id'] == 'synthetic-read'
                        if mode == 'on':
                            assert history[0]['reasoning_content'] == 'synthetic private reasoning'
                        else:
                            assert 'reasoning_content' not in history[0]
                    received.append({'thinking': copy.deepcopy(request.get('thinking')), 'tool_result_seen': not first})
                    message = {'role': 'assistant', 'content': None if first else 'SYNTHETIC_OK'}
                    if mode == 'on':
                        message['reasoning_content'] = 'synthetic private reasoning'
                    if first:
                        message['tool_calls'] = [{'id': 'synthetic-read', 'type': 'function', 'function': {
                            'name': 'Read', 'arguments': json.dumps({'file_path': str(source), 'limit': 1})}}]
                    response = openai_to_anthropic({'id': 'synthetic-response-' + str(len(received)),
                        'choices': [{'message': message, 'finish_reason': 'tool_calls' if first else 'stop'}],
                        'usage': {'prompt_tokens': 1, 'completion_tokens': 2}},
                        alias=alias, allowed_tools={'Read'}, reasoning_enabled=mode == 'on')
                    data = ''.join('event: ' + event + '\ndata: ' + json.dumps(value) + '\n\n'
                                   for event, value in sse_events(response)).encode()
                    self.send_response(200)
                    self.send_header('Content-Type', 'text/event-stream')
                    self.send_header('Content-Length', str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                except Exception as exc:
                    errors.append(type(exc).__name__ + ': ' + str(exc))
                    self.send_error(400, 'Synthetic fixture contract failed')

        server = ThreadingHTTPServer(('127.0.0.1', 0), Handler)
        thread = threading.Thread(target=server.serve_forever, daemon=True)
        thread.start()
        cfg['gateway_port'] = server.server_port
        env = claude.claude_env(cfg, alias)
        if previous_env is not None:
            # A stale caller environment from ON cannot leak into a later OFF launch.
            monkeypatch.setenv('CLAUDE_CODE_EXTRA_BODY', previous_env.get('CLAUDE_CODE_EXTRA_BODY', '{}'))
            env = claude.claude_env(cfg, alias)
        previous_env = env
        if mode == 'on':
            assert json.loads(env['CLAUDE_CODE_EXTRA_BODY']) == {'thinking': {'type': 'enabled', 'budget_tokens': 2048}}
        else:
            assert 'CLAUDE_CODE_EXTRA_BODY' not in env
        command = claude.claude_command(cfg, alias, headless=True, event_stream=True,
                                        prompt='Read fixture.txt, then return SYNTHETIC_OK. Do not edit any file.')
        try:
            process = subprocess.run(command, cwd=workspace, env=env, capture_output=True, text=True, timeout=45)
        finally:
            server.shutdown()
            server.server_close()
            thread.join(timeout=5)
        assert not errors, errors
        assert process.returncode == 0
        assert len(received) == 2 and received[-1]['tool_result_seen']
        records = [json.loads(line) for line in process.stdout.splitlines() if line.startswith('{')]
        result = next(record for record in reversed(records) if record.get('type') == 'result')
        assert result.get('is_error') is False and result['result'] == 'SYNTHETIC_OK'
        assert source.read_text() == 'SYNTHETIC_TOOL_RESULT\n'
