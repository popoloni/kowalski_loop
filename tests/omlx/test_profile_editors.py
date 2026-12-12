"""Existing editors share full rollback; all configuration and transports are fixtures."""
import copy
import json

import pytest

from llmstack.managed_config import default_config, load_config, write_config
from llmstack.managed_state import SessionState
from llmstack.m4.gateway import Engine
from llmstack.profiles import back_profile, save_profile, show_profile, snapshot, use_profile
from llmstack.tools.configure_omlx import configure
from llmstack.tools.set_context_budget import update
from llmstack.direct.commands import configure as configure_direct
from llmstack.workflows.commands import dispatch_workflow
from llmstack.workflows.resources import policy64


@pytest.fixture
def config_file(tmp_path, monkeypatch):
    path = tmp_path / 'llmstack_config.json'
    raw = default_config(lab=tmp_path / 'models')
    raw['resources'] = policy64()
    raw['session'].update(context_tokens=8192, output_tokens=2048)
    raw['claude']['compaction'] = 'disabled'
    write_config(path, raw)
    # These tests exercise configuration transactions, not host port discovery.
    monkeypatch.setattr('llmstack.workflows.stale.ensure_ports_clear_for_configuration', lambda cfg: None)
    return path


def read(path):
    return json.loads(path.read_text())


def test_prepare_both_omlx_profiles_then_restore_exact_original(config_file):
    original = read(config_file)
    save_profile(config_file, 'original')
    saved_bytes = config_file.read_bytes()
    preview = configure(config_file, profile='local-64g', no_auth=True)
    assert preview['would_change_active_configuration']
    assert not preview['active_configuration_changed']
    assert config_file.read_bytes() == saved_bytes
    for capacity in ('64g', '16g'):
        report = configure(config_file, profile='local-' + capacity, no_auth=True, save_as='omlx-' + capacity)
        assert not report['applied'] and not report['active_configuration_changed']
        assert config_file.read_bytes() == saved_bytes
    for capacity in ('64g', '16g'):
        configure(config_file, profile='local-' + capacity, no_auth=True, save_as='omlx-' + capacity, apply=True)
        assert snapshot(read(config_file)) == original
    for capacity in ('64g', '16g'):
        use_profile(config_file, 'omlx-' + capacity, apply=True)
        cfg = load_config(config_file)
        assert cfg['context_profile'] == 'local-' + capacity
        assert cfg['resources']['native_limit_tolerance_percent'] == 10
        back_profile(config_file, apply=True)
        assert snapshot(read(config_file)) == original
        assert load_config(config_file)['_active_profile'] == 'original'


@pytest.mark.parametrize('editor', ['omlx', 'context', 'direct', 'workflow'])
def test_each_existing_editor_records_full_previous_configuration(config_file, editor, capsys):
    original = read(config_file)
    save_profile(config_file, 'original')
    if editor == 'omlx':
        report = configure(config_file, profile='local-64g', no_auth=True, apply=True)
        assert report['restore_command'] == 'llmstack profile back --apply'
        assert report['active_configuration_changed']
    elif editor == 'context':
        update(config_file, profile='local-64g', apply=True)
    elif editor == 'direct':
        configure_direct(config_file, apply=True)
    else:
        dispatch_workflow(load_config(config_file), ['configure', '--apply'])
    assert snapshot(read(config_file)) != original
    assert load_config(config_file)['_active_profile'] is None
    assert show_profile(config_file, 'original') == original
    back_profile(config_file, apply=True)
    assert snapshot(read(config_file)) == original


def test_existing_editor_noop_preserves_profile_and_previous(config_file):
    update(config_file, profile='local-64g', apply=True)
    save_profile(config_file, 'large')
    before = config_file.read_bytes()
    result = update(config_file, profile='local-64g', apply=True)
    assert result['status'] == 'already configured'
    assert config_file.read_bytes() == before


def test_gateway_and_session_report_started_policy_and_process_provenance(config_file):
    save_profile(config_file, 'original')
    cfg = load_config(config_file)
    state = SessionState(cfg, 'fixture-session')
    cfg['_telemetry'] = state
    cfg['_session_id'] = 'fixture-session'
    engine = Engine(cfg, cfg['active_model'], 'test-key', counter=lambda payload: 1)
    state.update(backend_pid=42, backend_create_time=123.5)
    state.event('request_rejected', submitted=False)
    row = json.loads(state.events_path.read_text().splitlines()[-1])
    assert (row['backend'], row['backend_pid'], row['backend_create_time']) == ('mlx_packed', 42, 123.5)
    status = engine.status()
    assert status['running_profile'] == 'original'
    assert status['native_api_model'] == engine.model['api_model']
    assert status['component_policy']['resources_enabled'] is True
    policy = copy.deepcopy(status['resource_policy'])
    cfg['resources']['native_limit_gib'] = 1
    assert state.snapshot()['resource_policy'] == policy


def test_switch_during_gateway_session_closes_request_gate(config_file):
    cfg = load_config(config_file)
    wire = []
    engine = Engine(cfg, cfg['active_model'], 'test-key', counter=lambda payload: 1,
                    requester=lambda *args, **kwargs: wire.append(args))
    engine.tool_gate_passed = True
    # Simulate an out-of-band edit; normal profile writes are separately locked.
    raw = read(config_file)
    raw['dashboard']['auto_start'] = not raw['dashboard']['auto_start']
    write_config(config_file, raw)
    from llmstack.m4.common import LocalError
    with pytest.raises(LocalError, match='Configuration changed'):
        engine.generate({'model': cfg['active_model'], 'messages': [{'role': 'user', 'content': 'fixture'}]})
    assert wire == [] and engine.poisoned
    assert engine.status()['phase'] == 'configuration_changed'


def test_workflow_editor_rechecks_after_preparing_backup(config_file, monkeypatch):
    from llmstack.workflows import commands
    from llmstack.m4.common import LocalError
    raw = read(config_file)
    concurrent = copy.deepcopy(raw)
    concurrent['dashboard']['auto_start'] = False
    original_copy = commands.shutil.copy2
    def edit_during_backup(source, destination):
        original_copy(source, destination)
        write_config(source, concurrent)
    monkeypatch.setattr(commands.shutil, 'copy2', edit_during_backup)
    with pytest.raises(LocalError, match='Configuration changed'):
        commands._apply(config_file, raw, raw)
    assert read(config_file) == concurrent
