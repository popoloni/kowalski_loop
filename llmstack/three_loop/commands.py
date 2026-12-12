"""Three-loop inspection uses the same canonical Kowalski configuration."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import tempfile

from llmstack.m4.common import LocalError
from .reference import spec, verify
from .runner import validate_layout, run_managed


def dispatch(cfg, extra):
    parser = argparse.ArgumentParser(prog='llmstack three-loop')
    parser.add_argument('action', choices=('check', 'status', 'run', 'resume'))
    args = parser.parse_args(extra)
    if cfg.get('workflow', {}).get('engine') != 'three_loop':
        raise LocalError('Select workflow.engine=three_loop with an explicit project and run policy.')
    project, run_dir = validate_layout(cfg)
    if args.action == 'status':
        path = run_dir / 'summary.json'
        if not path.exists():
            path = run_dir / 'state.json'
        print(path.read_text() if path.exists() else json.dumps({'status': 'not_started'}))
        return 0
    if args.action == 'check':
        if not cfg['workflow'].get('allow_verification_code'):
            raise LocalError('Review the verifier, then approve workflow.allow_verification_code before three-loop check.')
        import shutil
        with tempfile.TemporaryDirectory(prefix='kowalski-three-loop-check-') as folder:
            root = Path(folder); ws = root / 'workspace'; ws.mkdir()
            if project.seed:
                shutil.copytree(project.seed, ws, dirs_exist_ok=True)
            for f in project.spec_files:
                shutil.copy2(f, ws / ('SPEC.md' if f == project.spec else f.name))
            milestones = [m.id for m in spec.load(project)]
            result = verify.run(project, ws, milestones, root / 'baseline.json')
        print(json.dumps({'milestones': milestones, 'baseline': result['summary'],
                          'frozen': project.frozen(), 'model_calls': 0}, indent=2))
        return 0
    if args.action == 'run' and (run_dir / 'state.json').exists():
        raise LocalError('Run already exists. Use three-loop resume; budgets and accepted state are retained.')
    if args.action == 'resume' and not (run_dir / 'state.json').exists():
        raise LocalError('No saved run to resume.')
    return run_managed(cfg)
