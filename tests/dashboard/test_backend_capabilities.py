"""Backend-bound monitoring fixtures: no server, inference, tokenizer or model load."""
from collections import deque
from copy import deepcopy
import io
import json
from pathlib import Path
from types import SimpleNamespace
import sys

import pytest
from rich.console import Console

from llmstack.managed_config import default_config, load_config, write_config
from llmstack.managed_state import SessionState
from llmstack.native_metrics import BACKENDS, extract_metrics, metric_capabilities, telemetry_metrics
from llmstack.tools import dflash_dashboard as dashboard


def native_response():
    return {'model': 'native-fixture', 'usage': {
        'prompt_tokens': 23, 'completion_tokens': 7, 'prompt_tokens_details': {'cached_tokens': 0},
        'generation_tokens_per_second': 8.5, 'prompt_eval_duration': .5, 'generation_duration': .8,
    }, 'timings': {'predicted_per_second': 9.5, 'prompt_ms': 250, 'predicted_ms': 750}}


@pytest.mark.parametrize('backend', sorted(BACKENDS))
def test_native_metric_contract_matrix(backend):
    metrics = extract_metrics(native_response(), backend)
    assert metrics['prompt_tokens'] == 23 and metrics['completion_tokens'] == 7
    assert metrics['cached_tokens'] == 0  # Explicit zero is different from absent.
    assert metrics['metric_sources']['prompt_tokens'] == 'usage.prompt_tokens'
    capabilities = metric_capabilities(backend)
    assert capabilities['known'] and capabilities['ttft_source'] is None
    expected = {'llamacpp_iq2': (9.5, .25, .75), 'omlx': (8.5, .5, .8)}.get(backend, (None, None, None))
    assert tuple(metrics[key] for key in ('decode_tokens_per_second', 'prefill_seconds', 'decode_seconds')) == expected
    assert metrics['decode_rate_source'] == capabilities['decode_rate_source']
    empty = extract_metrics({}, backend)
    assert all(empty[key] is None for key in ('prompt_tokens', 'completion_tokens', 'cached_tokens',
                                             'decode_tokens_per_second', 'prefill_seconds', 'decode_seconds'))


def test_unknown_backend_and_unbound_historical_rates_are_unavailable():
    unknown = extract_metrics(native_response(), 'unreviewed-runtime')
    assert unknown['prompt_tokens'] is unknown['decode_tokens_per_second'] is None
    assert dashboard.ManagedMonitor.native_rate(native_response()) is None
    for backend in ('dflash', 'mlx', 'turboquant', 'mlx_packed'):
        assert dashboard.ManagedMonitor.native_rate(native_response(), backend) is None
    assert dashboard.ManagedMonitor.native_rate(native_response(), 'omlx') == 8.5


@pytest.mark.parametrize('value', [True, -1, '12', float('nan'), float('inf')])
def test_invalid_omlx_measurements_are_unavailable_with_diagnostics(value):
    response = native_response()
    response['usage'].update(generation_tokens_per_second=value, prompt_eval_duration=value, generation_duration=value)
    metrics = extract_metrics(response, 'omlx')
    assert metrics['decode_tokens_per_second'] is metrics['prefill_seconds'] is metrics['decode_seconds'] is None
    assert len(metrics['warnings']) == 3


def test_typed_metrics_cannot_migrate_to_another_backend_or_invent_decode_rate():
    metrics = extract_metrics(native_response(), 'omlx')
    row = {'metrics': metrics, 'wall_seconds': .001, 'usage': {'completion_tokens': 99999}}
    assert telemetry_metrics(row, 'mlx')['decode_tokens_per_second'] is None
    assert telemetry_metrics(row, 'mlx')['completion_tokens'] is None
    row['metrics']['decode_rate_source'] = 'completion_tokens / wall_seconds'
    assert telemetry_metrics(row, 'omlx')['decode_tokens_per_second'] is None


def rig(tmp_path, monkeypatch, backend):
    raw = default_config(tmp_path / 'lab', tmp_path / 'llama')
    model = {'type': backend, 'target': str(tmp_path / 'weights'), 'source': 'synthetic',
             'api_model': 'native-fixture'}
    if backend == 'omlx':
        model.update(ownership='external', base_url='http://127.0.0.1:18080/v1', auth='none')
    elif backend == 'llamacpp_iq2':
        model['runtime_executable'] = str(tmp_path / 'llama-server')
    else:
        model['runtime_python'] = sys.executable
    raw['models']['serving-fixture'] = model
    raw['active_model'] = 'serving-fixture'
    raw['session']['state_dir'] = str(tmp_path / 'state')
    raw['log_dir'] = str(tmp_path / 'logs')
    path = tmp_path / 'llmstack_config.json'
    write_config(path, raw)
    cfg = load_config(path)
    state = SessionState(cfg, 'dashboard-fixture')
    state.update(backend_pid=4321, backend_create_time=12.5, phase='ready', tool_gate_passed=True,
                 running_profile='fixture-profile', context_profile='legacy',
                 component_policy={'headroom_enabled': False, 'direct_enabled': False, 'startup': 'serve',
                                   'auto_probe': False, 'claude_compaction': 'disabled'},
                 resource_policy={'native_limit_gib': 50, 'native_limit_tolerance_percent': 10},
                 dashboard={'phase': 'not_started', 'reason': 'stdout is not a TTY'})
    monkeypatch.setattr(dashboard.ManagedMonitor, '_process', staticmethod(
        lambda pid, born: SimpleNamespace(memory_info=lambda: SimpleNamespace(rss=1234))))
    return cfg, state


@pytest.mark.parametrize('backend', sorted(BACKENDS))
def test_snapshot_uses_session_events_never_incompatible_native_logs(tmp_path, monkeypatch, backend):
    cfg, state = rig(tmp_path, monkeypatch, backend)
    log = Path(cfg['log_dir']) / 'foreign-dflash-server.log'
    log.parent.mkdir(parents=True, exist_ok=True)
    log.write_text('[dflash] decode 999999 tok/s | prompt: 999999\n')
    state.update(backend_log=str(log))
    response = native_response()
    state.event('request', status='ok', submitted=True, native_identity='match',
                usage=response['usage'], metrics=extract_metrics(response, backend), wall_seconds=2.5)
    def forbidden(*args, **kwargs): pytest.fail('snapshot must not poll HTTP, load models, or parse a native log')
    monkeypatch.setattr(dashboard.urllib.request, 'urlopen', forbidden)
    monkeypatch.setattr(dashboard.DFlashParser, 'parse_line', forbidden)
    original_open = Path.open
    def guarded(path, *args, **kwargs):
        assert path != log, 'the native log is diagnostic only'
        return original_open(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', guarded)
    snap = dashboard.ManagedMonitor(cfg['_path']).snapshot()
    assert snap['metric_binding']['backend'] == backend
    assert snap['metric_binding']['backend_pid'] == 4321
    assert snap['metric_binding']['native_log_parsed'] is False
    assert snap['requests'][0]['dashboard_metrics']['prompt_tokens'] == 23
    assert snap['requests'][0]['wall_seconds'] == 2.5
    assert snap['backend_capabilities'] == metric_capabilities(backend)
    assert snap['running_components']['headroom_enabled'] is False


def test_events_with_wrong_backend_or_pid_are_not_attributed(tmp_path, monkeypatch):
    cfg, state = rig(tmp_path, monkeypatch, 'omlx')
    state.event('request', status='ok', metrics=extract_metrics(native_response(), 'omlx'))
    path = state.events_path
    event = json.loads(path.read_text().splitlines()[0])
    with path.open('a') as stream:
        for changes in ({'backend': 'dflash'}, {'backend_pid': 9876}, {'backend_create_time': 99.},
                        {'metrics': extract_metrics(native_response(), 'llamacpp_iq2')}, {'late_after_shutdown': True}):
            stream.write(json.dumps(dict(event, **changes))+'\n')
    snap = dashboard.ManagedMonitor(cfg['_path']).snapshot()
    assert len(snap['requests']) == 1 and snap['ignored_events'] == 5


def test_profile_restore_cannot_replace_running_identity_or_read_new_headroom_log(tmp_path, monkeypatch):
    cfg, state = rig(tmp_path, monkeypatch, 'omlx')
    state.event('request', status='ok', metrics=extract_metrics(native_response(), 'omlx'))
    raw = json.loads(Path(cfg['_path']).read_text())
    del raw['models']['serving-fixture']
    raw['active_model'] = 'bonsai-ternary'
    write_config(cfg['_path'], raw)
    from llmstack.workflows import headroom_metrics
    monkeypatch.setattr(headroom_metrics, 'read_metrics', lambda *a: pytest.fail('do not read a new profile log'))
    snap = dashboard.ManagedMonitor(cfg['_path']).snapshot()
    assert snap['phase'] == 'configuration_changed'
    assert snap['session']['backend'] == 'omlx' and snap['session']['model'] == 'serving-fixture'
    assert snap['configured_model'] == 'bonsai-ternary'
    assert snap['running_profile'] == 'fixture-profile'
    assert not snap['headroom_metrics']['available'] and not snap['effective_tool_gate']
    assert len(snap['requests']) == 1


def test_render_distinguishes_profile_policy_native_limits_and_gateway_time(tmp_path, monkeypatch):
    cfg, state = rig(tmp_path, monkeypatch, 'omlx')
    state.event('request', status='ok', metrics=extract_metrics({}, 'omlx'), wall_seconds=1.25)
    monitor = dashboard.ManagedMonitor(cfg['_path'])
    capture = io.StringIO()
    Console(file=capture, width=180, height=65).print(monitor.render(width=180, height=65))
    text = capture.getvalue()
    for expected in ('fixture-profile', 'HR / Pacman policy', 'Native cap', '10%', '55.0 GiB', 'Gateway s', 'N/D', 'not_started'):
        assert expected in text
    assert '16-GB capacity-policy simulation' not in text


@pytest.mark.parametrize('backend', ['omlx', 'mlx_packed', 'llamacpp_iq2', 'unknown'])
def test_legacy_unknown_or_non_dflash_backend_never_uses_dflash_parser(backend):
    parser = dashboard.Monitor._make_parser(None, backend)
    assert type(parser) is dashboard.BaseInferenceParser
    parser.parse_line(SimpleNamespace(), '[dflash] decode 999999 tok/s | prompt: 999999')


def test_legacy_backend_switch_clears_old_log_progress_and_unread_tail(tmp_path, monkeypatch):
    log = tmp_path / 'native.log'
    log.write_text('old dflash measurements\n')
    cfg = {'log_file': str(log), 'headroom_log': str(tmp_path / 'headroom.log')}
    monitor = dashboard.Monitor.__new__(dashboard.Monitor)
    monitor.runtime = {'backend_name': 'dflash', 'served_target': 'old-target'}
    monitor.parser = dashboard.DFlashParser()
    monitor.log_file, monitor.headroom_log = cfg['log_file'], cfg['headroom_log']
    monitor.recent = deque([{'decode_tps': 999999}])
    monitor.pending = {'decode_tps': 999999}
    monkeypatch.setattr(dashboard, '_load_runtime_config', lambda *a: cfg)
    monkeypatch.setattr(dashboard, 'detect_active_backend', lambda *a: {'backend_name': 'omlx', 'served_target': 'new-target'})
    monitor.refresh_runtime_context()
    assert type(monitor.parser) is dashboard.BaseInferenceParser
    assert not monitor.recent and monitor.pending is None
    assert monitor._fpos == log.stat().st_size
    assert monitor.mlx_active == 'N/A'
