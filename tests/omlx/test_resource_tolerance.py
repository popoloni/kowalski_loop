"""Process tolerance is explicit and never relaxes aggregate/MLX limits."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from llmstack.m4.common import LocalError
from llmstack.managed_config import default_config, load_config, write_config
from llmstack.workflows import resources


@pytest.mark.parametrize(('nominal', 'percent', 'expected'), [
    (10, 0, 10), (10, 5, 10.5), (10, 10, 11), (50, 10, 55),
])
def test_effective_native_limit_is_a_fixed_explicit_percentage(nominal, percent, expected):
    policy = dict(resources.policy16(), native_limit_gib=nominal, native_limit_tolerance_percent=percent)
    before = copy.deepcopy(policy)
    assert resources.effective_native_limit_gib(policy) == expected
    assert policy == before


@pytest.mark.parametrize('invalid', [-1, 10.01, True, False, '10', None, float('nan'), float('inf')])
def test_invalid_tolerances_are_rejected_even_without_config_loader(invalid):
    with pytest.raises(LocalError, match='native_limit_tolerance_percent'):
        resources.effective_native_limit_gib(dict(resources.policy16(), native_limit_tolerance_percent=invalid))


def test_legacy_profiles_keep_zero_tolerance_and_all_existing_limits():
    small, large = resources.policy16(), resources.policy64()
    assert 'native_limit_tolerance_percent' not in small
    assert 'native_limit_tolerance_percent' not in large
    assert resources.effective_native_limit_gib(small) == small['native_limit_gib'] == 10
    assert resources.effective_native_limit_gib(large) == large['native_limit_gib'] == 50
    assert (small['target_ram_gib'], small['os_reserve_gib'], small['mlx_memory_gib']) == (16, 4, 9)
    assert (large['target_ram_gib'], large['os_reserve_gib'], large['mlx_memory_gib']) == (64, 8, 46)


@pytest.mark.parametrize('tolerance', [0, 5, 10])
def test_config_accepts_explicit_bounded_tolerance_without_rewriting_file(tmp_path, tolerance):
    raw = default_config(tmp_path / 'lab', tmp_path / 'llama')
    raw['resources'] = dict(resources.policy16(), native_limit_tolerance_percent=tolerance)
    path = tmp_path / 'llmstack_config.json'
    write_config(path, raw)
    before = path.read_bytes()
    cfg = load_config(path)
    assert cfg['resources']['native_limit_tolerance_percent'] == tolerance
    assert path.read_bytes() == before


@pytest.mark.parametrize('tolerance', [-.01, 10.01, True, '10', None])
def test_config_rejects_invalid_explicit_tolerance(tmp_path, tolerance):
    raw = default_config(tmp_path / 'lab', tmp_path / 'llama')
    raw['resources'] = dict(resources.policy16(), native_limit_tolerance_percent=tolerance)
    path = tmp_path / 'llmstack_config.json'
    # Simulate a manually edited invalid file; write_config validates eagerly.
    path.write_text(json.dumps(raw))
    with pytest.raises(LocalError, match='native_limit_tolerance_percent'):
        load_config(path)


def test_legacy_config_preserves_absence_and_uses_zero_without_persisting_it(tmp_path):
    raw = default_config(tmp_path / 'lab', tmp_path / 'llama')
    raw['resources'] = resources.policy16()
    path = tmp_path / 'llmstack_config.json'
    write_config(path, raw)
    cfg = load_config(path)
    assert 'native_limit_tolerance_percent' not in cfg['resources']
    assert resources.effective_native_limit_gib(cfg['resources']) == 10
    assert 'native_limit_tolerance_percent' not in json.loads(path.read_text())['resources']


def preflight_config(tmp_path, size, tolerance):
    """Sparse local file provides byte size without allocating real model data."""
    target = tmp_path / 'fixture.gguf'
    with target.open('wb') as stream:
        stream.truncate(size)
    return {'active_model': 'fixture', 'models': {'fixture': {'target': str(target), 'ownership': 'external'}},
            'resources': dict(resources.policy16(), native_limit_tolerance_percent=tolerance)}


@pytest.mark.parametrize(('tolerance', 'size', 'accepted'), [
    (0, 10 * resources.GIB, True), (0, 10 * resources.GIB + 1, False),
    (10, 11 * resources.GIB, True), (10, 11 * resources.GIB + 1, False),
])
def test_weight_preflight_uses_identical_exact_boundary(tmp_path, monkeypatch, tolerance, size, accepted):
    monkeypatch.setattr(resources, 'host_chip', lambda: 'fixture')
    cfg = preflight_config(tmp_path, size, tolerance)
    if not accepted:
        with pytest.raises(LocalError, match='Weight payload'):
            resources.preflight(cfg)
    else:
        evidence = resources.preflight(cfg)
        assert evidence['weight_payload_bytes'] == size
        assert evidence['native_limit_nominal_gib'] == 10
        assert evidence['native_limit_effective_gib'] == resources.effective_native_limit_gib(cfg['resources'])
        assert evidence['native_limit_tolerance_percent'] == tolerance


@pytest.mark.parametrize(('target', 'host_bytes', 'simulated'), [
    (16, 64 * resources.GIB, True), (64, 64 * resources.GIB, False),
    (64, 64 * resources.GIB - 1024**2, False),
    (64, 64 * resources.GIB - 1024**2 - 1, True),
])
def test_capacity_simulation_distinguishes_physical_host_from_target(tmp_path, monkeypatch, target, host_bytes, simulated):
    calls = []
    def memory():
        calls.append(True)
        return SimpleNamespace(total=host_bytes)
    monkeypatch.setattr(resources.psutil, 'virtual_memory', memory)
    monkeypatch.setattr(resources, 'host_chip', lambda: 'fixture')
    cfg = preflight_config(tmp_path, 16, 0)
    cfg['resources']['target_ram_gib'] = target
    evidence = resources.preflight(cfg)
    assert evidence['capacity_simulation'] is simulated
    assert not evidence['m4_performance_emulated'] and not evidence['os_hard_cap']
    assert len(calls) == 1


def sampled_budget(tmp_path, monkeypatch, *, native_bytes, manager_bytes=0, tolerance=10, allocator_bytes=None):
    class Process:
        def __init__(self, pid): self.pid = pid
        def create_time(self): return float(self.pid)
        def children(self, recursive=True): return []
        def memory_info(self): return SimpleNamespace(rss={1: manager_bytes, 2: native_bytes}[self.pid])
    class Session:
        def snapshot(self):
            return {'manager_pid': 1, 'manager_create_time': 1., 'backend_pid': 2,
                    'backend_create_time': 2., 'backend_ownership': 'external'}
        def update(self, **values): self.record = values
    monkeypatch.setattr(resources.psutil, 'Process', Process)
    monkeypatch.setattr(resources.psutil, 'swap_memory', lambda: SimpleNamespace(used=0))
    monkeypatch.setattr(resources.psutil, 'virtual_memory', lambda: SimpleNamespace(total=64 * resources.GIB, available=48 * resources.GIB))
    if allocator_bytes is not None:
        (tmp_path / 'native-memory.json').write_text(json.dumps({
            'pid': 2, 'time': resources.time.time(), 'active_bytes': allocator_bytes, 'cache_bytes': 0}))
    cfg = {'state_dir': str(tmp_path), 'resources': dict(resources.policy16(), native_limit_tolerance_percent=tolerance)}
    monitor = resources.BudgetMonitor(cfg, Session())
    return monitor, cfg


@pytest.mark.parametrize(('tolerance', 'size', 'accepted'), [
    (0, 10 * resources.GIB, True), (0, 10 * resources.GIB + 1, False),
    (10, 11 * resources.GIB, True), (10, 11 * resources.GIB + 1, False),
])
def test_native_rss_uses_same_boundary_as_weight_preflight(tmp_path, monkeypatch, tolerance, size, accepted):
    monitor, cfg = sampled_budget(tmp_path, monkeypatch, native_bytes=size, tolerance=tolerance)
    before = copy.deepcopy(cfg['resources'])
    report = monitor.sample()
    assert report['capacity_accepted'] is accepted
    assert report['native_limit_nominal_gib'] == 10
    assert report['native_limit_effective_gib'] == resources.effective_native_limit_gib(before)
    assert report['native_limit_tolerance_percent'] == tolerance
    assert cfg['resources'] == before
    if not accepted:
        assert 'native RSS' in report['violation']


def test_native_tolerance_cannot_bypass_total_ram_and_fixed_reserve(tmp_path, monkeypatch):
    monitor, cfg = sampled_budget(tmp_path, monkeypatch, native_bytes=11 * resources.GIB,
                                  manager_bytes=resources.GIB + 1)
    report = monitor.sample()
    assert not report['capacity_accepted']
    assert 'fixed OS reserve exceeds target RAM' in report['violation']
    assert 'native RSS' not in report['violation']
    assert report['target_ram_gib'] == 16 and report['os_reserve_gib'] == 4
    assert cfg['resources']['mlx_memory_gib'] == 9


def test_tolerance_does_not_raise_mlx_allocation_limit(tmp_path, monkeypatch):
    monitor, cfg = sampled_budget(tmp_path, monkeypatch, native_bytes=10 * resources.GIB,
                                  allocator_bytes=9 * resources.GIB + 1)
    report = monitor.sample()
    assert 'MLX live/cache allocation' in report['violation']
    assert not report['capacity_accepted']
    assert cfg['resources']['mlx_memory_gib'] == 9


def test_repeated_process_breaches_never_auto_increase_the_limit(tmp_path, monkeypatch):
    monitor, cfg = sampled_budget(tmp_path, monkeypatch, native_bytes=11 * resources.GIB + 1)
    for _ in range(3):
        report = monitor.sample()
        assert not report['capacity_accepted']
        assert report['native_limit_effective_gib'] == 11
    assert cfg['resources']['native_limit_gib'] == 10
    assert cfg['resources']['native_limit_tolerance_percent'] == 10
