"""Owned-session read diagnostics stay fail-closed and omit record contents."""
import errno
import json
from pathlib import Path

import pytest

from llmstack import managed_control
from llmstack.m4.common import LocalError


@pytest.fixture
def owned(tmp_path, monkeypatch):
    cfg = {'active_model': 'fixture', 'gateway_port': 8790,
           'state_dir': str(tmp_path), '_path': str(tmp_path / 'config.json')}
    status = {'session_id': 'owned-id', 'config_path': cfg['_path']}
    requests = []

    def request(*args, **kwargs):
        requests.append((args, kwargs))
        return dict(status)

    monkeypatch.setattr(managed_control, 'request_json', request)
    monkeypatch.setattr(managed_control, 'get_key', lambda cfg: 'synthetic-key')
    return cfg, status, requests


@pytest.mark.parametrize('code', [errno.ENOENT, errno.EACCES, errno.EIO])
def test_io_error_preserves_class_errno_without_retry_or_sensitive_text(owned, monkeypatch, code):
    cfg, _, requests = owned
    error = OSError(code, 'private-record-content', '/private/key-name')
    reads = []

    def unreadable(path, *args, **kwargs):
        reads.append(path)
        raise error

    monkeypatch.setattr(Path, 'read_text', unreadable)
    with pytest.raises(LocalError) as raised:
        managed_control.attach(cfg, allow_changed=True)
    message = str(raised.value)
    assert type(error).__name__ in message
    assert f'errno={code}' in message
    assert 'private-record-content' not in message and '/private/key-name' not in message
    assert 'synthetic-key' not in message
    assert raised.value.__cause__ is error
    assert len(reads) == len(requests) == 1
    assert '_expected_session_id' not in cfg


@pytest.mark.parametrize('document', ['', '{"private":"secret-content",'])
def test_invalid_json_reports_position_and_length_without_contents(owned, document):
    cfg, _, requests = owned
    (Path(cfg['state_dir']) / 'session.json').write_text(document)
    with pytest.raises(LocalError) as raised:
        managed_control.attach(cfg, allow_changed=True)
    error = raised.value.__cause__
    assert isinstance(error, json.JSONDecodeError)
    assert f'JSONDecodeError pos={error.pos} document_chars={len(document)}' in str(raised.value)
    assert 'secret-content' not in str(raised.value)
    assert 'synthetic-key' not in str(raised.value)
    assert len(requests) == 1 and '_expected_session_id' not in cfg


def test_invalid_encoding_reports_only_exception_class(owned):
    cfg, _, requests = owned
    (Path(cfg['state_dir']) / 'session.json').write_bytes(b'private-secret\xff')
    with pytest.raises(LocalError, match='UnicodeDecodeError') as raised:
        managed_control.attach(cfg, allow_changed=True)
    assert 'private-secret' not in str(raised.value)
    assert len(requests) == 1 and '_expected_session_id' not in cfg


def test_readable_owned_record_still_attaches(owned):
    cfg, status, requests = owned
    (Path(cfg['state_dir']) / 'session.json').write_text(json.dumps(status))
    assert managed_control.attach(cfg, allow_changed=True) == status
    assert cfg['_expected_session_id'] == 'owned-id'
    assert len(requests) == 1


def test_readable_foreign_record_is_still_refused(owned):
    cfg, status, requests = owned
    (Path(cfg['state_dir']) / 'session.json').write_text(json.dumps({**status, 'session_id': 'foreign-id'}))
    with pytest.raises(LocalError, match='identities do not match'):
        managed_control.attach(cfg, allow_changed=True)
    assert len(requests) == 1 and '_expected_session_id' not in cfg
