"""Full profile changes and component switches use fixture configs only."""
import copy
import json

import pytest

from llmstack import managed_config, profiles
from llmstack.m4.common import LocalError
from llmstack.managed_control import dispatch
from llmstack.workflows import stale
from llmstack.workflows.resources import policy16


@pytest.fixture
def configured(tmp_path, monkeypatch):
    raw = managed_config.default_config(tmp_path / 'lab', tmp_path / 'llama')
    raw['resources'] = policy16()
    raw['headroom'] = {'enabled': True, 'executable': str(tmp_path / 'headroom'),
                       'port': 8789, 'guard_port': 8788, 'code_aware': True}
    raw['workflow'] = {'startup': 'loop', 'workspace_approved': True,
                       'allow_verification_code': True, 'allow_agent_edits': False}
    raw['claude']['compaction'] = 'disabled'
    raw['direct'] = {'enabled': False, 'task': 'pacman-mvp-v1', 'attempts_per_stage': 1,
                     'region_max_bytes': 4096, 'artifact_max_bytes': 32768,
                     'browser_timeout_seconds': 30, 'run_timeout_seconds': 600,
                     'temperature': .3, 'native_rss_limit_gib': 10, 'min_available_gib': 2,
                     'max_swap_growth_gib': .25}
    path = tmp_path / 'llmstack_config.json'
    managed_config.write_config(path, raw)
    monkeypatch.setattr(stale, 'ensure_ports_clear_for_configuration', lambda cfg: None)
    return path, raw


def alternate(raw, tmp_path):
    new = copy.deepcopy(raw)
    new['models'] = {'omlx-fixture': {'type': 'omlx', 'ownership': 'external',
                      'base_url': 'http://127.0.0.1:8000/v1', 'api_model': 'fixture',
                      'target': str(tmp_path / 'model'), 'auth': 'none'}}
    new['active_model'] = 'omlx-fixture'
    new['resources']['native_limit_tolerance_percent'] = 10
    new['hardware'] = {'ram_gb': 16, 'target_description': 'fixture'}
    new['session'].update(context_profile='local-16g', context_tokens=8192,
                          output_tokens=2048, auto_probe=False)
    new['claude']['compaction'] = 'auto'
    new['workflow'] = {'startup': 'serve', 'workspace_approved': False,
                       'allow_verification_code': False, 'allow_agent_edits': False}
    new['headroom']['enabled'] = False
    new.pop('direct')
    new['gateway_port'] = 8800
    return new


def read(path):
    return json.loads(path.read_text())


def saved_pair(path, raw):
    alternate_config = alternate(raw, path.parent)
    prepared = profiles.prepare_saved_profile(raw, 'original', raw)
    prepared = profiles.prepare_saved_profile(prepared, 'omlx-16g', alternate_config)
    managed_config.write_config(path, prepared)
    return alternate_config


def test_legacy_config_has_no_profile_metadata_until_explicit_change(configured):
    path, raw = configured
    before = path.read_bytes()
    assert profiles.list_profiles(path)['profiles'] == []
    assert profiles.show_profile(path) == raw
    assert profiles.prepare_snapshot(raw, copy.deepcopy(raw)) == raw
    assert path.read_bytes() == before


def test_save_prepared_profile_preserves_entire_active_configuration(configured):
    path, raw = configured
    other = alternate(raw, path.parent)
    proposed = profiles.prepare_saved_profile(raw, 'omlx-16g', other)
    assert profiles.snapshot(proposed) == raw
    assert proposed[profiles.KEY]['profiles']['omlx-16g'] == other
    assert proposed[profiles.KEY]['previous'] is None
    managed_config.write_config(path, proposed)
    assert profiles.show_profile(path, 'omlx-16g') == other
    assert profiles.list_profiles(path)['active_profile'] is None


def test_switch_and_back_restore_every_field_and_exact_model_registry(configured):
    path, raw = configured
    other = saved_pair(path, raw)
    before = path.read_bytes()
    report = profiles.use_profile(path, 'omlx-16g')
    assert not report['applied'] and report['changes']
    assert path.read_bytes() == before
    profiles.use_profile(path, 'omlx-16g', apply=True)
    assert profiles.snapshot(read(path)) == other
    assert set(read(path)['models']) == {'omlx-fixture'}
    assert read(path)[profiles.KEY]['previous'] == {'profile': 'original', 'snapshot': raw}
    before = path.read_bytes()
    assert not profiles.back_profile(path)['applied']
    assert path.read_bytes() == before
    profiles.back_profile(path, apply=True)
    assert profiles.snapshot(read(path)) == raw
    assert profiles.active_profile(read(path)) == 'original'
    assert set(read(path)[profiles.KEY]['profiles']) == {'original', 'omlx-16g'}
    assert read(path)[profiles.KEY]['previous']['snapshot'] == other
    profiles.back_profile(path, apply=True)
    assert profiles.snapshot(read(path)) == other


def test_noop_preserves_previous_and_named_identity(configured):
    path, raw = configured
    saved_pair(path, raw)
    profiles.use_profile(path, 'omlx-16g', apply=True)
    current = read(path)
    assert profiles.prepare_snapshot(current, profiles.snapshot(current)) == current
    profiles.use_profile(path, 'omlx-16g', apply=True)
    assert read(path) == current


def test_normalized_profile_label_cannot_claim_out_of_band_edits(configured):
    path, raw = configured
    profiles.save_profile(path, 'original')
    assert managed_config.load_config(path)['_active_profile'] == 'original'
    edited = read(path)
    edited['dashboard']['auto_start'] = False
    path.write_text(json.dumps(edited))
    assert managed_config.load_config(path)['_active_profile'] is None
    assert profiles.list_profiles(path)['active_profile'] is None


def test_save_current_and_explicit_replace(configured):
    path, raw = configured
    profiles.save_profile(path, 'baseline')
    assert profiles.active_profile(read(path)) == 'baseline'
    before = path.read_bytes()
    other = alternate(raw, path.parent)
    with pytest.raises(LocalError, match='--replace'):
        profiles.save_profile(path, 'baseline', proposed=other)
    assert path.read_bytes() == before
    profiles.save_profile(path, 'baseline', proposed=other, replace=True)
    assert profiles.snapshot(read(path)) == raw
    assert profiles.active_profile(read(path)) is None


def test_diff_shows_removed_values_and_does_not_resolve_or_load_assets(configured):
    path, raw = configured
    saved_pair(path, raw)
    diff = profiles.diff_profile(path, 'omlx-16g')
    assert {'path': '/direct', 'change': 'removed', 'before': raw['direct']} in diff
    assert any(row['path'] == '/session/auto_probe' and row['after'] is False for row in diff)
    assert any(row['path'] == '/models/omlx-fixture' and row['change'] == 'added' for row in diff)
    assert all(profiles.KEY not in row['path'] for row in diff)


@pytest.mark.parametrize('fault', ['partial', 'nested', 'invalid', 'unknown-field', 'bad-name', 'bad-active'])
def test_invalid_snapshots_and_metadata_fail_before_writing(configured, fault):
    path, raw = configured
    proposed = profiles.prepare_saved_profile(raw, 'saved', raw)
    store = proposed[profiles.KEY]
    if fault == 'partial': store['profiles']['saved'] = {'active_model': raw['active_model']}
    elif fault == 'nested': store['profiles']['saved'][profiles.KEY] = {}
    elif fault == 'invalid': store['profiles']['saved']['session']['context_tokens'] = 1
    elif fault == 'unknown-field': store['unexpected'] = True
    elif fault == 'bad-name': store['profiles']['../outside'] = store['profiles'].pop('saved')
    else: store['active'] = []
    before = path.read_bytes()
    with pytest.raises(LocalError): managed_config.write_config(path, proposed)
    assert path.read_bytes() == before


@pytest.mark.parametrize('operation', ['save', 'use', 'back', 'component', 'model'])
def test_lifecycle_lock_blocks_every_mutation(configured, operation):
    path, raw = configured
    saved_pair(path, raw)
    profiles.use_profile(path, 'omlx-16g', apply=True)
    before = path.read_bytes()
    actions = {'save': lambda: profiles.save_profile(path, 'blocked'),
               'use': lambda: profiles.use_profile(path, 'original', apply=True),
               'back': lambda: profiles.back_profile(path, apply=True),
               'component': lambda: profiles.set_component(path, 'dashboard', False, apply=True),
               'model': lambda: managed_config.select_model(path, raw['active_model'])}
    with managed_config.configuration_lock(path):
        with pytest.raises(LocalError, match='owns this configuration'):
            actions[operation]()
    assert path.read_bytes() == before


@pytest.mark.parametrize('blocked_port', [8790, 8800])
def test_both_old_and_new_ports_are_checked_before_commit(configured, monkeypatch, blocked_port):
    path, raw = configured
    saved_pair(path, raw)
    calls = []
    def check(cfg):
        calls.append(cfg['gateway_port'])
        if cfg['gateway_port'] == blocked_port:
            raise LocalError('occupied fixture port', 409)
    monkeypatch.setattr(stale, 'ensure_ports_clear_for_configuration', check)
    before = path.read_bytes()
    with pytest.raises(LocalError, match='occupied fixture'):
        profiles.use_profile(path, 'omlx-16g', apply=True)
    assert blocked_port in calls and path.read_bytes() == before


def test_failed_atomic_replace_retains_active_and_previous(configured, monkeypatch):
    path, raw = configured
    saved_pair(path, raw)
    before = path.read_bytes()
    def fail(*args): raise OSError('fixture replace failure')
    monkeypatch.setattr(managed_config.os, 'replace', fail)
    with pytest.raises(OSError, match='fixture replace failure'):
        profiles.use_profile(path, 'omlx-16g', apply=True)
    assert path.read_bytes() == before
    assert not list(path.parent.glob('.config-*'))


def test_detects_out_of_band_change_before_replace(configured, monkeypatch):
    path, raw = configured
    saved_pair(path, raw)
    external = dict(read(path), dev_root='./changed-externally')
    def check(cfg): path.write_text(json.dumps(external))
    monkeypatch.setattr(stale, 'ensure_ports_clear_for_configuration', check)
    with pytest.raises(LocalError, match='changed during preparation'):
        profiles.use_profile(path, 'omlx-16g', apply=True)
    assert read(path) == external


def test_model_use_restores_complete_profile_even_alias_missing_from_active_catalog(configured):
    path, raw = configured
    saved_pair(path, raw)
    managed_config.select_model(path, 'omlx-fixture')
    assert 'bonsai-ternary' not in read(path)['models']
    managed_config.select_model(path, 'bonsai-ternary')
    assert profiles.snapshot(read(path)) == raw


def test_model_use_rejects_ambiguous_or_unprofiled_omlx_crossing(configured):
    path, raw = configured
    other = saved_pair(path, raw)
    profiles.save_profile(path, 'another-omlx', proposed=dict(other, gateway_port=8801))
    before = path.read_bytes()
    with pytest.raises(LocalError, match='Several full profiles'):
        managed_config.select_model(path, 'omlx-fixture')
    assert path.read_bytes() == before
    raw['models'].update(other['models'])
    managed_config.write_config(path, raw)
    before = path.read_bytes()
    with pytest.raises(LocalError, match='complete saved profile'):
        managed_config.select_model(path, 'omlx-fixture')
    assert path.read_bytes() == before


def test_model_use_can_restore_unnamed_previous_snapshot(configured):
    path, raw = configured
    other = alternate(raw, path.parent)
    managed_config.write_config(path, profiles.prepare_snapshot(raw, other))
    managed_config.select_model(path, raw['active_model'])
    assert profiles.snapshot(read(path)) == raw


def test_component_change_preview_then_apply_then_exact_back(configured):
    path, raw = configured
    profiles.save_profile(path, 'original')
    before = path.read_bytes()
    report = profiles.set_component(path, 'headroom', False)
    assert not report['applied'] and path.read_bytes() == before
    profiles.set_component(path, 'headroom', False, apply=True)
    current = read(path)
    assert not current['headroom']['enabled']
    assert current['workflow'] == raw['workflow']  # direct-only loop needs no agent-edit permission
    assert current[profiles.KEY]['active'] is None
    profiles.back_profile(path, apply=True)
    assert profiles.snapshot(read(path)) == raw


@pytest.mark.parametrize('component', ['thinking', 'resources', 'probe', 'verification'])
def test_required_components_fail_without_mutating_the_config(configured, component):
    path, _ = configured
    before = path.read_bytes()
    with pytest.raises(LocalError):
        profiles.set_component(path, component, component == 'thinking', apply=True)
    assert path.read_bytes() == before


def test_loop_dependencies_are_explicit_and_no_approval_is_created(configured):
    path, raw = configured
    other = alternate(raw, path.parent)
    managed_config.write_config(path, other)
    before = path.read_bytes()
    with pytest.raises(LocalError, match='workspace_approved'):
        profiles.set_component(path, 'agent-loop', True, apply=True)
    assert path.read_bytes() == before
    other['workflow'].update(workspace_approved=True, allow_verification_code=True)
    managed_config.write_config(path, other)
    with pytest.raises(LocalError, match='probe on'):
        profiles.set_component(path, 'agent-loop', True, apply=True)
    profiles.set_component(path, 'probe', True, apply=True)
    profiles.set_component(path, 'agent-loop', True, apply=True)
    assert read(path)['workflow']['startup'] == 'loop'
    assert not read(path)['workflow']['allow_agent_edits']


def test_full_saved_profiles_cannot_bypass_loop_probe_dependency(configured):
    path, raw = configured
    invalid = copy.deepcopy(raw)
    invalid['session']['auto_probe'] = False
    before = path.read_bytes()
    with pytest.raises(LocalError, match='auto_probe=true'):
        profiles.save_profile(path, 'invalid-loop', proposed=invalid)
    assert path.read_bytes() == before


@pytest.mark.parametrize(('component', 'enabled', 'field', 'value'), [
    ('dashboard', False, ('dashboard', 'auto_start'), False),
    ('direct', True, ('direct', 'enabled'), True),
    ('agent-loop', False, ('workflow', 'startup'), 'serve'),
    ('agent-edits', True, ('workflow', 'allow_agent_edits'), True),
    ('review', True, ('review_enabled',), True),
    ('compaction', True, ('claude', 'compaction'), 'auto'),
])
def test_components_map_to_existing_effective_flags(configured, component, enabled, field, value):
    path, raw = configured
    profiles.set_component(path, component, enabled, apply=True)
    current = read(path)
    for key in field: current = current[key]
    assert current == value
    profiles.back_profile(path, apply=True)
    assert profiles.snapshot(read(path)) == raw


def test_cli_profile_and_component_commands_default_to_preview(configured, capsys):
    path, raw = configured
    saved_pair(path, raw)
    cfg = managed_config.load_config(path)
    before = path.read_bytes()
    assert dispatch(cfg, 'profile', ['use', 'omlx-16g']) == 0
    assert 'Preview only' in capsys.readouterr().out
    assert dispatch(cfg, 'component', ['set', 'dashboard', 'off']) == 0
    assert 'Preview only' in capsys.readouterr().out
    assert path.read_bytes() == before
    assert dispatch(cfg, 'component', ['list']) == 0
    report = json.loads(capsys.readouterr().out)
    assert next(item for item in report['components'] if item['name'] == 'thinking')['configurable'] is False
    assert report['mandatory']
