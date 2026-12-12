"""Optional search configuration/protocol tests; no installed CLI or model calls."""
from copy import deepcopy
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from llmstack import managed_config
from llmstack.m4 import claude, protocol
from llmstack.m4.common import LocalError
from llmstack.workflows.executor import ManagedExecutor


def configured(tmp_path, tools=None):
    raw = managed_config.default_config(lab=tmp_path / 'lab')
    if tools is not None:
        raw['claude']['tools'] = tools
    path = tmp_path / 'llmstack_config.json'
    path.write_text(json.dumps(raw))
    return managed_config.load_config(path)


def test_default_tools_remain_unchanged(tmp_path):
    cfg = configured(tmp_path)
    assert cfg['claude_tools'] == ['Read', 'Edit', 'Write', 'Glob']
    assert 'Grep' not in claude.claude_system_prompt(cfg)


@pytest.mark.parametrize('tools', [['Grep'], ['Read', 'Grep'], ['Read', 'Edit', 'Write', 'Glob', 'Grep']])
def test_grep_requires_explicit_configuration(tmp_path, tools):
    cfg = configured(tmp_path, tools)
    assert cfg['claude_tools'] == tools
    prompt = claude.claude_system_prompt(cfg)
    assert 'Available tools for this run: ' + ', '.join(tools) + '.' in prompt
    assert 'output_mode="content", -n=true and head_limit=20' in prompt
    assert 'known workspace file or narrow directory' in prompt
    assert ('then Read' in prompt) is ('Read' in tools)


@pytest.mark.parametrize('tools', [['Read', 'Grep', 'Grep'], ['Read', 'Bash'], ['Read', 'WebFetch'], ['Read', 'Task']])
def test_search_opt_in_does_not_permit_duplicates_shell_network_or_delegation(tmp_path, tools):
    with pytest.raises(LocalError, match='Claude tools'):
        configured(tmp_path, tools)


def test_search_command_preserves_restricted_scope_and_immutable_file_denials(tmp_path, monkeypatch):
    cfg = configured(tmp_path, ['Read', 'Edit', 'Write', 'Glob', 'Grep'])
    monkeypatch.setattr(claude.shutil, 'which', lambda _: '/fixture/claude')
    protected = tmp_path / 'workspace/SPEC.md'
    command = claude.claude_command(cfg, 'fixture', headless=True, prompt='Repair the current stage.',
                                    protected_files=[protected])
    assert command[command.index('--tools') + 1] == 'Read,Edit,Write,Glob,Grep'
    assert '--safe-mode' in command and '--restricted' in command
    assert command[command.index('--permission-mode') + 1] == 'acceptEdits'
    assert command[command.index('--setting-sources') + 1] == ''
    assert command[command.index('--mcp-config') + 1] == '{"mcpServers":{}}'
    assert command[command.index('--disallowedTools') + 1] == 'Edit(/' + protected.as_posix() + ')'
    assert '--dangerously-skip-permissions' not in command and '--add-dir' not in command


def grep_tool():
    return {'name': 'Grep', 'description': 'Search workspace source.', 'input_schema': {
        'type': 'object', 'properties': {
            'pattern': {'type': 'string'}, 'path': {'type': 'string'},
            'output_mode': {'type': 'string', 'enum': ['content', 'files_with_matches', 'count']},
            '-n': {'type': 'boolean'}, 'head_limit': {'type': 'integer'},
        }, 'required': ['pattern'], 'additionalProperties': False,
    }}


def grep_response():
    return {'id': 'completion', 'choices': [{'finish_reason': 'tool_calls', 'message': {
        'content': None, 'tool_calls': [{'id': 'grep-call', 'type': 'function', 'function': {
            'name': 'Grep', 'arguments': json.dumps({'pattern': 'function target', 'path': 'js/engine.js',
                                                 'output_mode': 'content', '-n': True, 'head_limit': 20})}}]}}],
        'usage': {'prompt_tokens': 100, 'completion_tokens': 20}}


@pytest.mark.parametrize('failed', [False, True])
def test_search_schema_arguments_and_permission_errors_survive_protocol_roundtrip(failed):
    tool = grep_tool()
    request = {'model': 'local', 'tools': [tool], 'messages': [{'role': 'user', 'content': 'Find target.'}]}
    before = deepcopy(request)
    normalized = protocol.anthropic_to_openai(request, alias='local', api_model='native')
    assert normalized['tools'][0]['function']['parameters'] == tool['input_schema']
    assert request == before
    response = protocol.openai_to_anthropic(grep_response(), alias='local', allowed_tools={'Grep'})
    call = response['content'][0]
    assert call['name'] == 'Grep' and call['input']['head_limit'] == 20 and call['input']['-n'] is True
    result = 'Permission denied: requested path is outside the permitted scope.' if failed else 'js/engine.js:12:function target() {'
    request['messages'].extend([
        {'role': 'assistant', 'content': [call]},
        {'role': 'user', 'content': [{'type': 'tool_result', 'tool_use_id': call['id'],
                                   'is_error': failed, 'content': result}]},
    ])
    normalized = protocol.anthropic_to_openai(request, alias='local', api_model='native')
    assert normalized['messages'][-1] == {
        'role': 'tool', 'tool_call_id': 'grep-call',
        'content': ('[Tool execution error]\n' if failed else '') + result,
    }


def test_unadvertised_search_is_still_refused():
    with pytest.raises(protocol.ToolContractError, match='unadvertised tool'):
        protocol.openai_to_anthropic(grep_response(), alias='local', allowed_tools={'Read'})


def test_task_cannot_add_search_to_a_narrower_controller(tmp_path):
    executor = object.__new__(ManagedExecutor)
    executor.native_cfg = {'claude_tools': ['Read', 'Edit'], 'workflow': {'allow_agent_edits': True}}
    executor.services = SimpleNamespace(check_before_attempt=lambda **kwargs: None)
    executor._folder = lambda *args: tmp_path
    with pytest.raises(LocalError, match='narrow, not widen'):
        executor.execute_task({'prompt': 'Inspect source', 'tools': ['Read', 'Grep']})
