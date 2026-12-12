"""Host relay fixtures only: no native server, model import or inference."""
from concurrent.futures import ThreadPoolExecutor
import copy
import http.client
import json
from pathlib import Path
import socket
import threading
from types import SimpleNamespace

import pytest

from llmstack import omlx_host as host
from llmstack.m4.common import LocalError

KEY = 'separate-relay-key-' + 'a' * 32


class FakeClient:
    _check_request = host.OMLXClient._check_request

    def __init__(self, state):
        self.state = state
        self.api_model = 'qwen-fixture'
        self.calls = []
        self.discovery = []
        self.callback = None

    def check_server_settings(self):
        self.discovery.append('settings')
        return copy.deepcopy(self.state['settings'])

    def check_model(self):
        self.discovery.append('model')
        return {'id': self.api_model, 'max_model_len': 32768}

    def check_contract(self):
        self.discovery.append('contract')
        return {'token_count_contract': 'tokenize-v1', 'tokenize_endpoint': '/v1/tokenize'}

    def check_server_tools(self):
        self.discovery.append('health')
        return {'status': 'healthy', 'mcp': None, 'server_tools_disabled': True}

    def request(self, path, payload, *, timeout):
        persisted = json.loads(self.state['directory'].joinpath('relay-state.json').read_text())
        assert persisted['status'] == 'active'  # Durable before native dispatch.
        assert 'sensitive prompt' not in json.dumps(persisted)
        self.calls.append((path, copy.deepcopy(payload), timeout))
        if self.callback:
            self.callback()
        return copy.deepcopy(self.state['response'])


@pytest.fixture
def rig(tmp_path):
    state = {
        'directory': tmp_path / 'relay-state',
        'identity': {'pid': 4321, 'create_time': 123.25},
        'assets': {'asset_fingerprint_sha256': 'asset-hash', 'target': str(tmp_path / 'model'),
                   'tokenizer_path': str(tmp_path / 'model')},
        'settings': {'settings_fingerprint_sha256': 'settings-hash', 'model_path': str(tmp_path / 'model'),
                     'tokenizer_path': str(tmp_path / 'model')},
        'memory': {'observation_complete': True, 'native_rss_bytes': 12 * 2**30,
                   'observer_rss_bytes': 20 * 2**20, 'host_total_bytes': 64 * 2**30,
                   'host_available_bytes': 40 * 2**30, 'swap_used_bytes': 0,
                   'weight_payload_bytes': 11 * 2**30, 'host_platform': 'fixture-macos', 'host_chip': 'fixture'},
        'response': {'model': 'qwen-fixture', 'usage': {'prompt_tokens': 3},
                     'choices': [{'message': {'role': 'assistant', 'content': 'fixture response'}}]},
        'clock': 1234567890.25,
    }
    model = {'type': 'omlx', 'ownership': 'external', 'base_url': 'http://127.0.0.1:18080/v1',
             'api_model': 'qwen-fixture', 'target': str(tmp_path / 'model'), 'auth': 'none'}
    client = FakeClient(state)
    client.model = model  # Match the production request validator's configured model.
    instances = []

    def create(**kwargs):
        relay = host.HostRelay(model, KEY, state['directory'], client=client,
                               identity_reader=lambda _model: copy.deepcopy(state['identity']),
                               assets_reader=lambda _model: copy.deepcopy(state['assets']),
                               memory_reader=lambda _identity: copy.deepcopy(state['memory']),
                               clock=lambda: state['clock'], **kwargs)
        instances.append(relay)
        return relay
    relay = create()
    yield SimpleNamespace(relay=relay, state=state, client=client, create=create, model=model)
    for item in instances:
        item.close()


def envelope(relay, path='/chat/completions'):
    return {'path': path, 'epoch': relay.epoch, 'identity': copy.deepcopy(relay.identity),
            'payload': {'model': 'qwen-fixture', 'messages': [{'role': 'user', 'content': 'sensitive prompt'}],
                        'chat_template_kwargs': {'enable_thinking': False, 'preserve_thinking': False}}}


@pytest.fixture
def http_server(rig):
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    server = host.build_server(rig.relay, port=port)
    thread = threading.Thread(target=lambda: server.serve_forever(poll_interval=.01), daemon=True)
    thread.start()
    yield SimpleNamespace(server=server, port=port)
    server.shutdown()
    server.server_close()
    thread.join(timeout=5)


def test_discovery_is_fresh_authenticated_evidence_without_native_post(rig):
    rig.state['clock'] += 1.5
    result = rig.relay.attestation()
    assert result['protocol'] == host.PROTOCOL
    assert result['sampled_at'] == 1234567891.75 and type(result['sampled_at']) is float
    assert result['contract_verified_at'] == 1234567890.25
    assert result['contract_verification_pending'] is False
    assert 'live identity and memory only' in result['contract_verification_scope']
    assert set(result['observation_timings']) == {'identity_seconds', 'memory_seconds', 'total_seconds'}
    assert all(value >= 0 for value in result['observation_timings'].values())
    assert result['contract_verification_timings']['total_seconds'] >= 0
    assert result['identity'] == {'pid': 4321, 'create_time': 123.25, 'namespace': 'macos-host'}
    assert result['assets'] == rig.state['assets'] and result['settings'] == rig.state['settings']
    assert result['memory']['observation_complete'] is True
    assert result['request_state'] == 'idle' and result['accepting_requests']
    assert not rig.client.calls
    assert set(rig.client.discovery) == {'settings', 'model', 'contract', 'health'}
    assert KEY not in json.dumps(result)


@pytest.mark.parametrize('path', ['/tokenize', '/chat/completions'])
def test_forwarded_body_and_native_response_remain_unchanged(rig, path):
    body = envelope(rig.relay, path)
    original = copy.deepcopy(body)
    result = rig.relay.request(body)
    assert result == rig.state['response'] and body == original
    assert rig.client.calls == [(path, original['payload'], 900)]
    persisted = json.loads((rig.state['directory'] / 'relay-state.json').read_text())
    assert persisted['status'] == 'idle' and 'operation_id' not in persisted
    assert persisted['last_completed_path'] == path
    assert 'sensitive prompt' not in json.dumps(persisted)


@pytest.mark.parametrize('change,status', [({'path': '/admin/api/models'}, 400),
                                        ({'epoch': 'old-epoch'}, 409),
                                        ({'identity': {'pid': 9999, 'create_time': 123.25, 'namespace': 'macos-host'}}, 409),
                                        ({'unexpected': True}, 400)])
def test_allowlist_and_binding_reject_before_submission(rig, change, status):
    body = dict(envelope(rig.relay), **change)
    with pytest.raises(LocalError) as exc:
        rig.relay.request(body)
    assert exc.value.status == status and rig.client.calls == []
    assert rig.relay.state['status'] == 'idle'


@pytest.mark.parametrize('field,value', [('stream', True), ('chat_template_kwargs', {'enable_thinking': True}), ('model', 'another-model')])
def test_native_template_and_model_contract_is_checked(rig, field, value):
    body = envelope(rig.relay)
    body['payload'][field] = value
    with pytest.raises(LocalError):
        rig.relay.request(body)
    assert not rig.client.calls


@pytest.mark.parametrize('field,value', [
    ('thinking_budget', 2048), ('max_tokens', 8192), ('temperature', .6),
    ('tool_choice', 'auto'), ('stream', False), ('stop', ['done']),
    ('response_format', {'type': 'json_object'}),
])
def test_tokenize_rejects_generation_fields_before_operation_or_native_submission(rig, field, value):
    rig.client.model.update(thinking_mode='on', thinking_budget_tokens=2048, max_tokens=8192)
    body = envelope(rig.relay, '/tokenize')
    body['payload']['chat_template_kwargs'] = {'enable_thinking': True, 'preserve_thinking': True}
    body['payload'][field] = value
    before = rig.relay.state_path.read_bytes()
    with pytest.raises(LocalError, match='generation-only'):
        rig.relay.request(body)
    assert not rig.client.calls and rig.relay.state_path.read_bytes() == before


@pytest.mark.parametrize('change', [
    lambda p: p.update(model='another-model'),
    lambda p: p.update(messages=[]),
    lambda p: p.pop('messages'),
    lambda p: p.update(chat_template_kwargs={'enable_thinking': False, 'preserve_thinking': False}),
    lambda p: p.update(chat_template_kwargs={'enable_thinking': True, 'preserve_thinking': False}),
    lambda p: p.update(chat_template_kwargs={'enable_thinking': 1, 'preserve_thinking': True}),
    lambda p: p['messages'][0].update(reasoning_content='user reasoning is invalid'),
    lambda p: p['messages'].append({'role': 'assistant', 'content': 'answer', 'reasoning_content': 1}),
])
def test_reasoning_tokenize_keeps_identity_template_and_history_guards(rig, change):
    rig.client.model.update(thinking_mode='on', thinking_budget_tokens=2048, max_tokens=8192)
    body = envelope(rig.relay, '/tokenize')
    body['payload']['chat_template_kwargs'] = {'enable_thinking': True, 'preserve_thinking': True}
    change(body['payload'])
    before = rig.relay.state_path.read_bytes()
    with pytest.raises(LocalError):
        rig.relay.request(body)
    assert not rig.client.calls and rig.relay.state_path.read_bytes() == before


@pytest.mark.parametrize('budget', [None, 1024, True, 2048.0])
def test_generation_still_requires_exact_configured_reasoning_budget(rig, budget):
    rig.client.model.update(thinking_mode='on', thinking_budget_tokens=2048, max_tokens=8192)
    body = envelope(rig.relay)
    body['payload'].update(max_tokens=8192, chat_template_kwargs={'enable_thinking': True, 'preserve_thinking': True})
    if budget is not None:
        body['payload']['thinking_budget'] = budget
    before = rig.relay.state_path.read_bytes()
    with pytest.raises(LocalError, match='thinking_budget must match'):
        rig.relay.request(body)
    assert not rig.client.calls and rig.relay.state_path.read_bytes() == before


@pytest.mark.parametrize('source', ['identity', 'assets', 'settings'])
def test_drift_before_submission_never_reaches_native(rig, source):
    if source == 'identity': rig.state[source]['create_time'] += 1
    elif source == 'assets': rig.state[source]['asset_fingerprint_sha256'] = 'changed'
    else: rig.state[source]['settings_fingerprint_sha256'] = 'changed'
    if source == 'identity':
        with pytest.raises(LocalError): rig.relay.attestation()
    else:
        # Polling reports pinned evidence and its original verification time;
        # each actual operation still revalidates native settings and assets.
        evidence = rig.relay.attestation()
        assert evidence[source] != rig.state[source]
    with pytest.raises(LocalError):
        rig.relay.request(envelope(rig.relay))
    assert not rig.client.calls


@pytest.mark.parametrize('failure', ['timeout', 'settings-drift'])
def test_uncertainty_is_durable_and_forbids_same_backend_reattach(rig, failure):
    def fail():
        if failure == 'timeout': raise LocalError('fixture transport timeout', 502)
        rig.state['settings']['settings_fingerprint_sha256'] = 'changed'
    rig.client.callback = fail
    with pytest.raises(LocalError):
        rig.relay.request(envelope(rig.relay))
    assert len(rig.client.calls) == 1
    assert rig.relay.state['status'] == 'uncertain'
    with pytest.raises(LocalError): rig.relay.attestation()
    rig.relay.close()
    with pytest.raises(LocalError, match='unfinished or uncertain'):
        rig.create(reconcile_idle_predecessor=True)
    rig.state['identity']['create_time'] += 10
    replacement = rig.create()
    assert replacement.epoch != rig.relay.epoch and replacement.state['status'] == 'idle'


def test_attestation_remains_readable_during_operation_but_second_post_is_rejected(rig):
    entered, finish = threading.Event(), threading.Event()
    def block():
        entered.set()
        assert finish.wait(5)
    rig.client.callback = block
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(rig.relay.request, envelope(rig.relay))
        try:
            assert entered.wait(5)
            assert rig.relay.attestation()['request_state'] == 'active'
            with pytest.raises(LocalError) as exc: rig.relay.request(envelope(rig.relay))
            assert exc.value.status == 429
        finally: finish.set()
        assert future.result(timeout=5) == rig.state['response']


def test_polling_does_not_wait_for_native_http_during_prefill(rig, monkeypatch):
    entered, finish = threading.Event(), threading.Event()
    def block():
        entered.set()
        assert finish.wait(5)
    rig.client.callback = block
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(rig.relay.request, envelope(rig.relay))
        try:
            assert entered.wait(5)
            verified_at = rig.relay.contract_verified_at
            def unavailable():
                raise LocalError('Native event loop unavailable during simulated prefill.', 502)
            with monkeypatch.context() as patch:
                for method in ('check_server_settings', 'check_contract', 'check_server_tools', 'check_model'):
                    patch.setattr(rig.client, method, unavailable)
                patch.setattr(rig.relay, 'assets_reader', lambda _model: (_ for _ in ()).throw(AssertionError('metadata hashing during polling')))
                rig.state['clock'] += 25
                rig.state['memory']['native_rss_bytes'] += 1234
                result = rig.relay.attestation()
                assert result['sampled_at'] == rig.state['clock']
                assert result['contract_verified_at'] == verified_at
                assert result['contract_verification_pending'] is True
                assert result['request_state'] == 'active'
                assert result['memory']['native_rss_bytes'] == rig.state['memory']['native_rss_bytes']
        finally: finish.set()
        assert future.result(timeout=5) == rig.state['response']
    assert rig.relay.contract_verified_at == rig.state['clock']


def test_idle_predecessor_proof_requires_explicit_restart_and_rejects_old_epoch(rig):
    old_epoch, old_body = rig.relay.epoch, envelope(rig.relay)
    rig.relay.request(old_body)
    rig.relay.close()
    # Exercise the actual legacy durable-idle shape: no operation ID retained.
    path = rig.state['directory'] / 'relay-state.json'
    legacy = json.loads(path.read_text())
    legacy.pop('last_completed_operation_id')
    legacy.pop('last_completed_at')
    path.write_text(json.dumps(legacy))
    successor = rig.create(reconcile_idle_predecessor=True)
    result = successor.attestation()
    assert successor.epoch != old_epoch
    assert result['predecessor'] == {
        'epoch': old_epoch, 'identity': rig.relay.identity, 'status': 'idle',
        'idle_persisted_at': legacy['updated_at'],
        'proof': 'durable-idle-before-epoch-rotation-v1',
    }
    with pytest.raises(LocalError) as exc: successor.request(old_body)
    assert exc.value.status == 409 and len(rig.client.calls) == 1
    successor.close()
    ordinary = rig.create()
    assert ordinary.attestation()['predecessor'] is None


def test_close_during_precheck_keeps_file_lock_until_old_handler_cannot_forward(rig, monkeypatch):
    entered, finish = threading.Event(), threading.Event()
    original_check = rig.client.check_server_settings
    calls = 0
    def block_first_check():
        nonlocal calls
        calls += 1
        if calls == 1:
            entered.set()
            assert finish.wait(5)
        return original_check()
    monkeypatch.setattr(rig.client, 'check_server_settings', block_first_check)
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(rig.relay.request, envelope(rig.relay))
        try:
            assert entered.wait(5)
            rig.relay.close()
            with pytest.raises(LocalError, match='Another observer'):
                rig.create(reconcile_idle_predecessor=True)
        finally: finish.set()
        with pytest.raises(LocalError): future.result(timeout=5)
    assert not rig.client.calls
    successor = rig.create(reconcile_idle_predecessor=True)
    assert successor.attestation()['predecessor']['epoch'] == rig.relay.epoch
    assert json.loads((rig.state['directory'] / 'relay-state.json').read_text())['epoch'] == successor.epoch


def test_shutdown_with_inflight_operation_leaves_latch_uncertain(rig):
    entered, finish = threading.Event(), threading.Event()
    def block():
        entered.set()
        assert finish.wait(5)
    rig.client.callback = block
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(rig.relay.request, envelope(rig.relay))
        assert entered.wait(5)
        rig.relay.close()
        # Even a new native PID/birth must not allow a successor to share the
        # state file while the old request handler can still persist failure.
        original_born = rig.state['identity']['create_time']
        rig.state['identity']['create_time'] += 10
        with pytest.raises(LocalError, match='Another observer'): rig.create()
        rig.state['identity']['create_time'] = original_born
        finish.set()
        with pytest.raises(LocalError): future.result(timeout=5)
    assert json.loads((rig.state['directory'] / 'relay-state.json').read_text())['status'] == 'uncertain'
    with pytest.raises(LocalError, match='unfinished or uncertain'): rig.create()


def test_monitor_latches_budget_violation_during_operation_without_stopping_native(rig):
    entered, finish = threading.Event(), threading.Event()
    def block():
        entered.set()
        assert finish.wait(5)
    rig.client.callback = block
    class OneSample:
        calls = 0
        def wait(self, _timeout):
            self.calls += 1
            return self.calls > 1
        def is_set(self): return False
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(rig.relay.request, envelope(rig.relay))
        try:
            assert entered.wait(5)
            original_stop = rig.relay.stopping
            rig.relay.stopping = OneSample()
            rig.state['memory']['native_rss_bytes'] = host.NATIVE_LIMIT_BYTES + 1
            try: rig.relay.monitor()
            finally: rig.relay.stopping = original_stop
            assert rig.relay.state['status'] == 'uncertain'
            assert not future.done()  # Observation is not native cancellation.
            with pytest.raises(LocalError): rig.relay.attestation()
            persisted = json.loads((rig.state['directory'] / 'relay-state.json').read_text())
            assert persisted['status'] == 'uncertain'
        finally: finish.set()
        with pytest.raises(LocalError): future.result(timeout=5)


@pytest.mark.parametrize('memory', [{'observation_complete': False, 'native_rss_bytes': 1},
                                  {'observation_complete': True, 'native_rss_bytes': host.NATIVE_LIMIT_BYTES + 1},
                                  {'observation_complete': True, 'native_rss_bytes': None}])
def test_unobserved_or_over_budget_memory_blocks_before_submission(rig, memory):
    rig.state['memory'] = memory
    with pytest.raises(LocalError): rig.relay.request(envelope(rig.relay))
    assert not rig.client.calls


def test_state_lock_and_private_atomic_latch(rig):
    with pytest.raises(LocalError, match='Another observer'): rig.create()
    path = rig.state['directory'] / 'relay-state.json'
    assert path.stat().st_mode & 0o777 == 0o600
    assert not list(rig.state['directory'].glob('.relay-*'))


def test_bad_persisted_state_is_not_silently_discarded(rig):
    rig.relay.close()
    (rig.state['directory'] / 'relay-state.json').write_text('{}')
    with pytest.raises(LocalError, match='Persistent relay state'): rig.create()


def test_memory_sampler_uses_tree_fallback_and_reports_separate_scope(tmp_path, monkeypatch):
    monkeypatch.setattr(host, 'host_chip', lambda: 'fixture-chip')
    monkeypatch.setattr(host.psutil, 'Process', lambda pid: SimpleNamespace(create_time=lambda: 25))
    monkeypatch.setattr(host, '_root_process', lambda label, pid, born: (SimpleNamespace(pid=pid), None))
    monkeypatch.setattr(host, '_collect_psutil', lambda roots: ({}, ['fixture access denied']))
    monkeypatch.setattr(host, '_collect_ps_table', lambda pids: ({pids[0]: 2048, pids[0] + 1000000: 1024}, []))
    monkeypatch.setattr(host.psutil, 'virtual_memory', lambda: SimpleNamespace(total=64 * 2**30, available=32 * 2**30))
    monkeypatch.setattr(host.psutil, 'swap_memory', lambda: SimpleNamespace(used=123))
    (tmp_path / 'fixture.safetensors').write_bytes(b'fixture')
    result = host.HostMemory({'target': str(tmp_path)})({'pid': 7654321, 'create_time': 25})
    assert result['observation_complete'] and result['observation_fallback_used']
    assert result['native_rss_bytes'] == 3072 and result['observer_rss_bytes'] == 3072
    assert result['weight_payload_bytes'] == 7 and result['metal_allocation_bytes'] is None
    assert 'container accounted separately' in result['scope']


def test_http_routes_require_distinct_bearer_and_allow_only_explicit_operations(rig):
    audit, audited_error = [], threading.Event()
    def record(event):
        audit.append(event)
        if event['event'] == 'http.end' and event.get('error_phase') == 'native.request':
            audited_error.set()
    rig.relay.audit_sink = record
    with socket.socket() as sock:
        sock.bind(('127.0.0.1', 0))
        port = sock.getsockname()[1]
    server = host.build_server(rig.relay, port=port)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    def call(method, path, key=None, body=None):
        connection = http.client.HTTPConnection('127.0.0.1', port, timeout=5)
        headers = {'Authorization': 'Bearer ' + key} if key else {}
        try:
            connection.request(method, path, body=None if body is None else json.dumps(body), headers=headers)
            response = connection.getresponse()
            return response.status, json.loads(response.read())
        finally: connection.close()
    try:
        assert call('GET', '/relay/attestation')[0] == 401
        assert call('GET', '/relay/attestation', 'wrong')[0] == 401
        assert call('GET', '/relay/attestation', KEY)[0] == 200
        assert call('GET', '/v1/models', KEY)[0] == 404
        assert call('GET', '/private?secret=' + KEY, KEY)[0] == 404
        assert call('POST', '/admin/api/models', KEY, {})[0] == 404
        assert not rig.client.calls
        status, result = call('POST', '/relay/request', KEY, envelope(rig.relay))
        assert status == 200 and result == rig.state['response']
        def fail(): raise LocalError('sensitive prompt ' + KEY, 503)
        rig.client.callback = fail
        assert call('POST', '/relay/request', KEY, envelope(rig.relay))[0] == 503
        assert audited_error.wait(5)
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    encoded = json.dumps(audit)
    assert KEY not in encoded and 'sensitive prompt' not in encoded and '/private' not in encoded
    starts = {event['request_id'] for event in audit if event['event'] == 'http.begin'}
    ends = [event for event in audit if event['event'] == 'http.end']
    assert {event['request_id'] for event in ends} == starts
    assert {event['http_status'] for event in ends} == {200, 401, 404, 503}
    assert all(event['elapsed_seconds'] >= 0 for event in ends)
    assert any(event.get('error_phase') == 'native.request' and event['http_status'] == 503 for event in ends)
    assert any(event.get('phase') == 'observation.identity' for event in audit)
    assert any(event.get('phase') == 'observation.memory' for event in audit)
    native = [event for event in audit if event.get('phase') == 'native.request']
    assert {event['event'] for event in native} == {'phase.begin', 'phase.end'}
    assert all(event['native_path'] == '/chat/completions' and event['operation_id'] for event in native)


@pytest.mark.parametrize('code,origin,status', [
    ('prefill_memory_exceeded', 'remote_http', 400),
    ('prefill_memory_aborted', 'remote_http', 400),
    ('sensitive prompt', 'remote_http', 400),
    ('prefill_memory_exceeded', 'local_transport', 400),
    ('prefill_memory_exceeded', 'remote_http', 503),
])
def test_memory_rejection_audit_is_diagnostic_only_and_keeps_uncertain_state(rig, code, origin, status):
    audit = []
    rig.relay.audit_sink = audit.append

    def reject():
        error = LocalError('sensitive prompt', status)
        error.request_diagnostics = dict(category='http_error', origin=origin, http_status=status,
                                         native_error_code=code, body='sensitive prompt')
        raise error

    rig.client.callback = reject
    with pytest.raises(LocalError):
        rig.relay.request(envelope(rig.relay))
    native_end = next(row for row in audit if row['event'] == 'phase.end' and row['phase'] == 'native.request')
    expected = code if code == 'prefill_memory_exceeded' and origin == 'remote_http' and status == 400 else None
    assert native_end.get('native_error_code') == expected
    assert all('native_error_code' not in row for row in audit if row is not native_end)
    assert 'sensitive prompt' not in json.dumps(audit)
    assert rig.relay.state['status'] == 'uncertain'
    assert json.loads(rig.relay.state_path.read_text())['status'] == 'uncertain'
    with pytest.raises(LocalError, match='uncertain'):
        rig.relay.request(envelope(rig.relay))
    assert len(rig.client.calls) == 1  # No automatic retry or new admission.


def test_phase_audit_records_begin_before_a_blocked_observation(rig):
    entered, finish = threading.Event(), threading.Event()
    audit = []
    original = rig.relay.identity_reader
    def blocked(model):
        entered.set()
        assert finish.wait(5)
        return original(model)
    rig.relay.audit_sink = audit.append
    rig.relay.identity_reader = blocked
    with ThreadPoolExecutor(max_workers=1) as executor:
        future = executor.submit(rig.relay.attestation)
        try:
            assert entered.wait(5)
            assert any(event['event'] == 'phase.begin' and event['phase'] == 'observation.identity' for event in audit)
            assert not any(event['event'] == 'phase.end' for event in audit)
        finally: finish.set()
        future.result(timeout=5)
    assert any(event['event'] == 'phase.end' and event['phase'] == 'observation.identity' for event in audit)


def test_audit_sink_failure_does_not_change_submission_or_expose_error_text(rig, capsys):
    def broken(_record): raise OSError('sensitive prompt ' + KEY)
    rig.relay.audit_sink = broken
    assert rig.relay.request(envelope(rig.relay)) == rig.state['response']
    assert rig.relay.state['status'] == 'idle' and len(rig.client.calls) == 1
    captured = capsys.readouterr()
    assert 'diagnostic audit unavailable' in captured.err
    assert KEY not in captured.err and 'sensitive prompt' not in captured.err


def test_audit_file_is_private_and_concurrent_records_remain_json_lines(tmp_path):
    path = tmp_path / 'audit.jsonl'
    audit = host.AuditLog(path)
    try:
        with ThreadPoolExecutor(max_workers=4) as executor:
            list(executor.map(lambda number: audit({'event': 'fixture', 'number': number}), range(20)))
    finally: audit.close()
    lines = [json.loads(line) for line in path.read_text().splitlines()]
    assert sorted(line['number'] for line in lines) == list(range(20))
    assert path.stat().st_mode & 0o777 == 0o600
    path.chmod(0o644)
    with pytest.raises(LocalError, match='private regular'): host.AuditLog(path)


def test_successful_authenticated_gets_reuse_one_http11_connection(rig, http_server):
    audit, complete = [], threading.Event()
    def record(event):
        audit.append(event)
        if len([item for item in audit if item['event'] == 'http.end']) == 2:
            complete.set()
    rig.relay.audit_sink = record
    connection = http.client.HTTPConnection('127.0.0.1', http_server.port, timeout=5)
    try:
        for attempt in range(2):
            connection.request('GET', '/relay/attestation', headers={'Authorization': 'Bearer ' + KEY})
            response = connection.getresponse()
            assert response.status == 200 and response.version == 11
            assert response.getheader('Connection') == 'keep-alive'
            assert not response.will_close
            assert json.loads(response.read())['identity'] == rig.relay.identity
            if attempt == 0: original_socket = connection.sock
            else: assert connection.sock is original_socket
        assert complete.wait(5)
    finally: connection.close()
    starts = [item for item in audit if item['event'] == 'http.begin']
    assert len({item['thread_id'] for item in starts}) == 1
    assert len({item['request_id'] for item in starts}) == 2
    assert not rig.client.calls


@pytest.mark.parametrize('method,path,key,body', [
    ('GET', '/relay/attestation', 'wrong', None),
    ('GET', '/unsupported', KEY, None),
    ('POST', '/relay/request', 'wrong', 'native-envelope'),
])
def test_errors_close_a_previously_persistent_get_connection(rig, http_server, method, path, key, body):
    connection = http.client.HTTPConnection('127.0.0.1', http_server.port, timeout=5)
    try:
        connection.request('GET', '/relay/attestation', headers={'Authorization': 'Bearer ' + KEY})
        initial = connection.getresponse()
        initial.read()
        assert initial.status == 200 and not initial.will_close
        connection.request(method, path, body=json.dumps(envelope(rig.relay)) if body else None,
                           headers={'Authorization': 'Bearer ' + key})
        result = connection.getresponse()
        result.read()
        assert result.getheader('Connection') == 'close' and result.will_close
        assert result.status == (401 if key == 'wrong' else 404)
        assert connection.sock is None
    finally: connection.close()
    assert not rig.client.calls


@pytest.mark.parametrize('headers,body', [({'Connection': 'keep-alive, close'}, None), ({}, 'unread GET body')])
def test_successful_get_closes_when_client_requests_close_or_leaves_body(rig, http_server, headers, body):
    connection = http.client.HTTPConnection('127.0.0.1', http_server.port, timeout=5)
    try:
        connection.request('GET', '/relay/attestation', body=body,
                           headers=dict(headers, Authorization='Bearer ' + KEY))
        result = connection.getresponse()
        result.read()
        assert result.status == 200 and result.getheader('Connection') == 'close'
        assert result.will_close and connection.sock is None
    finally: connection.close()


@pytest.mark.parametrize('method', ['GET', 'POST'])
def test_idle_connection_expires_without_holding_handler_forever(rig, http_server, monkeypatch, method):
    monkeypatch.setattr(host, 'KEEPALIVE_IDLE_SECONDS', .1)
    connection = http.client.HTTPConnection('127.0.0.1', http_server.port, timeout=5)
    try:
        connection.request(method, '/relay/attestation' if method == 'GET' else '/relay/request',
                           body=None if method == 'GET' else json.dumps(envelope(rig.relay)),
                           headers={'Authorization': 'Bearer ' + KEY})
        result = connection.getresponse()
        result.read()
        assert result.status == 200 and not result.will_close
        connection.sock.settimeout(2)
        assert connection.sock.recv(1) == b''
    finally: connection.close()


def test_successful_posts_reuse_socket_with_fresh_auth_and_exact_native_admission(rig, http_server):
    connection = http.client.HTTPConnection('127.0.0.1', http_server.port, timeout=5)
    operations = []
    original_epoch = rig.relay.epoch
    bodies = [envelope(rig.relay, '/tokenize'), envelope(rig.relay, '/chat/completions')]
    try:
        for index, body in enumerate(bodies):
            key = KEY if index == 0 else KEY + '-rotated'
            rig.relay.key = key
            connection.request('POST', '/relay/request', body=json.dumps(body),
                               headers={'Authorization': 'Bearer ' + key})
            response = connection.getresponse()
            assert response.status == 200 and not response.will_close
            assert response.getheader('Connection') == 'keep-alive'
            assert response.getheader('Keep-Alive') == 'timeout=5'
            assert json.loads(response.read()) == rig.state['response']
            if index == 0:
                original_socket = connection.sock
            else:
                assert connection.sock is original_socket
            state = json.loads(rig.relay.state_path.read_text())
            assert state['epoch'] == original_epoch and state['status'] == 'idle'
            operations.append(state['last_completed_operation_id'])
    finally:
        connection.close()
    assert len(set(operations)) == 2
    assert [(path, body) for path, body, _ in rig.client.calls] == [
        (body['path'], body['payload']) for body in bodies]


@pytest.mark.parametrize('sizes,transfer,body,status', [
    ([], None, b'{}', 400),
    (['2', '2'], None, b'{}', 400),
    (['2, 2'], None, b'{}', 400),
    (['+2'], None, b'{}', 400),
    (['2 '], None, b'{}', 400),
    (['-2'], None, b'{}', 400),
    (['2'], '', b'{}', 400),
    (['2'], 'chunked', b'{}', 400),
    (['0'], None, b'', 413),
    ([str(host.MAX_BODY + 1)], None, b'', 413),
    (['2'], None, b'xx', 400),
    (['13'], None, b'{"value":NaN}', 400),
    (['2'], None, b'{}', 400),
])
def test_invalid_post_framing_or_body_closes_without_native_dispatch(rig, http_server, sizes, transfer, body, status):
    connection = http.client.HTTPConnection('127.0.0.1', http_server.port, timeout=5)
    try:
        connection.putrequest('POST', '/relay/request')
        connection.putheader('Authorization', 'Bearer ' + KEY)
        for size in sizes:
            connection.putheader('Content-Length', size)
        if transfer is not None:
            connection.putheader('Transfer-Encoding', transfer)
        connection.endheaders(body)
        response = connection.getresponse()
        response.read()
        assert response.status == status
        assert response.getheader('Connection') == 'close' and response.will_close
        assert connection.sock is None
    finally:
        connection.close()
    assert not rig.client.calls and rig.relay.state['status'] == 'idle'


def test_incomplete_post_body_closes_without_native_dispatch(rig, http_server):
    connection = http.client.HTTPConnection('127.0.0.1', http_server.port, timeout=5)
    try:
        connection.request('POST', '/relay/request', body=b'{',
                           headers={'Authorization': 'Bearer ' + KEY, 'Content-Length': '8'})
        connection.sock.shutdown(socket.SHUT_WR)
        response = connection.getresponse()
        response.read()
        assert response.status == 400 and response.will_close
    finally:
        connection.close()
    assert not rig.client.calls


@pytest.mark.parametrize('failure', ['old_epoch', 'native_error', 'client_close'])
def test_post_errors_and_explicit_close_end_reuse_without_weakening_epoch_or_uncertainty(rig, http_server, failure):
    connection = http.client.HTTPConnection('127.0.0.1', http_server.port, timeout=5)
    try:
        connection.request('POST', '/relay/request', body=json.dumps(envelope(rig.relay)),
                           headers={'Authorization': 'Bearer ' + KEY})
        response = connection.getresponse()
        response.read()
        assert response.status == 200 and not response.will_close
        body, headers = envelope(rig.relay), {'Authorization': 'Bearer ' + KEY}
        if failure == 'old_epoch':
            body['epoch'] = 'obsolete-epoch'
        elif failure == 'native_error':
            def fail():
                raise LocalError('synthetic native failure', 503)
            rig.client.callback = fail
        else:
            headers['Connection'] = 'keep-alive, close'
        connection.request('POST', '/relay/request', body=json.dumps(body), headers=headers)
        response = connection.getresponse()
        response.read()
        assert response.status == {'old_epoch': 409, 'native_error': 503, 'client_close': 200}[failure]
        assert response.will_close and response.getheader('Connection') == 'close'
        assert connection.sock is None
    finally:
        connection.close()
    assert len(rig.client.calls) == (1 if failure == 'old_epoch' else 2)
    assert rig.relay.state['status'] == ('uncertain' if failure == 'native_error' else 'idle')


def test_server_shutdown_does_not_wait_for_or_cancel_active_native_post(rig, http_server):
    entered, finish = threading.Event(), threading.Event()
    def block():
        entered.set()
        assert finish.wait(5)
    rig.client.callback = block
    def post():
        connection = http.client.HTTPConnection('127.0.0.1', http_server.port, timeout=5)
        try:
            connection.request('POST', '/relay/request', json.dumps(envelope(rig.relay)),
                               {'Authorization': 'Bearer ' + KEY})
            result = connection.getresponse()
            result.read()
            return result.status
        finally: connection.close()
    def shutdown():
        http_server.server.shutdown()
        http_server.server.server_close()
    with ThreadPoolExecutor(max_workers=2) as executor:
        native = executor.submit(post)
        try:
            assert entered.wait(5)
            executor.submit(shutdown).result(timeout=2)
            assert not native.done() and rig.relay.state['status'] == 'active'
            rig.relay.close()
            assert rig.relay.state['status'] == 'uncertain' and not native.done()
        finally: finish.set()
        assert native.result(timeout=5) == 503
    assert len(rig.client.calls) == 1


def test_never_bind_lan_or_accept_main_api_key_as_relay_secret(rig, monkeypatch):
    with pytest.raises(LocalError, match='127.0.0.1'):
        host.build_server(rig.relay, host='0.0.0.0')
    monkeypatch.setattr(host, '_read_key', lambda model: KEY)
    with pytest.raises(LocalError, match='differ'):
        host.HostRelay(rig.model, KEY, rig.state['directory'])

