"""Exercise the real gateway against an explicit oMLX protocol fixture."""
import copy
import json
from pathlib import Path
import threading

import pytest

from llmstack.managed_config import default_config, normalize, write_config
from llmstack.m4.common import LocalError, request_json
from llmstack.m4.gateway import Engine, build_server
from llmstack.native_metrics import extract_metrics
from llmstack.tools.configure_omlx import configure
from llmstack.workflows.resources import policy64


@pytest.fixture
def cfg(tmp_path):
    target = tmp_path / 'qwen38-mlx3'
    target.mkdir()
    (target / 'config.json').write_text('{"model_type":"fixture"}')
    (target / 'tokenizer.json').write_text('{"model":{}}')
    raw = default_config(tmp_path/'lab', tmp_path/'llama')
    raw.update(active_model='qwen38-mlx3-omlx', resources=policy64())
    raw['models']['qwen38-mlx3-omlx'] = {
        'type': 'omlx', 'ownership': 'external', 'base_url': 'http://127.0.0.1:8000/v1',
        'target': str(target), 'api_model': 'qwen38-mlx3', 'auth': 'none'}
    raw['session'].update(context_profile='local-64g', context_tokens=32768,
                          output_tokens=4096, state_dir=str(tmp_path/'state'))
    raw['log_dir'] = str(tmp_path/'logs')
    result = normalize(raw, tmp_path/'llmstack_config.json')
    result.pop('_config_sha256')  # In-memory fixture; never claims a running disk config.
    return result


class NativeFixture:
    def __init__(self, cfg):
        self.cfg = cfg
        self.count = 50
        self.limit = 32768
        self.delta = 0
        self.reasoning = None
        self.model = 'qwen38-mlx3'
        self.choice = {'message': {'role': 'assistant', 'content': 'done'}, 'finish_reason': 'stop'}
        self.calls = []
        self.settings_version = 0
        self.change_on_tokenize = False
        self.tokenize_error = None

    def __call__(self, url, payload=None, **kwargs):
        self.calls.append((url, copy.deepcopy(payload)))
        if url.endswith('/health'):
            return {'status': 'healthy', 'mcp': None}
        if url.endswith('/admin/api/models'):
            return {'models': [{'id': 'qwen38-mlx3',
                'model_path': self.cfg['models'][self.cfg['active_model']]['target'],
                'model_type': 'llm', 'engine_type': 'batched', 'source_type': 'local', 'distributed': False, 'exposed_profiles': [],
                'settings': {'model_alias': None, 'max_tool_result_tokens': None,
                    'test_revision': self.settings_version,
                    'chat_template_kwargs': None, 'forced_ct_kwargs': None,
                    'enable_thinking': None, 'preserve_thinking': None,
                    'thinking_budget_enabled': False, 'thinking_budget_tokens': None, 'specprefill_enabled': False,
                    'guided_grammar_enabled': False, 'guided_grammar': None, 'force_sampling': False,
                    'external_engine': None, 'lora_adapter': None}}]}
        if url.endswith('/models'):
            return {'data': [{'id': 'qwen38-mlx3', 'max_model_len': self.limit}]}
        if url.endswith('/tokenize'):
            if self.tokenize_error:
                raise LocalError('synthetic native timeout', self.tokenize_error)
            if self.change_on_tokenize:
                self.settings_version += 1
            return {'count': self.count, 'max_model_len': self.limit, 'tokens': list(range(self.count))}
        assert url.endswith('/chat/completions')
        choice = copy.deepcopy(self.choice)
        if self.reasoning:
            choice['message']['reasoning_content'] = self.reasoning
        return {'model': self.model, 'choices': [choice],
                'usage': {'prompt_tokens': self.count+self.delta, 'completion_tokens': 3,
                          'total_tokens': self.count+self.delta+3}}


def request(cfg, **fields):
    return {'model': cfg['active_model'], 'messages': [{'role': 'user', 'content': 'fixture'}], **fields}


def tools():
    return [{'type': 'function', 'function': {'name': 'Read', 'parameters': {'type': 'object'}}}]


def test_exact_budget_boundary_and_no_generation_on_overflow(cfg):
    wire = NativeFixture(cfg)
    engine = Engine(cfg, cfg['active_model'], 'gateway-key', requester=wire)
    wire.count = 32768 - 4096 - 128
    engine.generate(request(cfg))
    assert len([u for u, _ in wire.calls if u.endswith('/chat/completions')]) == 1
    wire.count += 1
    with pytest.raises(LocalError, match='Context budget exceeded'):
        engine.generate(request(cfg))
    assert len([u for u, _ in wire.calls if u.endswith('/chat/completions')]) == 1
    assert not engine.poisoned


def test_complete_tool_history_is_identical_for_count_and_chat(cfg):
    wire = NativeFixture(cfg)
    engine = Engine(cfg, cfg['active_model'], 'key', requester=wire)
    messages = [{'role': 'user', 'content': 'read'},
                {'role': 'assistant', 'content': None, 'tool_calls': [
                    {'id': 'c1', 'type': 'function', 'function': {'name': 'Read', 'arguments': '{"path":"x.py"}'}}]},
                {'role': 'tool', 'tool_call_id': 'c1', 'content': 'unchanged result ' * 400}]
    original = copy.deepcopy(messages)
    engine.generate(request(cfg, messages=messages, tools=tools()))
    count = next(p for u, p in wire.calls if u.endswith('/tokenize'))
    chat = next(p for u, p in wire.calls if u.endswith('/chat/completions'))
    for key in ('model', 'messages', 'tools', 'chat_template_kwargs'):
        assert count[key] == chat[key]
    assert count['messages'] == original == messages
    assert chat['chat_template_kwargs'] == {'enable_thinking': False, 'preserve_thinking': False}


@pytest.mark.parametrize('messages', [
    [{'role': 'tool', 'tool_call_id': 'orphan', 'content': 'x'}],
    [{'role': 'assistant', 'tool_calls': [{'id': 'c', 'type': 'function', 'function': {'name': 'Read', 'arguments': '{}'}}]}],
    [{'role': 'assistant', 'tool_calls': [{'id': 'c', 'type': 'function', 'function': {'name': 'Read', 'arguments': '{}'}}]},
     {'role': 'user', 'content': 'interrupt'}],
])
def test_incomplete_tool_history_rejected_before_native_requests(cfg, messages):
    wire = NativeFixture(cfg)
    with pytest.raises(LocalError):
        Engine(cfg, cfg['active_model'], 'key', requester=wire).generate(request(cfg, messages=messages))
    assert wire.calls == []


def test_tool_choice_none_removes_definitions_on_both_routes(cfg):
    wire = NativeFixture(cfg)
    Engine(cfg, cfg['active_model'], 'key', requester=wire).generate(request(cfg, tools=tools(), tool_choice='none'))
    for url, payload in wire.calls:
        if url.endswith(('/tokenize', '/chat/completions')):
            assert 'tools' not in payload and 'tool_choice' not in payload


def test_required_tool_selection_checked_after_generation(cfg):
    wire = NativeFixture(cfg)
    engine = Engine(cfg, cfg['active_model'], 'key', requester=wire)
    with pytest.raises(LocalError, match='required structured tool'):
        engine.generate(request(cfg, tools=tools(), tool_choice='required'))
    wire.choice = {'message': {'role': 'assistant', 'content': None, 'tool_calls': [
        {'id': 'call', 'type': 'function', 'function': {'name': 'Read', 'arguments': '{}'}}]}, 'finish_reason': 'tool_calls'}
    result = engine.generate(request(cfg, tools=tools(), tool_choice='required'))
    assert result['choices'][0]['message']['tool_calls'][0]['function']['name'] == 'Read'


@pytest.mark.parametrize(('field', 'value', 'message'), [
    ('delta', 1, 'counts differ'), ('reasoning', 'unexpected reasoning', 'thinking was disabled'),
    ('model', 'wrong-model', 'does not match'),
])
def test_completed_contract_failure_poisoned_and_no_retry(cfg, field, value, message):
    wire = NativeFixture(cfg)
    setattr(wire, field, value)
    engine = Engine(cfg, cfg['active_model'], 'key', requester=wire)
    with pytest.raises(LocalError, match=message):
        engine.generate(request(cfg))
    assert engine.poisoned
    count = len(wire.calls)
    with pytest.raises(LocalError, match='uncertain state'):
        engine.generate(request(cfg))
    assert len(wire.calls) == count


def test_lower_server_context_refused_without_generation(cfg):
    wire = NativeFixture(cfg)
    wire.limit = 8192
    with pytest.raises(LocalError, match='catalogue limit'):
        Engine(cfg, cfg['active_model'], 'key', requester=wire).generate(request(cfg))
    assert not any(u.endswith(('/tokenize', '/chat/completions')) for u, _ in wire.calls)


def test_settings_drift_between_count_and_chat_requires_restart(cfg):
    wire = NativeFixture(cfg)
    wire.change_on_tokenize = True
    engine = Engine(cfg, cfg['active_model'], 'key', requester=wire)
    with pytest.raises(LocalError, match='settings changed'):
        engine.generate(request(cfg))
    assert engine.poisoned
    assert not any(u.endswith('/chat/completions') for u, _ in wire.calls)


def test_native_tokenize_failure_blocks_retry_even_before_generation(cfg):
    wire = NativeFixture(cfg)
    wire.tokenize_error = 502
    engine = Engine(cfg, cfg['active_model'], 'key', requester=wire)
    with pytest.raises(LocalError):
        engine.generate(request(cfg))
    assert engine.poisoned and not any(u.endswith('/chat/completions') for u, _ in wire.calls)
    attempts = len(wire.calls)
    with pytest.raises(LocalError, match='uncertain state'):
        engine.generate(request(cfg))
    assert len(wire.calls) == attempts


def test_shutdown_during_tokenization_cannot_submit_generation(cfg):
    wire = NativeFixture(cfg)
    def stop_during_count(url, payload=None, **kwargs):
        response = wire(url, payload, **kwargs)
        if url.endswith('/tokenize'):
            engine.worker_failed('Synthetic stop while tokenization was active')
        return response
    engine = Engine(cfg, cfg['active_model'], 'key', requester=stop_during_count)
    with pytest.raises(LocalError, match='No generation was submitted'):
        engine.generate(request(cfg))
    assert engine.poisoned
    assert not any(u.endswith('/chat/completions') for u, _ in wire.calls)


@pytest.mark.parametrize('choice', ['auto', 'none'])
def test_public_anthropic_count_and_completion_use_identical_prompt(cfg, choice):
    cfg['gateway_port'] = 0
    wire = NativeFixture(cfg)
    engine = Engine(cfg, cfg['active_model'], 'key', requester=wire)
    server = build_server(engine)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    body = {'model': cfg['active_model'], 'max_tokens': 1024,
            'messages': [{'role': 'user', 'content': 'read'},
                {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 'c1', 'name': 'Read', 'input': {'path': 'x'}}]},
                {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'c1', 'content': 'missing', 'is_error': True}]}],
            'tools': [{'name': 'Read', 'input_schema': {'type': 'object'}}],
            'tool_choice': {'type': choice}}
    try:
        url = 'http://127.0.0.1:' + str(server.server_port)
        assert request_json(url+'/v1/messages/count_tokens', body, token='key')['input_tokens'] == wire.count
        result = request_json(url+'/v1/messages', body, token='key')
        assert result['content'][0]['text'] == 'done'
    finally:
        server.shutdown()
        server.server_close()
        thread.join(5)
    tokenized = [p for u, p in wire.calls if u.endswith('/tokenize')]
    chat = next(p for u, p in wire.calls if u.endswith('/chat/completions'))
    assert len(tokenized) == 2 and tokenized[0] == tokenized[1]
    for key in ('model', 'messages', 'tools', 'chat_template_kwargs'):
        assert tokenized[0].get(key) == chat.get(key)
    assert chat['messages'][-1]['content'] == '[Tool execution error]\nmissing'


def test_configuration_preview_is_concrete_and_does_not_write(cfg, tmp_path):
    raw = default_config(tmp_path/'lab', tmp_path/'llama')
    path = tmp_path/'llmstack_config.json'
    write_config(path, raw)
    original = path.read_bytes()
    report = configure(path, profile='local-64g', target=cfg['models'][cfg['active_model']]['target'], no_auth=True)
    assert path.read_bytes() == original
    assert report['model']['api_model'] == 'qwen38-mlx3'
    assert report['after']['session']['context_tokens'] == 32768
    assert report['after']['session']['auto_probe'] is False
    assert report['after']['workflow']['startup'] == 'serve'
    assert report['after']['workflow']['allow_agent_edits'] is False
    assert not (report['after']['headroom'] or {}).get('enabled', False)
    report16 = configure(path, profile='local-16g', no_auth=True)
    assert report16['after']['resources']['target_ram_gib'] == 16
    assert report16['after']['session']['context_tokens'] == 8192


def test_omlx_metrics_use_only_reported_native_rates():
    metrics = extract_metrics({'usage': {'prompt_tokens': 10, 'completion_tokens': 4,
        'generation_tokens_per_second': 8.5, 'prompt_eval_duration': .5, 'generation_duration': .47}}, 'omlx')
    assert metrics['decode_tokens_per_second'] == 8.5
    assert metrics['decode_rate_source'] == 'usage.generation_tokens_per_second'
    assert extract_metrics({'usage': {}}, 'omlx')['decode_tokens_per_second'] is None
