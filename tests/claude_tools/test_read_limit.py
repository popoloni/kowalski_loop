"""Explicit Claude Read limits; fixture processes only, no native inference."""
import copy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from llmstack.managed_config import default_config, normalize
from llmstack.m4 import claude
from llmstack.m4.common import LocalError


@pytest.fixture
def raw_config(tmp_path):
    raw = default_config(lab=tmp_path / 'lab')
    raw['session']['state_dir'] = str(tmp_path / 'state')
    return raw


@pytest.mark.parametrize('value', [1, 2000, 25000])
def test_read_limit_is_optional_and_normalizes_without_mutating_source(raw_config, tmp_path, value):
    raw_config['claude']['read_max_tokens'] = value
    before = copy.deepcopy(raw_config)
    cfg = normalize(raw_config, tmp_path / 'llmstack_config.json')
    assert cfg['claude_read_max_tokens'] == value
    assert cfg['claude']['read_max_tokens'] == value
    assert raw_config == before


@pytest.mark.parametrize('value', [0, -1, True, False, None, 1.5, '2000', [], {}])
def test_read_limit_rejects_nonpositive_or_noninteger_values(raw_config, tmp_path, value):
    raw_config['claude']['read_max_tokens'] = value
    with pytest.raises(LocalError, match='read_max_tokens must be a positive integer'):
        normalize(raw_config, tmp_path / 'llmstack_config.json')


def test_legacy_config_does_not_gain_a_read_limit(raw_config, tmp_path):
    before = copy.deepcopy(raw_config)
    cfg = normalize(raw_config, tmp_path / 'llmstack_config.json')
    assert 'read_max_tokens' not in cfg['claude']
    assert 'claude_read_max_tokens' not in cfg
    assert raw_config == before


@pytest.mark.parametrize('configured', [False, True])
@pytest.mark.parametrize('inherited', ['999999', 'invalid'])
def test_launcher_read_limit_comes_only_from_explicit_config(raw_config, tmp_path, monkeypatch, configured, inherited):
    if configured:
        raw_config['claude']['read_max_tokens'] = 2000
    cfg = normalize(raw_config, tmp_path / 'llmstack_config.json')
    monkeypatch.setenv('CLAUDE_CODE_FILE_READ_MAX_OUTPUT_TOKENS', inherited)
    monkeypatch.setattr(claude, 'get_key', lambda cfg: 'fixture-local-key')
    env = claude.claude_env(cfg, cfg['active_model'])
    if configured:
        assert env['CLAUDE_CODE_FILE_READ_MAX_OUTPUT_TOKENS'] == '2000'
    else:
        assert 'CLAUDE_CODE_FILE_READ_MAX_OUTPUT_TOKENS' not in env
    assert env['CLAUDE_CODE_MAX_OUTPUT_TOKENS'] == str(cfg['output_tokens'])
    assert env['CLAUDE_CODE_MAX_CONTEXT_TOKENS'] == str(claude.claude_context_policy(cfg, cfg['active_model'])['client_context_tokens'])


def launch_fixture(cfg, tmp_path, monkeypatch, version='2.1.332'):
    workspace = tmp_path / 'workspace'
    workspace.mkdir()
    artifacts = tmp_path / 'artifacts'
    monkeypatch.setattr(claude, 'check_session', lambda *args, **kwargs: None)
    monkeypatch.setattr(claude, 'get_key', lambda cfg: 'fixture-local-key')
    monkeypatch.setattr(claude.shutil, 'which', lambda name: '/fixture/claude')
    monkeypatch.setattr(claude.subprocess, 'run', lambda *args, **kwargs:
                        SimpleNamespace(stdout=version + ' (Claude Code)', stderr=''))
    calls = []

    def process(command, **kwargs):
        calls.append((command, kwargs))
        return {'returncode': 0, 'timed_out': False}

    monkeypatch.setattr(claude, 'run_process', process)
    return workspace, artifacts, calls


@pytest.mark.parametrize('configured', [False, True])
def test_process_and_invocation_metadata_agree_on_read_limit(raw_config, tmp_path, monkeypatch, configured):
    if configured:
        raw_config['claude']['read_max_tokens'] = 2000
    cfg = normalize(raw_config, tmp_path / 'llmstack_config.json')
    workspace, artifacts, calls = launch_fixture(cfg, tmp_path, monkeypatch)
    monkeypatch.setenv('CLAUDE_CODE_FILE_READ_MAX_OUTPUT_TOKENS', '999999')
    result = claude.run_claude(cfg, cfg['active_model'], workspace, prompt='Small edit',
                              artifacts=artifacts, accept_edits=True)
    assert result['returncode'] == 0 and len(calls) == 1
    invocation = json.loads((artifacts / 'claude-invocation.json').read_text())
    assert invocation['read_max_tokens'] == (2000 if configured else None)
    env = calls[0][1]['env']
    assert env.get('CLAUDE_CODE_FILE_READ_MAX_OUTPUT_TOKENS') == ('2000' if configured else None)
    assert invocation['context_tokens'] == cfg['context_tokens']
    assert invocation['output_tokens'] == cfg['output_tokens']
    assert 'fixture-local-key' not in json.dumps(invocation)


def test_explicit_limit_refuses_unverified_old_cli_before_launch(raw_config, tmp_path, monkeypatch):
    raw_config['claude']['read_max_tokens'] = 2000
    cfg = normalize(raw_config, tmp_path / 'llmstack_config.json')
    workspace, artifacts, calls = launch_fixture(cfg, tmp_path, monkeypatch, '2.1.331')
    with pytest.raises(LocalError, match='Read limits require Claude Code >=2.1.332'):
        claude.run_claude(cfg, cfg['active_model'], workspace, prompt='Small edit',
                          artifacts=artifacts, accept_edits=True)
    assert calls == []


def test_legacy_launcher_keeps_its_existing_cli_version_requirement(raw_config, tmp_path, monkeypatch):
    cfg = normalize(raw_config, tmp_path / 'llmstack_config.json')
    workspace, artifacts, calls = launch_fixture(cfg, tmp_path, monkeypatch, '2.1.248')
    result = claude.run_claude(cfg, cfg['active_model'], workspace, prompt='Small edit',
                              artifacts=artifacts, accept_edits=True)
    assert result['returncode'] == 0 and len(calls) == 1
