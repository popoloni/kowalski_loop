"""Synthetic protocol/controller checks; not a real Claude/Metal run."""
import copy
import hashlib
import json
from pathlib import Path
import sys
import threading
import urllib.error
import urllib.request

import pytest
from llmstack.managed_config import default_config, load_config
from llmstack.m4.claude import claude_command, claude_env
from llmstack.m4.settings import get_key
from llmstack.tools.check_claude_tools import (
    capture, summarize_tools, tool_comparison, build_capture_server, SENTINEL,
)


@pytest.fixture
def cfg(tmp_path):
    p = tmp_path/'llmstack_config.json'
    raw = default_config(lab=tmp_path/'lab')
    raw['session']['context_tokens'] = 8192
    raw['session']['output_tokens'] = 2048
    raw['claude']['compaction'] = 'disabled'
    p.write_text(json.dumps(raw))
    return load_config(p)


def defs(*names):
    return [{'name': n, 'description': 'Synthetic tool',
             'input_schema': {'type': 'object', 'properties': {'file_path': {'type': 'string'}}}}
            for n in names]


@pytest.mark.parametrize('model', ['bonsai-ternary', 'qwen38-iq2s'])
@pytest.mark.parametrize('headless', [False, True])
def test_launcher_preserves_file_toolset(cfg, monkeypatch, model, headless):
    monkeypatch.setattr('llmstack.m4.claude.shutil.which', lambda name: '/test/claude')
    cmd = claude_command(cfg, model, headless=headless, prompt='test')
    assert '--bare' not in cmd and '--safe-mode' in cmd and '--restricted' in cmd
    assert cmd[cmd.index('--tools')+1] == 'Read,Edit,Write,Glob'
    assert cmd[cmd.index('--permission-mode')+1] == ('acceptEdits' if headless else 'default')
    assert '--dangerously-skip-permissions' not in cmd
    assert cmd[cmd.index('--mcp-config')+1] == '{"mcpServers":{}}'
    assert cmd[cmd.index('--setting-sources')+1] == ''
    assert '--no-chrome' in cmd


def test_subset_not_silently_expanded(cfg, monkeypatch):
    monkeypatch.setattr('llmstack.m4.claude.shutil.which', lambda _: '/test/claude')
    cfg['claude_tools'] = ['Read','Edit']
    cmd = claude_command(cfg, 'bonsai-ternary')
    assert cmd[cmd.index('--tools')+1] == 'Read,Edit'


@pytest.mark.parametrize('simple_value', ['1','true','0',''])
def test_no_inherited_bare_mode(cfg, monkeypatch, simple_value):
    get_key(cfg, create=True)
    monkeypatch.setenv('CLAUDE_CODE_SIMPLE', simple_value)
    monkeypatch.setenv('ANTHROPIC_API_KEY', 'secret')
    before = Path(cfg['_path']).read_bytes()
    env = claude_env(cfg, 'bonsai-ternary')
    assert 'CLAUDE_CODE_SIMPLE' not in env and 'ANTHROPIC_API_KEY' not in env
    assert env['DISABLE_COMPACT'] == '1'
    assert env['CLAUDE_CODE_MAX_CONTEXT_TOKENS'] == '8192'
    assert env['CLAUDE_CODE_MAX_OUTPUT_TOKENS'] == '2048'
    assert Path(cfg['_path']).read_bytes() == before


def test_tool_summary_has_no_arguments_or_descriptions():
    x = defs('Write')[0];x['description']='SENSITIVE_DESCRIPTION'
    x['input_schema']['properties']['content'] = {'type':'string', 'description':'PRIVATE'}
    result = summarize_tools([x])
    encoded=json.dumps(result)
    assert result['advertised_tools'] == ['Write']
    assert 'SENSITIVE' not in encoded and 'PRIVATE' not in encoded and 'content' not in encoded
    assert len(result['input_schema_sha256']['Write']) == 64


@pytest.mark.parametrize('tools', [None, {}, [False], [{'name': True}], [{'name':'bad name'}],
    [{'name':'Read'}], defs('Read','Read'), defs(*[str(i) for i in range(65)])])
def test_invalid_tool_schemas(tools):
    with pytest.raises(ValueError): summarize_tools(tools)


def test_cannot_hide_missing_write_in_union():
    r = tool_comparison(['Read','Write'], [summarize_tools(defs('Read','Write')), summarize_tools(defs('Read'))])
    assert not r['passed'] and r['missing_tools'] == ['Write']


def test_empty_capture_not_pass():
    assert not tool_comparison(['Read'], [])['passed']


def test_expected_names_and_control_tool():
    r=tool_comparison(['Read','Edit','Write','Glob'],[summarize_tools(defs('Edit','Read','Write','Glob','EndConversation'))])
    assert r['passed'] and r['control_tools_present'] == ['EndConversation']


def test_unexpected_shell_refused():
    r=tool_comparison(['Read'],[summarize_tools(defs('Read','Bash'))])
    assert not r['passed'] and r['unexpected_tools']==['Bash']


@pytest.fixture
def server():
    token='x'*64
    s=build_capture_server(token, 'bonsai-ternary')
    t=threading.Thread(target=s.serve_forever, daemon=True);t.start()
    yield s,token
    s.shutdown();s.server_close();t.join(5)


def post(server, body, *, token=True, origin=False, path='/v1/messages'):
    s,key=server
    body = {'messages': [{'role': 'user', 'content': 'synthetic toolset check'}], **body}
    headers={'Content-Type':'application/json'}
    if token: headers['Authorization']='Bearer '+key
    if origin: headers['Origin']='http://evil.example'
    req=urllib.request.Request(f'http://127.0.0.1:{s.server_port}'+path,
        data=json.dumps(body).encode(), headers=headers)
    opener=urllib.request.build_opener(urllib.request.ProxyHandler({}))
    with opener.open(req, timeout=10) as r:return r.read().decode()


@pytest.mark.parametrize('stream', [False,True])
def test_real_capture_http_never_returns_tool_use(server, stream):
    text=post(server, {'model':'bonsai-ternary','stream':stream,'tools':defs('Read','Write')})
    assert SENTINEL in text and 'tool_use' not in text
    assert server[0].captures[0]['advertised_tools']==['Read','Write']


@pytest.mark.parametrize('mode', ['no_auth','origin','wrong_model','bad_schema','unknown_endpoint'])
def test_capture_failures(server, mode):
    body={'model':'bonsai-ternary','tools':defs('Read')}
    if mode=='wrong_model':body['model']='cloud'
    if mode=='bad_schema':body['tools']=[{'name':'Read'}]
    with pytest.raises(urllib.error.HTTPError):
        post(server,body,token=mode!='no_auth',origin=mode=='origin',
             path='/evil' if mode=='unknown_endpoint' else '/v1/messages')
    assert not server[0].captures


def test_capture_counts_are_not_tool_advertisements(server):
    result=post(server,{'model':'bonsai-ternary','tools':defs('Read')},path='/v1/messages/count_tokens')
    assert json.loads(result)['input_tokens']==1
    assert not server[0].captures


def test_capture_request_limit(server):
    body={'model':'bonsai-ternary','tools':defs('Read')}
    for _ in range(4):post(server,body)
    with pytest.raises(urllib.error.HTTPError):post(server,body)
    assert len(server[0].captures)==4


@pytest.mark.parametrize('mode,passed,names', [('bare',False,['Edit','Read']),
                                           ('safe',True,['Edit','Glob','Read','Write'])])
def test_synthetic_cli_process_end_to_end(cfg, tmp_path, monkeypatch, mode, passed, names):
    # This executable explicitly SIMULATES the documented flag filtering. It is
    # not the real Claude CLI; on-Mac check_claude_tools supplies that next test.
    fake=tmp_path/'claude'
    fake.write_text('''#!'''+sys.executable+'''
import json,os,sys,urllib.request
if '--version' in sys.argv:
 print('2.1.293 (Synthetic Claude fixture)');sys.exit(0)
assert '--restricted' in sys.argv
assert 'CLAUDE_CODE_SIMPLE' not in os.environ
assert '--dangerously-skip-permissions' not in sys.argv
names=sys.argv[sys.argv.index('--tools')+1].split(',')
if '--bare' in sys.argv:names=[n for n in names if n in ('Read','Edit','Bash')]
body={'model':os.environ['ANTHROPIC_MODEL'],'messages':[{'role':'user','content':'diagnostic'}],
      'tools':[{'name':n,'input_schema':{'type':'object','properties':{}}} for n in names]}
req=urllib.request.Request(os.environ['ANTHROPIC_BASE_URL']+'/v1/messages',
 data=json.dumps(body).encode(),headers={'Content-Type':'application/json',
 'Authorization':'Bearer '+os.environ['ANTHROPIC_AUTH_TOKEN']})
r=json.load(urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req,timeout=10))
assert r['content'][0]['type']=='text'
print(json.dumps({'result':r['content'][0]['text'],'is_error':False}))
''');fake.chmod(0o700)
    monkeypatch.setattr('llmstack.m4.claude.shutil.which',lambda _: str(fake))
    before=Path(cfg['_path']).read_bytes()
    result=capture(cfg, mode=mode, timeout=10)
    assert result['passed'] is passed and result['advertised_tools']==names
    assert result['tool_use_blocks_returned']==0 and result['workspace_unchanged']
    assert Path(cfg['_path']).read_bytes()==before
    assert not (Path(cfg['state_dir'])/'gateway.key').exists()
