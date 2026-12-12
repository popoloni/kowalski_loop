"""Reasoning and sampler contracts using explicit synthetic native responses."""
import copy
import json

import pytest

from llmstack.generation_policy import reasoning_policy, sampler_defaults, set_reasoning
from llmstack.m4.common import LocalError
from llmstack.m4.gateway import Engine
from llmstack.m4.protocol import anthropic_to_openai, openai_to_anthropic, sse_events
from llmstack.managed_config import load_config, normalize, write_config
from llmstack.omlx import OMLXClient
from test_gateway import cfg, NativeFixture, request


def enabled(cfg):
    cfg['thinking_mode'] = 'on'
    cfg['thinking_budget_tokens'] = 2048
    cfg['output_tokens'] = 8192
    cfg['context_tokens'] = 49152
    cfg['models'][cfg['active_model']].update(thinking_mode='on', thinking_budget_tokens=2048, max_tokens=8192)
    return cfg


def test_full_sampler_is_forwarded_and_logged_without_content(cfg):
    model = cfg['models'][cfg['active_model']]
    model.update(temp=.6, top_p=.8, top_k=20, min_p=.05, presence_penalty=1.5, repeat_penalty=1.1, frequency_penalty=.2)
    wire = NativeFixture(cfg)
    engine = Engine(cfg, cfg['active_model'], 'test', requester=wire)
    engine.generate(request(cfg, temperature=0))
    expected = dict(sampler_defaults(model), temperature=0)
    chat = next(p for url, p in wire.calls if url.endswith('/chat/completions'))
    assert {key: chat[key] for key in expected} == expected
    event = json.loads(engine.log.read_text().splitlines()[-1])
    assert event['submitted_sampling'] == expected
    assert event['reasoning_policy']['enabled'] is False
    assert 'messages' not in event and 'reasoning_content' not in event


@pytest.mark.parametrize('bad', [{'top_p': float('nan')}, {'temperature': True}, {'top_k': 1.5},
                                 {'top_k': -1}, {'presence_penalty': 3}, {'min_p': -1},
                                 {'repetition_penalty': 0}, {'frequency_penalty': float('inf')}])
def test_invalid_sampler_rejected_before_native(cfg, bad):
    wire = NativeFixture(cfg)
    with pytest.raises(LocalError):
        Engine(cfg, cfg['active_model'], 'test', requester=wire).generate(request(cfg, **bad))
    assert wire.calls == []


def test_enabled_history_count_chat_and_output_accounting_are_identical(cfg):
    enabled(cfg)
    wire = NativeFixture(cfg)
    wire.limit = 49152
    wire.reasoning = 'synthetic local reasoning'
    engine = Engine(cfg, cfg['active_model'], 'test', requester=wire)
    first = engine.anthropic({'model': cfg['active_model'], 'max_tokens': 8192,
                             'messages': [{'role': 'user', 'content': 'fixture'}]})
    assert first['content'][0]['type'] == 'thinking'
    assert first['usage']['output_tokens'] == 3  # Native usage, never final-text-only counts.
    second = {'model': cfg['active_model'], 'max_tokens': 8192,
              'messages': [{'role': 'user', 'content': 'fixture'},
                           {'role': 'assistant', 'content': first['content']},
                           {'role': 'user', 'content': 'followup'}]}
    engine.anthropic(second)
    posts = [(url, p) for url, p in wire.calls if url.endswith(('/tokenize', '/chat/completions'))]
    count, chat = posts[-2][1], posts[-1][1]
    assert count['messages'] == chat['messages']
    assert chat['messages'][1]['reasoning_content'] == wire.reasoning
    assert chat['chat_template_kwargs'] == count['chat_template_kwargs'] == {'enable_thinking': True, 'preserve_thinking': True}
    assert chat['thinking_budget'] == 2048 and chat['max_tokens'] == 8192
    assert 'thinking_budget' not in count  # Budget changes output, not the explicit template.
    event = json.loads(engine.log.read_text().splitlines()[-1])
    assert event['native_prompt_delta'] == 0 and event['metrics']['reasoning_present'] is True
    assert wire.reasoning not in engine.log.read_text()


def test_small_output_is_rejected_without_native_or_automatic_increase(cfg):
    enabled(cfg)
    wire = NativeFixture(cfg)
    with pytest.raises(LocalError, match='smaller than'):
        Engine(cfg, cfg['active_model'], 'test', requester=wire).generate(request(cfg, max_tokens=2048))
    assert wire.calls == []


def test_enabled_probe_preserves_tool_reasoning_and_stays_bounded(cfg):
    enabled(cfg)
    wire = NativeFixture(cfg)
    wire.limit = 49152
    original = wire.__call__
    chats = []
    def respond(url, payload=None, **kw):
        if url.endswith('/chat/completions'):
            chats.append(copy.deepcopy(payload))
            wire.reasoning = 'synthetic probe reasoning'
            if len(chats) == 1:
                wire.choice = {'message': {'content': 'READY'}, 'finish_reason': 'stop'}
            elif len(chats) == 2:
                wire.choice = {'message': {'content': None, 'tool_calls': [
                    {'id': 'probe', 'type': 'function', 'function': {'name': 'lookup_order', 'arguments': '{"order_id":"ORD-27A9"}'}}]}, 'finish_reason': 'tool_calls'}
            else:
                wire.choice = {'message': {'content': 'OK-9X4'}, 'finish_reason': 'stop'}
        return original(url, payload, **kw)
    engine = Engine(cfg, cfg['active_model'], 'test', requester=respond)
    assert engine.probe()['passed']
    assert [p['max_tokens'] for p in chats] == [2112, 3072, 2112]
    assert all(p['thinking_budget'] == 2048 for p in chats)
    assert chats[2]['messages'][1]['reasoning_content'] == 'synthetic probe reasoning'
    assert len(chats) == 3


def native_response(*, thought='synthetic reasoning', text='answer', calls=None, finish='stop'):
    return {'choices': [{'message': {'content': text, 'reasoning_content': thought, 'tool_calls': calls}, 'finish_reason': finish}],
            'usage': {'prompt_tokens': 12, 'completion_tokens': 7}}


def test_reasoning_sse_and_tool_history_round_trip_keep_all_blocks():
    call = {'id': 'c1', 'type': 'function', 'function': {'name': 'Read', 'arguments': '{"path":"x"}'}}
    answer = openai_to_anthropic(native_response(text=None, calls=[call], finish='tool_calls'), alias='local', allowed_tools={'Read'}, reasoning_enabled=True)
    assert [b['type'] for b in answer['content']] == ['thinking', 'tool_use']
    events = list(sse_events(answer))
    deltas = [v['delta']['type'] for name, v in events if name == 'content_block_delta']
    assert deltas == ['thinking_delta', 'signature_delta', 'input_json_delta']
    request_body = {'model': 'local', 'thinking': {'type': 'enabled', 'budget_tokens': 2048},
                    'context_management': {'edits': [{'type': 'clear_thinking_20251015', 'keep': 'all'}]},
                    'messages': [{'role': 'user', 'content': 'read'}, {'role': 'assistant', 'content': answer['content']},
                                 {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': 'c1', 'content': 'result'}]}]}
    converted = anthropic_to_openai(request_body, alias='local', api_model='native', reasoning_enabled=True, thinking_budget_tokens=2048)
    assert converted['messages'][1]['reasoning_content'] == 'synthetic reasoning'
    actual_call = converted['messages'][1]['tool_calls'][0]
    assert actual_call['id'] == 'c1' and actual_call['function']['name'] == 'Read'
    assert json.loads(actual_call['function']['arguments']) == {'path': 'x'}
    assert converted['messages'][2]['content'] == 'result'
    assert answer['usage'] == {'input_tokens': 12, 'output_tokens': 7}
    request_body['messages'][1]['content'][0]['thinking'] = 'modified'
    with pytest.raises(LocalError, match='unchanged local reasoning'):
        anthropic_to_openai(request_body, alias='local', api_model='native', reasoning_enabled=True, thinking_budget_tokens=2048)


@pytest.mark.parametrize('thinking', [{'type': 'disabled'}, {'type': 'adaptive'}, {'type': 'enabled', 'budget_tokens': 1},
                                     {'type': 'enabled', 'budget_tokens': True}])
def test_explicit_caller_mode_cannot_override_common_policy(thinking):
    with pytest.raises(LocalError, match='common configured'):
        anthropic_to_openai({'model': 'local', 'thinking': thinking, 'messages': [{'role': 'user', 'content': 'x'}]},
                            alias='local', api_model='native', reasoning_enabled=True, thinking_budget_tokens=2048)


@pytest.mark.parametrize('context', [
    {'edits': [{'type': 'clear_thinking_20251015', 'keep': 1}]},
    {'edits': [{'type': 'clear_thinking_20251015', 'keep': 'none'}]},
    {'edits': [{'type': 'clear_thinking_20251015', 'keep': 'all', 'extra': True}]},
    {'edits': [{'type': 'clear_thinking_20251015', 'keep': 'all'}, {'type': 'clear_tool_uses_20250919'}]},
    {'edits': [{'type': 'clear_thinking_20251015', 'keep': 'all'}], 'extra': True},
    {'edits': [{'type': 'compact_20260112'}]},
])
def test_retain_all_reasoning_does_not_allow_context_edits(context):
    with pytest.raises(LocalError, match='context editing'):
        anthropic_to_openai({'model': 'local', 'context_management': context,
                             'messages': [{'role': 'user', 'content': 'fixture'}]},
                            alias='local', api_model='native', reasoning_enabled=True, thinking_budget_tokens=2048)


def test_retain_all_reasoning_is_not_enabled_implicitly_in_off_mode():
    with pytest.raises(LocalError, match='context editing'):
        anthropic_to_openai({'model': 'local',
                             'context_management': {'edits': [{'type': 'clear_thinking_20251015', 'keep': 'all'}]},
                             'messages': [{'role': 'user', 'content': 'fixture'}]}, alias='local', api_model='native')


@pytest.mark.parametrize('response', [native_response(thought=['not text']), native_response(text=None),
                                    native_response(calls=[{'id': 'c', 'type': 'function', 'function': {'name': 'Read', 'arguments': '{}'}}], finish='length')])
def test_malformed_incomplete_or_truncated_tool_reasoning_is_rejected(response):
    with pytest.raises(LocalError):
        openai_to_anthropic(response, alias='local', allowed_tools={'Read'}, reasoning_enabled=True)


def test_off_mode_still_refuses_native_reasoning():
    with pytest.raises(LocalError, match='non-thinking'):
        openai_to_anthropic(native_response(), alias='local', allowed_tools=set())
    truncated = openai_to_anthropic(native_response(text=None, finish='length'), alias='local', allowed_tools=set(), reasoning_enabled=True)
    assert truncated['stop_reason'] == 'max_tokens' and truncated['usage']['output_tokens'] == 7


@pytest.mark.parametrize('mode,budget', [('off', 1), ('on', 0), ('on', True), ('on', 8193), ('adaptive', 2048)])
def test_invalid_reasoning_policy(mode, budget):
    with pytest.raises(LocalError):
        reasoning_policy({'type': 'omlx', 'thinking_mode': mode, 'thinking_budget_tokens': budget, 'max_tokens': 8192})


def test_native_schema_requires_reasoning_history_and_budget(cfg):
    enabled(cfg)
    model = cfg['models'][cfg['active_model']]
    schema = {'paths': {'/v1/tokenize': {'post': {}}}, 'components': {'schemas': {
        'ChatCompletionRequest': {'properties': {key: {} for key in ('thinking_budget', 'chat_template_kwargs', 'messages')}},
        'TokenizeChatRequest': {'properties': {key: {} for key in ('chat_template_kwargs', 'messages')}},
        'Message': {'properties': {'reasoning_content': {}}}}}}
    client = OMLXClient(model, requester=lambda *a, **k: schema)
    assert client.check_contract()['reasoning_policy']['enabled']
    del schema['components']['schemas']['Message']['properties']['reasoning_content']
    with pytest.raises(LocalError, match='schema does not attest'):
        client.check_contract()


def test_on_native_forced_off_is_rejected_read_only(cfg):
    enabled(cfg)
    wire = NativeFixture(cfg)
    inventory = wire('http://fixture/admin/api/models')
    inventory['models'][0]['settings'].update(enable_thinking=False, forced_ct_kwargs=['enable_thinking'])
    with pytest.raises(LocalError, match='conflicting thinking'):
        OMLXClient(cfg['models'][cfg['active_model']], requester=lambda *a, **k: inventory).check_server_settings()
    inventory['models'][0]['settings']['forced_ct_kwargs'] = []
    result = OMLXClient(cfg['models'][cfg['active_model']], requester=lambda *a, **k: inventory).check_server_settings()
    assert result['effective_chat_template_kwargs'] == {'enable_thinking': True, 'preserve_thinking': True}
    inventory['models'][0]['settings']['force_sampling'] = True
    with pytest.raises(LocalError, match='force_sampling'):
        OMLXClient(cfg['models'][cfg['active_model']], requester=lambda *a, **k: inventory).check_server_settings()


@pytest.mark.parametrize('temperature', [.6, 1.0])
def test_omitted_anthropic_sampler_uses_configured_thinking_preset(cfg, temperature):
    enabled(cfg)
    cfg['models'][cfg['active_model']].update(temp=temperature, top_p=.95, top_k=20)
    wire = NativeFixture(cfg)
    wire.limit = 49152
    engine = Engine(cfg, cfg['active_model'], 'test', requester=wire)
    body = {'model': cfg['active_model'], 'max_tokens': 8192, 'messages': [{'role': 'user', 'content': 'fixture'}]}
    converted = engine.convert_anthropic(body)
    assert not {'temperature', 'top_p', 'top_k'} & converted.keys()
    engine.anthropic(body)
    chat = next(p for url, p in wire.calls if url.endswith('/chat/completions'))
    assert (chat['temperature'], chat['top_p'], chat['top_k']) == (temperature, .95, 20)


@pytest.fixture
def config_path(tmp_path):
    from llmstack.managed_config import default_config
    from llmstack.workflows.resources import policy64
    raw = default_config(tmp_path/'lab', tmp_path/'llama')
    raw['models'] = {'local': {'type': 'omlx', 'ownership': 'external', 'base_url': 'http://127.0.0.1:8000/v1',
                             'target': str(tmp_path/'model'), 'api_model': 'fixture', 'auth': 'none',
                             'thinking_mode': 'off', 'thinking_budget_tokens': 0}}
    raw.update(active_model='local', resources=policy64())
    raw['session'].update(context_profile='local-64g', context_tokens=49152, output_tokens=4096,
                          state_dir=str(tmp_path/'state'))
    path = tmp_path/'llmstack_config.json'
    write_config(path, raw)
    return path


def test_common_cli_toggle_is_previewed_stopped_reversible_and_preserves_profiles(config_path, monkeypatch):
    from llmstack.workflows import stale
    before = config_path.read_bytes()
    plan = set_reasoning(config_path, 'on', budget_tokens=2048, output_tokens=8192)
    assert plan['applied'] is False and plan['native_settings_modified'] is False
    assert config_path.read_bytes() == before
    observed = []
    monkeypatch.setattr(stale, 'ensure_ports_clear_for_configuration', lambda cfg: observed.append(cfg['thinking_mode']))
    set_reasoning(config_path, 'on', budget_tokens=2048, output_tokens=8192, apply=True)
    on = load_config(config_path)
    assert on['models']['local']['thinking_mode'] == 'on'
    assert on['models']['local']['thinking_budget_tokens'] == 2048 and on['output_tokens'] == 8192
    assert observed == ['off', 'on']
    first = json.loads(config_path.read_text())
    assert first['configuration_profiles']['previous']['snapshot'] == json.loads(before)
    set_reasoning(config_path, 'off', apply=True)
    off = load_config(config_path)
    assert off['models']['local']['thinking_budget_tokens'] == 0 and off['thinking_mode'] == 'off'
    set_reasoning(config_path, 'on', budget_tokens=4096, output_tokens=16384, apply=True)
    assert load_config(config_path)['thinking_budget_tokens'] == 4096
    assert json.loads(config_path.read_text())['configuration_profiles']['previous']['snapshot']['thinking_mode'] == 'off'


def test_cli_toggle_cannot_mutate_live_configuration(config_path, monkeypatch):
    from llmstack.workflows import stale
    before = config_path.read_bytes()
    def occupied(cfg):
        raise LocalError('synthetic live listener')
    monkeypatch.setattr(stale, 'ensure_ports_clear_for_configuration', occupied)
    with pytest.raises(LocalError, match='live listener'):
        set_reasoning(config_path, 'on', budget_tokens=2048, output_tokens=8192, apply=True)
    assert config_path.read_bytes() == before


def test_common_cli_dispatch_previews_reasoning_without_starting_runtime(config_path, capsys):
    from llmstack.managed_control import dispatch
    before = config_path.read_bytes()
    assert dispatch(load_config(config_path), 'reasoning', ['on', '--budget-tokens', '2048', '--output-tokens', '8192']) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['action'] == 'reasoning' and report['applied'] is False
    assert report['inference_started'] is False and report['native_settings_modified'] is False
    assert config_path.read_bytes() == before


@pytest.mark.parametrize('mode,budget,output', [('on', None, 8192), ('on', 8192, 8192),
                                            ('off', 2048, 8192), ('on', 2048, 32768)])
def test_invalid_cli_policy_does_not_write(config_path, mode, budget, output):
    before = config_path.read_bytes()
    with pytest.raises(LocalError):
        set_reasoning(config_path, mode, budget_tokens=budget, output_tokens=output)
    assert config_path.read_bytes() == before


def test_launcher_uses_common_reasoning_budget_and_drops_inherited_extra_body(config_path, monkeypatch):
    from llmstack.m4.claude import claude_env
    from llmstack.m4.settings import get_key
    raw = json.loads(config_path.read_text())
    raw.update(thinking_mode='on', thinking_budget_tokens=2048)
    raw['models']['local'].update(thinking_mode='on', thinking_budget_tokens=2048)
    raw['session']['output_tokens'] = 8192
    write_config(config_path, raw)
    cfg = load_config(config_path)
    get_key(cfg, create=True)
    monkeypatch.setenv('CLAUDE_CODE_EXTRA_BODY', '{"top_p":0.01,"thinking":{"type":"disabled"}}')
    monkeypatch.setenv('MAX_THINKING_TOKENS', '999999')
    monkeypatch.setenv('CLAUDE_CODE_DISABLE_THINKING', '1')
    monkeypatch.setenv('CLAUDE_CODE_DISABLE_ADAPTIVE_THINKING', '0')
    env = claude_env(cfg, 'local')
    assert json.loads(env['CLAUDE_CODE_EXTRA_BODY']) == {'thinking': {'type': 'enabled', 'budget_tokens': 2048}}
    assert env['MAX_THINKING_TOKENS'] == '2048'
    assert env['CLAUDE_CODE_MAX_OUTPUT_TOKENS'] == '8192'
    assert env['CLAUDE_CODE_DISABLE_THINKING'] == '0'
    assert env['CLAUDE_CODE_DISABLE_ADAPTIVE_THINKING'] == '1'
    cfg.update(thinking_mode='off', thinking_budget_tokens=0)
    off = claude_env(cfg, 'local')
    assert 'CLAUDE_CODE_EXTRA_BODY' not in off
    assert off['MAX_THINKING_TOKENS'] == '0' and off['CLAUDE_CODE_DISABLE_THINKING'] == '1'
