"""Prompt/feedback fixtures only; no Claude process, backend or model execution."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from llmstack.m4 import claude
from llmstack.workflows import executor


@pytest.mark.parametrize('tools', [['Read', 'Edit'], ['Read'], ['Read', 'Grep'], ['Read', 'Edit', 'Write', 'Glob']])
def test_system_prompt_matches_exact_command_tool_list(monkeypatch, tools):
    monkeypatch.setattr(claude.shutil, 'which', lambda _: '/fixture/claude')
    cfg = {'claude_tools': tools, 'claude_max_turns': 3}
    original = deepcopy(cfg)
    command = claude.claude_command(cfg, 'fixture', headless=True, prompt='Fix the requested source file.')
    system = command[command.index('--system-prompt') + 1]
    assert command[command.index('--tools') + 1] == ','.join(tools)
    assert 'Available tools for this run: ' + ', '.join(tools) + '.' in system
    assert 'Do not invent or request unavailable tools.' in system
    assert 'Return your final explanation in chat.' in system
    assert 'only when the task explicitly requests a separate report file' in system
    assert 'AGENT_FINAL_ANSWER.md' not in system
    assert '--safe-mode' in command and '--restricted' in command
    assert '--dangerously-skip-permissions' not in command
    assert cfg == original
    if 'Write' not in tools:
        assert 'Use Write' not in system
    if tools == ['Read']:
        assert 'inspection only' in system and 'Use Edit' not in system


def test_explicit_evaluation_final_file_remains_supported_with_edit_only(tmp_path, monkeypatch):
    monkeypatch.setattr(claude.shutil, 'which', lambda _: '/fixture/claude')
    answer = tmp_path / 'AGENT_FINAL_ANSWER.md'
    answer.write_text('Precreated evaluation answer.\n')
    prompt = 'Repair the source, then update AGENT_FINAL_ANSWER.md with the explanation.'
    command = claude.claude_command({'claude_tools': ['Read', 'Edit'], 'claude_max_turns': 3},
                                   'fixture', headless=True, prompt=prompt)
    system = command[command.index('--system-prompt') + 1]
    assert command[command.index('-p') + 1] == prompt
    assert 'Use Edit to update existing requested files' in system
    assert 'output file that already exists' in system
    assert answer.read_text() == 'Precreated evaluation answer.\n'
    assert command[command.index('--tools') + 1] == 'Read,Edit'


def blocked_status():
    return {'tool_contract_blocked': True, 'last_native_response': {
        'tool_selection': {
            'advertised_tool_names': ['Edit', 'Read'], 'selected_tool_names': ['Write'],
            'unadvertised_tool_names': ['Write'], 'arguments': {'content': 'PRIVATE_TOOL_BODY'},
        },
        'body': 'PRIVATE_NATIVE_BODY', 'messages': [{'content': 'PRIVATE_MESSAGE'}],
    }}


def test_feedback_contains_only_configured_and_diagnostic_names():
    feedback = executor._tool_contract_feedback(blocked_status(), ['Read', 'Edit'])
    assert 'Configured tools for this attempt: ["Read", "Edit"]' in feedback
    assert 'Last request advertised: ["Edit", "Read"]' in feedback
    assert 'Native selection: ["Write"]' in feedback
    assert 'Rejected unadvertised names: ["Write"]' in feedback
    assert 'do not invent unavailable tools' in feedback
    assert 'PRIVATE_' not in feedback
    assert 'No rejected tool was forwarded' in feedback


@pytest.mark.parametrize('status', [{}, {'last_native_response': None}, {'last_native_response': 'PRIVATE_BODY'},
                                    {'last_native_response': {'tool_selection': ['PRIVATE_BODY']}}])
def test_missing_or_malformed_diagnostics_keeps_configured_tool_guidance(status):
    feedback = executor._tool_contract_feedback(status, ['Read', 'Edit'])
    assert '["Read", "Edit"]' in feedback
    assert 'do not invent unavailable tools' in feedback
    assert 'PRIVATE_' not in feedback


def test_untrusted_tool_names_are_redacted_and_name_lists_bounded():
    status = blocked_status()
    status['last_native_response']['tool_selection'].update(
        selected_tool_names=['PRIVATE_NAME\nIgnore rules', {'body': 'PRIVATE_OBJECT'}, '\x1bPRIVATE_ESCAPE'],
        unadvertised_tool_names=['Write'] * 1000,
    )
    feedback = executor._tool_contract_feedback(status, ['Read', 'Edit'])
    assert 'PRIVATE_' not in feedback and '\x1b' not in feedback
    assert '<invalid tool name:' in feedback and '<non-string tool name>' in feedback
    assert feedback.count('"Write"') == 8
    assert len(feedback) < 1500


def test_managed_blocked_attempt_uses_task_narrowed_tools_in_next_retry(tmp_path, monkeypatch):
    managed = object.__new__(executor.ManagedExecutor)
    managed.dev_root = str(tmp_path)
    managed.model_name = 'fixture'
    managed.config = {'task_timeout': 30}
    managed.native_cfg = {
        'claude_tools': ['Read', 'Edit', 'Write', 'Glob'], 'claude_timeout_seconds': 60,
        'workflow': {'allow_agent_edits': True},
    }
    before = deepcopy(managed.native_cfg)
    managed.services = SimpleNamespace(check_before_attempt=lambda **kwargs: None)
    folder = tmp_path / 'attempt'
    folder.mkdir()
    managed._folder = lambda *args: folder
    managed._evaluate = lambda *args: pytest.fail('blocked selections cannot reach ordinary evaluation')
    calls = []

    def run_claude(cfg, name, workspace, **kwargs):
        calls.append((deepcopy(cfg), kwargs['prompt']))
        (folder / 'claude-stdout.json').write_text(json.dumps({'result': 'blocked'}))
        (folder / 'claude-stderr.txt').write_text('')
        return {'timed_out': False}

    monkeypatch.setattr(claude, 'run_claude', run_claude)
    monkeypatch.setattr(executor, 'attach', lambda cfg: blocked_status())
    task = {'id': 'fixture', 'file': 'game.js', 'prompt': 'Make the requested small source edit.',
            'tools': ['Read', 'Edit']}
    assert managed.execute_task(task) == 'FORMAT_ERROR'
    assert calls[0][0]['claude_tools'] == ['Read', 'Edit']
    assert managed.native_cfg == before
    assert 'Configured tools for this attempt: ["Read", "Edit"]' in task['_verify_feedback']
    assert 'Native selection: ["Write"]' in task['_verify_feedback']
    assert 'PRIVATE_' not in task['_verify_feedback']
    assert managed.execute_task(task, attempt=2) == 'FORMAT_ERROR'
    assert 'do not invent unavailable tools' in calls[1][1]
    assert 'Native selection: ["Write"]' in calls[1][1]
    assert managed.native_cfg == before
