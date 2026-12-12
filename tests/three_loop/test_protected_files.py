import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from llmstack.m4 import claude
from llmstack.m4.common import LocalError


def command_cfg():
    return {'claude_tools': ['Read', 'Edit', 'Write', 'Glob'], 'claude_max_turns': 10}


def test_scoped_denies_keep_read_and_code_edit_tools_available(tmp_path, monkeypatch):
    monkeypatch.setattr(claude.shutil, 'which', lambda name: '/fixture/claude')
    paths = [tmp_path / 'SPEC.md', tmp_path / 'map layout.txt']
    command = claude.claude_command(command_cfg(), 'local', headless=True,
                                    protected_files=[*paths, paths[0]])
    start = command.index('--disallowedTools') + 1
    assert command[start:start + 2] == ['Edit(/' + path.as_posix() + ')' for path in paths]
    assert command[start + 2] == '--max-turns'
    assert command[command.index('--tools') + 1] == 'Read,Edit,Write,Glob'
    assert not any(item.startswith(('Read(', 'Write(')) for item in command)
    assert '--safe-mode' in command and '--restricted' in command


@pytest.mark.parametrize('name', ['relative.txt', '/tmp/glob*.txt', '/tmp/map?.txt',
                                  '/tmp/map[1].txt', '/tmp/!map.txt', '/tmp/map\\x.txt',
                                  '/tmp/map\n.txt', '/tmp/map.txt '])
def test_permission_patterns_fail_closed_instead_of_broadening_protection(name, monkeypatch):
    monkeypatch.setattr(claude.shutil, 'which', lambda name: '/fixture/claude')
    with pytest.raises(LocalError, match='absolute literal paths'):
        claude.claude_command(command_cfg(), 'local', protected_files=[name])


def test_legacy_command_has_no_new_permissions_without_protected_files(monkeypatch):
    monkeypatch.setattr(claude.shutil, 'which', lambda name: '/fixture/claude')
    original = claude.claude_command(command_cfg(), 'local', headless=True, prompt='task')
    explicit = claude.claude_command(command_cfg(), 'local', headless=True, prompt='task', protected_files=())
    assert original == explicit
    assert '--disallowedTools' not in original


@pytest.mark.parametrize('kind', ['outside', 'missing', 'directory', 'symlink', 'relative'])
def test_launcher_refuses_invalid_protected_paths_before_starting_cli(tmp_path, monkeypatch, kind):
    workspace = tmp_path / 'workspace'; workspace.mkdir()
    inside = workspace / 'SPEC.md'; inside.write_text('immutable')
    outside = tmp_path / 'outside.md'; outside.write_text('outside')
    link = workspace / 'link.md'; link.symlink_to(inside)
    paths = {'outside': outside, 'missing': workspace / 'missing', 'directory': workspace,
             'symlink': link, 'relative': Path('SPEC.md')}
    monkeypatch.setattr(claude, 'check_session', lambda *args, **kwargs: None)
    monkeypatch.setattr(claude, 'claude_env', lambda *args: pytest.fail('CLI environment must not be built'))
    with pytest.raises(LocalError, match='existing regular files inside'):
        claude.run_claude(command_cfg(), 'local', workspace, prompt='task', accept_edits=True,
                          protected_files=[paths[kind]])


def test_launcher_records_and_passes_protection_to_process(tmp_path, monkeypatch):
    workspace = tmp_path / 'workspace'; workspace.mkdir()
    protected = workspace / 'SPEC.md'; protected.write_text('immutable')
    artifacts = tmp_path / 'artifacts'
    cfg = {**command_cfg(), 'context_tokens': 32768, 'output_tokens': 4096,
           'claude_timeout_seconds': 30, 'claude_compaction': 'disabled'}
    monkeypatch.setattr(claude, 'check_session', lambda *args, **kwargs: None)
    monkeypatch.setattr(claude.shutil, 'which', lambda name: '/fixture/claude')
    monkeypatch.setattr(claude, 'claude_env', lambda *args: {})
    monkeypatch.setattr(claude, 'claude_context_policy', lambda *args: {})
    monkeypatch.setattr(claude.subprocess, 'run', lambda *args, **kwargs:
                        SimpleNamespace(stdout='2.1.332 (Claude Code)', stderr=''))
    commands = []
    def process(command, **kwargs):
        commands.append(command)
        assert kwargs['cwd'] == workspace.resolve()
        return {'returncode': 0, 'timed_out': False}
    monkeypatch.setattr(claude, 'run_process', process)
    result = claude.run_claude(cfg, 'local', workspace, prompt='task', accept_edits=True,
                              artifacts=artifacts, protected_files=[protected])
    assert result['returncode'] == 0 and len(commands) == 1
    invocation = json.loads((artifacts / 'claude-invocation.json').read_text())
    assert invocation['command'] == commands[0]
    assert 'Edit(/' + protected.resolve().as_posix() + ')' in invocation['command']
    assert protected.read_text() == 'immutable'
