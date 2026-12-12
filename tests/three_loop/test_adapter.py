import hashlib
import json
from pathlib import Path

import pytest

from llmstack.m4.common import LocalError
from llmstack.three_loop import adapter, native_budget


def context_error_event():
    return {'type': 'assistant', 'error': 'invalid_request', 'is_api_error_message': True,
            'message': {'model': '<synthetic>', 'role': 'assistant',
                        'content': [{'type': 'text', 'text': 'Prompt is too long'}]}}


@pytest.fixture
def setup(tmp_path, monkeypatch):
    project = tmp_path / 'project'
    (project / 'spec').mkdir(parents=True)
    (project / 'tests').mkdir()
    for name in ('contract.md', 'map-layout.txt', 'schema.json'):
        (project / 'spec' / name).write_text('fixture')
    project_config = project / 'threeloop.json'
    project_config.write_text(json.dumps({
        'spec': 'spec/contract.md', 'spec_extra': ['spec/map-layout.txt', 'spec/schema.json'],
        'verify': {'tests': 'tests'}}))
    cfg = {'active_model': 'tested-qwen', '_config_sha256': 'fixture',
           '_expected_session_id': 'same-session', 'context_tokens': 32768,
           'output_tokens': 4096, 'request_timeout_seconds': 900,
           'claude_timeout_seconds': 1800, 'workflow': {
               'engine': 'three_loop', 'three_loop': {
                   'project_config': str(project_config),
                   'run_dir': str(tmp_path / 'run'), 'max_run_seconds': 7200,
                   'max_native_calls': 10, 'max_total_tokens': 100000,
                   'max_attempts': 4}}}
    native_budget.initialize(cfg)
    events = tmp_path / 'gateway.jsonl'; events.write_text('')
    status = {'events_path': str(events), 'in_flight': False}
    monkeypatch.setattr(adapter, 'attach', lambda c: status)
    return cfg, status


@pytest.fixture
def patch_setup(setup, tmp_path, monkeypatch):
    cfg, status = setup
    path = Path(cfg['workflow']['three_loop']['project_config'])
    project = json.loads(path.read_text())
    project['agent'] = {'execution_mode': 'direct_patch', 'patch_files': ['main.js']}
    path.write_text(json.dumps(project))
    workspace = tmp_path / 'workspace'; workspace.mkdir()
    for name in ('SPEC.md', 'map-layout.txt', 'schema.json'):
        (workspace / name).write_text('fixture')
    (workspace / 'main.js').write_text('const x = 1;\nconst y = 2;\n')
    def forbidden(*args, **kwargs):
        pytest.fail('Direct patch must not start a CLI or its own verifier')
    monkeypatch.setattr('llmstack.m4.claude.run_claude', forbidden)
    return cfg, status, workspace


def patch_request(cfg, payload, *, settle=True):
    assert payload['model'] == 'tested-qwen' and 'tools' not in payload
    assert 'temperature' not in payload  # Preserve the tested gateway sampling profile.
    assert payload['max_tokens'] == 4096
    data = json.loads(payload['messages'][1]['content'])
    assert data['specifications'][0] == {'name': 'contract.md', 'text': 'fixture'}
    source = data['editable_sources'][0]
    assert 'sha256' not in source  # Hashes stay in controller-owned evidence, outside model output.
    assert source['numbered_lines'] == [[1, 'const x = 1;\n'], [2, 'const y = 2;\n']]
    token = native_budget.reserve(cfg, 100, 4096)
    if settle:
        native_budget.settle(cfg, token, {'usage': {'completion_tokens': 50}})
    return {'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps({
        'edits': [{'path': source['path'],
                   'start_line': 1, 'end_line': 1, 'text': 'const x = 3;\n'}],
        'summary': 'Changed x.'})}}]}


def test_direct_patch_uses_same_gateway_and_records_source_and_usage(patch_setup, tmp_path, monkeypatch):
    cfg, status, workspace = patch_setup
    calls = []
    sent = []
    def request(c, path, payload, **kwargs):
        calls.append(path)
        sent.append(payload['messages'][1]['content'])
        assert c is cfg and kwargs['timeout'] == 60
        return patch_request(cfg, payload)
    monkeypatch.setattr(adapter, 'session_request', request)
    out = tmp_path / 'out'
    result = adapter.ManagedRoleExecutor(cfg).run('repair', 'Fix x', workspace, out, timeout_s=60)
    assert calls == ['/v1/chat/completions']
    assert result['ok'] and result['stop'] == 'patch_applied'
    assert result['usage'] == {'native_calls': 1, 'input_tokens': 100, 'output_tokens': 50}
    assert result['changed_paths'] == ['main.js']
    assert (workspace / 'main.js').read_text() == 'const x = 3;\nconst y = 2;\n'
    assert (workspace / 'SPEC.md').read_text() == 'fixture'
    assert json.loads((out / 'patch-input.json').read_text())['assignment'] == 'Fix x'
    bindings = json.loads((out / 'patch-source-bindings.json').read_text())
    assert bindings[0]['path'] == 'main.js' and len(bindings[0]['sha256']) == 64
    input_payload = json.loads((out / 'patch-input.json').read_text())
    assert sent == [json.dumps(input_payload, ensure_ascii=False)]  # JSON default stays byte-identical.
    request_bytes = (out / 'patch-request.txt').read_bytes()
    assert request_bytes == sent[0].encode('utf-8')
    assert json.loads((out / 'patch-request-metadata.json').read_text()) == {
        'format': 'json', 'encoding': 'utf-8', 'bytes': len(request_bytes),
        'sha256': hashlib.sha256(request_bytes).hexdigest(),
    }
    assert (out / 'patch-result.json').is_file() and (out / 'native-response.json').is_file()


def literal_project(cfg):
    path = Path(cfg['workflow']['three_loop']['project_config'])
    project = json.loads(path.read_text())
    project['agent']['patch_prompt_format'] = 'literal'
    path.write_text(json.dumps(project))
    return path.parent


def test_literal_patch_sends_full_exact_sources_specs_and_audits_gateway_input(patch_setup, tmp_path, monkeypatch):
    cfg, status, workspace = patch_setup
    project_dir = literal_project(cfg)
    texts = {'contract.md': 'Entire contract: café\r\nLast rule without newline',
             'map-layout.txt': '###\r\n#雪#\r\n###\r\n',
             'schema.json': '{"mandatory":true}\r\n'}
    for index, (name, text) in enumerate(texts.items()):
        (project_dir / 'spec' / name).write_bytes(text.encode('utf-8'))
        (workspace / ('SPEC.md' if index == 0 else name)).write_bytes(text.encode('utf-8'))
    original = 'const x = 1;\r\nconst snow = "雪";\r\nlast'.encode('utf-8')
    (workspace / 'main.js').write_bytes(original)
    assignment = 'Fix x.\r\nPreserve the complete contract.'
    out = tmp_path / 'out'
    calls = []

    def request(c, path, payload, **kwargs):
        calls.append(path)
        assert c is cfg and path == '/v1/chat/completions'
        assert payload['model'] == 'tested-qwen' and payload['max_tokens'] == 4096
        assert 'temperature' not in payload and 'tools' not in payload and payload['stream'] is False
        content = payload['messages'][1]['content']
        assert content.startswith('PATCH-PROMPT-LITERAL-V1\n')
        assert assignment in content
        for text in texts.values():
            assert content.count(text) == 1  # Full canonical specification content, no escaping or omission.
        assert '1|const x = 1;\r\n2|const snow = "雪";\r\n3|last\nEND-BLOCK\n' in content
        assert 'sha256' not in content
        request_bytes = (out / 'patch-request.txt').read_bytes()
        assert request_bytes == content.encode('utf-8')
        assert json.loads((out / 'patch-request-metadata.json').read_text()) == {
            'format': 'literal', 'encoding': 'utf-8', 'bytes': len(request_bytes),
            'sha256': hashlib.sha256(request_bytes).hexdigest(),
        }
        audit = json.loads((out / 'patch-input.json').read_text())
        assert audit['specifications'] == [{'name': name, 'text': text} for name, text in texts.items()]
        assert ''.join(row[1] for row in audit['editable_sources'][0]['numbered_lines']).encode('utf-8') == original
        assert json.loads((out / 'patch-source-bindings.json').read_text()) == [
            {'path': 'main.js', 'sha256': hashlib.sha256(original).hexdigest()}]
        token = native_budget.reserve(cfg, 100, 4096)
        native_budget.settle(cfg, token, {'usage': {'completion_tokens': 50}})
        return {'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps({
            'edits': [{'path': 'main.js', 'start_line': 1, 'end_line': 1, 'text': 'const x = 3;\r\n'}],
            'summary': 'Changed x.'})}}]}

    monkeypatch.setattr(adapter, 'session_request', request)
    result = adapter.ManagedRoleExecutor(cfg).run('repair', assignment, workspace, out)
    assert calls == ['/v1/chat/completions'] and result['ok']
    assert result['usage'] == {'native_calls': 1, 'input_tokens': 100, 'output_tokens': 50}
    assert (workspace / 'main.js').read_bytes() == 'const x = 3;\r\nconst snow = "雪";\r\nlast'.encode('utf-8')
    assert (workspace / 'SPEC.md').read_bytes() == texts['contract.md'].encode('utf-8')


@pytest.mark.parametrize('mode', ['duplicate_spec_names', 'renderer_error'])
def test_literal_render_failure_makes_zero_native_calls(patch_setup, tmp_path, monkeypatch, mode):
    from llmstack.three_loop import patch_prompt
    cfg, status, workspace = patch_setup
    project_dir = literal_project(cfg)
    original = (workspace / 'main.js').read_bytes()
    if mode == 'duplicate_spec_names':
        (project_dir / 'extra').mkdir()
        (project_dir / 'extra' / 'contract.md').write_text('second contract')
        (workspace / 'contract.md').write_text('second contract')
        config_path = project_dir / 'threeloop.json'
        project = json.loads(config_path.read_text())
        project['spec_extra'].append('extra/contract.md')
        config_path.write_text(json.dumps(project))
    else:
        def malformed(_):
            raise patch_prompt.PatchPromptError('Invalid original line boundaries.')
        monkeypatch.setattr(patch_prompt, 'render_patch_prompt', malformed)
    def forbidden(*args, **kwargs):
        pytest.fail('A literal prompt error must be rejected before inference')
    monkeypatch.setattr(adapter, 'session_request', forbidden)
    out = tmp_path / 'out'
    result = adapter.ManagedRoleExecutor(cfg).run('repair', 'Fix x', workspace, out)
    assert not result['ok'] and result['stop'] == 'patch_rejected'
    assert result['usage'] == {'native_calls': 0, 'input_tokens': 0, 'output_tokens': 0}
    assert (workspace / 'main.js').read_bytes() == original
    assert (out / 'patch-rejection.json').is_file()
    assert not (out / 'patch-request.txt').exists()
    assert not (out / 'patch-request-metadata.json').exists()


@pytest.mark.parametrize('mode', ['stale_source', 'pending'])
def test_literal_patch_still_requires_original_snapshot_and_settled_native_request(patch_setup, tmp_path, monkeypatch, mode):
    cfg, status, workspace = patch_setup
    literal_project(cfg)
    original = (workspace / 'main.js').read_bytes()
    def request(c, path, payload, **kwargs):
        assert payload['messages'][1]['content'].startswith('PATCH-PROMPT-LITERAL-V1\n')
        token = native_budget.reserve(cfg, 100, 4096)
        if mode == 'stale_source':
            native_budget.settle(cfg, token, {'usage': {'completion_tokens': 50}})
            (workspace / 'main.js').write_bytes(b'external change\n')
        return {'choices': [{'finish_reason': 'stop', 'message': {'content': json.dumps({
            'edits': [{'path': 'main.js', 'start_line': 1, 'end_line': 1, 'text': 'const x = 3;\n'}],
            'summary': 'Changed x.'})}}]}
    monkeypatch.setattr(adapter, 'session_request', request)
    if mode == 'pending':
        with pytest.raises(LocalError, match='not confirmed idle'):
            adapter.ManagedRoleExecutor(cfg).run('repair', 'Fix x', workspace, tmp_path / 'out')
        assert (workspace / 'main.js').read_bytes() == original
    else:
        result = adapter.ManagedRoleExecutor(cfg).run('repair', 'Fix x', workspace, tmp_path / 'out')
        assert not result['ok'] and result['stop'] == 'patch_rejected'
        assert (workspace / 'main.js').read_bytes() == b'external change\n'


@pytest.mark.parametrize('mode', ['length', 'tools', 'missing', 'invalid_json', 'stale_source', 'changed_spec'])
def test_direct_patch_rejects_invalid_or_stale_response_without_applying(patch_setup, tmp_path, monkeypatch, mode):
    cfg, status, workspace = patch_setup
    original = (workspace / 'main.js').read_text()
    calls = []
    def request(c, path, payload, **kwargs):
        calls.append(path)
        answer = patch_request(cfg, payload)
        if mode == 'length': answer['choices'][0]['finish_reason'] = 'length'
        if mode == 'tools': answer['choices'][0]['message']['tool_calls'] = [{'id': 'bad'}]
        if mode == 'missing': answer = {'choices': []}
        if mode == 'invalid_json': answer['choices'][0]['message']['content'] = 'not a patch'
        if mode == 'stale_source': (workspace / 'main.js').write_text('concurrent edit\n')
        if mode == 'changed_spec': (workspace / 'SPEC.md').write_text('changed')
        return answer
    monkeypatch.setattr(adapter, 'session_request', request)
    result = adapter.ManagedRoleExecutor(cfg).run('build', 'Fix x', workspace, tmp_path / 'out')
    assert not result['ok'] and len(calls) == 1
    assert (workspace / 'main.js').read_text() == ('concurrent edit\n' if mode == 'stale_source' else original)


@pytest.mark.parametrize('mode', ['pending', 'in_flight', 'unknown_idle', 'pending_truncated'])
def test_direct_patch_uncertainty_is_fatal_before_any_apply(patch_setup, tmp_path, monkeypatch, mode):
    cfg, status, workspace = patch_setup
    def request(c, path, payload, **kwargs):
        answer = patch_request(cfg, payload, settle=not mode.startswith('pending'))
        if mode == 'in_flight': status['in_flight'] = True
        if mode == 'unknown_idle': status.pop('in_flight')
        if mode == 'pending_truncated': answer['choices'][0]['finish_reason'] = 'length'
        return answer
    monkeypatch.setattr(adapter, 'session_request', request)
    with pytest.raises(LocalError, match='not confirmed idle') as error:
        adapter.ManagedRoleExecutor(cfg).run('build', 'Fix x', workspace, tmp_path / 'out')
    assert error.value.status == 503
    assert (workspace / 'main.js').read_text().startswith('const x = 1;')


def test_direct_patch_unrecoverable_rollback_is_fatal(patch_setup, tmp_path, monkeypatch):
    from llmstack.three_loop import patches
    cfg, status, workspace = patch_setup
    monkeypatch.setattr(adapter, 'session_request', lambda c, path, payload, **kwargs: patch_request(cfg, payload))
    def broken(*args):
        exc = patches.PatchError('rollback failed')
        exc.rollback_failed = True
        raise exc
    monkeypatch.setattr(patches, 'apply_response', broken)
    with pytest.raises(LocalError, match='rollback could not restore') as error:
        adapter.ManagedRoleExecutor(cfg).run('build', 'Fix x', workspace, tmp_path / 'out')
    assert error.value.status == 503


@pytest.mark.parametrize('mode', ['spec_symlink', 'source_symlink', 'oversized_spec'])
def test_direct_patch_bad_inputs_make_no_native_call(patch_setup, tmp_path, monkeypatch, mode):
    cfg, status, workspace = patch_setup
    original = (workspace / 'main.js').read_text()
    if mode.endswith('symlink'):
        target = tmp_path / 'outside'; target.write_text(original if mode == 'source_symlink' else 'fixture')
        path = workspace / ('main.js' if mode == 'source_symlink' else 'SPEC.md')
        path.unlink(); path.symlink_to(target)
    else:
        config_path = Path(cfg['workflow']['three_loop']['project_config'])
        (config_path.parent / 'spec' / 'contract.md').write_text('x' * 40001)
    def forbidden(*args, **kwargs):
        pytest.fail('Invalid patch input must be rejected before inference')
    monkeypatch.setattr(adapter, 'session_request', forbidden)
    result = adapter.ManagedRoleExecutor(cfg).run('repair', 'Fix x', workspace, tmp_path / 'out')
    assert not result['ok'] and result['stop'] == 'patch_rejected'
    assert result['usage'] == {'native_calls': 0, 'input_tokens': 0, 'output_tokens': 0}


def test_direct_patch_new_tool_contract_block_refuses_apply(patch_setup, tmp_path, monkeypatch):
    cfg, status, workspace = patch_setup
    def request(c, path, payload, **kwargs):
        answer = patch_request(cfg, payload)
        status['tool_contract_blocked'] = True
        return answer
    monkeypatch.setattr(adapter, 'session_request', request)
    result = adapter.ManagedRoleExecutor(cfg).run('repair', 'Fix x', workspace, tmp_path / 'out')
    assert not result['ok'] and result['stop'] == 'request_rejected'
    assert (workspace / 'main.js').read_text().startswith('const x = 1;')


@pytest.mark.parametrize('agent', [
    {'execution_mode': 'bad'}, {'execution_mode': 'direct_patch'},
    {'patch_files': 'main.js'}, {'patch_files': ['main.js', 'main.js']},
    {'patch_files': [True]}, {'patch_files': ['']},
    {'patch_files': [f'{i}.js' for i in range(13)]},
    {'patch_prompt_format': 'xml'}, {'patch_prompt_format': ''}, {'patch_prompt_format': None},
    {'patch_prompt_format': True}, {'patch_prompt_format': []}, {'patch_prompt_format': {}},
])
def test_invalid_patch_configuration_rejected_before_inference(setup, monkeypatch, agent):
    from llmstack.three_loop.reference.config import load
    cfg, _ = setup
    path = Path(cfg['workflow']['three_loop']['project_config'])
    project = json.loads(path.read_text()); project['agent'] = agent
    path.write_text(json.dumps(project))
    with pytest.raises(ValueError):
        load(path)


@pytest.mark.parametrize('agent,expected_mode,expected_format', [
    ({}, 'claude', 'json'),
    ({'execution_mode': 'direct_patch', 'patch_files': ['main.js']}, 'direct_patch', 'json'),
    ({'execution_mode': 'direct_patch', 'patch_files': ['main.js'], 'patch_prompt_format': 'literal'},
     'direct_patch', 'literal'),
])
def test_patch_prompt_format_is_explicit_and_json_remains_default(setup, agent, expected_mode, expected_format):
    from llmstack.three_loop.reference.config import load
    cfg, _ = setup
    path = Path(cfg['workflow']['three_loop']['project_config'])
    project = json.loads(path.read_text()); project['agent'] = agent
    path.write_text(json.dumps(project))
    configured = load(path)
    assert configured['agent']['execution_mode'] == expected_mode
    assert configured['agent']['patch_prompt_format'] == expected_format


@pytest.mark.parametrize('role', ['dream', 'check'])
def test_learning_uses_same_gateway_model_and_preserves_usage(setup, tmp_path, monkeypatch, role):
    cfg, status = setup
    def request(c, path, payload, **kwargs):
        assert c is cfg and path == '/v1/chat/completions'
        assert payload['model'] == 'tested-qwen' and 'tools' not in payload
        token = native_budget.reserve(cfg, 100, 4096)
        native_budget.settle(cfg, token, {'usage': {'completion_tokens': 12}})
        return {'choices': [{'finish_reason': 'stop', 'message': {'content': '{"files":[]}'}}]}
    monkeypatch.setattr(adapter, 'session_request', request)
    result = adapter.ManagedRoleExecutor(cfg).run(role, 'memory prompt', tmp_path, tmp_path / role)
    assert result['ok'] and result['summary'] == '{"files":[]}'
    assert result['usage'] == {'native_calls': 1, 'input_tokens': 100, 'output_tokens': 12}


def test_coding_captures_stream_and_does_not_run_its_own_verifier(setup, tmp_path, monkeypatch):
    cfg, _ = setup
    def cli(c, model, workspace, **kwargs):
        assert model == 'tested-qwen' and kwargs['event_stream'] is True
        assert kwargs['accept_edits'] is True and c['claude_timeout_seconds'] == 60
        assert kwargs['protected_files'] == (
            workspace / 'SPEC.md', workspace / 'map-layout.txt', workspace / 'schema.json')
        (kwargs['artifacts'] / 'claude-stdout.json').write_text(
            json.dumps({'type': 'assistant', 'message': 'fixture'}) + '\n' +
            json.dumps({'type': 'result', 'subtype': 'success', 'is_error': False,
                        'result': 'edited', 'num_turns': 2}) + '\n')
        return {'timed_out': False}
    monkeypatch.setattr('llmstack.m4.claude.run_claude', cli)
    result = adapter.ManagedRoleExecutor(cfg).run('build', 'implement', tmp_path, tmp_path / 'out', timeout_s=60)
    assert result['ok'] and result['summary'] == 'edited'
    assert (tmp_path / 'out' / 'transcript.jsonl').is_file()


def test_learning_budget_rejection_and_uncertainty_have_distinct_outcomes(setup, tmp_path, monkeypatch):
    cfg, _ = setup
    def reject(*args, **kwargs):
        raise LocalError('budget', 429)
    monkeypatch.setattr(adapter, 'session_request', reject)
    result = adapter.ManagedRoleExecutor(cfg).run('dream', 'prompt', tmp_path, tmp_path / 'out')
    assert not result['ok'] and result['stop'] == 'budget_exhausted'
    def uncertain(*args, **kwargs):
        raise LocalError('unknown completion', 503)
    monkeypatch.setattr(adapter, 'session_request', uncertain)
    with pytest.raises(LocalError, match='unknown completion'):
        adapter.ManagedRoleExecutor(cfg).run('check', 'prompt', tmp_path, tmp_path / 'out2')


def test_settled_local_context_limit_hands_off_to_verifier_without_retry(setup, tmp_path, monkeypatch):
    cfg, _ = setup
    calls = []
    observed = {'type': 'result', 'subtype': 'success', 'is_error': True,
                'terminal_reason': 'blocking_limit', 'num_turns': 9, 'result': 'Prompt is too long',
                'api_error_status': None, 'permission_denials': []}
    def cli(c, model, workspace, **kwargs):
        calls.append(model)
        token = native_budget.reserve(cfg, 100, 4096)
        native_budget.settle(cfg, token, {'usage': {'completion_tokens': 42}})
        (kwargs['artifacts'] / 'claude-stdout.json').write_text(
            json.dumps(context_error_event()) + '\n' + json.dumps(observed) + '\n')
        return {'timed_out': False, 'returncode': 1}
    monkeypatch.setattr('llmstack.m4.claude.run_claude', cli)

    result = adapter.ManagedRoleExecutor(cfg).run('build', 'implement', tmp_path, tmp_path / 'out')

    assert calls == ['tested-qwen']
    assert result['ok'] is True and result['stop'] == 'bounded_handoff'
    assert result['client_stop'] == 'success' and result['client_is_error'] is True
    assert result['client_terminal_reason'] == 'blocking_limit'
    assert result['summary'] == 'Prompt is too long' and result['turns'] == 9
    assert result['usage'] == {'native_calls': 1, 'input_tokens': 100, 'output_tokens': 42}
    assert [json.loads(line) for line in (tmp_path / 'out' / 'transcript.jsonl').read_text().splitlines()] == [
        context_error_event(), observed]


@pytest.mark.parametrize('mode', ['pending', 'in_flight', 'timeout', 'blocked', 'signal', 'missing_returncode',
                                 'bool_returncode', 'unknown_in_flight', 'other_result', 'remote_error', 'other_error',
                                 'missing_synthetic', 'wrong_synthetic_error', 'native_model_error',
                                 'different_synthetic_text', 'non_api_synthetic', 'later_native_assistant'])
def test_context_handoff_requires_exact_local_limit_and_quiescent_native_state(setup, tmp_path, monkeypatch, mode):
    cfg, status = setup
    calls = []

    def cli(c, model, workspace, **kwargs):
        calls.append(model)
        token = native_budget.reserve(cfg, 100, 4096)
        if mode != 'pending':
            native_budget.settle(cfg, token, {'usage': {'completion_tokens': 42}})
        if mode == 'blocked': status['tool_contract_blocked'] = True
        if mode == 'in_flight': status['in_flight'] = True
        if mode == 'unknown_in_flight': status.pop('in_flight')
        observed = {'type': 'result', 'subtype': 'success', 'is_error': True,
                    'terminal_reason': 'blocking_limit', 'result': 'Prompt is too long',
                    'api_error_status': None}
        if mode == 'other_result': observed['result'] = 'A different blocking condition'
        if mode == 'remote_error': observed['api_error_status'] = 400
        if mode == 'other_error': observed['subtype'] = 'error_during_execution'
        synthetic = context_error_event()
        if mode == 'wrong_synthetic_error': synthetic['error'] = 'permission_denied'
        if mode == 'native_model_error': synthetic['message']['model'] = 'tested-qwen'
        if mode == 'different_synthetic_text': synthetic['message']['content'][0]['text'] = 'A different error'
        if mode == 'non_api_synthetic': synthetic['is_api_error_message'] = False
        events = [] if mode == 'missing_synthetic' else [synthetic]
        if mode == 'later_native_assistant':
            events.append({'type': 'assistant', 'message': {'model': 'tested-qwen', 'role': 'assistant'}})
        events.append(observed)
        (kwargs['artifacts'] / 'claude-stdout.json').write_text(''.join(json.dumps(event) + '\n' for event in events))
        return {'timed_out': mode == 'timeout',
                'returncode': {'signal': -15, 'missing_returncode': None, 'bool_returncode': False}.get(mode, 1)}

    monkeypatch.setattr('llmstack.m4.claude.run_claude', cli)
    executor = adapter.ManagedRoleExecutor(cfg)
    if mode in ('pending', 'in_flight', 'timeout'):
        with pytest.raises(LocalError):
            executor.run('build', 'implement', tmp_path, tmp_path / 'out')
    else:
        result = executor.run('build', 'implement', tmp_path, tmp_path / 'out')
        assert result['ok'] is False and result['stop'] != 'bounded_handoff'
        assert result['usage'] == {'native_calls': 1, 'input_tokens': 100, 'output_tokens': 42}
    assert calls == ['tested-qwen']


@pytest.mark.parametrize('mode', ['safe', 'pending', 'in_flight', 'timeout', 'blocked', 'signal', 'other_error'])
def test_only_definitive_quiescent_turn_cap_hands_off_to_l2(setup, tmp_path, monkeypatch, mode):
    cfg, status = setup
    def cli(c, model, workspace, **kwargs):
        token = native_budget.reserve(cfg, 100, 4096)
        if mode != 'pending':
            native_budget.settle(cfg, token, {'usage': {'completion_tokens': 42}})
        if mode == 'blocked': status['tool_contract_blocked'] = True
        if mode == 'in_flight': status['in_flight'] = True
        (kwargs['artifacts'] / 'claude-stdout.json').write_text(json.dumps({
            'type': 'result', 'subtype': 'error_during_execution' if mode == 'other_error' else 'error_max_turns',
            'terminal_reason': 'max_turns', 'is_error': True, 'num_turns': 11}) + '\n')
        return {'timed_out': mode == 'timeout', 'returncode': -15 if mode == 'signal' else 1}
    monkeypatch.setattr('llmstack.m4.claude.run_claude', cli)
    executor = adapter.ManagedRoleExecutor(cfg)
    if mode in ('pending', 'in_flight', 'timeout'):
        with pytest.raises(LocalError):
            executor.run('build', 'implement', tmp_path, tmp_path / 'out')
    else:
        result = executor.run('build', 'implement', tmp_path, tmp_path / 'out')
        assert result['ok'] is (mode == 'safe')
        assert result['usage'] == {'native_calls': 1, 'input_tokens': 100, 'output_tokens': 42}
        if mode == 'safe':
            assert result['stop'] == 'bounded_handoff' and result['client_stop'] == 'error_max_turns'


def test_each_short_attempt_starts_fresh_cli_and_keeps_shared_budget(setup, tmp_path, monkeypatch):
    from llmstack.m4 import claude

    cfg, status = setup
    cfg["claude_max_turns"] = 12
    monkeypatch.setattr(claude.shutil, "which", lambda name: "/fixture/claude")
    commands = []

    def cli(c, model, workspace, **kwargs):
        command = claude.claude_command(
            c, model, headless=True, prompt=kwargs["prompt"], event_stream=kwargs["event_stream"],
            protected_files=kwargs["protected_files"])
        commands.append(command)
        token = native_budget.reserve(c, 100, 4096)
        native_budget.settle(c, token, {"usage": {"completion_tokens": 42}})
        event = ({"type": "result", "subtype": "error_max_turns", "terminal_reason": "max_turns",
                  "is_error": True, "num_turns": 13} if len(commands) == 1 else
                 {"type": "result", "subtype": "success", "is_error": False, "result": "focused edit done"})
        (kwargs["artifacts"] / "claude-stdout.json").write_text(json.dumps(event) + "\n")
        return {"timed_out": False, "returncode": 0}

    monkeypatch.setattr(claude, "run_claude", cli)
    executor = adapter.ManagedRoleExecutor(cfg)
    first = executor.run("build", "FIRST WORK ITEM", tmp_path, tmp_path / "attempt_01")
    second = executor.run("repair", "SECOND WORK ITEM", tmp_path, tmp_path / "attempt_02")
    assert first["stop"] == "bounded_handoff" and first["client_terminal_reason"] == "max_turns"
    assert second["ok"] and second["stop"] == "success"
    assert len(commands) == 2
    for command in commands:
        assert command[command.index("--max-turns") + 1] == "12"
        assert "--no-session-persistence" in command
        assert not {"--resume", "--continue", "--session-id"}.intersection(command)
    assert "FIRST WORK ITEM" in commands[0][commands[0].index("-p") + 1]
    assert "FIRST WORK ITEM" not in commands[1][commands[1].index("-p") + 1]
    assert "SECOND WORK ITEM" in commands[1][commands[1].index("-p") + 1]
    budget = json.loads((Path(cfg["workflow"]["three_loop"]["run_dir"]) / "native-budget.json").read_text())
    assert budget["native_calls"] == 2 and budget["input_tokens"] == 200 and budget["output_tokens"] == 84
    assert not budget["pending"]
