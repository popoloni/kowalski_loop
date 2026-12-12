"""Typed, backend-specific monitoring fields. No text, prompts, or invented rates.

The managed wire response is returned unchanged to callers. This module builds a
separate safe telemetry view, including evidence on a response rejected later by
protocol validation. All seconds and bytes are labelled by their actual source.
"""
from __future__ import annotations
import math


BACKENDS = frozenset({'dflash', 'mlx', 'turboquant', 'mlx_packed', 'llamacpp_iq2', 'omlx'})


def metric_capabilities(backend):
    """Evidence contracts, not a promise that every response supplies a field."""
    timing = {
        'llamacpp_iq2': ('timings.predicted_per_second', 'timings.prompt_ms / 1000', 'timings.predicted_ms / 1000'),
        'omlx': ('usage.generation_tokens_per_second', 'usage.prompt_eval_duration', 'usage.generation_duration'),
    }.get(backend, (None, None, None))
    return {
        'backend': backend, 'known': backend in BACKENDS,
        'token_source': 'native response usage' if backend in BACKENDS else None,
        'decode_rate_source': timing[0], 'prefill_source': timing[1], 'decode_time_source': timing[2],
        'wall_source': 'gateway event wall_seconds (token counting + backend request + validation)',
        'ttft_source': None,
        'managed_source': 'session-bound gateway response events; native logs are not parsed',
        'legacy_log_parser': {'dflash': 'DFlash tagged log lines', 'mlx': 'MLX prompt progress only',
                              'turboquant': 'MLX prompt progress only'}.get(backend),
        'unavailable_reason': ('Native timings are optional response fields; missing values remain unavailable.'
                               if timing[0] else 'This backend has no verified native timing fields in the managed response contract.'),
    }


def mapping(value):
    return value if isinstance(value, dict) else {}


def nonnegative_int(value):
    return value if type(value) is int and value >= 0 else None


def finite_number(value):
    if type(value) not in (int, float):
        return None
    try:
        return value if math.isfinite(value) and value >= 0 else None
    except (OverflowError, ValueError):
        return None


def text(value):
    return value[:1024] if isinstance(value, str) and value else None


def extract_metrics(response, backend):
    response = mapping(response)
    usage = mapping(response.get('usage'))
    timings = mapping(response.get('timings'))
    capabilities = metric_capabilities(backend)
    warnings = []
    def count(obj, key, path):
        value = nonnegative_int(obj.get(key))
        if key in obj and value is None:
            warnings.append('Invalid '+path+'; unavailable.')
        return value
    def measured(obj, key, path):
        value = finite_number(obj.get(key))
        if key in obj and value is None:
            warnings.append('Invalid '+path+'; unavailable.')
        return value
    prompt = count(usage, 'prompt_tokens', 'usage.prompt_tokens')
    completion = count(usage, 'completion_tokens', 'usage.completion_tokens')
    details = mapping(usage.get('prompt_tokens_details'))
    if 'prompt_tokens_details' in usage and not isinstance(usage['prompt_tokens_details'], dict):
        warnings.append('Invalid usage.prompt_tokens_details; ignored.')
    cached = count(details, 'cached_tokens', 'usage.prompt_tokens_details.cached_tokens')
    cache_source = 'usage.prompt_tokens_details.cached_tokens' if cached is not None else None
    if cached is None and backend == 'llamacpp_iq2':
        cached = count(timings, 'cache_n', 'timings.cache_n')
        if cached is not None: cache_source = 'timings.cache_n'
    if cached is not None and (prompt is None or cached > prompt):
        warnings.append('Cached token count cannot be validated against prompt_tokens; unavailable.')
        cached = cache_source = None
    rate = prefill = decode = None
    # MLX-LM 0.31.3 exposes usage/cached tokens but not HTTP decode timing.
    # Never divide whole-request wall time, or import another backend's rate.
    if backend == 'llamacpp_iq2':
        for key in ('predicted_per_second', 'prompt_ms', 'predicted_ms'):
            if key in timings and finite_number(timings[key]) is None:
                warnings.append('Invalid timings.'+key+'; unavailable.')
        rate = finite_number(timings.get('predicted_per_second'))
        ms = finite_number(timings.get('prompt_ms'))
        prefill = None if ms is None else ms / 1000
        ms = finite_number(timings.get('predicted_ms'))
        decode = None if ms is None else ms / 1000
    elif backend == 'omlx':
        rate = measured(usage, 'generation_tokens_per_second', 'usage.generation_tokens_per_second')
        prefill = measured(usage, 'prompt_eval_duration', 'usage.prompt_eval_duration')
        decode = measured(usage, 'generation_duration', 'usage.generation_duration')
    if not capabilities['known']:
        prompt = completion = cached = cache_source = None
        warnings.append('Unknown backend metric contract; native values unavailable.')
    choices = response.get('choices')
    choice = mapping(choices[0]) if isinstance(choices, list) and choices else {}
    message = mapping(choice.get('message'))
    reasoning_fields = [k for k in ('reasoning','reasoning_content','thinking') if message.get(k)]
    model = text(response.get('model'))
    if model is None: warnings.append('Native response.model absent; observed identity unavailable.')
    return {
        'schema_version': 1, 'backend': backend, 'reasoning_present': bool(reasoning_fields),
        'reasoning_fields': reasoning_fields,
        'reported_model': model, 'response_id': text(response.get('id')),
        'system_fingerprint': text(response.get('system_fingerprint')),
        'prompt_tokens': prompt, 'completion_tokens': completion,
        'cached_tokens': cached, 'cached_tokens_source': cache_source,
        'prefill_seconds': prefill, 'decode_seconds': decode,
        'decode_tokens_per_second': rate,
        'decode_rate_source': (('usage.generation_tokens_per_second' if backend == 'omlx'
                               else 'timings.predicted_per_second') if rate is not None else None),
        'metric_sources': {
            'prompt_tokens': 'usage.prompt_tokens' if prompt is not None else None,
            'completion_tokens': 'usage.completion_tokens' if completion is not None else None,
            'cached_tokens': cache_source,
            'prefill_seconds': capabilities['prefill_source'] if prefill is not None else None,
            'decode_seconds': capabilities['decode_time_source'] if decode is not None else None,
            'decode_tokens_per_second': capabilities['decode_rate_source'] if rate is not None else None,
        },
        'latency_scope': 'gateway wall includes token counting + backend request; not client TTFT',
        'warnings': warnings,
    }


def telemetry_metrics(row, backend=None):
    """Read one typed event under its serving backend's metric contract.

    Historical events without typed metrics require an explicit backend; never
    infer a backend from a convenient timing key or completion/wall quotient.
    """
    row = mapping(row)
    recorded = mapping(row.get('metrics'))
    backend = backend or row.get('backend') or recorded.get('backend')
    empty = extract_metrics({}, backend)
    if (row.get('native_identity') == 'mismatch'
            or row.get('backend') not in (None, backend)
            or recorded.get('backend') not in (None, backend)):
        return empty
    if not recorded:
        return extract_metrics(row, backend)
    if recorded.get('backend') != backend or backend not in BACKENDS:
        return empty
    # Keep only typed, validated fields; rates are admitted only for the two
    # backend APIs with a demonstrated response timing contract.
    result = dict(recorded)
    for key in ('prompt_tokens', 'completion_tokens', 'cached_tokens'):
        result[key] = nonnegative_int(recorded.get(key))
    if (result['cached_tokens'] is not None and
            (result['prompt_tokens'] is None or result['cached_tokens'] > result['prompt_tokens'])):
        result['cached_tokens'] = None
    capabilities = metric_capabilities(backend)
    for key, source_key in (('prefill_seconds', 'prefill_source'), ('decode_seconds', 'decode_time_source'),
                            ('decode_tokens_per_second', 'decode_rate_source')):
        result[key] = finite_number(recorded.get(key)) if capabilities[source_key] else None
    if recorded.get('decode_rate_source') != capabilities['decode_rate_source']:
        result['decode_tokens_per_second'] = None
    return result


def response_evidence(response, backend):
    """Bounded telemetry metadata only; retain no response prose or tool arguments."""
    response = mapping(response)
    metrics = extract_metrics(response, backend)
    usage = {k: metrics[k] for k in ('prompt_tokens', 'completion_tokens') if metrics[k] is not None}
    if metrics['cached_tokens'] is not None:
        usage['prompt_tokens_details'] = {'cached_tokens': metrics['cached_tokens']}
    total = nonnegative_int(mapping(response.get('usage')).get('total_tokens'))
    if total is not None: usage['total_tokens'] = total
    timings = {k: v for k, value in mapping(response.get('timings')).items()
               if k in ('cache_n', 'prompt_n', 'prompt_ms', 'prompt_per_second', 'predicted_n', 'predicted_ms', 'predicted_per_second')
               and (v := finite_number(value)) is not None}
    choices = response.get('choices')
    choice = mapping(choices[0]) if isinstance(choices, list) and choices else {}
    return {'usage': usage, 'timings': timings or None, 'metrics': metrics,
            'native_model': metrics['reported_model'], 'native_response_id': metrics['response_id'],
            'native_fingerprint': metrics['system_fingerprint'], 'finish_reason': text(choice.get('finish_reason')),
            'response_received': bool(response)}
