import json

import pytest

from llmstack.m4.common import LocalError
from llmstack.three_loop import native_budget as budget


@pytest.fixture
def cfg(tmp_path):
    return {'active_model': 'tested-local-model', 'context_tokens': 32768,
            'output_tokens': 4096, '_config_sha256': 'fixture',
            'workflow': {'engine': 'three_loop', 'three_loop': {
                'run_dir': str(tmp_path / 'run'), 'project_config': '/fixture/project.json',
                'max_run_seconds': 7200, 'max_native_calls': 2,
                'max_total_tokens': 100, 'max_attempts': 4}}}


def state(cfg):
    return json.loads(budget._path(cfg).read_text())


def test_unused_output_reservation_is_released_and_resume_preserves_usage(cfg):
    budget.initialize(cfg)
    token = budget.reserve(cfg, 20, 60)
    budget.settle(cfg, token, {'usage': {'completion_tokens': 5}})
    budget.deactivate(cfg)
    budget.initialize(cfg)
    token = budget.reserve(cfg, 10, 60)
    budget.settle(cfg, token, {'usage': {'completion_tokens': 2}})
    assert state(cfg)['input_tokens'] == 30
    assert state(cfg)['output_tokens'] == 7
    assert state(cfg)['native_calls'] == 2
    with pytest.raises(LocalError, match='native-call budget'):
        budget.reserve(cfg, 1, 1)
    assert state(cfg)['native_calls'] == 2


def test_token_admission_covers_full_next_output_before_submit(cfg):
    budget.initialize(cfg)
    with pytest.raises(LocalError, match='cannot cover'):
        budget.reserve(cfg, 41, 60)
    assert state(cfg)['native_calls'] == 0
    assert state(cfg)['pending'] is None


@pytest.mark.parametrize('settle', [False, True])
def test_uncertain_call_remains_blocked_across_restart(cfg, settle):
    budget.initialize(cfg)
    token = budget.reserve(cfg, 20, 60)
    if settle:
        budget.settle(cfg, token, uncertain=True)
        assert state(cfg)['output_tokens'] == 60
    with pytest.raises(LocalError, match='Unresolved'):
        budget.reserve(cfg, 1, 1)
    budget.deactivate(cfg)
    with pytest.raises(LocalError, match='unresolved'):
        budget.initialize(cfg)


def test_downtime_and_configuration_changes_cannot_reset_budget(cfg, monkeypatch):
    monkeypatch.setattr(budget.time, 'time', lambda: 1000)
    budget.initialize(cfg)
    monkeypatch.setattr(budget.time, 'time', lambda: 8200)
    budget.initialize(cfg)
    with pytest.raises(LocalError, match='duration budget'):
        budget.reserve(cfg, 1, 1)
    cfg['workflow']['three_loop']['max_run_seconds'] += 1
    with pytest.raises(LocalError, match='changed'):
        budget.initialize(cfg)


def test_legacy_and_preflight_are_inert(cfg):
    assert budget.reserve(cfg, 1, 1) is None
    cfg['workflow']['engine'] = 'supervisor'
    budget.initialize(cfg)
    assert budget.reserve(cfg, 1, 1) is None


def test_gateway_rejects_exhausted_budget_without_backend_post(tmp_path, monkeypatch):
    # Reuse the real oMLX protocol fixture; assertions count actual POSTs.
    from tests.omlx.test_gateway import cfg as gateway_cfg, NativeFixture, request
    from llmstack.m4.gateway import Engine
    runtime = gateway_cfg.__wrapped__(tmp_path)
    runtime['_config_sha256'] = 'fixture'
    runtime['workflow'].update(engine='three_loop', three_loop={
        'run_dir': str(tmp_path / 'run'), 'max_run_seconds': 7200,
        'max_native_calls': 1, 'max_total_tokens': 10000, 'max_attempts': 4})
    budget.initialize(runtime)
    wire = NativeFixture(runtime)
    engine = Engine(runtime, runtime['active_model'], 'key', requester=wire)
    monkeypatch.setattr(engine, 'assert_current', lambda: None)
    engine.generate(request(runtime))
    with pytest.raises(LocalError, match='native-call budget'):
        engine.generate(request(runtime))
    assert len([url for url, _ in wire.calls if url.endswith('/chat/completions')]) == 1
    assert not engine.poisoned
    assert state(runtime)['native_calls'] == 1
    assert state(runtime)['output_tokens'] == 3
