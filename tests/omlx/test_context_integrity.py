"""Context diagnostic control fixtures: no native server, tokenizer or inference."""
import copy
import json

import pytest

from llmstack.m4.common import LocalError
from llmstack.tools import check_omlx_context as check


@pytest.fixture
def fixture(tmp_path):
    target = tmp_path / 'model'
    target.mkdir()
    (target / 'config.json').write_text('{"model_type":"qwen3_5_moe"}')
    (target / 'tokenizer.json').write_text('{}')
    model = {'type': 'omlx', 'ownership': 'external', 'base_url': 'http://127.0.0.1:8000/v1',
             'api_model': check.Q3, 'target': str(target), 'auth': 'none', 'text_only': True}
    config = tmp_path / 'model.json'
    config.write_text(json.dumps(model))
    state = {'posts': [], 'counts': [], 'requests': 0, 'count': 14000, 'bad_answer': None,
             'bad_finish': None, 'timeout': None, 'settings_drift': False, 'listeners': [],
             'bad_usage': False, 'bad_tool': False, 'busy': False, 'cached': True,
             'concurrent': False, 'settings': {'turboquant_kv_enabled': True,
              'turboquant_kv_scheme': 'turboquant', 'turboquant_kv_bits': 3,
              'turboquant_skip_last': True, 'force_sampling': False,
              'temperature': 0.7, 'top_p': 0.8, 'top_k': 20}}
    case = check.make_case(846629, 'fixture')
    output = tmp_path / 'report.json'

    class Client:
        def __init__(self, value):
            self.model, self.api_model, self.base_url = value, value['api_model'], value['base_url']

        def _call(self, url, *, timeout):
            assert timeout == 10
            if url.endswith('/api/status'):
                return {'version': '0.8.5', 'active_requests': int(state['busy']),
                        'waiting_requests': 0, 'models_loading': 0,
                        'total_requests': state['requests'] + int(state['concurrent'])}
            assert url.endswith('/admin/api/models')
            return {'models': [{'id': self.api_model, 'settings': copy.deepcopy(state['settings'])}]}

        def check_server_tools(self):
            return {'status': 'healthy', 'mcp': None}

        def check_server_settings(self):
            return {'settings_fingerprint_sha256': check.digest(state['settings'])}

        def check_contract(self):
            return {'token_count_contract': 'tokenize-v1'}

        def check_model(self):
            return {'id': self.api_model}

        def count_tokens(self, payload, *, timeout):
            pending = json.loads(output.read_text())
            assert pending['pending_operation']['kind'] == 'tokenize'
            assert pending['native_state_uncertain'] is True
            state['counts'].append(copy.deepcopy(payload))
            if state['timeout'] == 'tokenize':
                raise LocalError('SECRET must never be copied into report')
            return {'input_tokens': state['count'], 'max_model_len': 262144,
                    'method': 'omlx-native-tokenize-v1', 'token_ids_sha256': check.digest(payload)}

        def chat(self, payload, *, timeout):
            pending = json.loads(output.read_text())
            assert pending['pending_operation']['kind'] == 'generation'
            assert pending['native_state_uncertain'] is True
            index = len(state['posts'])
            state['posts'].append(copy.deepcopy(payload))
            if state['timeout'] == 'generation':
                raise LocalError('SECRET must never be copied into report')
            state['requests'] += 1
            if state['settings_drift']:
                state['settings']['temperature'] = 1.0
            if index == 2:
                args = dict(case['tool_arguments'])
                if state['bad_tool']:
                    args['seal'] = 'wrong'
                message = {'role': 'assistant', 'content': None, 'tool_calls': [
                    {'id': 'call_1', 'type': 'function', 'function': {'name': 'inspect_record',
                     'arguments': json.dumps(args)}}]}
                finish = 'tool_calls'
            else:
                facts = dict(case['facts'])
                if index == 3:
                    facts.update(policy=case['new_policy'], receipt=case['receipt'])
                if state['bad_answer'] == index:
                    facts['begin'] = 'wrong'
                message = {'role': 'assistant', 'content': json.dumps(facts)}
                finish = 'stop'
            if state['bad_finish'] == index:
                finish = 'length'
            usage = {'prompt_tokens': state['count'], 'completion_tokens': 100,
                     'total_tokens': state['count'] + 100,
                     'completion_tokens_details': {'reasoning_tokens': 0}}
            if state['cached']:
                usage['prompt_tokens_details'] = {'cached_tokens': 0 if index == 0 else state['count'] - 200}
            if state['bad_usage']:
                usage['prompt_tokens'] += 1
            return {'model': self.api_model, 'choices': [{'finish_reason': finish, 'message': message}], 'usage': usage}

    def listener(model, identity):
        state['listeners'].append(identity)
        assert identity == {'pid': 10, 'create_time': 1.0}

    def run(**kwargs):
        return check.run_check(config, output, 'qwen3-turboquant-on', case_id='fixture',
                               client_factory=Client, identity_factory=lambda _: {'pid': 10, 'create_time': 1.0},
                               listener_check=listener, **kwargs)

    return config, output, state, Client, listener, run


def test_seeded_case_is_reproducible_and_distributed():
    a = check.make_case(12, 'first')
    assert a == check.make_case(12, 'first')
    assert a['corpus_sha256'] != check.make_case(13, 'first')['corpus_sha256']
    assert a['corpus_sha256'] != check.make_case(12, 'second')['corpus_sha256']
    corpus = a['messages'][1]['content']
    assert check.RECORDS == 400
    assert corpus.index('R0000 seal=') < corpus.index('R0200 seal=') < corpus.index('R0399 seal=')
    assert 'R0256 using' not in corpus and 'seal of R0200' in corpus and 'seal of R0399' in corpus
    assert a['facts']['policy'] != a['new_policy']
    assert a['tool_arguments']['seal'] == a['facts']['middle']
    assert a['tool_arguments']['record'] == 'R0200'


@pytest.mark.parametrize(('seed', 'case_id'), [(True, 'x'), (-1, 'x'), (2**32, 'x'), (1, ''),
                                               (1, '../x'), (1, 'x\nsecret'), (1, 'a' * 65)])
def test_invalid_case_never_generates(seed, case_id):
    with pytest.raises(LocalError):
        check.make_case(seed, case_id)


def test_four_calls_exact_replay_tools_suffix_and_complete_bounds(fixture):
    config, output, state, _, _, run = fixture
    result = run()
    assert result['passed'] is True
    assert result['native_generation_attempts'] == result['native_tokenize_attempts'] == 4
    assert state['posts'][0] == state['posts'][1]
    assert state['posts'] == state['counts']
    assert state['posts'][3]['messages'][-2]['role'] == 'tool'
    assert state['posts'][3]['messages'][-2]['tool_call_id'] == 'call_1'
    assert 'exactly once for R0200 using' in state['posts'][2]['messages'][-1]['content']
    assert 'R0256 using' not in state['posts'][2]['messages'][-1]['content']
    assert result['checks'][3]['result']['actual']['policy'] == result['case']['new_policy']
    assert result['native_usage'] == {'prompt_tokens': 56000, 'completion_tokens': 400, 'total_tokens': 56400}
    assert result['pending_operation'] is None and result['native_state_uncertain'] is False
    assert result['cache_evidence']['replay_cached_tokens'] == 13800
    assert result['cache_evidence']['suffix_uncached_tokens'] == 200
    assert result['settings_mutated'] is False
    assert result['turboquant']['runtime_activation_proven'] is False
    assert json.loads(output.read_text()) == result
    for payload in state['posts']:
        assert payload['max_tokens'] == 256
        assert all(payload[k] == v for k, v in check.SAMPLING.items())
        assert payload['chat_template_kwargs'] == {'enable_thinking': False, 'preserve_thinking': False}


def test_existing_destination_rejects_before_any_discovery_or_native(fixture):
    _, output, state, _, _, run = fixture
    output.write_text('preserve me')
    with pytest.raises(FileExistsError):
        run()
    assert output.read_text() == 'preserve me'
    assert not state['listeners'] and not state['posts'] and not state['counts']


def test_thinking_mode_rejected_before_any_native_attempt(fixture):
    config, _, state, _, _, run = fixture
    model = json.loads(config.read_text())
    model.update(thinking_mode='on', thinking_budget_tokens=128)
    config.write_text(json.dumps(model))
    result = run()
    assert result['passed'] is False
    assert result['phase'] == 'configuration'
    assert 'thinking_mode=off' in result['error_reason']
    assert not state['counts'] and not state['posts']


@pytest.mark.parametrize('operation', ['tokenize', 'generation'])
def test_timeout_persists_uncertainty_never_retries_or_leaks_error(fixture, operation):
    _, output, state, _, _, run = fixture
    state['timeout'] = operation
    result = run()
    assert result['status'] == 'diagnostic_stopped' and result['passed'] is False
    assert result['native_state_uncertain'] is True
    assert result['pending_operation']['kind'] == operation
    assert len(state['counts']) == 1
    assert len(state['posts']) == int(operation == 'generation')
    assert 'SECRET' not in output.read_text()


@pytest.mark.parametrize('count', [0, 7999, 20001, True])
def test_exact_admission_rejects_outside_fixed_bound(fixture, count):
    _, _, state, _, _, run = fixture
    state['count'] = count
    result = run()
    assert result['passed'] is False and len(state['counts']) == 1 and not state['posts']
    assert result['pending_operation'] is None
    assert result['phase'] == 'distant_facts:admission'
    assert result['error_type'] == 'diagnostic_validation'
    assert result['error_reason'] == 'Exact prompt tokens are outside the fixed diagnostic admission bounds.'


@pytest.mark.parametrize('index', range(4))
def test_failed_fact_stops_without_an_extra_attempt(fixture, index):
    _, _, state, _, _, run = fixture
    if index == 2:
        state['bad_tool'] = True
    else:
        state['bad_answer'] = index
    result = run()
    assert result['status'] == 'context_check_failed' and result['passed'] is False
    assert len(state['posts']) == index + 1
    assert result['checks'][-1]['passed'] is False


@pytest.mark.parametrize('flag', ['bad_usage', 'settings_drift', 'busy'])
def test_guard_failure_stops_and_never_claims_success(fixture, flag):
    _, _, state, _, _, run = fixture
    state[flag] = True
    result = run()
    assert result['passed'] is False and result['status'] == 'diagnostic_stopped'
    assert len(state['posts']) <= 1


def test_length_truncation_is_not_a_fact_result_and_is_not_retried(fixture):
    _, _, state, _, _, run = fixture
    state['bad_finish'] = 0
    result = run()
    assert result['passed'] is False and len(state['posts']) == 1


def test_missing_cache_evidence_never_assumes_cache_hit(fixture):
    _, _, state, _, _, run = fixture
    state['cached'] = False
    result = run()
    assert result['passed'] is True
    assert result['cache_evidence']['replay_cached_tokens'] is None
    assert result['cache_evidence']['suffix_cached_tokens'] is None
    assert result['coverage']['identical_replay_cache_reuse_observed'] is False


def test_qwen4_condition_is_explicit_about_qsa_exclusion():
    result = check.check_condition('qwen4-qsa', {'model_id': check.Q4, 'status': {'version': '0.8.5'}, 'settings': {
        'turboquant_kv_enabled': True, 'turboquant_kv_scheme': 'turboquant', 'turboquant_kv_bits': 3}})
    assert result['runtime_activation_proven'] is False
    assert 'excluded' in result['scope'] and 'not compressed' in result['scope']
    with pytest.raises(LocalError):
        check.check_condition('qwen3-turboquant-on', {'model_id': check.Q4, 'settings': {}})


def test_log_capture_only_append_events_no_raw_log_or_activation_claim(tmp_path):
    path = tmp_path / 'server.log'
    path.write_text('old secret\n')
    start = check._log_start(path)
    with path.open('a') as log:
        log.write('some secret\nturboquant: converted 9/40 cache layers to 3.0-bit, skipped last KVCache layer\n')
    result = check._log_finish(start)
    assert result['conversion_events'] == [{'converted_layers': 9, 'total_layers': 40, 'bits': 3.0}]
    assert 'secret' not in json.dumps(result)
    path.write_text('')
    assert check._log_finish(start)['available'] is False


@pytest.mark.parametrize('text', ['{"x":1,"x":2}', '{"x":NaN}', '{"x":Infinity}', '{"x":1e9999}'])
def test_strict_json_rejects_ambiguous_values(text):
    with pytest.raises(ValueError):
        check.strict_json(text)


def make_comparison(fixture):
    config, output, state, Client, listener, run = fixture
    on = run()
    on_path = output.parent / 'on.json'
    output.rename(on_path)
    # Saved-evidence fixtures isolate comparison validation from a second fake conversation.
    off = copy.deepcopy(on)
    off['condition'] = 'qwen3-turboquant-off'
    native_off = dict(state['settings'], turboquant_kv_enabled=False)
    for key in ('before', 'after'):
        off[key]['settings']['turboquant_kv_enabled'] = False
        off[key]['settings_sha256'] = check.digest(native_off)
        off[key]['settings_field_sha256']['turboquant_kv_enabled'] = check.digest(False)
    off_path = output.parent / 'off.json'
    off_path.write_text(json.dumps(off))
    def compare():
        return check.compare_reports(on_path, off_path, config, output, client_factory=Client,
                                     identity_factory=lambda _: {'pid': 10, 'create_time': 1.0},
                                     listener_check=listener)
    return on_path, off_path, state, compare


def test_compare_performs_get_only_restoration_check(fixture):
    _, _, state, compare = make_comparison(fixture)
    count = len(state['posts'])
    result = compare()
    assert result['passed'] is True and result['settings_restored'] is True
    assert result['comparability']['only_changed_setting'] == ['turboquant_kv_enabled']
    assert result['native_post_attempts'] == 0 and len(state['posts']) == count
    assert result['turboquant_comparison_coverage']['on_conversion_observed'] is False


def test_compare_does_not_restore_settings_itself(fixture):
    _, _, state, compare = make_comparison(fixture)
    state['settings']['turboquant_kv_enabled'] = False
    result = compare()
    assert result['passed'] is False and result['settings_restored'] is False
    assert state['settings']['turboquant_kv_enabled'] is False


@pytest.mark.parametrize('change', ['case', 'sampling', 'uncertain', 'extra_setting', 'failed'])
def test_compare_rejects_mismatched_or_failed_conditions(fixture, change):
    _, off_path, _, compare = make_comparison(fixture)
    off = json.loads(off_path.read_text())
    if change == 'case':
        off['case']['seed'] += 1
    elif change == 'sampling':
        off['sampling']['temperature'] = 1
    elif change == 'uncertain':
        off['native_state_uncertain'] = True
    elif change == 'failed':
        off['passed'] = False
    else:
        off['before']['settings_field_sha256']['top_p'] = check.digest(0.9)
    off_path.write_text(json.dumps(off))
    assert compare()['passed'] is False
