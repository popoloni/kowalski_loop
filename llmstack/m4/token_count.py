"""Tokenizer-only subprocess; never loads model weights or checkpoint Python.

Transformers 5 may return a BatchEncoding by default. len(BatchEncoding) is
its number of fields, not its number of input tokens. Request a flat token
list explicitly, then validate/extract input_ids rather than trusting len().
"""
from __future__ import annotations

from collections.abc import Mapping
from copy import deepcopy
import hashlib
from importlib.metadata import PackageNotFoundError, version
import json
import sys
from pathlib import Path
from types import SimpleNamespace

COUNTER_REVISION = '2.2-token-count'


def normalize_messages(messages):
    """Match MLX-LM 0.31.3 content/tool-history normalization, on a copy."""
    messages = deepcopy(messages)
    if not isinstance(messages, list) or not messages:
        raise ValueError('Tokenizer requires a nonempty message list.')
    for message in messages:
        if not isinstance(message, dict):
            raise ValueError('Each tokenizer message must be an object.')
        content = message.get('content')
        if isinstance(content, list):
            if any(not isinstance(b, dict) or b.get('type') != 'text'
                   or not isinstance(b.get('text'), str) for b in content):
                raise ValueError('Tokenizer accepts text content only.')
            message['content'] = ''.join(b['text'] for b in content)
        elif content is None:
            message['content'] = ''
        elif not isinstance(content, str):
            raise ValueError('Tokenizer accepts text content only.')
        for call in message.get('tool_calls') or []:
            fn = call.get('function') or {}
            if fn.get('arguments'):
                # The native HTTP wire carries historical arguments as JSON strings.
                fn['arguments'] = json.loads(fn['arguments'])
    return messages


def input_ids(value):
    """Accept exactly one integer-token sequence, never a field/batch count."""
    if isinstance(value, Mapping):
        if 'input_ids' not in value:
            raise ValueError('Tokenizer mapping has no input_ids.')
        value = value['input_ids']
    if not isinstance(value, (list, tuple)):
        raise ValueError('Tokenizer must return input_ids as a list, not text or a tensor.')
    if value and isinstance(value[0], (list, tuple)):
        if len(value) != 1:
            raise ValueError('Tokenizer returned multiple sequences for one request.')
        value = value[0]
    if not value or any(type(t) is not int or t < 0 for t in value):
        raise ValueError('Tokenizer returned an empty or malformed token sequence.')
    return list(value)


def template_arguments(data):
    kwargs = data.get('chat_template_kwargs') or {'enable_thinking': False}
    if not isinstance(kwargs, dict) or set(kwargs) - {'enable_thinking', 'preserve_thinking'}:
        raise ValueError('Unsupported tokenizer template options.')
    if kwargs.get('enable_thinking', False) is not False:
        raise ValueError('This managed profile requires enable_thinking=false.')
    if 'preserve_thinking' in kwargs and type(kwargs['preserve_thinking']) is not bool:
        raise ValueError('preserve_thinking must be a Boolean.')
    return {'add_generation_prompt': True, 'tokenize': True,
            'tools': data.get('tools'), 'enable_thinking': False, **kwargs}


def count_prompt(tokenizer, data):
    # MLX can select an installed Python template instead of HF Jinja. This
    # tokenizer-only counter must not pretend those renderings are equivalent.
    if (getattr(tokenizer, 'init_kwargs', {}) or {}).get('chat_template_type'):
        raise ValueError('An MLX-specific Python chat template requires a matching counter; no inference submitted.')
    messages = normalize_messages(data['messages'])
    args = template_arguments(data)
    result = tokenizer.apply_chat_template(messages, **args, return_dict=False,
                                           return_tensors=None, padding=False, truncation=False)
    ids = input_ids(result)
    report = {'input_tokens': len(ids), 'method': 'local-tokenizer-chat-template-return-dict-false',
              'counter_revision': COUNTER_REVISION, 'result_type': type(result).__name__,
              'return_dict': False, 'token_ids_sha256': hashlib.sha256(
                  json.dumps(ids, separators=(',', ':')).encode()).hexdigest()}
    if data.get('diagnose_default') is True:
        # Read-only diagnostic of the OLD expression against this installation.
        old = tokenizer.apply_chat_template(deepcopy(messages), **args)
        old_ids = input_ids(old)
        report['default_result_type'] = type(old).__name__
        report['legacy_len_result'] = len(old)
        report['default_input_id_count'] = len(old_ids)
        report['default_tokens_equal_explicit'] = old_ids == ids
        if old_ids != ids:
            raise ValueError('Explicit return_dict changed the token sequence; inspect the tokenizer.')
    return report, ids


def compare_native_tokens(data, ids):
    """Read-only installed-server parity check, for the pinned MLX-LM version.

    Instantiate neither a model nor a ResponseGenerator (which would start a
    worker). Invoke only the tokenization method with a tokenizer and arguments.
    """
    if version('mlx-lm') != '0.31.3':
        raise ValueError('Native tokenization comparison is supported for mlx-lm 0.31.3 only; no environment changed.')
    from mlx_lm.tokenizer_utils import load as load_tokenizer
    from mlx_lm.server import ResponseGenerator

    tokenizer = load_tokenizer(Path(data['model_path']),
        tokenizer_config_extra={'local_files_only': True, 'trust_remote_code': False})
    dummy = SimpleNamespace(model_provider=SimpleNamespace(
        cli_args=SimpleNamespace(chat_template_args={'enable_thinking': False})))
    request = SimpleNamespace(request_type='chat', messages=deepcopy(data['messages']),
                              tools=deepcopy(data.get('tools')), role_mapping=None)
    arguments = SimpleNamespace(chat_template_kwargs=data.get('chat_template_kwargs') or {'enable_thinking': False})
    tokens, _, _, _ = ResponseGenerator._tokenize(dummy, tokenizer, request, arguments)
    native_ids = input_ids(tokens)
    return {'native_input_tokens': len(native_ids), 'native_tokens_match': native_ids == ids,
            'comparison_scope': 'Installed mlx_lm.server._tokenize only; no model load or inference.'}


def error_report(exc: Exception) -> dict:
    """Content-free classification. Never return arbitrary exception text."""
    is_template = any(cls.__name__ in {'TemplateError', 'TemplateSyntaxError', 'UndefinedError'}
                      and cls.__module__.startswith('jinja2') for cls in type(exc).__mro__)
    if is_template:
        code = 'system_position' if str(exc) == 'System message must be at the beginning.' else 'template_incompatible'
        message = ('System message must be at the beginning.' if code == 'system_position' else
                   'The selected chat template cannot render this request. Inspect structural diagnostics, not memory limits.')
        return {'ok': False, 'error': {'kind': 'chat_template_error', 'code': code,
                'exception_type': type(exc).__name__, 'message': message, 'retryable': False,
                'inference_submitted': False, 'exception_content_recorded': False}}
    return {'ok': False, 'error': {'kind': 'tokenizer_runtime_error', 'code': 'tokenizer_unavailable',
            'exception_type': type(exc).__name__,
            'message': 'Tokenizer-only runtime failed. Inspect local assets and environment; no inference submitted.',
            'retryable': False, 'inference_submitted': False, 'exception_content_recorded': False}}


def main():
    try:
        from transformers import AutoTokenizer
        data = json.load(sys.stdin)
        tokenizer = AutoTokenizer.from_pretrained(data['model_path'], local_files_only=True, trust_remote_code=False)
        report, ids = count_prompt(tokenizer, data)
        try:
            report['transformers_version'] = version('transformers')
        except PackageNotFoundError:
            report['transformers_version'] = None
        if data.get('compare_native') is True:
            report.update(compare_native_tokens(data, ids))
        print(json.dumps(report))
        return 0 if report.get('native_tokens_match', True) else 1
    except Exception as exc:
        # KeyboardInterrupt/SystemExit are deliberately not intercepted.
        report = error_report(exc)
        print(json.dumps(report))
        print(report['error']['message'], file=sys.stderr)
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
