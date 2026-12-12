"""Three-loop wiring uses temporary configs and a gateway with no native backend."""
import contextlib
import copy
import io
import json
import sys
import threading
import types
import urllib.error
import urllib.request

import pytest
from rich.console import Console

from llmstack import cli, managed_config, managed_control
from llmstack.m4.common import LocalError
from llmstack.m4.gateway import Engine, build_server
from llmstack.managed_state import SessionState, runtime_configuration
from llmstack.tools.dflash_dashboard import ManagedMonitor
from llmstack.workflows import runner
from llmstack.workflows.resources import policy16


def raw_config(tmp_path):
    raw = managed_config.default_config(tmp_path / 'lab', tmp_path / 'llama')
    raw['resources'] = policy16()
    raw['workflow'] = {
        'startup': 'serve', 'engine': 'three_loop', 'workspace_approved': True,
        'allow_verification_code': True, 'allow_agent_edits': True,
        'three_loop': {'project_config': 'oracle/project.json', 'run_dir': 'run',
                       'max_run_seconds': 7200, 'max_native_calls': 200,
                       'max_total_tokens': 2000000, 'max_attempts': 4},
    }
    raw['dev_root'] = 'run/workspace'
    return raw


@pytest.fixture
def configured(tmp_path):
    path = tmp_path / 'llmstack_config.json'
    managed_config.write_config(path, raw_config(tmp_path))
    return managed_config.load_config(path)


def test_three_loop_paths_are_normalized_without_creating_workspace(tmp_path):
    raw = raw_config(tmp_path)
    before = copy.deepcopy(raw)
    cfg = managed_config.normalize(raw, tmp_path / 'llmstack_config.json')
    assert cfg['workflow']['three_loop']['project_config'] == str(tmp_path / 'oracle/project.json')
    assert cfg['workflow']['three_loop']['run_dir'] == str(tmp_path / 'run')
    assert cfg['dev_root'] == str(tmp_path / 'run/workspace')
    assert cfg['claude_tools'] == ['Read', 'Edit', 'Write', 'Glob']
    assert raw == before
    assert not (tmp_path / 'run').exists()


@pytest.mark.parametrize('mode', ['plan', 'continuous', 'watch', 'supervised'])
def test_legacy_engine_and_task_source_modes_remain_available(tmp_path, mode):
    raw = raw_config(tmp_path)
    raw['workflow'].pop('engine')
    raw['workflow'].pop('three_loop')
    raw['loop_mode'] = mode
    cfg = managed_config.normalize(raw, tmp_path / 'llmstack_config.json')
    assert cfg['workflow']['engine'] == 'supervisor'
    assert cfg['loop_mode'] == mode
    assert 'three_loop' not in cfg['workflow']
    assert 'engine' not in raw['workflow']


@pytest.mark.parametrize('engine', [None, [], 'unknown', True])
def test_unknown_engine_fails_closed(tmp_path, engine):
    raw = raw_config(tmp_path)
    raw['workflow']['engine'] = engine
    with pytest.raises(LocalError, match='workflow.engine'):
        managed_config.normalize(raw, tmp_path / 'llmstack_config.json')


@pytest.mark.parametrize('key', ['project_config', 'run_dir', 'max_run_seconds',
                                'max_native_calls', 'max_total_tokens', 'max_attempts'])
def test_every_three_loop_field_requires_explicit_configuration(tmp_path, key):
    raw = raw_config(tmp_path)
    raw['workflow']['three_loop'].pop(key)
    with pytest.raises(LocalError, match='requires explicit'):
        managed_config.normalize(raw, tmp_path / 'llmstack_config.json')


@pytest.mark.parametrize('policy', [None, [], {}, {'max_cost_usd': 5}])
def test_three_loop_policy_has_strict_schema(tmp_path, policy):
    raw = raw_config(tmp_path)
    raw['workflow']['three_loop'] = policy
    with pytest.raises(LocalError, match='workflow.three_loop'):
        managed_config.normalize(raw, tmp_path / 'llmstack_config.json')


@pytest.mark.parametrize('key,value', [
    ('project_config', ''), ('run_dir', None),
    ('max_run_seconds', 0), ('max_run_seconds', True), ('max_run_seconds', 1.5), ('max_run_seconds', float('nan')),
    ('max_run_seconds', float('inf')), ('max_run_seconds', 86401),
    ('max_native_calls', True), ('max_native_calls', 1.5), ('max_native_calls', 10001),
    ('max_total_tokens', 0), ('max_total_tokens', '200'), ('max_total_tokens', 100000001),
    ('max_attempts', 0), ('max_attempts', 9), ('max_attempts', True), ('max_attempts', 8.0),
])
def test_three_loop_budget_and_paths_are_bounded(tmp_path, key, value):
    raw = raw_config(tmp_path)
    raw['workflow']['three_loop'][key] = value
    with pytest.raises(LocalError, match=key):
        managed_config.normalize(raw, tmp_path / 'llmstack_config.json')


@pytest.mark.parametrize('attempts', [1, 4, 6, 8])
def test_explicit_attempt_limit_boundaries_are_allowed(tmp_path, attempts):
    raw = raw_config(tmp_path)
    raw['workflow']['three_loop']['max_attempts'] = attempts
    cfg = managed_config.normalize(raw, tmp_path / 'llmstack_config.json')
    assert cfg['workflow']['three_loop']['max_attempts'] == attempts


def test_supervisor_cannot_silently_ignore_three_loop_policy(tmp_path):
    raw = raw_config(tmp_path)
    raw['workflow']['engine'] = 'supervisor'
    with pytest.raises(LocalError, match='only valid'):
        managed_config.normalize(raw, tmp_path / 'llmstack_config.json')


@pytest.mark.parametrize('mode', ['continuous', 'watch', 'supervised'])
def test_three_loop_rejects_legacy_task_source_modes(tmp_path, mode):
    raw = raw_config(tmp_path)
    raw['loop_mode'] = mode
    with pytest.raises(LocalError, match='ordered milestones'):
        managed_config.normalize(raw, tmp_path / 'llmstack_config.json')


def test_loop_dispatches_once_without_starting_nested_supervisor(configured, monkeypatch):
    calls = []
    module = types.SimpleNamespace(run_managed=lambda cfg: calls.append(cfg) or 17)
    monkeypatch.setitem(sys.modules, 'llmstack.three_loop.runner', module)
    monkeypatch.setattr(runner, 'WorkflowSupervisor', lambda *a, **kw: pytest.fail('Nested Supervisor'))
    monkeypatch.setattr(runner, 'operation', lambda *a, **kw: pytest.fail('Nested operation'))
    # A new three-loop run creates its own confined workspace after its layout checks.
    assert runner.run_loop(configured) == 17
    assert calls == [configured]


@pytest.mark.parametrize('approval', ['restored', 'workspace_approved', 'allow_verification_code'])
def test_shared_approvals_precede_three_loop_dispatch(configured, monkeypatch, approval):
    configured['workflow'][approval] = False
    module = types.SimpleNamespace(run_managed=lambda cfg: pytest.fail('Unapproved dispatch'))
    monkeypatch.setitem(sys.modules, 'llmstack.three_loop.runner', module)
    with pytest.raises(LocalError):
        runner.run_loop(configured)


def test_legacy_loop_keeps_original_operation_boundary(configured, monkeypatch):
    from pathlib import Path
    configured['workflow']['engine'] = 'supervisor'
    configured['workflow'].pop('three_loop')
    Path(configured['dev_root']).mkdir(parents=True)
    monkeypatch.setitem(sys.modules, 'llmstack.three_loop.runner',
                        types.SimpleNamespace(run_managed=lambda cfg: pytest.fail('Wrong runner')))

    @contextlib.contextmanager
    def original_operation(cfg, kind):
        assert cfg is configured and kind == 'loop'
        raise RuntimeError('original operation reached')
        yield

    monkeypatch.setattr(runner, 'operation', original_operation)
    with pytest.raises(RuntimeError, match='original operation reached'):
        runner.run_loop(configured)


def test_managed_command_routes_arguments_to_three_loop_commands(configured, monkeypatch):
    calls = []
    monkeypatch.setitem(sys.modules, 'llmstack.three_loop.commands', types.SimpleNamespace(
        dispatch=lambda cfg, extra: calls.append((cfg, extra)) or 7))
    assert managed_control.dispatch(configured, 'three-loop', ['status']) == 7
    assert calls == [(configured, ['status'])]


def test_public_cli_accepts_three_loop_command(configured, monkeypatch):
    calls = []
    monkeypatch.setattr(cli, 'load_config', lambda: configured)
    monkeypatch.setattr(managed_control, 'dispatch',
                        lambda cfg, command, extra: calls.append((cfg, command, extra)) or 8)
    assert cli.main(['three-loop', 'check']) == 8
    assert calls == [(configured, 'three-loop', ['check'])]


def test_legacy_pacman_plan_cannot_inherit_three_loop_engine(configured, monkeypatch):
    from llmstack.workflows import commands, stale
    monkeypatch.setattr(stale, 'ensure_ports_clear_for_configuration', lambda cfg: None)
    assert commands.dispatch_workflow(configured, ['pacman', '--mode', 'direct',
                                                  '--allow-verification-code', '--apply']) == 0
    updated = managed_config.load_config(configured['_path'])
    assert updated['workflow']['engine'] == 'supervisor'
    assert 'three_loop' not in updated['workflow']
    assert updated['configuration_profiles']['previous']['snapshot']['workflow']['engine'] == 'three_loop'


def progress(**changes):
    return dict({'suite': 'loop', 'run_id': 'wordfreq-fixture', 'stage': 'running',
                 'completed': 1, 'planned': 3, 'passed': 1, 'failed': 0,
                 'phase': 'L3', 'milestone': 'M1', 'memory_store': 'store-001.md',
                 'stop_reason': None, 'native_calls': 4, 'input_tokens': 120,
                 'output_tokens': 30}, **changes)


@pytest.fixture
def telemetry_gateway(configured):
    def forbidden(*args, **kwargs):
        pytest.fail('Telemetry must never count tokens or call a native model')
    configured['_session_id'] = 'three-loop-fixture'
    state = SessionState(configured, configured['_session_id'])
    configured['_telemetry'] = state
    configured['gateway_port'] = 0
    engine = Engine(configured, configured['active_model'], 'x' * 64,
                    requester=forbidden, counter=forbidden)
    engine.activity = {'kind': 'loop', 'id': 'loop-owned'}
    server = build_server(engine)
    thread = threading.Thread(target=server.serve_forever, kwargs={'poll_interval': .01}, daemon=True)
    thread.start()
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def post(body):
        request = urllib.request.Request(
            'http://127.0.0.1:%s/control/evaluation' % server.server_address[1],
            data=json.dumps(body).encode(), headers={'Content-Type': 'application/json',
            'Authorization': 'Bearer ' + 'x' * 64, 'X-Kowalski-Session': engine.session_id})
        try:
            with opener.open(request, timeout=5) as response:
                return response.status, json.load(response)
        except urllib.error.HTTPError as error:
            return error.code, json.load(error)

    try:
        yield post, state, engine
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)


def test_three_loop_progress_reaches_session_without_native_calls(telemetry_gateway):
    post, state, _ = telemetry_gateway
    assert post(progress())[0] == 200
    assert state.snapshot()['evaluation'] == progress()
    assert state.snapshot()['requests']['completed'] == 0
    assert post({'suite': 'loop', 'run_id': 'wordfreq-fixture', 'stage': 'running',
                 'phase': 'L1', 'milestone': 'M2', 'native_calls': 5})[0] == 200
    recorded = state.snapshot()['evaluation']
    assert recorded['phase'] == 'L1' and recorded['milestone'] == 'M2'
    assert recorded['memory_store'] == 'store-001.md' and recorded['input_tokens'] == 120


@pytest.mark.parametrize('key,value', [
    ('native_calls', True), ('input_tokens', -1), ('output_tokens', 1.5),
    ('native_calls', '4'), ('input_tokens', None), ('phase', 3),
    ('memory_store', []), ('stop_reason', 'x' * 1025), ('stage', 'L3'),
    ('unknown', 'extra'),
])
def test_invalid_three_loop_progress_is_not_recorded(telemetry_gateway, key, value):
    post, state, _ = telemetry_gateway
    assert post(progress(**{key: value}))[0] == 400
    assert state.snapshot()['evaluation'] is None


@pytest.mark.parametrize('key', ['native_calls', 'input_tokens', 'output_tokens'])
def test_native_usage_is_monotonic_within_run_but_resets_for_new_run(telemetry_gateway, key):
    post, state, _ = telemetry_gateway
    assert post(progress())[0] == 200
    assert post(progress(**{key: 0}))[0] == 400
    assert state.snapshot()['evaluation'][key] == progress()[key]
    assert post(progress(run_id='next-run', **{key: 0}))[0] == 200


def test_progress_cannot_escape_operation_ownership(telemetry_gateway):
    post, state, engine = telemetry_gateway
    engine.activity = {'id': 'other', 'kind': 'reasoning'}
    assert post(progress())[0] == 409
    engine.activity = None
    assert post(progress())[0] == 409
    assert state.snapshot()['evaluation'] is None


def test_dashboard_uses_immutable_three_loop_policy_and_preserves_existing_rows(configured):
    evidence = runtime_configuration(configured)
    configured['workflow']['three_loop']['max_native_calls'] = 999
    assert evidence['three_loop_policy']['max_native_calls'] == 200
    state = {'phase': 'ready', 'session': dict(evidence, model='fixture', backend='omlx', execution_mode='mixed',
             evaluation=progress(stop_reason='milestone accepted')), 'requests': []}
    output = io.StringIO()
    console = Console(file=output, width=210, height=75, color_system=None, force_terminal=False)
    console.print(ManagedMonitor(configured['_path']).render(state, width=210, height=75))
    text = output.getvalue()
    for value in ('three_loop / L3', 'M1', 'store-001.md', '4 / 200', '120 / 30',
                  '150 / 2000000', '4 / 7200', 'milestone accepted', 'Pass / fail', 'Task',
                  'Ordered milestones; L2 owns retries'):
        assert value in text
    assert '4 / 999' not in text


def test_legacy_runtime_evidence_has_no_three_loop_budget(configured):
    configured['workflow']['engine'] = 'supervisor'
    configured['workflow'].pop('three_loop')
    evidence = runtime_configuration(configured)
    assert evidence['workflow_engine'] == 'supervisor'
    assert evidence['three_loop_policy'] == {}
