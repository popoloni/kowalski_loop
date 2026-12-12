"""Synthetic ownership/accounting regressions; no listeners, clients or models run."""
from copy import deepcopy
import json
import os
from pathlib import Path
from types import SimpleNamespace

import psutil
import pytest

from llmstack import omlx, omlx_runtime
from llmstack.managed_config import default_config, load_config, write_config
from llmstack.m4 import session
from llmstack.m4.common import LocalError
from llmstack.workflows import resources, stale


@pytest.fixture
def cfg(tmp_path):
    target = tmp_path / 'fixture-model'
    target.mkdir()
    (target / 'config.json').write_text('{"model_type":"fixture"}')
    (target / 'tokenizer.json').write_text('{"model":{"type":"fixture"}}')
    (target / 'tokenizer_config.json').write_text('{"chat_template":"fixture"}')
    (target / 'model.safetensors').write_bytes(b'not real model weights')
    raw = default_config(lab=tmp_path / 'lab')
    raw['active_model'] = 'omlx-fixture'
    raw['models']['omlx-fixture'] = {
        'type': 'omlx', 'ownership': 'external', 'base_url': 'http://127.0.0.1:18080/v1',
        'api_model': 'fixture-model', 'target': str(target), 'auth': 'none',
        'source': 'synthetic local fixture',
    }
    raw['session'].update(state_dir=str(tmp_path / 'state'), auto_probe=False)
    raw['log_dir'] = str(tmp_path / 'logs')
    raw['dashboard']['auto_start'] = False
    path = tmp_path / 'llmstack_config.json'
    write_config(path, raw)
    return dict(load_config(path), _session_id='synthetic-external-session')


class Telemetry:
    def __init__(self, **values):
        self.values = values
        self.events = []

    def update(self, **values):
        self.values.update(values)

    def snapshot(self):
        return deepcopy(self.values)

    def event(self, event, **values):
        self.events.append((event, values))


class Process:
    def __init__(self, pid, *, born=10.0, rss=1, children=(), uid=None, port=18080, ip='127.0.0.1', command=()):
        self.pid, self.born, self.rss = pid, born, rss
        self.members, self.uid = list(children), os.getuid() if uid is None else uid
        self.port, self.ip, self.command = port, ip, list(command)

    def create_time(self): return self.born
    def memory_info(self): return SimpleNamespace(rss=self.rss)
    def children(self, recursive=False): return list(self.members)
    def uids(self): return SimpleNamespace(real=self.uid)
    def is_running(self): return True
    def status(self): return psutil.STATUS_RUNNING
    def cmdline(self): return list(self.command)
    def net_connections(self, kind='tcp'):
        return [SimpleNamespace(status=psutil.CONN_LISTEN, laddr=SimpleNamespace(ip=self.ip, port=self.port))]
    def terminate(self): pytest.fail('an external process must never be terminated')
    def kill(self): pytest.fail('an external process must never be killed')


def test_preflight_reads_metadata_without_http_processes_or_weight_load(cfg, monkeypatch):
    def forbidden(*args, **kwargs):
        pytest.fail('preflight must not contact HTTP, instantiate a client, or spawn a process')
    monkeypatch.setattr(omlx, 'OMLXClient', forbidden)
    monkeypatch.setattr(session, 'request_json', forbidden)
    monkeypatch.setattr(session.subprocess, 'Popen', forbidden)
    monkeypatch.setattr(session.subprocess, 'run', forbidden)
    original = Path.open
    weights = Path(cfg['models'][cfg['active_model']]['target']) / 'model.safetensors'
    def guarded(path, *args, **kwargs):
        assert path != weights, 'preflight must not read checkpoint weights'
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', guarded)
    assert session.serve(cfg, preflight_only=True) == 0
    report = json.loads((Path(cfg['state_dir']) / 'omlx-fixture-preflight.json').read_text())
    assert report['ownership'] == 'external' and report['command'] == []
    assert report['live_contract_verified'] is False
    assert report['assets']['asset_fingerprint_sha256']
    assert not (Path(cfg['state_dir']) / 'session.json').exists()


@pytest.mark.parametrize('outcome', ['shutdown', 'listener-lost', 'settings-rejected', 'stop-in-flight'])
def test_external_attachment_never_spawns_or_terminates_native(cfg, monkeypatch, outcome):
    checks, threads, engines, servers = [], [], [], []
    identity = {'pid': 7001, 'create_time': 10.0}
    telemetry = Telemetry()
    class Client:
        def __init__(self, model, **kwargs):
            assert model['ownership'] == 'external'
        def check_contract(self): checks.append('contract'); return {'token_count_contract': 'tokenize-v1'}
        def check_server_tools(self): checks.append('tools'); return {'server_tools_disabled': True}
        def check_model(self):
            checks.append('model')
            return {'id': 'fixture-model', 'max_model_len': 32768}
        def check_server_settings(self):
            checks.append('settings')
            if outcome == 'settings-rejected':
                raise LocalError('synthetic settings rejected')
            return {'settings_fingerprint_sha256': 'a' * 64, 'tool_result_truncation_disabled': True,
                    'distributed': False, 'specprefill_enabled': False}
    class Engine:
        def __init__(self, *args):
            self.poisoned = False
            self.tool_gate_passed = False
            self.in_flight = outcome == 'stop-in-flight'
            self.stop_callback = None
            engines.append(self)
        def worker_failed(self, reason):
            self.poisoned = True
            telemetry.update(phase='failed', last_error=reason)
        def probe(self, **kwargs): pytest.fail('no model probe is enabled in this fixture')
    class Event:
        stopped = False
        def set(self): self.stopped = True
        def wait(self, seconds): return self.stopped
    class Thread:
        def __init__(self, target, **kwargs): self.target = target
        def start(self): threads.append(self.target)
    class Server:
        closed = False
        stopped = False
        def __init__(self, engine):
            self.engine = engine
            servers.append(self)
        def shutdown(self): self.stopped = True
        def server_close(self): self.closed = True
        def serve_forever(self, **kwargs):
            if outcome == 'listener-lost':
                next(target for target in threads if target.__name__ == 'watch')()
            else:
                self.engine.stop_callback()
    def forbidden(*args, **kwargs): pytest.fail('external attachment must not spawn or terminate any native process')
    def assert_listener(*args, **kwargs):
        if outcome == 'listener-lost': raise LocalError('synthetic listener identity changed', 503)
    monkeypatch.setattr(omlx, 'OMLXClient', Client)
    monkeypatch.setattr(omlx_runtime, 'listener_identity', lambda model: dict(identity))
    monkeypatch.setattr(omlx_runtime, 'assert_listener', assert_listener)
    monkeypatch.setattr(session, 'Engine', Engine)
    monkeypatch.setattr(session, 'build_server', Server)
    monkeypatch.setattr(session.threading, 'Event', Event)
    monkeypatch.setattr(session.threading, 'Thread', Thread)
    monkeypatch.setattr(session.subprocess, 'Popen', forbidden)
    monkeypatch.setattr(session, 'stop_owned_process', forbidden)
    monkeypatch.setattr(session, 'request_json', forbidden)
    provenance = {'ownership': 'external', 'command': [], 'base_url': cfg['models'][cfg['active_model']]['base_url']}
    if outcome == 'settings-rejected':
        with pytest.raises(LocalError, match='synthetic settings rejected'):
            session._run_owned(cfg, cfg['active_model'], provenance, telemetry)
        assert not engines and not servers
        assert telemetry.values['phase'] == 'failed'
    else:
        result = session._run_owned(cfg, cfg['active_model'], provenance, telemetry)
        failed = outcome in ('listener-lost', 'stop-in-flight')
        assert result == (1 if failed else 0)
        assert servers[0].closed and servers[0].stopped
        assert telemetry.values['backend_ownership'] == 'external'
        assert telemetry.values['backend_pid'] == identity['pid']
        assert cfg['_external_backend_identity'] == identity
        assert telemetry.values['phase'] == ('failed' if failed else 'stopped')
        if outcome == 'stop-in-flight':
            assert telemetry.values['generation_state_uncertain'] is True
    assert 'contract' in checks and 'tools' in checks and 'settings' in checks
    assert any(event == 'session_end' for event, _ in telemetry.events)


@pytest.mark.parametrize('record_ownership', ['external', None])
def test_stale_cleanup_never_adopts_external_native_even_with_matching_command(cfg, monkeypatch, record_ownership):
    model = cfg['models'][cfg['active_model']]
    process = Process(7001, command=['omlx', '--model', model['target'], '--port', str(cfg['backend_port'])])
    record = {'config_path': cfg['_path'], 'session_id': 'old', 'manager_pid': 99999,
              'manager_create_time': 1.0, 'backend_pid': process.pid,
              'backend_create_time': process.born, 'backend_port': cfg['backend_port'],
              'target': model['target']}
    if record_ownership:
        record['backend_ownership'] = record_ownership
    state = Path(cfg['state_dir']); state.mkdir(parents=True)
    (state / 'session.json').write_text(json.dumps(record))
    monkeypatch.setattr(stale, '_alive', lambda pid, born: process if (pid, born) == (process.pid, process.born) else None)
    monkeypatch.setattr(stale, '_port_open', lambda port: port == cfg['backend_port'])
    monkeypatch.setattr(stale, '_terminate', lambda *a, **k: pytest.fail('external listener cannot become stale-owned'))
    report = stale.cleanup(cfg, apply=True, automatic=True)
    assert 'native' not in stale.managed_ports(cfg)
    assert not report['verified_stale_owned'] and not report['actions']
    assert report['cleanup_complete'] is True


def test_recorded_external_ownership_survives_a_later_config_change(cfg, monkeypatch):
    state = Path(cfg['state_dir']); state.mkdir(parents=True)
    target = cfg['models'][cfg['active_model']]['target']
    process = Process(7001, command=['native', '--model', target, '--port', str(cfg['backend_port'])])
    (state / 'session.json').write_text(json.dumps({
        'config_path': cfg['_path'], 'backend_ownership': 'external', 'backend_pid': process.pid,
        'backend_create_time': process.born, 'backend_port': cfg['backend_port'], 'target': target,
    }))
    cfg['active_model'] = 'bonsai-ternary'
    monkeypatch.setattr(stale, '_alive', lambda pid, born: process if pid == process.pid else None)
    monkeypatch.setattr(stale, '_port_open', lambda port: port == cfg['backend_port'])
    monkeypatch.setattr(stale, '_terminate', lambda *a, **k: pytest.fail('recorded external process cannot be killed'))
    report = stale.cleanup(cfg, apply=True)
    assert not report['actions'] and not report['verified_stale_owned']
    assert report['unknown_occupied_ports']['native'] == cfg['backend_port']


@pytest.mark.parametrize('processes', [[], [Process(7001), Process(7002)], [Process(7001, uid=os.getuid()+1)]])
def test_listener_identity_requires_one_same_user_listener(cfg, monkeypatch, processes):
    monkeypatch.setattr(omlx_runtime.psutil, 'process_iter', lambda attrs: iter(processes))
    with pytest.raises(LocalError, match='exactly one same-user'):
        omlx_runtime.listener_identity(cfg['models'][cfg['active_model']])


@pytest.mark.parametrize('mismatch', ['create-time', 'uid', 'port', 'address', 'missing'])
def test_external_identity_changes_fail_closed(cfg, monkeypatch, mismatch):
    process = Process(7001)
    if mismatch == 'create-time': process.born = 11.0
    if mismatch == 'uid': process.uid += 1
    if mismatch == 'port': process.port += 1
    if mismatch == 'address': process.ip = '0.0.0.0'
    def lookup(pid):
        if mismatch == 'missing': raise psutil.NoSuchProcess(pid)
        return process
    monkeypatch.setattr(omlx_runtime.psutil, 'Process', lookup)
    with pytest.raises(LocalError, match='identity changed'):
        omlx_runtime.assert_listener(cfg['models'][cfg['active_model']], {'pid': 7001, 'create_time': 10.0})


@pytest.mark.parametrize('state_flag', ['generation_state_uncertain', 'in_flight'])
@pytest.mark.parametrize('age_delta', [0.0, .009])
def test_uncertain_generation_blocks_reattaching_the_same_external_process(monkeypatch, state_flag, age_delta):
    previous = {'backend_ownership': 'external', 'backend_pid': 7001,
                'backend_create_time': 0.0, state_flag: True}
    original = deepcopy(previous)
    monkeypatch.setattr(omlx_runtime.psutil, 'Process',
                        lambda *args, **kwargs: pytest.fail('reattach check must not manage a process'))
    with pytest.raises(LocalError, match='Deliberately restart the external') as caught:
        omlx_runtime.assert_safe_reattach({'pid': 7001, 'create_time': age_delta}, previous)
    assert caught.value.status == 503
    assert 'does not cancel server-side generation' in str(caught.value)
    assert previous == original


@pytest.mark.parametrize('previous, identity', [
    (None, {'pid': 7001, 'create_time': 0.0}),
    ({}, {'pid': 7001, 'create_time': 0.0}),
    ({'backend_ownership': 'external', 'backend_pid': 7001, 'backend_create_time': 0.0,
      'generation_state_uncertain': False, 'in_flight': False}, {'pid': 7001, 'create_time': 0.0}),
    ({'backend_ownership': 'owned', 'backend_pid': 7001, 'backend_create_time': 0.0,
      'generation_state_uncertain': True}, {'pid': 7001, 'create_time': 0.0}),
    ({'backend_ownership': 'external', 'backend_pid': 7001, 'backend_create_time': 0.0,
      'generation_state_uncertain': True}, {'pid': 7002, 'create_time': 0.0}),
    ({'backend_ownership': 'external', 'backend_pid': 7001, 'backend_create_time': 0.0,
      'generation_state_uncertain': True}, {'pid': 7001, 'create_time': .01}),
    ({'backend_ownership': 'external', 'backend_pid': 7001, 'backend_create_time': 0.0,
      'in_flight': True}, {'pid': 7001, 'create_time': 1.0}),
])
def test_reattach_allows_clean_history_or_a_restarted_server(previous, identity):
    assert omlx_runtime.assert_safe_reattach(identity, previous) is None


def budget_fixture(cfg, monkeypatch, *, external_born=10.0):
    shared = Process(7003, rss=3 * resources.GIB)
    manager = Process(7000, rss=resources.GIB, children=[shared])
    external = Process(7001, born=external_born, rss=2 * resources.GIB, children=[shared])
    processes = {p.pid: p for p in [manager, external, shared]}
    monkeypatch.setattr(resources.psutil, 'Process', lambda pid: processes[pid])
    monkeypatch.setattr(resources.psutil, 'virtual_memory', lambda: SimpleNamespace(total=64 * resources.GIB, available=32 * resources.GIB))
    monkeypatch.setattr(resources.psutil, 'swap_memory', lambda: SimpleNamespace(used=0))
    cfg['resources'] = resources.policy64()
    telemetry = Telemetry(manager_pid=7000, manager_create_time=10.0, backend_pid=7001,
                          backend_create_time=10.0, backend_ownership='external',
                          activity={'pid': 7003, 'create_time': 10.0})
    return resources.BudgetMonitor(cfg, telemetry), telemetry


def test_external_backend_tree_is_charged_once_alongside_controller_and_activity(cfg, monkeypatch):
    budget, telemetry = budget_fixture(cfg, monkeypatch)
    result = budget.sample()
    assert result['process_count'] == 3
    assert result['workload_charge_bytes'] == 6 * resources.GIB
    assert result['native_rss_bytes'] == 2 * resources.GIB
    assert result['observation_complete'] and result['capacity_accepted']
    assert result['violation'] is None
    assert result['backend_ownership'] == 'external'
    assert 'not terminated' in result['breach_action']
    assert telemetry.values['resource_budget'] == result


def test_changed_external_pid_identity_never_counts_as_accepted_capacity(cfg, monkeypatch):
    budget, telemetry = budget_fixture(cfg, monkeypatch, external_born=11.0)
    first = budget.sample()
    assert not first['observation_complete'] and not first['capacity_accepted']
    assert any('external-backend:PID identity changed' in error for error in first['observation_errors'])
    for _ in range(budget.incomplete_grace_samples - 1):
        result = budget.sample()
    assert result['violation'] and 'incomplete' in result['violation']
    assert not result['capacity_accepted']
    assert 'not terminated' in result['breach_action']
