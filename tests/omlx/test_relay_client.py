"""Host/container integration fixtures; no server, model or native inference."""
from copy import deepcopy
from concurrent.futures import ThreadPoolExecutor
import http.client
import io
import json
from pathlib import Path
from types import SimpleNamespace
import time
import threading

import pytest

from llmstack import omlx, omlx_runtime, omlx_relay
from llmstack.managed_config import default_config, load_config, write_config
from llmstack.managed_state import SessionState
from llmstack.m4 import session
from llmstack.m4.common import LocalError
from llmstack.m4.gateway import Engine
from llmstack.omlx_relay import OMLXRelayClient, CAPACITY_SCOPE, assert_safe_remote_reattach, observation_fields
from llmstack.workflows import resources


@pytest.fixture
def cfg(tmp_path):
    key = tmp_path / 'relay.key'
    key.write_text('synthetic-relay-only-key')
    key.chmod(0o600)
    raw = default_config(lab=tmp_path / 'lab')
    raw['models'] = {'remote': {
        'type': 'omlx', 'ownership': 'external', 'transport': 'host-relay-v1',
        'target': '/host-only/model', 'tokenizer_path': '/host-only/model',
        'source': 'fixture', 'api_model': 'fixture-model',
        'base_url': 'http://host.docker.internal:8766/v1', 'api_key_file': str(key), 'auth': 'bearer',
    }}
    raw.update(active_model='remote', resources=resources.policy64(), log_dir=str(tmp_path / 'logs'))
    raw['session'].update(context_profile='local-64g', context_tokens=32768, output_tokens=4096,
                          state_dir=str(tmp_path / 'state'), auto_probe=False)
    raw['dashboard']['auto_start'] = False
    raw['headroom'] = {'enabled': False, 'executable': str(tmp_path / 'headroom'),
                       'port': 8789, 'guard_port': 8788, 'code_aware': True}
    path = tmp_path / 'llmstack_config.json'
    write_config(path, raw)
    result = load_config(path)
    result['_session_id'] = 'fixture-session'
    Path(result['log_dir']).mkdir()
    return result


def evidence(cfg):
    model = cfg['models']['remote']
    return {
        'protocol': 'omlx-host-relay-v1', 'epoch': 'fixture-epoch', 'sampled_at': time.time(),
        'contract_verified_at': time.time(), 'contract_verification_pending': False,
        'contract_verification_scope': 'Pinned contract checked before/after native operations; sampled_at is live identity/memory only.',
        'identity': {'pid': 987654, 'create_time': 12345.0, 'namespace': 'macos-host'},
        'assets': {'target': model['target'], 'tokenizer_path': model['tokenizer_path'],
                   'asset_fingerprint_sha256': 'a' * 64},
        'settings': {'api_model': model['api_model'], 'model_path': model['target'],
                     'tokenizer_path': model['tokenizer_path'], 'source_type': 'local',
                     'model_type': 'llm', 'engine_type': 'batched', 'token_count_contract': 'tokenize-v1',
                     'distributed': False, 'specprefill_enabled': False,
                     'settings_fingerprint_sha256': 'b' * 64, 'tool_result_truncation_disabled': True,
                     'effective_chat_template_kwargs': {'enable_thinking': False, 'preserve_thinking': False}},
        'model': {'id': model['api_model'], 'max_model_len': 32768},
        'contract': {'token_count_contract': 'tokenize-v1', 'tokenize_endpoint': '/v1/tokenize'},
        'health': {'status': 'healthy', 'mcp': None, 'server_tools_disabled': True},
        'memory': {'host_total_bytes': 64 * resources.GIB, 'host_available_bytes': 30 * resources.GIB,
                   'swap_used_bytes': 0, 'native_rss_bytes': 20 * resources.GIB,
                   'observer_rss_bytes': 100_000, 'weight_payload_bytes': 15 * resources.GIB,
                   'host_platform': 'macOS fixture', 'host_chip': 'Apple fixture', 'observation_complete': True},
        'request_state': 'idle', 'accepting_requests': True,
    }


class Wire:
    def __init__(self, cfg):
        self.evidence = evidence(cfg)
        self.calls = []
        self.failure = None
        self.count = 4
        self.mutate_after_post = None

    def __call__(self, url, payload=None, **kwargs):
        self.calls.append((url, deepcopy(payload)))
        assert kwargs['token'] == 'synthetic-relay-only-key'
        if url.endswith('/relay/attestation'):
            assert payload is None
            return deepcopy(self.evidence)
        assert url.endswith('/relay/request')
        assert payload['epoch'] == self.evidence['epoch']
        assert payload['identity'] == self.evidence['identity']
        if self.failure:
            raise LocalError('synthetic relay failure', self.failure)
        if self.mutate_after_post:
            self.mutate_after_post(self.evidence)
        if payload['path'] == '/tokenize':
            return {'model': 'fixture-model', 'count': self.count,
                    'tokens': list(range(self.count)), 'max_model_len': 32768}
        assert payload['path'] == '/chat/completions'
        return {'id': 'fixture-response', 'model': 'fixture-model',
                'choices': [{'message': {'role': 'assistant', 'content': 'done'}, 'finish_reason': 'stop'}],
                'usage': {'prompt_tokens': self.count, 'completion_tokens': 1}}


def client(cfg, wire):
    result = omlx.OMLXClient(cfg['models']['remote'], requester=wire)
    cfg['_host_relay_client'] = result
    return result


def payload():
    return {'model': 'fixture-model', 'messages': [{'role': 'user', 'content': 'fixture'}],
            'chat_template_kwargs': {'enable_thinking': False, 'preserve_thinking': False},
            'stream': False, 'max_tokens': 16}


def test_text_only_model_config_normalizes_without_accessing_host_paths(cfg):
    raw=json.loads(Path(cfg['_path']).read_text())
    raw['models']['remote']['text_only']=True
    write_config(Path(cfg['_path']),raw)
    model=load_config(cfg['_path'])['models']['remote']
    assert model['text_only'] is True
    assert model['target']==model['tokenizer_path']=='/host-only/model'


@pytest.mark.parametrize('mismatch', [None, 'budget', 'mode', 'schema'])
def test_relay_attests_reasoning_policy_before_native_post(cfg, mismatch):
    from llmstack.generation_policy import reasoning_policy
    cfg['models']['remote'].update(thinking_mode='on', thinking_budget_tokens=2048, max_tokens=8192)
    wire = Wire(cfg)
    policy = reasoning_policy(cfg['models']['remote'])
    wire.evidence['settings'].update(effective_chat_template_kwargs=policy['chat_template_kwargs'], reasoning_policy=deepcopy(policy))
    wire.evidence['contract']['reasoning_policy'] = deepcopy(policy)
    if mismatch == 'budget':
        wire.evidence['settings']['reasoning_policy']['budget_tokens'] = 1024
    elif mismatch == 'mode':
        wire.evidence['settings']['effective_chat_template_kwargs'] = {'enable_thinking': False, 'preserve_thinking': False}
    elif mismatch == 'schema':
        wire.evidence['contract'].pop('reasoning_policy')
    c = client(cfg, wire)
    body = dict(payload(), max_tokens=8192, thinking_budget=2048, chat_template_kwargs=policy['chat_template_kwargs'])
    if mismatch:
        with pytest.raises(LocalError, match='contract|reasoning policy'):
            c.count_tokens(body)
        assert all(data is None for _, data in wire.calls)
    else:
        assert c.count_tokens(body)['input_tokens'] == 4
        assert c.chat(body)['usage']['completion_tokens'] == 1


@pytest.mark.parametrize('mode', ['off', 'on'])
@pytest.mark.parametrize('text_only', [False, True])
def test_real_client_and_host_relay_validate_projected_count_before_generation(cfg, tmp_path, monkeypatch, mode, text_only):
    """Only native HTTP/discovery is synthetic; both relay validators are real."""
    from llmstack.generation_policy import reasoning_policy, sampler_defaults
    from llmstack.omlx_host import HostRelay

    model = cfg['models']['remote']
    model.update(thinking_mode=mode, thinking_budget_tokens=2048 if mode == 'on' else 0,
                 max_tokens=8192, text_only=text_only)
    relay_key = 'synthetic-distinct-relay-key-' + 'x' * 32
    Path(model['api_key_file']).write_text(relay_key)
    observed = evidence(cfg)
    policy = reasoning_policy(model)
    observed['settings'].update(effective_chat_template_kwargs=policy['chat_template_kwargs'],
                                reasoning_policy=deepcopy(policy), text_only=text_only)
    observed['contract']['reasoning_policy'] = deepcopy(policy)
    direct_model = dict(model, base_url='http://127.0.0.1:18080/v1', auth='none')
    direct_model.pop('transport')
    direct_model.pop('api_key_file')
    native_calls = []

    def native_wire(url, payload=None, **kwargs):
        native_calls.append((url, deepcopy(payload)))
        assert kwargs['token'] is None
        if url.endswith('/tokenize'):
            return {'model': model['api_model'], 'count': 4, 'tokens': [1, 2, 3, 4], 'max_model_len': 32768}
        assert url.endswith('/chat/completions')
        message = {'role': 'assistant', 'content': 'done'}
        if mode == 'on':
            message['reasoning_content'] = 'synthetic native reasoning'
        return {'model': model['api_model'], 'choices': [{'message': message, 'finish_reason': 'stop'}],
                'usage': {'prompt_tokens': 4, 'completion_tokens': 3}}

    native = omlx.OMLXClient(direct_model, requester=native_wire)
    for method, field in [('check_server_settings', 'settings'), ('check_contract', 'contract'),
                          ('check_server_tools', 'health'), ('check_model', 'model')]:
        monkeypatch.setattr(native, method, lambda field=field: deepcopy(observed[field]))
    relay = HostRelay(direct_model, relay_key, tmp_path / 'real-relay-state', client=native,
                      identity_reader=lambda _: deepcopy(observed['identity']),
                      assets_reader=lambda _: deepcopy(observed['assets']),
                      memory_reader=lambda _: deepcopy(observed['memory']))
    envelopes = []

    def relay_wire(url, payload=None, **kwargs):
        assert kwargs['token'] == relay_key
        if url.endswith('/relay/attestation'):
            assert payload is None
            return relay.attestation()
        assert url.endswith('/relay/request')
        envelopes.append(deepcopy(payload))
        return relay.request(payload)

    remote = omlx.OMLXClient(model, requester=relay_wire)
    assert isinstance(remote, OMLXRelayClient)
    body = dict(payload(), max_tokens=8192, chat_template_kwargs=policy['chat_template_kwargs'])
    if mode == 'on':
        body['thinking_budget'] = 2048
        body['messages'].extend([{'role': 'assistant', 'content': 'prior', 'reasoning_content': 'prior reasoning'},
                                 {'role': 'user', 'content': 'followup'}])
    try:
        assert remote.count_tokens(body)['input_tokens'] == 4
        assert remote.chat(body)['usage']['prompt_tokens'] == 4
        assert [item['path'] for item in envelopes] == ['/tokenize', '/chat/completions']
        count, chat = [item[1] for item in native_calls]
        assert set(count) == {'model', 'messages', 'chat_template_kwargs'}
        assert count['messages'] == chat['messages'] == body['messages']
        assert count['chat_template_kwargs'] == chat['chat_template_kwargs'] == policy['chat_template_kwargs']
        assert {key: chat[key] for key in sampler_defaults(model)} == sampler_defaults(model)
        assert chat.get('thinking_budget') == (2048 if mode == 'on' else None)
        assert relay.state['status'] == 'idle' and 'operation_id' not in relay.state
    finally:
        remote.close()
        relay.close()


def test_text_only_vlm_relay_preserves_native_labels_and_exact_count_chat(cfg):
    cfg['models']['remote']['text_only']=True
    wire=Wire(cfg)
    wire.evidence['settings'].update(model_type='vlm',engine_type='vlm',source_type='hf_cache',text_only=True)
    c=client(cfg,wire)
    attested=c.check_server_settings()
    assert (attested['model_type'],attested['engine_type'],attested['source_type'])==('vlm','vlm','hf_cache')
    assert c.count_tokens(payload())['input_tokens']==wire.count
    assert c.chat(payload())['usage']['prompt_tokens']==wire.count
    posts=[body for _,body in wire.calls if body is not None]
    assert [body['path'] for body in posts]==['/tokenize','/chat/completions']
    assert posts[0]['payload']['messages']==posts[1]['payload']['messages']


def test_relay_vlm_attestation_is_not_an_implicit_opt_in(cfg):
    wire=Wire(cfg)
    wire.evidence['settings'].update(model_type='vlm',engine_type='vlm',source_type='hf_cache',text_only=True)
    with pytest.raises(LocalError,match='native model/tool contract'):
        client(cfg,wire).count_tokens(payload())
    assert all(body is None for _,body in wire.calls)


@pytest.mark.parametrize('change',[
    lambda e:e['settings'].pop('text_only'),
    lambda e:e['settings'].update(text_only=1),
    lambda e:e['settings'].update(engine_type='external'),
    lambda e:e['settings'].update(engine_type='distributed'),
    lambda e:e['settings'].update(source_type='remote'),
    lambda e:e['settings'].update(model_path='/different/model'),
    lambda e:e['settings'].update(tokenizer_path='/different/tokenizer'),
    lambda e:e['assets'].update(target='/different/model'),
    lambda e:e['settings'].update(effective_chat_template_kwargs={'enable_thinking':True,'preserve_thinking':False}),
])
def test_text_only_relay_requires_explicit_host_proof_and_all_existing_guards(cfg,change):
    cfg['models']['remote']['text_only']=True
    wire=Wire(cfg)
    wire.evidence['settings'].update(model_type='vlm',engine_type='vlm',source_type='hf_cache',text_only=True)
    change(wire.evidence)
    with pytest.raises(LocalError) as caught:client(cfg,wire).count_tokens(payload())
    assert caught.value.status==503
    assert all(body is None for _,body in wire.calls)


@pytest.mark.parametrize('operation',['count_tokens','chat'])
def test_text_only_relay_rejects_multimedia_before_any_http(cfg,operation):
    cfg['models']['remote']['text_only']=True
    wire=Wire(cfg)
    data=payload()
    data['messages'][0]['content']=[{'type':'image_url','image_url':{'url':'data:image/png;base64,fixture'}}]
    with pytest.raises(LocalError,match='text_only messages'):
        getattr(client(cfg,wire),operation)(data)
    assert wire.calls==[]


@pytest.mark.parametrize('text_only',[False,True])
@pytest.mark.parametrize('control',['distributed','specprefill_enabled'])
@pytest.mark.parametrize('value',[True,None,0,'false','missing'])
def test_relay_requires_explicit_single_engine_and_full_prefill_evidence(cfg,text_only,control,value):
    cfg['models']['remote']['text_only']=text_only
    wire=Wire(cfg)
    if text_only:wire.evidence['settings'].update(model_type='vlm',engine_type='vlm',source_type='hf_cache',text_only=True)
    if value=='missing':wire.evidence['settings'].pop(control)
    else:wire.evidence['settings'][control]=value
    with pytest.raises(LocalError,match='native model/tool contract'):
        client(cfg,wire).count_tokens(payload())
    assert all(body is None for _,body in wire.calls)


def observation_failure(category='timeout', origin='local_transport', status=502):
    error = LocalError('synthetic-private-exception-must-not-appear', status)
    error.request_diagnostics = {
        'category': category, 'origin': origin, 'stage': 'connect_or_headers',
        'elapsed_seconds': 5.007, 'timeout_seconds': 5,
        'exception': 'synthetic-private-exception-must-not-appear',
    }
    return error


class FlakyObservationWire(Wire):
    def __init__(self, cfg):
        super().__init__(cfg)
        self.get_failures = []
        self.get_timeouts = []
        self.post_attempts = []
        self.post_failure = None

    def __call__(self, url, payload=None, **kwargs):
        if url.endswith('/relay/attestation'):
            self.get_timeouts.append(kwargs['timeout'])
            if self.get_failures:
                raise self.get_failures.pop(0)
        else:
            self.post_attempts.append(deepcopy(payload))
            if self.post_failure:
                raise self.post_failure
        return super().__call__(url, payload, **kwargs)


@pytest.mark.parametrize('category', [
    'timeout', 'dns_failure', 'connection_refused', 'connection_reset', 'connection_closed', 'socket_failure',
])
def test_single_observation_transport_failure_recovers_and_is_reported(cfg, category):
    wire = FlakyObservationWire(cfg)
    wire.get_failures = [observation_failure(category)]
    c = client(cfg, wire)
    result = c.attestation(timeout=30)
    record = result['observation_transport_recovery']
    assert wire.get_timeouts == [5, 5]
    assert not wire.post_attempts
    assert record['count'] == 1
    assert record['last']['attempts'] == 2
    assert record['last']['first_failure']['category'] == category
    assert 'synthetic-private' not in json.dumps(record)
    assert observation_fields(result)['observation_transport_recovery'] == record
    assert c.attestation()['observation_transport_recovery'] == record
    wire.get_failures = [observation_failure(category)]
    assert c.attestation()['observation_transport_recovery']['count'] == 2


def test_two_transport_failures_stop_before_native_count_without_third_attempt(cfg):
    wire = FlakyObservationWire(cfg)
    wire.get_failures = [observation_failure('dns_failure'), observation_failure('socket_failure')]
    c = client(cfg, wire)
    with pytest.raises(LocalError, match='one read-only GET retry') as error:
        c.count_tokens(payload())
    assert wire.get_timeouts == [5, 5]
    assert wire.post_attempts == []
    assert error.value.observation_transport_recovery['recovered'] is False
    assert error.value.observation_transport_recovery['first_failure']['category'] == 'dns_failure'
    assert error.value.request_diagnostics['category'] == 'socket_failure'
    assert 'No native operation was retried' in str(error.value)
    assert 'synthetic-private' not in str(error.value)
    assert c.last_attestation is None


@pytest.mark.parametrize('category,origin,status', [
    ('http_error', 'remote_http', 502), ('http_error', 'remote_http', 503),
    ('http_error', 'remote_http', 409), ('invalid_json', 'local_response', 502),
    ('invalid_response', 'local_response', 502), ('request_failure', 'unknown', 502),
    ('timeout', 'remote_http', 502),
])
def test_observation_http_body_and_unclassified_errors_are_not_retried(cfg, category, origin, status):
    wire = FlakyObservationWire(cfg)
    wire.get_failures = [observation_failure(category, origin, status)]
    with pytest.raises(LocalError):
        client(cfg, wire).attestation()
    assert wire.get_timeouts == [5]
    assert wire.post_attempts == []


@pytest.mark.parametrize('change', [
    lambda e: e.update(sampled_at=time.time() - 20),
    lambda e: e['memory'].update(observation_complete=False),
    lambda e: e['identity'].update(namespace='container'),
])
def test_invalid_observation_metadata_is_never_retried(cfg, change):
    wire = FlakyObservationWire(cfg)
    change(wire.evidence)
    with pytest.raises(LocalError):
        client(cfg, wire).attestation()
    assert wire.get_timeouts == [5]
    assert wire.post_attempts == []


@pytest.mark.parametrize('transport_failure_first', [False, True])
def test_observation_pin_change_fails_even_after_transport_retry(cfg, transport_failure_first):
    wire = FlakyObservationWire(cfg)
    c = client(cfg, wire)
    c.attestation()
    wire.evidence['epoch'] = 'unexpected-replacement'
    if transport_failure_first:
        wire.get_failures = [observation_failure()]
    with pytest.raises(LocalError, match='changed'):
        c.attestation()
    assert len(wire.get_timeouts) == (3 if transport_failure_first else 2)
    assert c.last_attestation['observation_transport_recovery']['count'] == 0
    assert wire.post_attempts == []


@pytest.mark.parametrize('operation', ['count_tokens', 'chat'])
def test_native_post_transport_failure_is_never_retried(cfg, operation):
    wire = FlakyObservationWire(cfg)
    wire.post_failure = observation_failure()
    with pytest.raises(LocalError) as error:
        getattr(client(cfg, wire), operation)(payload())
    assert len(wire.post_attempts) == 1
    assert wire.get_timeouts == [5]
    assert error.value.request_diagnostics['category'] == 'timeout'
    assert 'No native operation was retried' in str(error.value)


class PersistentResponse:
    def __init__(self, value, *, status=200, close=False, headers=None):
        self.body = value if isinstance(value, bytes) else json.dumps(value).encode()
        self.status = status
        self.will_close = close
        self.headers = {'Content-Length': str(len(self.body)), 'Connection': 'close' if close else 'keep-alive',
                        'Keep-Alive': 'timeout=5'}
        if headers is not None:
            self.headers = headers
        self.closed = False

    def getheader(self, key, default=None):
        return self.headers.get(key, default)

    def read(self, limit):
        return self.body[:limit]

    def close(self):
        self.closed = True


@pytest.fixture
def persistent_wire(cfg, monkeypatch):
    owner = SimpleNamespace(connections=[], outcomes=[], post_outcomes=[], entered=None, release=None)

    class Connection:
        def __init__(self, host, port, timeout):
            assert host == 'host.docker.internal' and port == 8766
            self.timeout = timeout
            self.sock = SimpleNamespace(settimeout=lambda value: None)
            self.requests = []
            self.closed = False
            owner.connections.append(self)

        def request(self, method, path, *, body=None, headers):
            assert not self.closed
            assert (method, path) in [('GET', '/relay/attestation'), ('POST', '/relay/request')]
            assert method == 'POST' or body is None
            self.requests.append((method, path, deepcopy(headers), body))

        def getresponse(self):
            if owner.entered is not None:
                owner.entered.set()
                assert owner.release.wait(2)
            if self.requests[-1][0] == 'POST':
                body = json.loads(self.requests[-1][3])
                value = ({'model': 'fixture-model', 'count': 4, 'tokens': [1, 2, 3, 4], 'max_model_len': 32768}
                         if body['path'] == '/tokenize' else
                         {'model': 'fixture-model', 'choices': [{'message': {'role': 'assistant', 'content': 'done'},
                                                               'finish_reason': 'stop'}],
                          'usage': {'prompt_tokens': 4, 'completion_tokens': 1}})
                result = owner.post_outcomes.pop(0) if owner.post_outcomes else PersistentResponse(value)
            else:
                result = owner.outcomes.pop(0) if owner.outcomes else PersistentResponse(evidence(cfg))
            if isinstance(result, BaseException):
                raise result
            return result

        def close(self):
            self.closed = True
            self.sock = None

    monkeypatch.setattr(omlx_relay.http.client, 'HTTPConnection', Connection)
    return owner


def test_default_observation_connection_reuses_get_and_refreshes_bearer(cfg, persistent_wire):
    c = omlx.OMLXClient(cfg['models']['remote'])
    c.attestation()
    Path(cfg['models']['remote']['api_key_file']).write_text('rotated-relay-key')
    c.attestation()
    assert len(persistent_wire.connections) == 1
    headers = [request[2] for request in persistent_wire.connections[0].requests]
    assert [item['Host'] for item in headers] == ['host.docker.internal:8766'] * 2
    assert [item['Authorization'] for item in headers] == ['Bearer synthetic-relay-only-key', 'Bearer rotated-relay-key']
    c.close()
    assert persistent_wire.connections[0].closed


def test_server_connection_close_is_respected_without_replaying_get(cfg, persistent_wire):
    persistent_wire.outcomes = [PersistentResponse(evidence(cfg), close=True)]
    c = omlx.OMLXClient(cfg['models']['remote'])
    c.attestation()
    assert persistent_wire.connections[0].closed
    c.attestation()
    assert len(persistent_wire.connections) == 2
    assert [len(connection.requests) for connection in persistent_wire.connections] == [1, 1]


def test_failed_persistent_connection_is_closed_and_only_outer_get_retry_reconnects(cfg, persistent_wire):
    persistent_wire.outcomes = [TimeoutError('synthetic-private')]
    result = omlx.OMLXClient(cfg['models']['remote']).attestation()
    assert len(persistent_wire.connections) == 2
    assert persistent_wire.connections[0].closed
    assert result['observation_transport_recovery']['count'] == 1
    assert result['observation_transport_recovery']['last']['first_failure']['category'] == 'timeout'


def test_two_persistent_transport_failures_do_not_trigger_hidden_replay(cfg, persistent_wire):
    persistent_wire.outcomes = [TimeoutError(), TimeoutError()]
    with pytest.raises(LocalError, match='one read-only GET retry'):
        omlx.OMLXClient(cfg['models']['remote']).attestation()
    assert len(persistent_wire.connections) == 2
    assert all(connection.closed and len(connection.requests) == 1 for connection in persistent_wire.connections)


@pytest.mark.parametrize('outcome,category', [
    (PersistentResponse({}, status=503), 'http_error'),
    (PersistentResponse(b'private-malformed-json'), 'invalid_json'),
    (PersistentResponse([]), 'invalid_response'),
    (PersistentResponse({}, headers={}), 'invalid_response'),
    (PersistentResponse({}, headers={'Content-Length': '2', 'Transfer-Encoding': 'chunked'}), 'invalid_response'),
    (http.client.BadStatusLine('private-invalid-http'), 'invalid_response'),
])
def test_bad_persistent_response_closes_without_observation_retry(cfg, persistent_wire, outcome, category):
    persistent_wire.outcomes = [outcome]
    with pytest.raises(LocalError) as error:
        omlx.OMLXClient(cfg['models']['remote']).attestation()
    assert error.value.request_diagnostics['category'] == category
    assert len(persistent_wire.connections) == 1
    assert persistent_wire.connections[0].closed
    assert 'private-' not in str(error.value)


def test_changed_pinned_identity_closes_persistent_connection(cfg, persistent_wire):
    c = omlx.OMLXClient(cfg['models']['remote'])
    c.attestation()
    changed = evidence(cfg)
    changed['epoch'] = 'changed'
    persistent_wire.outcomes = [PersistentResponse(changed)]
    with pytest.raises(LocalError, match='changed'):
        c.attestation()
    assert persistent_wire.connections[0].closed
    assert len(persistent_wire.connections[0].requests) == 2


def test_native_posts_reuse_dedicated_connection_refresh_auth_and_preserve_envelopes(cfg, persistent_wire):
    c = omlx.OMLXClient(cfg['models']['remote'])
    original = payload()
    assert c.count_tokens(original)['input_tokens'] == 4
    Path(cfg['models']['remote']['api_key_file']).write_text('rotated-relay-key')
    assert c.chat(original)['usage'] == {'prompt_tokens': 4, 'completion_tokens': 1}
    assert len(persistent_wire.connections) == 2
    get, post = persistent_wire.connections
    assert [r[0] for r in get.requests] == ['GET'] * 4
    assert [r[0] for r in post.requests] == ['POST'] * 2
    assert [r[2]['Authorization'] for r in post.requests] == [
        'Bearer synthetic-relay-only-key', 'Bearer rotated-relay-key']
    sent = [json.loads(r[3]) for r in post.requests]
    assert [e['path'] for e in sent] == ['/tokenize', '/chat/completions']
    assert all(e['epoch'] == 'fixture-epoch' and e['identity'] == evidence(cfg)['identity'] for e in sent)
    assert sent[0]['payload'] == {key: original[key] for key in ('model', 'messages', 'chat_template_kwargs')}
    from llmstack.generation_policy import sampler_defaults
    assert sent[1]['payload'] == dict(original, **sampler_defaults(c.model))
    assert original == payload()
    assert all(int(r[2]['Content-Length']) == len(r[3]) for r in post.requests)
    c.close()
    assert get.closed and post.closed


@pytest.mark.parametrize('outcome,category', [
    (TimeoutError('private-timeout'), 'timeout'),
    (OSError(101, 'private-network'), 'socket_failure'),
    (http.client.RemoteDisconnected('private-close'), 'connection_reset'),
    (http.client.BadStatusLine('private-status'), 'invalid_response'),
    (PersistentResponse({}, status=302), 'http_error'),
    (PersistentResponse({}, status=503), 'http_error'),
    (PersistentResponse(b'private-malformed'), 'invalid_json'),
    (PersistentResponse(b'{"value":NaN}'), 'invalid_json'),
    (PersistentResponse(b'{"value":' + b'[' * 2000 + b'0' + b']' * 2000 + b'}'), 'invalid_json'),
    (PersistentResponse([]), 'invalid_response'),
    (PersistentResponse({}, headers={}), 'invalid_response'),
    (PersistentResponse({}, headers={'Content-Length': '2, 2'}), 'invalid_response'),
    (PersistentResponse({}, headers={'Content-Length': '+2'}), 'invalid_response'),
    (PersistentResponse({}, headers={'Content-Length': '2', 'Transfer-Encoding': ''}), 'invalid_response'),
    (PersistentResponse({}, headers={'Content-Length': str(16 * 1024 * 1024 + 1)}), 'response_too_large'),
    (PersistentResponse(b'{}', headers={'Content-Length': '9'}), 'connection_closed'),
])
def test_bad_post_closes_without_redirect_retry_or_resend(cfg, persistent_wire, outcome, category):
    c = omlx.OMLXClient(cfg['models']['remote'])
    persistent_wire.post_outcomes = [outcome]
    with pytest.raises(LocalError) as error:
        c.count_tokens(payload())
    assert error.value.request_diagnostics['category'] == category
    post = persistent_wire.connections[1]
    assert post.closed and len(post.requests) == 1
    assert len(persistent_wire.connections) == 2
    assert len(persistent_wire.connections[0].requests) == 1  # Only the preceding GET.
    assert 'private-' not in str(error.value)
    c.close()


def test_deep_request_json_discards_existing_post_socket_before_any_send(cfg, persistent_wire):
    c = omlx.OMLXClient(cfg['models']['remote'])
    c.count_tokens(payload())
    nested = {}
    for _ in range(2000):
        nested = {'value': nested}
    with pytest.raises(LocalError) as error:
        c._call(c.base_url[:-3] + '/relay/request', nested)
    assert error.value.status == 400
    assert persistent_wire.connections[1].closed
    assert len(persistent_wire.connections[1].requests) == 1
    c.close()


def test_completed_post_with_connection_close_opens_only_for_next_request(cfg, persistent_wire):
    c = omlx.OMLXClient(cfg['models']['remote'])
    persistent_wire.post_outcomes = [PersistentResponse({}, close=True)]
    assert c.request('/tokenize', payload()) == {}
    assert persistent_wire.connections[1].closed
    c.request('/tokenize', payload())
    assert [len(x.requests) for x in persistent_wire.connections] == [4, 1, 1]
    c.close()


@pytest.mark.parametrize('lease', [None, '', 'timeout=bogus', 'timeout=5, timeout=5', 'timeout=inf', 'timeout=-1'])
def test_invalid_or_missing_post_lease_closes_after_valid_response(cfg, persistent_wire, lease):
    headers = {'Content-Length': '2', 'Connection': 'keep-alive'}
    if lease is not None:
        headers['Keep-Alive'] = lease
    persistent_wire.post_outcomes = [PersistentResponse({}, headers=headers)]
    c = omlx.OMLXClient(cfg['models']['remote'])
    assert c.request('/tokenize', payload()) == {}
    assert persistent_wire.connections[1].closed
    assert len(persistent_wire.connections[1].requests) == 1
    c.close()


@pytest.mark.parametrize('slow_body', [False, True])
def test_post_lease_expires_before_send_and_does_not_restart_after_slow_body(cfg, persistent_wire, monkeypatch, slow_body):
    clock = [100.0]
    monkeypatch.setattr(omlx_relay.time, 'monotonic', lambda: clock[0])
    c = omlx.OMLXClient(cfg['models']['remote'])
    if slow_body:
        response = PersistentResponse({})
        def read(limit):
            clock[0] += 6
            return response.body[:limit]
        response.read = read
        persistent_wire.post_outcomes = [response]
    c.request('/tokenize', payload())
    first = persistent_wire.connections[1]
    assert first.closed is slow_body
    if not slow_body:
        clock[0] += 6
    c.request('/tokenize', payload())
    assert first.closed and len(first.requests) == 1
    assert len(persistent_wire.connections) == 3
    assert len(persistent_wire.connections[2].requests) == 1
    c.close()


def test_post_lock_times_out_without_parallel_send_or_disrupting_active_call(cfg, persistent_wire):
    c = omlx.OMLXClient(cfg['models']['remote'])
    persistent_wire.entered, persistent_wire.release = threading.Event(), threading.Event()
    body = {'path': '/tokenize', 'payload': payload(), 'epoch': 'fixture-epoch', 'identity': evidence(cfg)['identity']}
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(c._call, c.base_url[:-3] + '/relay/request', body)
        assert persistent_wire.entered.wait(1)
        try:
            second = pool.submit(c._call, c.base_url[:-3] + '/relay/request', body, timeout=.02)
            with pytest.raises(LocalError) as error:
                second.result(timeout=1)
            assert error.value.request_diagnostics['category'] == 'timeout'
            assert len(persistent_wire.connections) == 1
            assert len(persistent_wire.connections[0].requests) == 1
            assert not persistent_wire.connections[0].closed
        finally:
            persistent_wire.release.set()
        assert first.result(timeout=1)['count'] == 4
    c.close()


def test_changed_epoch_rejects_before_another_post(cfg, persistent_wire):
    c = omlx.OMLXClient(cfg['models']['remote'])
    c.count_tokens(payload())
    changed = evidence(cfg)
    changed['epoch'] = 'another-epoch'
    persistent_wire.outcomes = [PersistentResponse(changed)]
    with pytest.raises(LocalError, match='changed'):
        c.chat(payload())
    assert persistent_wire.connections[0].closed
    assert len(persistent_wire.connections[1].requests) == 1
    c.close()
    assert all(connection.closed for connection in persistent_wire.connections)


def test_persistent_post_tokenizer_failure_preserves_generation_budget_and_uncertainty(cfg, persistent_wire, tmp_path):
    from llmstack.three_loop import native_budget
    cfg['workflow'].update(engine='three_loop', three_loop={
        'run_dir': str(tmp_path / 'run'), 'max_run_seconds': 3600,
        'max_native_calls': 2, 'max_total_tokens': 100000})
    native_budget.initialize(cfg)
    engine = Engine(cfg, 'remote', 'gateway-key')
    request = {'model': 'remote', 'messages': payload()['messages'], 'max_tokens': 16}
    engine.generate(request)
    ledger = tmp_path / 'run' / 'native-budget.json'
    settled = json.loads(ledger.read_text())
    assert settled['native_calls'] == 1 and settled['input_tokens'] == 4
    assert settled['output_tokens'] == 1 and settled['pending'] is None
    persistent_wire.post_outcomes = [TimeoutError()]
    with pytest.raises(LocalError):
        engine.generate(request)
    assert engine.poisoned and json.loads(ledger.read_text()) == settled
    posts = sum(len(c.requests) for c in persistent_wire.connections if c.requests[0][0] == 'POST')
    assert posts == 3  # Successful tokenize + chat, then one failed tokenize.
    with pytest.raises(LocalError, match='uncertain'):
        engine.generate(request)
    assert sum(len(c.requests) for c in persistent_wire.connections if c.requests[0][0] == 'POST') == posts
    engine.omlx.close()


def test_observation_lock_is_bounded_without_parallel_use_of_connection(cfg, persistent_wire):
    c = omlx.OMLXClient(cfg['models']['remote'])
    persistent_wire.entered = threading.Event()
    persistent_wire.release = threading.Event()
    with ThreadPoolExecutor(max_workers=2) as pool:
        first = pool.submit(c.attestation)
        assert persistent_wire.entered.wait(1)
        try:
            second = pool.submit(c.attestation, timeout=.02)
            with pytest.raises(LocalError) as error:
                second.result(timeout=1)
            assert error.value.request_diagnostics['category'] == 'timeout'
            assert error.value.request_diagnostics['stage'] == 'request'
            assert len(persistent_wire.connections) == 1
            assert len(persistent_wire.connections[0].requests) == 1
        finally:
            persistent_wire.release.set()
        assert first.result(timeout=1)['epoch'] == 'fixture-epoch'


def test_factory_and_get_preflight_preserve_host_paths_without_local_file_access(cfg, monkeypatch):
    wire = Wire(cfg)
    c = client(cfg, wire)
    assert isinstance(c, OMLXRelayClient)
    monkeypatch.setattr(omlx, 'OMLXClient', lambda *a, **k: c)
    def forbidden(*a, **k): pytest.fail('host paths and host PID must never be inspected in container')
    monkeypatch.setattr(omlx, '_metadata', forbidden)
    monkeypatch.setattr(omlx_runtime, 'listener_identity', forbidden)
    report = session.inspect_backend(cfg, 'remote')
    assert report['assets']['target'] == '/host-only/model'
    assert report['target_capacity']['capacity_accepted'] is None
    assert report['target_capacity']['capacity_scope'] == CAPACITY_SCOPE
    assert all(url.endswith('/relay/attestation') and body is None for url, body in wire.calls)
    assert c.check_contract()['token_count_contract'] == 'tokenize-v1'


@pytest.mark.parametrize('override', [
    {'base_url': 'http://example.invalid:8766/v1'}, {'base_url': 'http://127.0.0.1:8766/v1'},
    {'base_url': 'https://host.docker.internal:8766/v1'}, {'auth': 'none'},
    {'target': '~/model'}, {'target': '/host/../model'}, {'transport': 'unknown'},
])
def test_remote_transport_requires_explicit_restricted_endpoint_auth_and_host_paths(cfg, override):
    with pytest.raises(LocalError):
        omlx.validate_model(dict(cfg['models']['remote'], **override))


def test_native_count_and_chat_keep_tool_transcript_and_native_response(cfg):
    wire = Wire(cfg)
    c = client(cfg, wire)
    request = payload()
    request['tools'] = [{'type': 'function', 'function': {'name': 'lookup', 'parameters': {'type': 'object'}}}]
    request['messages'] += [
        {'role': 'assistant', 'content': '', 'tool_calls': [{'id': 'call-1', 'type': 'function',
                                                          'function': {'name': 'lookup', 'arguments': '{}'}}]},
        {'role': 'tool', 'tool_call_id': 'call-1', 'content': 'complete tool result preserved'},
    ]
    original = deepcopy(request)
    assert c.count_tokens(request)['input_tokens'] == 4
    assert c.chat(request)['id'] == 'fixture-response'
    posts = [body for _, body in wire.calls if body is not None]
    assert [p['path'] for p in posts] == ['/tokenize', '/chat/completions']
    for post in posts:
        assert post['payload']['messages'] == request['messages']
        assert post['payload']['tools'] == request['tools']
    assert request == original


@pytest.mark.parametrize('change', [
    lambda e: e.update(epoch='replacement'),
    lambda e: e['identity'].update(pid=987655),
    lambda e: e['identity'].update(create_time=12345.001),
    lambda e: e['assets'].update(asset_fingerprint_sha256='c' * 64),
    lambda e: e['settings'].update(settings_fingerprint_sha256='d' * 64),
    lambda e: e.update(sampled_at=time.time() - 11),
    lambda e: e.update(sampled_at=time.time() + 20),
    lambda e: e['identity'].update(namespace='container'),
    lambda e: e['memory'].update(observation_complete=False),
    lambda e: e.update(request_state='uncertain'),
    lambda e: e.update(accepting_requests=False),
    lambda e: e.update(contract_verified_at=None),
    lambda e: e.update(contract_verified_at=True),
    lambda e: e.update(contract_verified_at=time.time() + 20),
    lambda e: e.update(contract_verification_pending=None),
    lambda e: e.update(contract_verification_scope=None),
])
def test_stale_or_changed_attestation_rejected_before_native_post(cfg, change):
    wire = Wire(cfg)
    c = client(cfg, wire)
    c.attestation()
    change(wire.evidence)
    with pytest.raises(LocalError) as error:
        c.count_tokens(payload())
    assert error.value.status == 503
    assert all(body is None for _, body in wire.calls)


def test_changed_identity_after_post_rejects_response_without_retry(cfg):
    wire = Wire(cfg)
    wire.mutate_after_post = lambda e: e['identity'].update(create_time=12346.0)
    with pytest.raises(LocalError, match='changed'):
        client(cfg, wire).chat(payload())
    assert len([body for _, body in wire.calls if body is not None]) == 1


@pytest.mark.parametrize('status', [409, 502, 503])
def test_failed_native_count_poisons_engine_without_retry_or_chat(cfg, status):
    wire = Wire(cfg)
    wire.failure = status
    client(cfg, wire)
    engine = Engine(cfg, 'remote', 'synthetic-gateway-key')
    request = dict(payload(), model='remote')
    request.pop('chat_template_kwargs')  # Public gateway constructs native-only options itself.
    with pytest.raises(LocalError):
        engine.generate(request)
    assert engine.poisoned
    posts = [body for _, body in wire.calls if body is not None]
    assert len(posts) == 1 and posts[0]['path'] == '/tokenize'
    with pytest.raises(LocalError):
        engine.generate(request)
    assert len([body for _, body in wire.calls if body is not None]) == 1


def test_native_exact_count_remains_final_admission_gate(cfg):
    wire = Wire(cfg)
    wire.count = cfg['context_tokens']
    client(cfg, wire)
    engine = Engine(cfg, 'remote', 'synthetic-gateway-key')
    request = dict(payload(), model='remote')
    request.pop('chat_template_kwargs')
    with pytest.raises(LocalError, match='Context budget exceeded'):
        engine.generate(request)
    assert [body['path'] for _, body in wire.calls if body is not None] == ['/tokenize']
    assert not engine.poisoned


def test_gateway_attestation_change_closes_session_before_native_count(cfg):
    wire = Wire(cfg)
    c = client(cfg, wire)
    c.attestation()
    wire.evidence['epoch'] = 'changed-relay'
    engine = Engine(cfg, 'remote', 'synthetic-gateway-key')
    request = dict(payload(), model='remote')
    request.pop('chat_template_kwargs')
    with pytest.raises(LocalError):
        engine.generate(request)
    assert engine.poisoned
    assert all(body is None for _, body in wire.calls)


def test_reattach_requires_deliberate_external_restart_even_if_relay_epoch_changes(cfg):
    e = evidence(cfg)
    previous = {'backend_ownership': 'external', 'host_backend_identity': deepcopy(e['identity']),
                'generation_state_uncertain': True, 'relay_epoch': 'old-relay'}
    with pytest.raises(LocalError, match='timeout is not cancellation'):
        assert_safe_remote_reattach(e, previous)
    e['identity']['create_time'] += 1
    assert_safe_remote_reattach(e, previous)


def test_attach_rejects_active_host_request_even_without_a_previous_container_record(cfg):
    e = evidence(cfg)
    e['request_state'] = 'active'
    with pytest.raises(LocalError, match='active or uncertain'):
        assert_safe_remote_reattach(e, None)


def recovery_evidence(cfg):
    attested = evidence(cfg)
    previous = {'backend_ownership': 'external', 'session_id': 'old-session',
                'host_backend_identity': deepcopy(attested['identity']),
                'generation_state_uncertain': True, 'relay_epoch': 'old-epoch'}
    attested['predecessor'] = {
        'epoch': previous['relay_epoch'], 'identity': deepcopy(attested['identity']),
        'status': 'idle', 'idle_persisted_at': time.time() - 60,
        'proof': 'durable-idle-before-epoch-rotation-v1',
    }
    return attested, previous


def test_durable_idle_predecessor_reconciles_without_changing_previous_failure(cfg):
    attested, previous = recovery_evidence(cfg)
    before = deepcopy(previous)
    report = assert_safe_remote_reattach(attested, previous)
    assert report['method'] == 'durable-idle-predecessor'
    assert report['previous_session_id'] == 'old-session'
    assert report['previous_relay_epoch'] == 'old-epoch'
    assert report['relay_epoch'] == 'fixture-epoch'
    assert report['native_restart_required'] is False
    assert 'last_completed_operation_id' not in report['predecessor']  # Never invent legacy evidence.
    assert previous == before and previous['generation_state_uncertain']


@pytest.mark.parametrize('change', [
    lambda e, p: e.update(predecessor=None),
    lambda e, p: e.update(epoch=p['relay_epoch']),
    lambda e, p: e.update(request_state='active'),
    lambda e, p: e.update(accepting_requests=False),
    lambda e, p: e['predecessor'].update(epoch='unrelated'),
    lambda e, p: e['predecessor'].update(status='active'),
    lambda e, p: e['predecessor'].update(status='uncertain'),
    lambda e, p: e['predecessor'].update(proof='operator-cleared'),
    lambda e, p: e['predecessor'].update(idle_persisted_at=None),
    lambda e, p: e['predecessor'].update(idle_persisted_at=True),
    lambda e, p: e['predecessor'].update(idle_persisted_at=time.time() + 20),
    lambda e, p: e['predecessor']['identity'].update(create_time=12345.001),
    lambda e, p: p.pop('relay_epoch'),
    lambda e, p: p.pop('host_backend_identity'),
])
def test_uncertain_controller_requires_exact_idle_predecessor_proof(cfg, change):
    attested, previous = recovery_evidence(cfg)
    change(attested, previous)
    with pytest.raises(LocalError) as error:
        assert_safe_remote_reattach(attested, previous)
    assert error.value.status == 503


def test_contract_age_is_explicit_while_live_host_memory_stays_fresh(cfg):
    wire = Wire(cfg)
    wire.evidence.update(request_state='active', contract_verification_pending=True,
                         contract_verified_at=time.time() - 600)
    attested = client(cfg, wire).attestation()
    fields = observation_fields(attested)
    assert fields['host_contract_verified_at'] < fields['host_relay_sampled_at'] - 590
    assert fields['host_contract_verification_pending'] is True
    assert 'live identity/memory only' in fields['host_contract_verification_scope']
    assert all(body is None for _, body in wire.calls)


def test_predecessor_cannot_change_within_a_pinned_relay_epoch(cfg):
    wire = Wire(cfg)
    c = client(cfg, wire)
    c.attestation()
    wire.evidence['predecessor'] = recovery_evidence(cfg)[0]['predecessor']
    with pytest.raises(LocalError, match='changed'):
        c.attestation()


class Telemetry:
    def __init__(self, **values): self.values = values
    def snapshot(self): return deepcopy(self.values)
    def update(self, **values): self.values.update(values)
    def event(self, *args, **kwargs): pass


def test_remote_budget_never_looks_up_host_pid_or_certifies_total_mac_capacity(cfg, monkeypatch):
    wire = Wire(cfg)
    client(cfg, wire)
    manager = SimpleNamespace(pid=10, create_time=lambda: 100.0, children=lambda **kw: [],
                              memory_info=lambda: SimpleNamespace(rss=1234))
    def local_process(pid):
        assert pid == 10, 'host PID must never enter container psutil'
        return manager
    monkeypatch.setattr(resources.psutil, 'Process', local_process)
    monkeypatch.setattr(resources.psutil, 'swap_memory', lambda: SimpleNamespace(used=0))
    monkeypatch.setattr(resources, '_container_cgroup', lambda: {
        'version': 2, 'memory_current_bytes': 10000, 'memory_max_bytes': 8 * resources.GIB,
        'memory_swap_current_bytes': 0, 'scope': 'container cgroup only'})
    telemetry = Telemetry(manager_pid=10, manager_create_time=100.0, backend_pid=None,
                          backend_ownership='external', host_backend_identity=wire.evidence['identity'])
    monitor = resources.BudgetMonitor(cfg, telemetry)
    report = monitor.sample()
    assert report['violation'] is None and report['observation_complete']
    assert report['capacity_accepted'] is None and report['capacity_scope'] == CAPACITY_SCOPE
    assert report['workload_charge_bytes'] is None
    assert report['container_rss_bytes'] == 1234 and report['native_rss_bytes'] == 20 * resources.GIB
    wire.evidence['memory']['native_rss_bytes'] = 60 * resources.GIB
    assert 'host native RSS' in monitor.sample()['violation']


def test_remote_memory_observation_failure_stops_without_claiming_zero_host_rss(cfg, monkeypatch):
    wire = Wire(cfg)
    wire.evidence['sampled_at'] = time.time() - 11
    client(cfg, wire)
    monkeypatch.setattr(resources.psutil, 'swap_memory', lambda: SimpleNamespace(used=0))
    monkeypatch.setattr(resources, '_root_process', lambda *a: (None, None))
    monkeypatch.setattr(resources, '_collect_psutil', lambda *a: ({}, []))
    telemetry = Telemetry(backend_pid=None, backend_ownership='external')
    result = resources.BudgetMonitor(cfg, telemetry).sample()
    assert result['violation'] and not result['observation_complete']
    assert result['native_rss_bytes'] is None
    assert result['capacity_accepted'] is None
    assert 'not terminated' in result['breach_action']
    assert result['violation_kind'] == 'observation'
    message = resources.violation_message(result['violation'], result['violation_kind'])
    assert message.startswith('Resource observation failed:')
    assert 'Target capacity exceeded' not in message


def test_remote_weight_preflight_uses_host_size_not_container_files(cfg):
    wire = Wire(cfg)
    wire.evidence['memory']['weight_payload_bytes'] = 60 * resources.GIB
    client(cfg, wire)
    with pytest.raises(LocalError, match='Host weight payload'):
        resources.preflight(cfg)


def test_host_relay_native_allowance_never_overrides_the_client_16g_policy(cfg):
    wire = Wire(cfg)
    wire.evidence['memory'].update(weight_payload_bytes=5 * resources.GIB,
                                   native_limit_effective_gib=55, native_limit_nominal_gib=50,
                                   native_limit_tolerance_percent=10)
    client(cfg, wire)
    cfg['resources'] = dict(resources.policy16(), native_limit_tolerance_percent=10)
    report = resources.preflight(cfg)
    assert report['native_limit_nominal_gib'] == 10
    assert report['native_limit_effective_gib'] == 11
    assert report['host_relay_memory']['native_limit_effective_gib'] == 55
    assert report['capacity_accepted'] is None


def test_cgroup_unknown_is_not_zero_and_actual_max_is_explicit(tmp_path):
    assert resources._container_cgroup(tmp_path)['memory_current_bytes'] is None
    (tmp_path / 'memory.current').write_text('1234')
    (tmp_path / 'memory.max').write_text('max')
    report = resources._container_cgroup(tmp_path)
    assert report['version'] == 2 and report['memory_current_bytes'] == 1234
    assert report['memory_max_bytes'] is None


@pytest.mark.parametrize('outcome', ['shutdown', 'host-identity-lost', 'stop-in-flight'])
def test_remote_session_never_looks_up_or_terminates_host_pid(cfg, monkeypatch, outcome):
    wire = Wire(cfg)
    client(cfg, wire)
    cfg['resources']['enabled'] = False
    telemetry = Telemetry()
    threads = []
    class FakeEngine:
        def __init__(self, *args):
            self.poisoned = False
            self.tool_gate_passed = False
            self.in_flight = outcome == 'stop-in-flight'
        def worker_failed(self, reason): self.poisoned = True
        def probe(self, **kwargs): pytest.fail('discovery must not invoke a model probe')
    class Event:
        stopped = False
        def set(self): self.stopped = True
        def wait(self, seconds): return self.stopped
    class Thread:
        def __init__(self, target, **kwargs): self.target = target
        def start(self): threads.append(self.target)
    class Server:
        def __init__(self, engine): self.engine = engine
        def shutdown(self): pass
        def server_close(self): pass
        def serve_forever(self, **kwargs):
            if outcome == 'host-identity-lost':
                wire.evidence['identity']['create_time'] += 1
                next(t for t in threads if t.__name__ == 'watch')()
            else:
                self.engine.stop_callback()
    def forbidden(*args, **kwargs): pytest.fail('host relay must not spawn, inspect or terminate native host process')
    monkeypatch.setattr(session, 'Engine', FakeEngine)
    monkeypatch.setattr(session, 'build_server', Server)
    monkeypatch.setattr(session.threading, 'Event', Event)
    monkeypatch.setattr(session.threading, 'Thread', Thread)
    monkeypatch.setattr(session.subprocess, 'Popen', forbidden)
    monkeypatch.setattr(session, 'stop_owned_process', forbidden)
    monkeypatch.setattr(omlx_runtime, 'listener_identity', forbidden)
    monkeypatch.setattr(omlx_runtime, 'assert_listener', forbidden)
    provenance = {'ownership': 'external', 'command': [], 'base_url': cfg['models']['remote']['base_url']}
    code = session._run_owned(cfg, 'remote', provenance, telemetry)
    assert code == (0 if outcome == 'shutdown' else 1)
    assert telemetry.values['backend_pid'] is None
    assert telemetry.values['backend_create_time'] is None
    assert telemetry.values['host_backend_identity']['namespace'] == 'macos-host'
    assert telemetry.values['host_backend_identity']['pid'] == 987654
    assert telemetry.values['generation_state_uncertain'] is (outcome != 'shutdown')
    assert '_external_backend_identity' not in cfg
    assert all(body is None for _, body in wire.calls)


def test_dashboard_host_identity_and_epoch_bind_events_without_psutil_host_pid(cfg, monkeypatch):
    from llmstack.tools import dflash_dashboard as dashboard
    from rich.console import Console
    e = evidence(cfg)
    state = SessionState(cfg, cfg['_session_id'])
    state.update(phase='ready', tool_gate_passed=True, host_backend_identity=e['identity'],
                 relay_epoch=e['epoch'], host_relay_sampled_at=e['sampled_at'], host_memory=e['memory'])
    def local_process(pid, born):
        assert pid != e['identity']['pid'], 'dashboard must not inspect host PID in container'
        if pid is None: return None
        return SimpleNamespace(memory_info=lambda: SimpleNamespace(rss=1234))
    monkeypatch.setattr(dashboard.ManagedMonitor, '_process', staticmethod(local_process))
    state.event('request', status='ok', usage={'prompt_tokens': 4, 'completion_tokens': 1},
                native_model='fixture-model', native_identity='match', wall_seconds=1.0)
    other = json.loads(Path(state.events_path).read_text().splitlines()[-1])
    other['relay_epoch'] = 'different-relay'
    with Path(state.events_path).open('a') as stream:
        stream.write(json.dumps(other) + '\n')
    monitor = dashboard.ManagedMonitor(cfg['_path'])
    snap = monitor.snapshot()
    assert snap['backend_identity_verified'] and snap['effective_tool_gate']
    assert len(snap['requests']) == 1 and snap['ignored_events'] == 1
    output = io.StringIO()
    Console(file=output, width=160, height=60, color_system=None).print(monitor.render(snap, height=60))
    assert 'macos-host' in output.getvalue()
    state.update(host_relay_sampled_at=time.time() - 20)
    assert not monitor.snapshot()['effective_tool_gate']
