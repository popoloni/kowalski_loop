"""Attach the optional three-loop engine to the ordinary managed session."""
from __future__ import annotations

import json
from pathlib import Path

from llmstack.m4.common import LocalError, write_json
from llmstack.managed_control import operation, attach, report_evaluation, session_request
from .adapter import ManagedRoleExecutor
from . import native_budget
from .reference import config, spec


def _progress(run_dir, planned, *, summary=None):
    """Read durable milestone state, including accepted work on resume."""
    path = run_dir / 'state.json'
    if path.is_symlink():
        raise LocalError('Symlinked three-loop state is refused.')
    state = summary if summary is not None else (json.loads(path.read_text()) if path.exists() else {})
    if not isinstance(state, dict):
        raise LocalError('Malformed three-loop progress state.')
    steps = state.get('milestones', state.get('steps', {}))
    if not isinstance(steps, dict) or any(not isinstance(step, dict) for step in steps.values()):
        raise LocalError('Malformed three-loop milestone progress.')
    passed = sum(step.get('status') == 'accepted' for step in steps.values())
    failed = sum(step.get('status') == 'escalated' for step in steps.values())
    values = {'planned': planned, 'completed': passed + failed, 'passed': passed, 'failed': failed,
              'not_run': max(0, planned - passed - failed),
              'memory_store': state.get('memory', {}).get('store')}
    current = next((key for key, step in steps.items() if step.get('active_attempt') or step.get('status') == 'running'), None)
    if current is None and steps:
        current = next(reversed(steps))
    if current is not None:
        values['milestone'] = current
    return values


def validate_layout(cfg):
    policy = cfg['workflow']['three_loop']
    project = Path(policy['project_config']).resolve()
    run = Path(policy['run_dir']).resolve()
    candidate = Path(cfg['dev_root']).resolve()
    if candidate != run / 'workspace':
        raise LocalError('Three-loop dev_root must equal workflow.three_loop.run_dir/workspace.')
    controller = Path(__file__).resolve().parents[2]
    if run == Path.home() or run == Path('/') or run.is_relative_to(controller):
        raise LocalError('Run directory must be disposable and outside the controller checkout.')
    project_cfg = config.load(project)
    for protected in (project.parent, project_cfg.tests, project_cfg.spec):
        if run == protected or run.is_relative_to(protected) or protected.is_relative_to(run):
            raise LocalError('Three-loop run and frozen project inputs must be disjoint.')
    for p in [Path(policy['run_dir']), Path(cfg['dev_root'])]:
        if p.is_symlink():
            raise LocalError('Symlinked three-loop workspace/run is refused.')
    return project_cfg, run


def run_managed(cfg):
    w = cfg['workflow']
    if not all(w.get(k) for k in ('workspace_approved', 'allow_verification_code', 'allow_agent_edits')):
        raise LocalError('Three-loop requires workspace, agent edits and verifier execution approval in configuration.')
    project, run_dir = validate_layout(cfg)
    from .engine import run_project
    from llmstack.workflows.runner import ManagedServices
    policy = w['three_loop']
    limits = {key: policy[key] for key in ('max_run_seconds', 'max_native_calls', 'max_total_tokens', 'max_attempts')}
    run_id = run_dir.name
    planned = len(spec.load(project))
    summary = None
    with operation(cfg, 'loop'):
        services = ManagedServices(cfg)
        budget_active = False
        def observe(event=None, data=None, **extra):
            # Engine events are richer than the public gateway progress contract.
            data = {**(data or {}), **extra}
            if isinstance(event, dict):
                data = {**event, **data}
            counters = json.loads((run_dir / 'native-budget.json').read_text())
            phase = data.get('phase')
            if not phase and data.get('role'):
                phase = ('L1/' if data['role'] in ('build', 'repair') else 'L3/') + str(data['role'])
            if not phase and event in ('verification', 'attempt_verified', 'strategy_changed'):
                phase = 'L2/' + event
            values = {'suite': 'loop', 'run_id': run_id, 'stage': 'running',
                      **_progress(run_dir, planned),
                      'phase': str(phase or data.get('event') or event or 'running')[:200],
                      'native_calls': counters['native_calls'], 'input_tokens': counters['input_tokens'],
                      'output_tokens': counters['output_tokens']}
            for key in ('milestone', 'memory_store', 'stop_reason'):
                if data.get(key) is not None:
                    values[key] = str(data[key])[:1024]
            if type(data.get('attempt')) is int:
                values['attempt'] = data['attempt']
            report_evaluation(cfg, **values)
        try:
            native_budget.initialize(cfg)
            budget_active = True
            # A pending reservation must refuse resume before even a probe can
            # submit native work; required probes share the active run budget.
            services.check_before_attempt(require_tools=True)
            native = attach(cfg)
            write_json(run_dir / 'runtime.json', {
                'workflow_engine': 'three_loop', 'model': cfg['active_model'],
                'session_id': cfg['_expected_session_id'], 'config_sha256': cfg['_config_sha256'],
                'context_tokens': cfg['context_tokens'], 'output_tokens': cfg['output_tokens'],
                'resources': cfg['resources'], 'native_identity': native.get('host_backend_identity') or (
                    {'pid': native.get('backend_pid'), 'create_time': native.get('backend_create_time')}
                    if native.get('backend_ownership') == 'external' and native.get('backend_pid') else None),
                'tools': cfg['claude_tools'], 'learning_transport': 'managed gateway text calls',
                'coding_transport': 'restricted Claude CLI through managed gateway',
                'cloud_fallback': False, 'project_config': str(project.path), 'limits': limits})
            counters = json.loads((run_dir / 'native-budget.json').read_text())
            report_evaluation(cfg, suite='loop', run_id=run_id, stage='started',
                              **_progress(run_dir, planned), phase='preflight',
                              **{key: counters[key] for key in ('native_calls', 'input_tokens', 'output_tokens')})
            summary = run_project(project.path, run_dir, ManagedRoleExecutor(cfg),
                                  limits=limits, observer=observe)
            complete = summary.get('status') == 'completed'
            progress = _progress(run_dir, planned, summary=summary)
            counters = json.loads((run_dir / 'native-budget.json').read_text())
            report_evaluation(cfg, suite='loop', run_id=run_id,
                              **progress,
                              **{key: counters[key] for key in ('native_calls', 'input_tokens', 'output_tokens')},
                              stage='completed' if complete else 'failed',
                              phase='completed' if complete else 'stopped',
                              stop_reason=str(summary.get('reason') or summary.get('note') or '')[:1024],
                              result_path=str(run_dir))
        finally:
            try:
                if budget_active:
                    native_budget.deactivate(cfg)
            finally:
                services.stop()
    print(json.dumps(summary, indent=2))
    if w.get('stop_server_on_complete'):
        try:
            session_request(cfg, '/control/stop', {}, timeout=10)
        except LocalError:
            pass  # Match the original runner's best-effort managed detach policy.
    return 0 if summary.get('status') == 'completed' else 2
