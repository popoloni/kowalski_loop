"""Read content-free message-format evidence for the common-config session.

No HTTP, tokenization, inference, tool execution or readiness/config changes.
Old incidents cannot reveal roles or block types they never recorded.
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
        raise LocalError('Session does not belong to this configuration.')
    failure = data.get('last_protocol_error')
    failure = failure if isinstance(failure, dict) else None
    return {
        'source': 'saved session metadata; not a live health check',
        'session_id': data.get('session_id'),
        'controller_revision': data.get('controller_revision'),
        'phase': data.get('phase'),
        'configuration_matches_record': data.get('config_sha256') == cfg['_config_sha256'],
        'generation_state_uncertain': data.get('generation_state_uncertain'),
        'tool_gate_passed': data.get('tool_gate_passed'),
        'last_error': data.get('last_error'),
        'last_protocol_error': failure,
        'last_accepted_request_shape': data.get('last_request_shape'),
        'error_is_current': bool(failure) and data.get('last_error') == failure.get('error'),
        'limitation': None if failure else 'No message-format failure captured. Older generic errors cannot reveal their original roles.',
    }


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', type=Path, default=Path('llmstack_config.json'))
    args = parser.parse_args()
    try:
        print(json.dumps(report(args.config), indent=2, ensure_ascii=True))
    except (LocalError, OSError, ValueError, TypeError) as exc:
        print('ERROR:', str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
