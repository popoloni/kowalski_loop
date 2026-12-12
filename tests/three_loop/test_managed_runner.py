"""Real managed dispatch and engine with fixture executors; no model or session."""
import contextlib
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from llmstack import managed_config
from llmstack.m4.common import LocalError
from llmstack.three_loop import commands, engine, native_budget, runner
from llmstack.workflows import runner as workflow_runner
from llmstack.workflows.resources import policy16


@pytest.fixture
def rig(tmp_path, monkeypatch):
    project = tmp_path / 'project'
    (project / 'seed').mkdir(parents=True)
    (project / 'seed' / 'score.txt').write_text('0')
    (project / 'tests').mkdir()
    (project / 'tests' / 'oracle.txt').write_text('frozen fixture oracle')
    (project / 'SPEC.md').write_text('## M1 — First\n- **AC-1** First works.\n\n## M2 — Second\n- **AC-2** Second works.\n')
    project_path = project / 'threeloop.json'
    project_path.write_text(json.dumps({'project': 'fixture', 'spec': 'SPEC.md', 'seed': 'seed',
                                       'verify': {'tests': 'tests'}, 'memory': {'enabled': False}}))
    raw = managed_config.default_config(tmp_path / 'lab', tmp_path / 'llama')
    raw['resources'] = policy16()
    raw['dev_root'] = str(tmp_path / 'run' / 'workspace')
    raw['workflow'] = {'startup': 'serve', 'engine': 'three_loop', 'workspace_approved': True,
                       'allow_agent_edits': True, 'allow_verification_code': True,
                       'three_loop': {'project_config': str(project_path), 'run_dir': str(tmp_path / 'run'),
                                      'max_run_seconds': 7200, 'max_native_calls': 200,
                                      'max_total_tokens': 2000000, 'max_attempts': 4}}
    path = tmp_path / 'llmstack_config.json'
    managed_config.write_config(path, raw)
    cfg = managed_config.load_config(path)
    fixture = SimpleNamespace(cfg=cfg, reports=[], role_calls=[], service_calls=[], operation_active=False,
                              run_dir=tmp_path / 'run', project_path=project_path)

    @contextlib.contextmanager
    def operation(config, kind):
        assert config is cfg and kind == 'loop'
        config['_expected_session_id'] = 'fixture-session'
        fixture.operation_active = True
        try:
            yield
        finally:
            fixture.operation_active = False

    class Services:
        def __init__(self, config):
            assert config is cfg

        def check_before_attempt(self, require_tools=False):
            assert require_tools
            fixture.service_calls.append('check')

        def stop(self):
            fixture.service_calls.append('stop')

    class Executor:
        def run(self, role, prompt, workspace, out, timeout_s=None):
            fixture.role_calls.append(role)
            (workspace / 'score.txt').write_text(str(len(fixture.role_calls)))
            reservation = native_budget.reserve(cfg, 2, 10)
            native_budget.settle(cfg, reservation, {'usage': {'completion_tokens': 1}})
            return {'ok': True, 'stop': 'success', 'summary': 'updated fixture score',
                    'usage': {'input_tokens': 2, 'output_tokens': 1, 'native_calls': 1}, 'duration_s': .01}

    def verifier(project_config, workspace, scope, out):
        score = int((workspace / 'score.txt').read_text())
        rows = [{'id': f'test_m{n}_works', 'milestone': f'M{n}', 'pass': score >= n,
                 'message': f'score must reach {n}', 'details': '', 'cls': 'score'}
                for n in (1, 2) if scope is None or f'M{n}' in scope]
        return {'results': rows, 'summary': {'passed': sum(row['pass'] for row in rows), 'total': len(rows)}}

    def report(config, **values):
        # The public telemetry endpoint requires these invariants; enforce them
        # across resume too, rather than replacing telemetry with an inert spy.
        assert values['passed'] + values['failed'] == values['completed']
        assert values['completed'] + values['not_run'] == values['planned']
        if fixture.reports:
            prior = fixture.reports[-1]
            for key in ('completed', 'native_calls', 'input_tokens', 'output_tokens'):
                assert values[key] >= prior[key]
        fixture.reports.append(values)

    monkeypatch.setattr(runner, 'operation', operation)
    monkeypatch.setattr(workflow_runner, 'ManagedServices', Services)
    monkeypatch.setattr(runner, 'attach', lambda cfg: {'host_backend_identity': {'pid': 42}})
    monkeypatch.setattr(runner, 'ManagedRoleExecutor', lambda cfg: Executor())
    monkeypatch.setattr(runner, 'report_evaluation', report)
    monkeypatch.setattr(engine.verify, 'run', verifier)
    return fixture


def test_real_engine_receives_only_budget_fields_and_reports_accepted_progress(rig):
    assert runner.run_managed(rig.cfg) == 0
    assert rig.role_calls == ['build', 'build']
    final = rig.reports[-1]
    assert (final['stage'], final['completed'], final['passed'], final['failed'], final['not_run']) == ('completed', 2, 2, 0, 0)
    assert (final['native_calls'], final['input_tokens'], final['output_tokens']) == (2, 4, 2)
    assert {'L1/build', 'L2/verification', 'L2/attempt_verified'} <= {row['phase'] for row in rig.reports}
    runtime = json.loads((rig.run_dir / 'runtime.json').read_text())
    assert set(runtime['limits']) == {'max_run_seconds', 'max_native_calls', 'max_total_tokens', 'max_attempts'}
    assert runtime['cloud_fallback'] is False
    assert json.loads((rig.run_dir / 'native-budget.json').read_text())['active'] is False
    assert rig.service_calls == ['check', 'stop']


def test_completed_resume_keeps_progress_and_budget_without_replaying_roles(rig):
    assert runner.run_managed(rig.cfg) == 0
    count = len(rig.reports)
    previous_budget = json.loads((rig.run_dir / 'native-budget.json').read_text())
    assert runner.run_managed(rig.cfg) == 0
    first = rig.reports[count]
    assert first['stage'] == 'started'
    assert (first['completed'], first['passed'], first['not_run']) == (2, 2, 0)
    assert first['native_calls'] == 2
    assert rig.role_calls == ['build', 'build']
    budget = json.loads((rig.run_dir / 'native-budget.json').read_text())
    assert budget['started_at'] == previous_budget['started_at']
    assert budget['native_calls'] == previous_budget['native_calls']
    assert rig.service_calls == ['check', 'stop', 'check', 'stop']


def test_optional_manager_stop_waits_for_operation_release(rig, monkeypatch):
    calls = []
    rig.cfg['workflow']['stop_server_on_complete'] = True
    def stop(cfg, path, body, timeout):
        assert not rig.operation_active
        assert rig.service_calls[-1] == 'stop'
        assert json.loads((rig.run_dir / 'native-budget.json').read_text())['active'] is False
        calls.append((path, body, timeout))
    monkeypatch.setattr(runner, 'session_request', stop)
    assert runner.run_managed(rig.cfg) == 0
    assert calls == [('/control/stop', {}, 10)]


@pytest.mark.parametrize('failure', ['attach', 'runtime_write', 'initial_report', 'engine'])
def test_setup_and_engine_failures_deactivate_budget_and_stop_services(rig, monkeypatch, failure):
    def fail(*args, **kwargs):
        raise LocalError('fixture failure')
    if failure == 'attach':
        monkeypatch.setattr(runner, 'attach', fail)
    elif failure == 'runtime_write':
        monkeypatch.setattr(runner, 'write_json', fail)
    elif failure == 'initial_report':
        monkeypatch.setattr(runner, 'report_evaluation', fail)
    else:
        monkeypatch.setattr(engine, 'run_project', fail)
    with pytest.raises(LocalError, match='fixture failure'):
        runner.run_managed(rig.cfg)
    assert json.loads((rig.run_dir / 'native-budget.json').read_text())['active'] is False
    assert rig.service_calls == ['check', 'stop']


def test_service_stop_is_guaranteed_even_when_budget_cleanup_fails(rig, monkeypatch):
    def fail(cfg):
        raise LocalError('fixture cleanup failure')
    monkeypatch.setattr(native_budget, 'deactivate', fail)
    with pytest.raises(LocalError, match='fixture cleanup failure'):
        runner.run_managed(rig.cfg)
    assert rig.service_calls[-1] == 'stop'


def test_initialize_failure_does_not_deactivate_an_unacquired_budget(rig, monkeypatch):
    def fail(cfg):
        raise LocalError('unresolved reservation', 503)
    monkeypatch.setattr(native_budget, 'initialize', fail)
    monkeypatch.setattr(native_budget, 'deactivate', lambda cfg: pytest.fail('Unacquired budget'))
    with pytest.raises(LocalError, match='unresolved reservation'):
        runner.run_managed(rig.cfg)
    assert rig.service_calls == ['stop']


def test_check_requires_verification_permission_but_status_remains_read_only(rig, monkeypatch, capsys):
    rig.cfg['workflow']['allow_verification_code'] = False
    monkeypatch.setattr(commands.verify, 'run', lambda *a, **kw: pytest.fail('Unapproved verifier'))
    with pytest.raises(LocalError, match='allow_verification_code'):
        commands.dispatch(rig.cfg, ['check'])
    assert commands.dispatch(rig.cfg, ['status']) == 0
    assert json.loads(capsys.readouterr().out)['status'] == 'not_started'
    assert not rig.run_dir.exists()


def test_check_runs_fixture_verifier_without_model_or_candidate_writes(rig, monkeypatch, capsys):
    monkeypatch.setattr(commands, 'run_managed', lambda cfg: pytest.fail('Check must not launch engine'))
    assert commands.dispatch(rig.cfg, ['check']) == 0
    report = json.loads(capsys.readouterr().out)
    assert report['model_calls'] == 0 and report['milestones'] == ['M1', 'M2']
    assert report['baseline'] == {'passed': 0, 'total': 2}
    assert not rig.run_dir.exists()


def test_run_resume_commands_preserve_explicit_resume_boundary(rig, monkeypatch):
    calls = []
    monkeypatch.setattr(commands, 'run_managed', lambda cfg: calls.append(cfg) or 0)
    with pytest.raises(LocalError, match='No saved run'):
        commands.dispatch(rig.cfg, ['resume'])
    assert commands.dispatch(rig.cfg, ['run']) == 0
    rig.run_dir.mkdir()
    (rig.run_dir / 'state.json').write_text('{}')
    with pytest.raises(LocalError, match='Run already exists'):
        commands.dispatch(rig.cfg, ['run'])
    assert commands.dispatch(rig.cfg, ['resume']) == 0
    assert calls == [rig.cfg, rig.cfg]
