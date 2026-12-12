"""Read names-only tool-failure evidence from the common-config session record.

No HTTP calls, model loading, tool execution, readiness changes or raw prompt
logging. Historical 2.3 records cannot reveal tool names they never recorded.
"""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import sys
from llmstack.managed_config import load_config
from llmstack.m4.common import LocalError


def report(config_path: Path) -> dict:
    cfg = load_config(config_path)
    path = Path(cfg['state_dir']) / 'session.json'
    if path.is_symlink():
        raise LocalError('Refusing symlinked session record.')
    data = json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(data, dict) or data.get('config_path') != cfg['_path']:
        raise LocalError('Session record does not belong to this configuration path.')
    current = data.get('last_tool_error')
    source_record = 'last_tool_error' if isinstance(current, dict) else None
    recent = data.get('last_request')
    if (isinstance(recent, dict) and recent.get('status') == 'error'
            and isinstance(recent.get('tool_selection'), dict)
            and (not isinstance(current, dict) or (str(recent.get('at', '')) > str(current.get('at', '')) and recent.get('error') != current.get('error')))):
        current = {**recent['tool_selection'], 'at': recent.get('at'), 'error': recent.get('error'),
                   'http_status': recent.get('http_status'), 'session_id': recent.get('session_id'),
                   'model': recent.get('model'), 'code': 'backend_validation',
                   'tool_calls_forwarded': False, 'automatic_retry': False}
        source_record = 'last_request.tool_selection'
    fields = ('at', 'session_id', 'model', 'code', 'http_status', 'error',
              'advertised_tool_names', 'advertised_tool_count', 'selected_tool_names',
              'selected_tool_types', 'tool_call_count', 'unadvertised_tool_names',
              'diagnostic_limited', 'native_response_completed', 'tool_calls_forwarded',
              'tool_arguments_recorded', 'automatic_retry')
    failure = {k: current[k] for k in fields if k in current} if isinstance(current, dict) else None
    return {
        'source': 'local session record; not a live health or readiness test',
        'session_id': data.get('session_id'),
        'controller_revision': data.get('controller_revision'),
        'phase': data.get('phase'),
        'generation_state_uncertain': data.get('generation_state_uncertain'),
        'tool_contract_blocked': data.get('tool_contract_blocked', False),
        'tool_gate_passed': data.get('tool_gate_passed'),
        'configuration_matches_record': data.get('config_sha256') == cfg['_config_sha256'],
        'last_error': data.get('last_error'),
        'last_tool_error': failure,
        'failure_source_record': source_record,
        'limitation': None if failure else 'No names-only tool failure is recorded in this session. Old 2.3 failures cannot be reconstructed from the native progress log.',
    }


def main() -> int:
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config', type=Path, default=Path('llmstack_config.json'))
    args = p.parse_args()
    try:
        print(json.dumps(report(args.config), indent=2, ensure_ascii=True))
    except (OSError, ValueError, TypeError, LocalError) as exc:
        print('ERROR:', str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
