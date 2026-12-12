"""Exercise the installed Headroom route without loading any model or file tools."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import secrets
from llmstack.managed_config import load_config, configuration_lock, unchanged
from llmstack.m4.common import LocalError, stamp, write_json
from llmstack.workflows.headroom import HeadroomRoute, REVISION


class DiagnosticEngine:
    def __init__(self, cfg):
        self.cfg = cfg; self.alias = cfg['active_model']; self.session_id = 'route-check-' + secrets.token_hex(12)
        self.token = secrets.token_hex(32); self.data = {}; self.events = []
    def update(self, **values): self.data.update(values)
    def emit(self, event, **values): self.events.append({'event': event, **values})
    def assert_current(self):
        if not unchanged(self.cfg): raise LocalError('Common configuration changed during diagnostic.', 409)
    def generate(self, *args, **kwargs):
        raise AssertionError('The no-model diagnostic must never invoke generation')


def check(cfg):
    if not cfg.get('headroom', {}).get('enabled'):
        raise LocalError('Headroom must be configured and enabled in llmstack_config.json.')
    engine = DiagnosticEngine(cfg)
    route = HeadroomRoute(cfg, engine, diagnostic_only=True)
    result = {'revision': REVISION, 'passed': False, 'config_path': cfg['_path'],
              'config_sha256': cfg['_config_sha256'], 'selected_model': cfg['active_model'],
              'native_inference': False, 'scope': 'installed Headroom -> authenticated synthetic local guard; no compression-quality or model test'}
    try:
        route.start()
        result.update(passed=route.verified, route_verified=route.verified)
    except (LocalError, OSError, ValueError) as exc:
        result['error'] = route.safe_error(exc)
    finally:
        result['headroom'] = dict(route.details)
        route.close()
    result['processes_stopped'] = route.process is None or route.process.poll() is not None
    result['events'] = engine.events
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--out', type=Path)
    args = parser.parse_args()
    try:
        cfg = load_config()
        with configuration_lock(cfg['_path']):
            report = check(cfg)
        path = args.out or Path(cfg['state_dir']) / 'diagnostics' / ('headroom-route-' + stamp() + '.json')
        write_json(path, report, exclusive=True)
        report['report_path'] = str(path)
        print(json.dumps(report, indent=2))
        return 0 if report['passed'] else 1
    except (LocalError, OSError, ValueError) as exc:
        print('ERROR:', str(exc))
        return 2


if __name__ == '__main__':
    raise SystemExit(main())
