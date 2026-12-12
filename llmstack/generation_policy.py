"""Explicit generation policy shared by the gateway and native oMLX adapter.

Output tokens include reasoning and the final answer. A thinking budget limits
the reasoning phase; it is not additional capacity. Template kwargs and complete
assistant reasoning history are identical on tokenization and generation paths.
"""
from __future__ import annotations

import math

from .m4.common import LocalError


# Native wire name: (common configuration name, default, minimum, maximum).
SAMPLERS = {
    'temperature': ('temp', .7, 0, 2),
    'top_p': ('top_p', .95, .01, 1),
    'top_k': ('top_k', 20, 0, 100),
    'min_p': ('min_p', 0., 0, 1),
    'presence_penalty': ('presence_penalty', 0., -2, 2),
    'repetition_penalty': ('repeat_penalty', 1., 0.01, 2),
    'frequency_penalty': ('frequency_penalty', 0., -2, 2),
}


def validate_sampling(values):
    for key, value in values.items():
        if key not in SAMPLERS:
            raise LocalError('Unsupported sampling field: ' + key)
        _, _, low, high = SAMPLERS[key]
        valid_type = type(value) is int if key == 'top_k' else type(value) in (int, float)
        if not valid_type or not low <= value <= high or not math.isfinite(value):
            raise LocalError(f'{key} must be a finite {"integer" if key == "top_k" else "number"} in {low}..{high}.')
    return values


def sampler_defaults(model):
    """All request samplers, never implicit native/UI fallbacks."""
    return validate_sampling({key: model.get(config_key, default)
                              for key, (config_key, default, _, _) in SAMPLERS.items()})


def reasoning_policy(model, *, output_tokens=None):
    mode = model.get('thinking_mode', 'off')
    budget = model.get('thinking_budget_tokens', 0)
    if mode not in ('off', 'on') or not isinstance(mode, str):
        raise LocalError('thinking_mode must be off or on.')
    if type(budget) is not int or (mode == 'off' and budget != 0) or (mode == 'on' and not 1 <= budget <= 8192):
        raise LocalError('thinking_budget_tokens must be 0 when off, or an explicit integer in 1..8192 when on.')
    if mode == 'on':
        if model.get('type') != 'omlx':
            raise LocalError('Explicit reasoning is currently supported only by the oMLX adapter.')
        maximum = output_tokens if output_tokens is not None else model.get('max_tokens')
        if maximum is not None and (type(maximum) is not int or budget >= maximum):
            raise LocalError('The thinking budget must be smaller than the total output token budget; reasoning is included in output usage.')
    enabled = mode == 'on'
    return {'mode': mode, 'enabled': enabled, 'budget_tokens': budget,
            'chat_template_kwargs': {'enable_thinking': enabled, 'preserve_thinking': enabled},
            'output_accounting': 'reasoning and final answer share max_tokens'}


def set_reasoning(path, mode, *, budget_tokens=None, output_tokens=None, apply=False):
    """Preview or atomically change the common config while stopped; no native I/O."""
    from .managed_config import configuration_lock
    from .profiles import _read, _commit, prepare_snapshot, snapshot
    with configuration_lock(path):
        path, raw = _read(path)
        changed = snapshot(raw)
        changed['thinking_mode'] = mode
        changed['thinking_budget_tokens'] = (0 if mode == 'off' else budget_tokens)
        for model in changed['models'].values():
            if model.get('type') == 'omlx':
                for key in ('thinking_mode', 'thinking_budget_tokens'):
                    if key in model:
                        model[key] = changed[key]
        if mode == 'off' and budget_tokens not in (None, 0):
            raise LocalError('Reasoning off requires a zero budget.')
        if output_tokens is not None:
            changed['session']['output_tokens'] = output_tokens
        document = prepare_snapshot(raw, changed)
        report = _commit(path, raw, document, apply=apply, action='reasoning')
        report['native_settings_modified'] = False
        return report
