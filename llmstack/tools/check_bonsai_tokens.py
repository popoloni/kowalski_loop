"""Read-only local tokenizer/server parity check; no model weights or generation.

Uses only the selected repository's llmstack_config.json for the Bonsai path
and runtime. Does not edit configuration, session state, code approvals, or logs.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import subprocess
import sys
from llmstack.managed_config import load_config
from llmstack.m4.common import LocalError, offline_env
from llmstack.m4.protocol import anthropic_to_openai


def synthetic_requests():
    model = 'bonsai-ternary'
    tool = {'name': 'lookup_order',
            'description': 'Look up the specified synthetic order. This is a probe, not a real external tool.',
            'input_schema': {'type': 'object', 'properties': {'order_id': {'type': 'string'}},
                             'required': ['order_id'], 'additionalProperties': False}}
    q = {'role': 'user', 'content': 'Use lookup_order for order ORD-27A9. Do not answer without calling it.'}
    return [
        ('readiness', {'model': model, 'max_tokens': 64,
                      'messages': [{'role': 'user', 'content': 'Reply with READY and nothing else.'}]}),
        ('tool_request', {'model': model, 'max_tokens': 192, 'messages': [q], 'tools': [tool],
                          'tool_choice': {'type': 'tool', 'name': 'lookup_order'}}),
        ('tool_result_history', {'model': model, 'max_tokens': 64, 'tools': [tool],
          'tool_choice': {'type': 'none'}, 'messages': [q,
           {'role': 'assistant', 'content': [{'type': 'tool_use', 'id': 'synthetic-call',
             'name': 'lookup_order', 'input': {'order_id': 'ORD-27A9'}}]},
           {'role': 'user', 'content': [
             {'type': 'tool_result', 'tool_use_id': 'synthetic-call', 'content': '{"status":"OK-9X4"}'},
             {'type': 'text', 'text': 'Reply with the exact status string from the tool result, and nothing else.'}]}]})]


def check(cfg, runner=subprocess.run):
    model = cfg['models']['bonsai-ternary']
    worker = Path(__file__).resolve().parents[1] / 'm4' / 'token_count.py'
    rows = []
    for case, request in synthetic_requests():
        native = anthropic_to_openai(request, alias='bonsai-ternary', api_model=model['api_model'])
        data = {'model_path': model['target'], 'messages': native['messages'], 'tools': native.get('tools'),
                'chat_template_kwargs': {'enable_thinking': False},
                'diagnose_default': True, 'compare_native': True}
        p = runner([model['runtime_python'], '-I', str(worker)], input=json.dumps(data),
                   text=True, capture_output=True, timeout=60, env=offline_env())
        if p.returncode:
            raise LocalError(f'Tokenizer parity check failed for {case}: {p.stderr[-1600:]} {p.stdout[-1600:]}')
        row = json.loads(p.stdout.strip().splitlines()[-1])
        if row.get('native_tokens_match') is not True or row.get('default_tokens_equal_explicit') is not True:
            raise LocalError(f'Tokenizer parity did not pass for {case}; do not raise token_margin.')
        row['case'] = case
        row['legacy_would_exceed_margin'] = row['native_input_tokens'] > row['legacy_len_result'] + cfg['token_margin']
        rows.append(row)
    return {'passed': True, 'counter_revision': '2.2-token-count', 'configuration': cfg['_path'],
            'token_margin_unchanged': cfg['token_margin'], 'cases': rows,
            'scope': 'Actual local tokenizer and installed MLX-LM tokenization only. No model load, generation, tool execution, configuration write, or session admission.'}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', default='llmstack_config.json')
    args = parser.parse_args(argv)
    try:
        result = check(load_config(args.config))
    except (LocalError, OSError, ValueError, KeyError, TypeError, subprocess.TimeoutExpired) as exc:
        print('TOKENIZER CHECK FAILED:', exc, file=sys.stderr)
        return 1
    print(json.dumps(result, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
