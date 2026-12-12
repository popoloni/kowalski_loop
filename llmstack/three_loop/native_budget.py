"""Durable admission before EACH native request, including hidden CLI turns.

Unknown completion retains its reservation and blocks further inference. This
counter is separate from the engine ledger, which attributes costs to roles.
"""
from __future__ import annotations

from contextlib import contextmanager
import fcntl
import hashlib
import json
from pathlib import Path
import time
import uuid

from llmstack.m4.common import LocalError, write_json


def _path(cfg):
    w = cfg.get('workflow', {})
    if w.get('engine') != 'three_loop':
        return None
    return Path(w['three_loop']['run_dir']) / 'native-budget.json'


@contextmanager
def _locked(path):
    if path.is_symlink() or path.with_suffix('.lock').is_symlink():
        raise LocalError('Symlinked native budget is refused.')
    with path.with_suffix('.lock').open('a+') as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def initialize(cfg):
    path = _path(cfg)
    if path is None:
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    policy = cfg['workflow']['three_loop']
    contract = {'model': cfg['active_model'], 'policy': policy,
                'context_tokens': cfg['context_tokens'], 'output_tokens': cfg['output_tokens']}
    fingerprint = hashlib.sha256(json.dumps(contract, sort_keys=True).encode()).hexdigest()
    with _locked(path):
        if path.exists():
            state = json.loads(path.read_text())
            if state['contract'] != fingerprint:
                raise LocalError('Native run budget/model changed; use a new run directory.')
            if state.get('pending'):
                raise LocalError('An unresolved native reservation prevents resume.', 503)
        else:
            state = {'schema_version': 1, 'contract': fingerprint, 'started_at': time.time(),
                     'native_calls': 0, 'input_tokens': 0, 'output_tokens': 0,
                     'max_run_seconds': policy['max_run_seconds'],
                     'max_native_calls': policy['max_native_calls'],
                     'max_total_tokens': policy['max_total_tokens'], 'pending': None}
        state.update(active=True, config_sha256=cfg['_config_sha256'])
        write_json(path, state)


def deactivate(cfg):
    path = _path(cfg)
    if path is not None and path.exists():
        with _locked(path):
            state = json.loads(path.read_text())
            state['active'] = False
            write_json(path, state)


def reserve(cfg, input_tokens, max_output_tokens):
    path = _path(cfg)
    if path is None or not path.exists():
        return None
    with _locked(path):
        state = json.loads(path.read_text())
        if not state.get('active'):
            return None
        if state.get('config_sha256') != cfg['_config_sha256']:
            raise LocalError('Native budget belongs to a different runtime configuration.', 409)
        if state.get('pending'):
            raise LocalError('Unresolved native reservation; generation is not replayed.', 503)
        if time.time() - state['started_at'] >= state['max_run_seconds']:
            raise LocalError('Three-loop run duration budget exhausted.', 429)
        if state['native_calls'] >= state['max_native_calls']:
            raise LocalError('Three-loop native-call budget exhausted.', 429)
        if state['input_tokens'] + state['output_tokens'] + input_tokens + max_output_tokens > state['max_total_tokens']:
            raise LocalError('Three-loop token budget cannot cover this native request.', 429)
        reservation = {'id': uuid.uuid4().hex, 'input_tokens': input_tokens,
                       'output_reserve': max_output_tokens, 'at': time.time()}
        state['pending'] = reservation
        state['native_calls'] += 1
        state['input_tokens'] += input_tokens
        write_json(path, state)
        return reservation


def settle(cfg, reservation, response=None, *, uncertain=False):
    if reservation is None:
        return
    path = _path(cfg)
    with _locked(path):
        state = json.loads(path.read_text())
        if not state.get('pending') or state['pending']['id'] != reservation['id']:
            raise LocalError('Native budget reservation identity mismatch.', 503)
        usage = response.get('usage', {}) if isinstance(response, dict) else {}
        count = usage.get('completion_tokens')
        if type(count) is not int or count < 0:
            count = reservation['output_reserve']
        state['output_tokens'] += count
        if uncertain:
            state['pending']['uncertain'] = True
        else:
            state['pending'] = None
        write_json(path, state)
