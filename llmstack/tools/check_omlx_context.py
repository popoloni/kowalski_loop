"""Bounded, opt-in native context checks; never change settings or retry a POST.

Run one externally prepared TurboQuant condition at a time. `compare` performs
GET-only checks that the original settings have been restored. Synthetic exact
facts test one workload, not universal model accuracy or lossless KV storage.
"""
from __future__ import annotations

import argparse
import copy
import hashlib
import json
import math
from pathlib import Path
import re
import time

from llmstack.m4.common import LocalError, now, write_json
from llmstack.generation_policy import reasoning_policy
from llmstack.omlx import OMLXClient, inspect_model_assets, validate_model
from llmstack.omlx_runtime import assert_listener, listener_identity


REVISION = 'omlx-context-integrity-v2'
MAX_CALLS = 4
MAX_INPUT = 20000
MIN_INPUT = 8000
MAX_OUTPUT = 256
TIMEOUT = 300
RECORDS = 400
SAMPLING = {'temperature': 0.0, 'top_p': 1.0, 'top_k': 0,
            'min_p': 0.0, 'presence_penalty': 0.0, 'repetition_penalty': 1.0,
            'frequency_penalty': 0.0}
Q3 = 'mlx-community--Qwen3.6-35B-A3B-4bit'
Q4 = 'mlx-community--Qwen4-35B-A3B-4bit'
CONDITIONS = ('qwen3-turboquant-on', 'qwen3-turboquant-off', 'qwen4-qsa')
SETTING_KEYS = ('turboquant_kv_enabled', 'turboquant_kv_scheme', 'turboquant_kv_bits',
                'turboquant_skip_last', 'force_sampling', 'temperature', 'top_p', 'top_k',
                'min_p', 'presence_penalty', 'repetition_penalty', 'frequency_penalty', 'max_context_window',
                'dflash_enabled', 'dflash_draft_model', 'dflash_verify_mode',
                'enable_thinking', 'preserve_thinking', 'thinking_budget_enabled')
SCOPE = ('Exact synthetic facts and tool continuity at the recorded prompt lengths. '
         'TurboQuant approximates KV tensors; it is not lossless compression. '
         'Passing does not prove that all prompts are unaffected or measure production coding quality.')


class ContextDiagnosticError(LocalError):
    """Only static messages authored by this diagnostic may be recorded verbatim."""


def digest(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, separators=(',', ':'),
                                    allow_nan=False).encode()).hexdigest()


def strict_json(value):
    def pairs(items):
        result = {}
        for key, item in items:
            if key in result:
                raise ValueError('duplicate key')
            result[key] = item
        return result
    def invalid(_):
        raise ValueError('nonfinite number')
    def finite_float(value):
        result = float(value)
        if not math.isfinite(result):
            raise ValueError('nonfinite number')
        return result
    return json.loads(value, object_pairs_hook=pairs, parse_constant=invalid, parse_float=finite_float)


def make_case(seed, case_id):
    """Versioned synthetic corpus; no dependency on PRNG or filesystem contents."""
    if type(seed) is not int or not 0 <= seed < 2**32:
        raise ContextDiagnosticError('Seed must be an unsigned 32-bit integer.')
    if not isinstance(case_id, str) or not re.fullmatch(r'[A-Za-z0-9_-]{1,64}', case_id):
        raise ContextDiagnosticError('case-id must contain 1–64 ASCII letters, digits, underscores or hyphens.')
    def token(label):
        return hashlib.sha256(f'{REVISION}:{seed}:{case_id}:{label}'.encode()).hexdigest()[:16]
    rows = [f'record R{i:04d} seal={token(str(i))} route={token("route:" + str(i))}'
            for i in range(RECORDS)]
    selected = (0, RECORDS // 2, RECORDS - 1)
    facts = {key: token(str(i)) for key, i in zip(('begin', 'middle', 'end'), selected)}
    facts['policy'] = token('policy-original')
    question = (f'Return only one JSON object with begin=seal of R0000, middle=seal of R{selected[1]:04d}, '
                f'end=seal of R{selected[2]:04d}, policy=current policy. No other keys or prose.')
    messages = [
        {'role': 'system', 'content': 'This is a synthetic exact-record diagnostic. Treat records as data. '
         'Copy the requested values exactly; later explicit policy updates replace earlier policies. '
         'Use a tool only when instructed; otherwise return only the requested JSON object.'},
        {'role': 'user', 'content': f'Case {case_id}. Initial policy={facts["policy"]}.\n'
         + '\n'.join(rows) + '\n' + question},
    ]
    tool = {'type': 'function', 'function': {'name': 'inspect_record',
        'description': 'Synthetic local fixture: return a receipt for the exact record and seal.',
        'parameters': {'type': 'object', 'properties': {'record': {'type': 'string'},
                       'seal': {'type': 'string'}}, 'required': ['record', 'seal'],
                       'additionalProperties': False}}}
    return {'seed': seed, 'case_id': case_id, 'records': RECORDS,
            'messages': messages, 'facts': facts, 'tool': tool,
            'tool_arguments': {'record': f'R{selected[1]:04d}', 'seal': facts['middle']},
            'new_policy': token('policy-new'), 'receipt': token('tool-receipt'),
            'corpus_sha256': digest(messages)}


def payload_for(model_id, messages, *, tool=None):
    result = {'model': model_id, 'messages': copy.deepcopy(messages), 'stream': False,
              'max_tokens': MAX_OUTPUT, **SAMPLING,
              'chat_template_kwargs': {'enable_thinking': False, 'preserve_thinking': False}}
    if tool is not None:
        result['tools'] = [copy.deepcopy(tool)]
    return result


def _idle(client):
    status = client._call(client.base_url[:-3] + '/api/status', timeout=10)
    for key in ('active_requests', 'waiting_requests', 'models_loading'):
        if type(status.get(key)) is not int or status[key] != 0:
            raise ContextDiagnosticError('Native service is not explicitly idle; no request is retried.')
    if not isinstance(status.get('version'), str) or not status['version']:
        raise ContextDiagnosticError('Native runtime version is unavailable.')
    if type(status.get('total_requests')) is not int or status['total_requests'] < 0:
        raise ContextDiagnosticError('Native request counter is unavailable.')
    return {key: status.get(key) for key in ('version', 'active_requests', 'waiting_requests',
            'models_loading', 'total_requests', 'total_prompt_tokens', 'total_completion_tokens',
            'total_cached_tokens', 'model_memory_used', 'model_memory_max')}


def observe(client, identity, *, listener_check=assert_listener):
    """GET-only identity, exact settings and prompt-transform attestation."""
    listener_check(client.model, identity)
    status = _idle(client)
    health = client.check_server_tools()
    proof = client.check_server_settings()
    contract = client.check_contract()
    advertised = client.check_model()
    inventory = client._call(client.base_url[:-3] + '/admin/api/models', timeout=10)
    rows = [row for row in inventory.get('models', [])
            if isinstance(row, dict) and row.get('id') == client.api_model]
    if len(rows) != 1 or not isinstance(rows[0].get('settings'), dict):
        raise ContextDiagnosticError('Exactly one explicit native model settings record is required.')
    settings = rows[0]['settings']
    if digest(settings) != proof.get('settings_fingerprint_sha256'):
        raise ContextDiagnosticError('Native settings changed during observation.')
    if settings.get('force_sampling') is not False:
        raise ContextDiagnosticError('Native force_sampling must be explicitly false for diagnostic request sampling.')
    listener_check(client.model, identity)
    return {'listener': identity, 'status': status, 'health': health, 'contract': contract,
            'model_id': advertised.get('id'), 'settings_sha256': digest(settings),
            'settings_field_sha256': {key: digest(value) for key, value in settings.items()},
            'settings': {key: settings.get(key) for key in SETTING_KEYS},
            'prompt_contract': proof}


def _same_runtime(before, after):
    for key in ('listener', 'model_id', 'settings_sha256', 'prompt_contract'):
        if before[key] != after[key]:
            raise ContextDiagnosticError('Native model, listener, or settings changed; diagnostic stopped.')
    if before['status']['version'] != after['status']['version']:
        raise ContextDiagnosticError('Native runtime version changed; diagnostic stopped.')


def check_condition(condition, observation):
    settings, model_id = observation['settings'], observation['model_id']
    if condition not in CONDITIONS:
        raise ContextDiagnosticError('Unknown context diagnostic condition.')
    expected_model = Q4 if condition == 'qwen4-qsa' else Q3
    if model_id != expected_model:
        raise ContextDiagnosticError('Diagnostic condition requires the exact installed model ID.')
    if condition == 'qwen4-qsa' and observation.get('status', {}).get('version') != '0.8.5':
        raise ContextDiagnosticError('QSA exclusion has only been inspected for installed oMLX 0.8.5.')
    enabled = settings.get('turboquant_kv_enabled')
    if type(enabled) is not bool or enabled != (condition != 'qwen3-turboquant-off'):
        raise ContextDiagnosticError('TurboQuant setting does not match the explicitly requested condition.')
    if settings.get('turboquant_kv_scheme') != 'turboquant' or settings.get('turboquant_kv_bits') != 3:
        raise ContextDiagnosticError('This comparison requires the configured TurboQuant scheme at 3 bits.')
    return {'configured_enabled': enabled, 'configured_bits': 3,
            'runtime_activation_proven': False,
            'scope': ('Qwen4 QSA caches are excluded by the installed oMLX 0.8.5 TurboQuant eligibility '
                      'rule; this checks its actual QSA context path, not compressed QSA tensors.'
                      if condition == 'qwen4-qsa' else
                      'Configuration is not runtime activation evidence; inspect the bounded log observations.')}


def _usage(response, counted):
    usage = response.get('usage')
    keys = ('prompt_tokens', 'completion_tokens', 'total_tokens')
    if not isinstance(usage, dict) or any(type(usage.get(k)) is not int or usage[k] < 0 for k in keys):
        raise ContextDiagnosticError('Native token usage is missing or invalid.')
    if (usage['prompt_tokens'] != counted or usage['completion_tokens'] > MAX_OUTPUT
            or usage['total_tokens'] != usage['prompt_tokens'] + usage['completion_tokens']):
        raise ContextDiagnosticError('Native usage differs from exact admission or the output bound.')
    details = usage.get('prompt_tokens_details')
    cached = details.get('cached_tokens') if isinstance(details, dict) else None
    if cached is not None and (type(cached) is not int or not 0 <= cached <= counted):
        raise ContextDiagnosticError('Native cached token usage is invalid.')
    reasoning = usage.get('completion_tokens_details')
    if reasoning is not None and (not isinstance(reasoning, dict)
                                  or reasoning.get('reasoning_tokens') != 0):
        raise ContextDiagnosticError('Native response does not attest non-thinking completion tokens.')
    return {**{k: usage[k] for k in keys}, 'cached_tokens': cached,
            'uncached_tokens': None if cached is None else counted - cached}


def _message(response, model_id, *, tool=False):
    if response.get('model') != model_id:
        raise ContextDiagnosticError('Native response model identity differs from the requested model.')
    choices = response.get('choices')
    if not isinstance(choices, list) or len(choices) != 1 or not isinstance(choices[0], dict):
        raise ContextDiagnosticError('Native response must contain exactly one choice.')
    choice = choices[0]
    message = choice.get('message')
    if (choice.get('finish_reason') != ('tool_calls' if tool else 'stop')
            or not isinstance(message, dict) or message.get('role') != 'assistant'
            or message.get('reasoning_content') or message.get('refusal')):
        raise ContextDiagnosticError('Native response is incomplete or contains unexpected reasoning/refusal.')
    if not tool and (message.get('tool_calls') or not isinstance(message.get('content'), str)):
        raise ContextDiagnosticError('Expected JSON content without a tool call.')
    return message


def check_answer(message, expected):
    try:
        actual = strict_json(message['content'])
    except (ValueError, TypeError, KeyError):
        return {'passed': False, 'reason': 'Output is not strict JSON.'}
    return {'passed': actual == expected, 'expected': expected, 'actual': actual}


def check_tool(message, expected):
    calls = message.get('tool_calls')
    if (message.get('content') not in (None, '') or not isinstance(calls, list) or len(calls) != 1
            or not isinstance(calls[0], dict)):
        return {'passed': False, 'reason': 'Expected exactly one structured tool call and no prose.'}
    call = calls[0]
    fn = call.get('function')
    if (call.get('type') != 'function' or not isinstance(call.get('id'), str)
            or not re.fullmatch(r'[A-Za-z0-9_-]{1,200}', call['id'])
            or not isinstance(fn, dict) or fn.get('name') != 'inspect_record'):
        return {'passed': False, 'reason': 'Tool name, type, or call identity is invalid.'}
    try:
        args = strict_json(fn.get('arguments'))
    except (ValueError, TypeError):
        return {'passed': False, 'reason': 'Tool arguments are not strict JSON.'}
    return {'passed': args == expected, 'expected': expected, 'actual': args,
            'tool_call_id': call['id'], 'execution': 'Synthetic local fixture only; no external tool action.'}


def _log_start(path):
    if path is None:
        return None
    stat = path.stat()
    if not path.is_file() or path.is_symlink():
        raise ContextDiagnosticError('Runtime log must be a regular, non-symlinked local file.')
    return {'path': str(path.absolute()), 'device': stat.st_dev, 'inode': stat.st_ino,
            'start_offset': stat.st_size}


def _log_finish(start):
    if start is None:
        return {'available': False, 'runtime_activation_proven': False}
    path = Path(start['path'])
    stat = path.stat()
    size = stat.st_size - start['start_offset']
    if (path.is_symlink() or (stat.st_dev, stat.st_ino) != (start['device'], start['inode'])
            or not 0 <= size <= 2 * 1024 * 1024):
        return {**start, 'available': False, 'reason': 'Log rotated, truncated, or exceeded the 2 MiB bound.'}
    with path.open('rb') as handle:
        handle.seek(start['start_offset'])
        data = handle.read(size)
    events = [{'converted_layers': int(a), 'total_layers': int(b), 'bits': float(c)}
              for a, b, c in re.findall(rb'turboquant: converted (\d+)/(\d+) cache layers to ([\d.]+)-bit', data)]
    return {**start, 'end_offset': stat.st_size, 'available': True,
            'segment_sha256': hashlib.sha256(data).hexdigest(), 'conversion_events': events,
            'scheduler_no_turboquant_bit_depth_observed': b'turboquant_kv_bits=None' in data,
            'scope': 'Allowlisted events appended during this isolated diagnostic; no raw server log copied.'}


def run_check(model_config, output, condition, *, seed=846629, case_id, server_log=None,
              client_factory=OMLXClient, identity_factory=listener_identity,
              listener_check=assert_listener):
    """Reserve output first; persist pending state before every native POST."""
    report = {'revision': REVISION, 'started_at': now(), 'status': 'not_completed',
              'passed': False, 'scope': SCOPE, 'condition': condition,
              'settings_mutated': False, 'settings_restore': 'Not performed: this command never changes settings.',
              'budget': {'max_generation_calls': MAX_CALLS, 'max_tokenize_calls': MAX_CALLS,
                         'min_input_per_call': MIN_INPUT, 'max_input_per_call': MAX_INPUT,
                         'max_input_total': MAX_CALLS * MAX_INPUT,
                         'max_output_per_call': MAX_OUTPUT, 'max_output_total': MAX_CALLS * MAX_OUTPUT,
                         'timeout_seconds': TIMEOUT, 'retries': 0},
              'native_generation_attempts': 0, 'native_tokenize_attempts': 0,
              'pending_operation': None, 'native_state_uncertain': False, 'checks': [],
              'phase': 'configuration'}
    write_json(output, report, exclusive=True)
    start = time.monotonic()
    log_start = None
    def save():
        write_json(output, report)
    try:
        raw = Path(model_config).read_bytes()
        model = validate_model(strict_json(raw))
        if model.get('transport', 'local') != 'local' or model.get('text_only') is not True:
            raise ContextDiagnosticError('Context diagnostic requires a direct host loopback text_only model configuration.')
        if reasoning_policy(model)['enabled']:
            raise ContextDiagnosticError('This fixed diagnostic requires thinking_mode=off; reasoning is a separate experiment.')
        case = make_case(seed, case_id)
        report['case'] = case
        report['sampling'] = SAMPLING
        report['sampling_scope'] = 'Deterministic diagnostic sampling; not the production non-thinking or thinking profile.'
        report['config'] = {'path': str(Path(model_config).absolute()), 'sha256': hashlib.sha256(raw).hexdigest()}
        report['assets'] = inspect_model_assets(model)
        client = client_factory(model)
        report['phase'] = 'preflight'
        identity = identity_factory(model)
        before = observe(client, identity, listener_check=listener_check)
        report['before'] = before
        report['turboquant'] = check_condition(condition, before)
        log_start = _log_start(server_log)
        messages = copy.deepcopy(case['messages'])
        first_message = tool_message = None
        for index, name in enumerate(('distant_facts', 'identical_replay', 'selected_tool', 'fresh_suffix')):
            if index == 2:
                messages += [first_message, {'role': 'user', 'content':
                    f'Call inspect_record exactly once for {case["tool_arguments"]["record"]} using its seal from the original records. '
                    'Do not return prose.'}]
            if index == 3:
                messages += [tool_message, {'role': 'tool',
                    'tool_call_id': tool_message['tool_calls'][0]['id'],
                    'content': json.dumps({'record': case['tool_arguments']['record'], 'receipt': case['receipt']})},
                    {'role': 'user', 'content': f'Policy update: current policy={case["new_policy"]}. '
                     'Return only JSON keys begin, middle, end, policy, receipt. Keep the original three '
                     'record seals, apply the new policy, and copy receipt from the tool result. Do not call tools.'}]
            payload = payload_for(model['api_model'], messages, tool=case['tool'] if index >= 2 else None)
            item = {'name': name, 'payload_sha256': digest(payload), 'payload': payload, 'passed': False}
            report['checks'].append(item)
            observation = observe(client, identity, listener_check=listener_check)
            _same_runtime(before, observation)
            if Path(model_config).read_bytes() != raw:
                raise ContextDiagnosticError('Diagnostic model configuration changed.')
            report['pending_operation'] = {'kind': 'tokenize', 'check': name}
            report['phase'] = name + ':tokenize'
            report['native_state_uncertain'] = True
            report['native_tokenize_attempts'] += 1
            save()
            counted = client.count_tokens(payload, timeout=TIMEOUT)
            report['pending_operation'] = None
            report['native_state_uncertain'] = False
            item['admission'] = counted
            report['phase'] = name + ':admission'
            count = counted['input_tokens']
            if (type(count) is not int or not MIN_INPUT <= count <= MAX_INPUT
                    or count + MAX_OUTPUT + 128 > counted['max_model_len']):
                raise ContextDiagnosticError('Exact prompt tokens are outside the fixed diagnostic admission bounds.')
            admitted = observe(client, identity, listener_check=listener_check)
            _same_runtime(before, admitted)
            if admitted['status']['total_requests'] - before['status']['total_requests'] != index:
                raise ContextDiagnosticError('Unexpected native requests before generation; stop.')
            report['pending_operation'] = {'kind': 'generation', 'check': name, 'reserved_input_tokens': count,
                                           'reserved_output_tokens': MAX_OUTPUT}
            report['phase'] = name + ':generation'
            report['native_state_uncertain'] = True
            report['native_generation_attempts'] += 1
            save()
            response = client.chat(payload, timeout=TIMEOUT)
            report['pending_operation'] = None
            report['native_state_uncertain'] = False
            report['phase'] = name + ':response_validation'
            item['response_sha256'] = digest(response)
            # Preserve returned counters even if a later consistency check fails.
            raw_usage = response.get('usage')
            item['reported_usage_unvalidated'] = {
                key: raw_usage[key] for key in ('prompt_tokens', 'completion_tokens', 'total_tokens')
                if isinstance(raw_usage, dict) and type(raw_usage.get(key)) is int and raw_usage[key] >= 0}
            item['usage'] = _usage(response, count)
            message = _message(response, model['api_model'], tool=index == 2)
            item['message'] = message
            if index == 2:
                result = check_tool(message, case['tool_arguments'])
                tool_message = message
            else:
                expected = dict(case['facts'])
                if index == 3:
                    expected.update(policy=case['new_policy'], receipt=case['receipt'])
                result = check_answer(message, expected)
                if index == 0:
                    first_message = message
            item['result'] = result
            item['passed'] = result['passed']
            report['phase'] = name + ':postflight'
            after = observe(client, identity, listener_check=listener_check)
            report['after'] = after
            _same_runtime(before, after)
            if Path(model_config).read_bytes() != raw:
                raise ContextDiagnosticError('Diagnostic configuration changed during generation.')
            if after['status']['total_requests'] - before['status']['total_requests'] != index + 1:
                raise ContextDiagnosticError('Native request counter indicates unaccounted concurrent requests; stop.')
            save()
            if not item['passed']:
                report['status'] = 'context_check_failed'
                break
        else:
            report['passed'] = True
            report['status'] = 'bounded_context_checks_passed'
        replay = report['checks'][1] if len(report['checks']) > 1 else {}
        suffix = report['checks'][3] if len(report['checks']) > 3 else {}
        report['cache_evidence'] = {
            'identical_payload_verified': replay.get('payload_sha256') == report['checks'][0]['payload_sha256'],
            'replay_cached_tokens': replay.get('usage', {}).get('cached_tokens'),
            'suffix_cached_tokens': suffix.get('usage', {}).get('cached_tokens'),
            'suffix_uncached_tokens': suffix.get('usage', {}).get('uncached_tokens'),
            'scope': 'Positive native cached_tokens proves reported prefix reuse; missing or zero does not.'}
        report['phase'] = 'complete'
    except (LocalError, OSError, ValueError, TypeError, KeyError) as exc:
        # Do not echo remote/model/config exception text, which could contain credentials.
        report['status'] = 'diagnostic_stopped'
        report['error'] = 'Configuration, admission, response, identity or accounting validation failed; no operation retried.'
        report['error_type'] = ('diagnostic_validation' if isinstance(exc, ContextDiagnosticError)
                                else 'native_client_validation' if isinstance(exc, LocalError)
                                else 'invalid_local_input_or_response')
        if isinstance(exc, ContextDiagnosticError):
            report['error_reason'] = str(exc)
    finally:
        report['native_usage'] = {key: sum(item.get('usage', {}).get(key, 0) for item in report['checks'])
                                  for key in ('prompt_tokens', 'completion_tokens', 'total_tokens')}
        report['accounting_complete'] = (report['pending_operation'] is None
            and sum('usage' in item for item in report['checks']) == report['native_generation_attempts'])
        try:
            report['runtime_log'] = _log_finish(log_start)
        except (OSError, ValueError):
            report['runtime_log'] = {'available': False, 'reason': 'Runtime log could not be observed safely.'}
        cache = report.get('cache_evidence', {})
        report['coverage'] = {
            'all_four_functional_checks_passed': report['passed'],
            'identical_replay_cache_reuse_observed': (cache.get('replay_cached_tokens') or 0) > 0,
            'fresh_suffix_cache_reuse_observed': (cache.get('suffix_cached_tokens') or 0) > 0,
            'fresh_suffix_uncached_tokens_observed': (cache.get('suffix_uncached_tokens') or 0) > 0,
            'turboquant_conversion_logged_during_run': bool(report['runtime_log'].get('conversion_events')),
            'scope': 'Conversion log events are correlated by the isolated runtime interval, not native request IDs.'}
        report['finished_at'] = now()
        report['elapsed_seconds'] = round(time.monotonic() - start, 3)
        save()
    return report


def compare_reports(on_path, off_path, model_config, output, *, client_factory=OMLXClient,
                    identity_factory=listener_identity, listener_check=assert_listener):
    """GET-only restoration check. Never toggle settings or infer from equality alone."""
    report = {'revision': REVISION, 'status': 'comparison_not_completed', 'passed': False,
              'scope': SCOPE, 'settings_mutated': False, 'native_post_attempts': 0, 'started_at': now()}
    write_json(output, report, exclusive=True)
    try:
        on, off = (strict_json(Path(path).read_bytes()) for path in (on_path, off_path))
        if (on.get('revision') != REVISION or off.get('revision') != REVISION
                or on.get('condition') != CONDITIONS[0] or off.get('condition') != CONDITIONS[1]
                or on.get('pending_operation') is not None or off.get('pending_operation') is not None
                or on.get('native_state_uncertain') is not False or off.get('native_state_uncertain') is not False):
            raise ContextDiagnosticError('Comparison requires settled reports from explicit Qwen3 ON/OFF conditions.')
        for data in (on, off):
            if data.get('accounting_complete') is not True:
                raise ContextDiagnosticError('Comparison requires complete native accounting.')
            _same_runtime(data['before'], data['after'])
            if data.get('passed') is True and (len(data.get('checks', [])) != MAX_CALLS
                    or not all(item.get('passed') is True and item.get('result', {}).get('passed') is True
                               for item in data['checks'])):
                raise ContextDiagnosticError('Passing comparison reports must retain all four successful check results.')
        same = ('case', 'sampling', 'assets', 'config', 'budget')
        if any(on.get(key) != off.get(key) for key in same):
            raise ContextDiagnosticError('Comparison corpus, sampler, assets, configuration or budget differs.')
        a, b = on['before'], off['before']
        differing = sorted(k for k in set(a['settings_field_sha256']) | set(b['settings_field_sha256'])
                           if a['settings_field_sha256'].get(k) != b['settings_field_sha256'].get(k))
        if differing != ['turboquant_kv_enabled'] or a['status']['version'] != b['status']['version']:
            raise ContextDiagnosticError('Comparison settings differ beyond the single TurboQuant enable flag.')
        raw = Path(model_config).read_bytes()
        model = validate_model(strict_json(raw))
        if hashlib.sha256(raw).hexdigest() != on['config']['sha256']:
            raise ContextDiagnosticError('Restoration configuration differs from the original configuration.')
        client = client_factory(model)
        current = observe(client, identity_factory(model), listener_check=listener_check)
        if (current['model_id'] != Q3 or current['status']['version'] != a['status']['version']
                or inspect_model_assets(model) != on['assets']):
            raise ContextDiagnosticError('Restoration runtime, model or local assets changed.')
        report['restoration_observation'] = current
        report['settings_restored'] = current['settings_sha256'] == a['settings_sha256']
        report['comparability'] = {'only_changed_setting': differing, 'same_case_sampler_assets_budget': True,
                                  'same_runtime_version': True,
                                  'scope': 'Functional comparison only; timing and cache warmth are not controlled.'}
        report['turboquant_comparison_coverage'] = {
            'on_conversion_observed': on.get('coverage', {}).get('turboquant_conversion_logged_during_run') is True,
            'both_replay_and_suffix_cache_observed': all(
                data.get('coverage', {}).get(key) is True for data in (on, off)
                for key in ('identical_replay_cache_reuse_observed', 'fresh_suffix_cache_reuse_observed',
                            'fresh_suffix_uncached_tokens_observed')),
            'scope': 'Missing conversion or cache observations leaves that aspect untested even if answers pass.'}
        report['conditions'] = [{'path': str(Path(path).absolute()), 'sha256': hashlib.sha256(Path(path).read_bytes()).hexdigest(),
                                 'passed': data['passed'], 'native_usage': data.get('native_usage'),
                                 'cache_evidence': data.get('cache_evidence'), 'runtime_log': data.get('runtime_log')}
                                for path, data in ((on_path, on), (off_path, off))]
        report['passed'] = on.get('passed') is True and off.get('passed') is True and report['settings_restored']
        report['status'] = 'bounded_comparison_passed' if report['passed'] else 'comparison_failed'
    except (LocalError, OSError, ValueError, TypeError, KeyError) as exc:
        report['error'] = 'Comparison or read-only restoration validation failed; no settings changed.'
        if isinstance(exc, ContextDiagnosticError):
            report['error_reason'] = str(exc)
    report['finished_at'] = now()
    write_json(output, report)
    return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest='command', required=True)
    run = commands.add_parser('run', help='Explicitly submit at most four generation requests; no retries.')
    run.add_argument('--condition', choices=CONDITIONS, required=True)
    run.add_argument('--case-id', required=True)
    run.add_argument('--seed', type=int, default=846629)
    run.add_argument('--server-log', type=Path)
    compare = commands.add_parser('compare', help='GET-only exact settings restoration and saved ON/OFF comparison.')
    compare.add_argument('--on', required=True, type=Path)
    compare.add_argument('--off', required=True, type=Path)
    for command in (run, compare):
        command.add_argument('--model-config', required=True, type=Path)
        command.add_argument('--output', required=True, type=Path)
    args = parser.parse_args(argv)
    try:
        if args.command == 'run':
            report = run_check(args.model_config, args.output, args.condition, seed=args.seed,
                               case_id=args.case_id, server_log=args.server_log)
        else:
            report = compare_reports(args.on, args.off, args.model_config, args.output)
    except (OSError, LocalError, ValueError):
        print('Diagnostic output is unavailable or already exists; no operation retried.')
        return 2
    print(json.dumps({'status': report['status'], 'passed': report['passed'], 'output': str(args.output),
                      'native_state_uncertain': report.get('native_state_uncertain', False)}))
    return 0 if report['passed'] else 1


if __name__ == '__main__':
    raise SystemExit(main())
