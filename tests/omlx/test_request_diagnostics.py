"""Transport fault fixtures: no sockets, model loads, retries or secret logging."""
import errno
import http.client
import io
import json
import socket
from types import SimpleNamespace
import urllib.error

import pytest

from llmstack import omlx
from llmstack.m4.common import LocalError


SECRET = 'synthetic-private-prompt-and-bearer'


class Response:
    def __init__(self, outcome):
        self.outcome = outcome

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, limit):
        if isinstance(self.outcome, BaseException):
            raise self.outcome
        return self.outcome


@pytest.mark.parametrize('phase,outcome,category,origin', [
    ('open', TimeoutError(SECRET), 'timeout', 'local_transport'),
    ('open', urllib.error.URLError(TimeoutError(SECRET)), 'timeout', 'local_transport'),
    ('open', urllib.error.URLError(socket.gaierror(socket.EAI_AGAIN, SECRET)), 'dns_failure', 'local_transport'),
    ('open', socket.gaierror(socket.EAI_NONAME, SECRET), 'dns_failure', 'local_transport'),
    ('open', urllib.error.URLError(ConnectionRefusedError(errno.ECONNREFUSED, SECRET)),
     'connection_refused', 'local_transport'),
    ('open', urllib.error.URLError(SECRET), 'socket_failure', 'local_transport'),
    ('open', urllib.error.HTTPError('http://private/' + SECRET, 502, SECRET, {}, io.BytesIO(SECRET.encode())),
     'http_error', 'remote_http'),
    ('body', TimeoutError(SECRET), 'timeout', 'local_transport'),
    ('body', ConnectionResetError(errno.ECONNRESET, SECRET), 'connection_reset', 'local_transport'),
    ('body', http.client.IncompleteRead(SECRET.encode(), 100), 'connection_closed', 'local_transport'),
    ('body', SECRET.encode(), 'invalid_json', 'local_response'),
])
def test_request_failure_identifies_phase_and_origin_without_exposing_exception(monkeypatch, phase, outcome, category, origin):
    calls = []

    def open_request(request, timeout):
        calls.append((request.get_method(), timeout))
        if phase == 'open':
            raise outcome
        return Response(outcome)

    monkeypatch.setattr(omlx.urllib.request, 'build_opener', lambda *a: SimpleNamespace(open=open_request))
    clock = iter((100.0, 105.125))
    monkeypatch.setattr(omlx.time, 'monotonic', lambda: next(clock))
    with pytest.raises(LocalError) as error:
        omlx._request_json('http://private/' + SECRET, {'prompt': SECRET}, token=SECRET, timeout=5)
    details = error.value.request_diagnostics
    assert error.value.status == 502
    assert details['category'] == category
    assert details['origin'] == origin
    assert details['stage'] == ('connect_or_headers' if phase == 'open' else
                                'decode' if category == 'invalid_json' else 'body')
    assert details['elapsed_seconds'] == 5.125
    assert details['timeout_seconds'] == 5
    assert details.get('http_status') == (502 if origin == 'remote_http' else None)
    if category == 'dns_failure':
        reason = outcome.reason if isinstance(outcome, urllib.error.URLError) else outcome
        assert details['error_type'] == 'gaierror'
        assert details['errno'] == reason.errno
    assert SECRET not in str(error.value) + json.dumps(details)
    assert 'category=' + category in str(error.value)
    assert error.value.__suppress_context__
    assert calls == [('POST', 5)]


def model():
    return {'type': 'omlx', 'ownership': 'external', 'base_url': 'http://127.0.0.1:8000/v1',
            'api_model': 'fixture', 'target': '/fixture/model', 'tokenizer_path': '/fixture/model',
            'auth': 'none'}


def test_client_wrapper_preserves_only_safe_diagnostics_in_existing_error_message(monkeypatch):
    monkeypatch.setattr(omlx.time, 'monotonic', lambda: 100.0)

    def requester(*args, **kwargs):
        error = LocalError(SECRET, 502)
        error.request_diagnostics = {
            'category': 'timeout', 'origin': 'local_transport', 'stage': 'body',
            'elapsed_seconds': 5.125, 'timeout_seconds': 5, 'http_status': 502,
            'url': SECRET, 'headers': {'Authorization': SECRET}, 'exception': SECRET,
        }
        raise error

    with pytest.raises(LocalError) as error:
        omlx.OMLXClient(model(), requester=requester).health(timeout=5)
    assert error.value.request_diagnostics == {
        'category': 'timeout', 'origin': 'local_transport', 'stage': 'body',
        'elapsed_seconds': 5.125, 'timeout_seconds': 5,
    }
    assert 'category=timeout' in str(error.value)
    assert 'stage=body' in str(error.value)
    assert SECRET not in str(error.value)


@pytest.mark.parametrize('bad_number', [float('nan'), float('inf'), -1, True, 10 ** 1000, SECRET])
def test_custom_transport_cannot_inject_diagnostic_values_or_status(monkeypatch, bad_number):
    monkeypatch.setattr(omlx.time, 'monotonic', lambda: 100.0)

    def requester(*args, **kwargs):
        error = LocalError(SECRET, SECRET)
        error.request_diagnostics = dict(category=SECRET, origin=SECRET, stage=[SECRET],
                                         elapsed_seconds=bad_number, timeout_seconds=bad_number,
                                         http_status=SECRET, arbitrary=SECRET)
        raise error

    with pytest.raises(LocalError) as error:
        omlx.OMLXClient(model(), requester=requester).health(timeout=5)
    assert error.value.status == 502
    assert error.value.request_diagnostics == {
        'category': 'request_failure', 'origin': 'unknown', 'stage': 'request',
        'elapsed_seconds': 0.0, 'timeout_seconds': 5,
    }
    assert SECRET not in str(error.value)


def test_wrapper_retains_received_http_status_as_distinct_from_local_timeout(monkeypatch):
    def open_request(*args, **kwargs):
        raise urllib.error.HTTPError('http://private/' + SECRET, 503, SECRET, {}, io.BytesIO(SECRET.encode()))

    monkeypatch.setattr(omlx.urllib.request, 'build_opener', lambda *a: SimpleNamespace(open=open_request))
    with pytest.raises(LocalError) as error:
        omlx.OMLXClient(model()).health(timeout=5)
    assert error.value.status == 503
    assert error.value.request_diagnostics['http_status'] == 503
    assert error.value.request_diagnostics['origin'] == 'remote_http'
    assert error.value.request_diagnostics['category'] == 'http_error'
    assert SECRET not in str(error.value)


def native_error_body(code='prefill_memory_exceeded'):
    # Native 0.8.5's structured rejection, including fields we must never expose.
    return json.dumps({'type': 'error', 'error': {
        'omlx_code': code, 'code': code, 'type': 'invalid_request_error',
        'message': SECRET, 'param': None, 'estimated_bytes': 123, 'limit_bytes': 100,
        'arbitrary': SECRET}, 'headers': {'Authorization': SECRET}}).encode()


@pytest.mark.parametrize('status,body,expected', [
    (400, native_error_body(), 'prefill_memory_exceeded'),
    (500, native_error_body(), None),
    (400, native_error_body('prefill_memory_aborted'), None),
    (400, native_error_body(SECRET), None),
    (400, json.dumps({'error': {'omlx_code': 'prefill_memory_exceeded'}}).encode(), None),
    (400, json.dumps({'type': 'error', 'error': {'code': 'prefill_memory_exceeded', 'message': SECRET}}).encode(), None),
    (400, json.dumps({'type': 'error', 'error': SECRET}).encode(), None),
    (400, b'[]', None),
    (400, b'{"type":"error",', None),
    (400, b'\xff' + SECRET.encode(), None),
    (400, native_error_body() + b' ' * 8192, None),
    (400, native_error_body()[:-1] + b', "extra": NaN}', None),
])
def test_native_memory_admission_diagnostic_is_bounded_and_redacted(monkeypatch, status, body, expected):
    reads, calls = [], []

    class TrackedBody(io.BytesIO):
        def read(self, size=-1):
            reads.append(size)
            assert size == 8193
            return super().read(size)

    stream = TrackedBody(body)

    def open_request(request, timeout):
        calls.append((request.get_method(), timeout))
        raise urllib.error.HTTPError(request.full_url, status, SECRET, {}, stream)

    monkeypatch.setattr(omlx.urllib.request, 'build_opener', lambda *a: SimpleNamespace(open=open_request))
    with pytest.raises(LocalError) as error:
        omlx.OMLXClient(model()).request('/chat/completions', {'prompt': SECRET}, timeout=5)
    details = error.value.request_diagnostics
    assert error.value.status == status
    assert details['category'] == 'http_error' and details['origin'] == 'remote_http'
    assert details['http_status'] == status
    assert details.get('native_error_code') == expected
    assert set(details) == {'category', 'origin', 'stage', 'elapsed_seconds', 'timeout_seconds', 'http_status'} | (
        {'native_error_code'} if expected else set())
    assert SECRET not in str(error.value) + json.dumps(details)
    assert calls == [('POST', 5)]  # Classification must not resubmit a rejection.
    assert reads == ([8193] if status == 400 else [])
    assert stream.closed


@pytest.mark.parametrize('failure', [TimeoutError(SECRET), http.client.IncompleteRead(SECRET.encode()), OSError(SECRET)])
def test_failed_native_error_body_read_preserves_redacted_http_failure(monkeypatch, failure):
    class BrokenBody(io.BytesIO):
        def read(self, size=-1):
            assert size == 8193
            raise failure

    stream = BrokenBody()

    def open_request(*args, **kwargs):
        raise urllib.error.HTTPError('http://private/' + SECRET, 400, SECRET, {}, stream)

    monkeypatch.setattr(omlx.urllib.request, 'build_opener', lambda *a: SimpleNamespace(open=open_request))
    with pytest.raises(LocalError) as error:
        omlx.OMLXClient(model()).request('/chat/completions', {'prompt': SECRET})
    assert error.value.status == 400
    assert error.value.request_diagnostics['category'] == 'http_error'
    assert 'native_error_code' not in error.value.request_diagnostics
    assert SECRET not in str(error.value)
    assert stream.closed


@pytest.mark.parametrize('override', [
    {'native_error_code': SECRET}, {'native_error_code': ['prefill_memory_exceeded']},
    {'origin': 'local_transport'}, {'http_status': 503}, {'category': 'timeout'},
])
def test_native_code_requires_exact_http_rejection_diagnostics(override):
    details = dict(category='http_error', origin='remote_http', http_status=400,
                   native_error_code='prefill_memory_exceeded', body=SECRET)
    details.update(override)
    safe = omlx._safe_request_diagnostics(details)
    assert 'native_error_code' not in safe and SECRET not in json.dumps(safe)


def test_valid_response_remains_unchanged(monkeypatch):
    monkeypatch.setattr(omlx.urllib.request, 'build_opener',
                        lambda *a: SimpleNamespace(open=lambda *a, **k: Response(b'{"status":"healthy"}')))
    assert omlx.OMLXClient(model()).health() == {'status': 'healthy'}


def test_dns_type_and_errno_survive_wrapper_without_exception_text(monkeypatch):
    def open_request(*args, **kwargs):
        raise urllib.error.URLError(socket.gaierror(socket.EAI_AGAIN, SECRET))

    monkeypatch.setattr(omlx.urllib.request, 'build_opener', lambda *a: SimpleNamespace(open=open_request))
    with pytest.raises(LocalError) as error:
        omlx.OMLXClient(model()).health(timeout=5)
    assert error.value.request_diagnostics['category'] == 'dns_failure'
    assert error.value.request_diagnostics['error_type'] == 'gaierror'
    assert error.value.request_diagnostics['errno'] == socket.EAI_AGAIN
    assert 'error_type=gaierror' in str(error.value)
    assert 'errno=' + str(socket.EAI_AGAIN) in str(error.value)
    assert SECRET not in str(error.value)


@pytest.mark.parametrize('code', [True, 65536, -65536, float('nan'), SECRET])
def test_custom_error_type_and_errno_are_allowlisted(code):
    assert omlx._safe_request_diagnostics({'origin': 'local_transport', 'error_type': SECRET, 'errno': code}) == {
        'origin': 'local_transport',
    }
    assert omlx._safe_request_diagnostics({'origin': 'remote_http', 'errno': 5}) == {'origin': 'remote_http'}


@pytest.mark.parametrize('exception_type', [
    http.client.BadStatusLine, http.client.LineTooLong, http.client.UnknownProtocol,
])
@pytest.mark.parametrize('wrapped', [False, True])
def test_malformed_http_is_not_a_retryable_observation_failure(tmp_path, monkeypatch, exception_type, wrapped):
    key = tmp_path / 'relay.key'
    key.write_text('synthetic-relay-key')
    key.chmod(0o600)
    relay_model = dict(model(), transport='host-relay-v1',
                       base_url='http://host.docker.internal:8766/v1', auth='bearer', api_key_file=str(key))
    calls = []

    def open_request(request, **kwargs):
        calls.append(request.get_method())
        error = exception_type(SECRET)
        raise urllib.error.URLError(error) if wrapped else error

    monkeypatch.setattr(omlx.urllib.request, 'build_opener', lambda *a: SimpleNamespace(open=open_request))
    with pytest.raises(LocalError) as error:
        omlx.OMLXClient(relay_model, requester=omlx._request_json).attestation()
    assert calls == ['GET']
    assert error.value.request_diagnostics['category'] == 'invalid_response'
    assert error.value.request_diagnostics['origin'] == 'local_response'
    assert SECRET not in str(error.value)


@pytest.mark.parametrize('exception_type', [http.client.RemoteDisconnected, http.client.IncompleteRead])
def test_interrupted_http_remains_a_retryable_transport_failure(tmp_path, monkeypatch, exception_type):
    key = tmp_path / 'relay.key'
    key.write_text('synthetic-relay-key')
    key.chmod(0o600)
    relay_model = dict(model(), transport='host-relay-v1',
                       base_url='http://host.docker.internal:8766/v1', auth='bearer', api_key_file=str(key))
    calls = []

    def open_request(request, **kwargs):
        calls.append(request.get_method())
        if exception_type is http.client.IncompleteRead:
            return Response(http.client.IncompleteRead(SECRET.encode(), 100))
        raise http.client.RemoteDisconnected(SECRET)

    monkeypatch.setattr(omlx.urllib.request, 'build_opener', lambda *a: SimpleNamespace(open=open_request))
    with pytest.raises(LocalError, match='one read-only GET retry') as error:
        omlx.OMLXClient(relay_model, requester=omlx._request_json).attestation()
    assert calls == ['GET', 'GET']
    assert error.value.request_diagnostics['origin'] == 'local_transport'
    assert error.value.request_diagnostics['category'] in ('connection_closed', 'connection_reset')
    assert SECRET not in str(error.value)
