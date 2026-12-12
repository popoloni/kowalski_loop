"""2.7 regressions: source protocol != native capability; no real models/Claude.

The tiny Jinja guard below reproduces the observed native restriction, not a
substitute for the complete model template. The on-Mac capture uses that full
installed template and compares native tokenizer IDs without loading weights.
"""
from copy import deepcopy
import contextlib
import io
import json
from pathlib import Path
import subprocess
import sys
import threading
from types import SimpleNamespace
import urllib.error
import urllib.request

import jinja2
import pytest
from llmstack.managed_config import default_config, load_config
from llmstack.managed_state import SessionState
from llmstack.m4.common import LocalError
from llmstack.m4.protocol import anthropic_to_openai, validate_native_message_layout, NativeCapabilityError, message_shape
from llmstack.m4.gateway import Engine, build_server
from llmstack.m4.claude import claude_env
from llmstack.m4.token_count import error_report, main as token_main
from llmstack.tools.check_claude_tools import (build_capture_server, protocol_checks_passed,
                                           check_local_template, SENTINEL)

@pytest.fixture(params=['bonsai-ternary','qwen38-iq2s'])
def rig(tmp_path,request):
    alias=request.param
    raw=default_config(tmp_path/'lab',tmp_path/'llama')
    raw.update(active_model=alias,log_dir=str(tmp_path/'logs'))
    raw['session'].update(state_dir=str(tmp_path/'state'),context_tokens=8192,output_tokens=2048)
    p=tmp_path/'llmstack_config.json';p.write_text(json.dumps(raw))
    cfg=load_config(p);cfg['_session_id']='capability-test';cfg['gateway_port']=0
    state=SessionState(cfg,cfg['_session_id']);cfg['_telemetry']=state
    sent=[];counted=[]
    def counter(payload):counted.append(deepcopy(payload));return 20
    def requester(url,payload,**kw):
        sent.append(deepcopy(payload));return {'model':cfg['models'][alias]['api_model'],
            'choices':[{'message':{'role':'assistant','content':'READY'},'finish_reason':'stop'}],
            'usage':{'prompt_tokens':20,'completion_tokens':2}}
    e=Engine(cfg,alias,'z'*64,requester=requester,counter=counter)
    e.tool_gate_passed=True;e.update(phase='ready',tool_gate_passed=True)
    return e,state,sent,counted

def body(e,*,late=False,stream=False,schema=False):
    b={'model':e.alias,'max_tokens':64,'stream':stream,'system':'Keep within this workspace.',
       'messages':[{'role':'user','content':'Say READY'}]}
    if late:b['messages'].append({'role':'system','content':'PRIVATE_LATE_RULE'})
    if schema:b['output_config']={'format':{'type':'json_schema','schema':{'type':'object'}}}
    return b

@contextlib.contextmanager
def serving(server):
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    try:yield server
    finally:server.shutdown();server.server_close();thread.join(5)

def post(server,b,path='/v1/messages',token='z'*64):
    r=urllib.request.Request(f'http://127.0.0.1:{server.server_port}'+path,
       data=json.dumps(b).encode(),headers={'Authorization':'Bearer '+token,
       'Content-Type':'application/json','X-Kowalski-Session':'capability-test'})
    return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(r,timeout=5)

@pytest.mark.parametrize('stream',[False,True])
def test_http_capability_rejection_then_supported_request_is_not_503(rig,stream):
    e,s,sent,counted=rig;b=body(e,late=True,stream=stream);original=deepcopy(b)
    with serving(build_server(e)) as server:
        with pytest.raises(urllib.error.HTTPError) as exc:post(server,b)
        message=json.load(exc.value)
        assert exc.value.code==400 and message['error']['type']=='invalid_request_error'
        assert 'mid-conversation system' in message['error']['message']
        assert not sent and not counted and not e.poisoned and e.tool_gate_passed
        with post(server,body(e,stream=stream)) as r:assert b'READY' in r.read()
    assert b==original and len(sent)==len(counted)==1
    assert sent[0]['messages']==counted[0]['messages']
    assert [m['role'] for m in sent[0]['messages']]==['system','user']
    assert s.snapshot()['last_error'] is None
    assert 'PRIVATE_LATE_RULE' not in json.dumps(s.snapshot())

@pytest.mark.parametrize('path',['/v1/messages','/v1/messages/count_tokens'])
def test_schema_not_stripped_not_submitted(rig,path):
    e,s,sent,counted=rig;b=body(e,schema=True);original=deepcopy(b)
    with serving(build_server(e)) as server:
        with pytest.raises(urllib.error.HTTPError) as exc:post(server,b,path)
        assert exc.value.code==400 and 'output_config.format' in exc.value.read().decode()
    assert not sent and not counted and b==original and not e.poisoned
    assert s.snapshot()['last_protocol_error']['request_shape']['output_format_requested']

@pytest.mark.parametrize('role_position',[1,2,3])
def test_no_later_instruction_hoisting_or_demotion(rig,role_position):
    e,_,sent,counted=rig
    native={'model':e.alias,'messages':[{'role':'user','content':'U'}]*role_position+
            [{'role':'system','content':'PRIVATE_POLICY'}]}
    before=deepcopy(native)
    with pytest.raises(NativeCapabilityError) as exc:e.generate(native)
    assert exc.value.status==400 and exc.value.native_index==role_position
    assert not sent and not counted and native==before and not e.poisoned


def test_top_system_tool_history_keeps_count_and_generation_identical(rig):
    e,_,sent,counted=rig;b=body(e)
    b['tools']=[{'name':'Read','input_schema':{'type':'object'}},
                {'name':'Write','input_schema':{'type':'object'}}]
    b['messages']=[{'role':'user','content':'Read PLAN.md'},
        {'role':'assistant','content':[{'type':'tool_use','id':'t1','name':'Read','input':{'file_path':'PLAN.md'}}]},
        {'role':'user','content':[{'type':'tool_result','tool_use_id':'t1','content':'Grid milestone.'}]},
        {'role':'assistant','content':'I will implement step one.'},
        {'role':'user','content':'Create index.html using Write.'}]
    before=deepcopy(b);e.anthropic(b)
    assert before==b and sent[0]['messages']==counted[0]['messages']
    assert [m['role'] for m in sent[0]['messages']]==['system','user','assistant','tool','assistant','user']
    assert [t['function']['name'] for t in sent[0]['tools']]==['Read','Write']


def test_tiny_jinja_fixture_reproduces_native_guard():
    env=jinja2.Environment()
    def reject(x):raise jinja2.TemplateError(x)
    template=env.from_string("{% for m in messages %}{% if m.role=='system' and not loop.first %}{{ raise_exception('System message must be at the beginning.') }}{% endif %}{{ m.content }}{% endfor %}")
    env.globals['raise_exception']=reject
    assert template.render(messages=[{'role':'system','content':'S'},{'role':'user','content':'U'}])=='SU'
    with pytest.raises(jinja2.TemplateError,match='System message must be at the beginning'):
        template.render(messages=[{'role':'user','content':'U'},{'role':'system','content':'S'}])

@pytest.mark.parametrize('exc,kind,code',[
    (jinja2.TemplateError('System message must be at the beginning.'),'chat_template_error','system_position'),
    (jinja2.TemplateError('PRIVATE_PROMPT'),'chat_template_error','template_incompatible'),
    (jinja2.UndefinedError('PRIVATE_PROMPT'),'chat_template_error','template_incompatible'),
    (ValueError('PRIVATE_PROMPT'),'tokenizer_runtime_error','tokenizer_unavailable'),
])
def test_error_classification_keeps_root_cause_without_prompt_leak(exc,kind,code):
    r=error_report(exc);s=json.dumps(r)
    assert r['error']['kind']==kind and r['error']['code']==code
    assert not r['error']['inference_submitted'] and not r['error']['retryable']
    assert 'PRIVATE_PROMPT' not in s


def test_real_token_main_processes_template_exception_without_traceback(monkeypatch,capsys):
    class Tokenizer:
        init_kwargs={}
        def apply_chat_template(self,*a,**kw):raise jinja2.TemplateError('System message must be at the beginning.')
    class Auto:
        @staticmethod
        def from_pretrained(*a,**kw):
            assert kw=={'local_files_only':True,'trust_remote_code':False}
            return Tokenizer()
    monkeypatch.setitem(sys.modules,'transformers',SimpleNamespace(AutoTokenizer=Auto))
    monkeypatch.setattr(sys,'stdin',io.StringIO(json.dumps({'model_path':'unused',
                   'messages':[{'role':'user','content':'U'}]})))
    assert token_main()==2
    out=capsys.readouterr();r=json.loads(out.out)
    assert r['error']['code']=='system_position' and 'Traceback' not in out.err

@pytest.mark.parametrize('code',['system_position','template_incompatible'])
def test_token_subprocess_template_failure_is_400_without_inference(rig,monkeypatch,code):
    e,_,sent,_=rig
    if e.model['type']!='mlx_packed':pytest.skip('Specific to tokenizer-only MLX subprocess')
    e.counter_override=None
    fake={'error':{'kind':'chat_template_error','code':code}}
    monkeypatch.setattr('llmstack.m4.gateway.subprocess.run',lambda *a,**kw:
       subprocess.CompletedProcess(a[0],1,stdout=json.dumps(fake),stderr='SECRET /Users/local traceback'))
    with pytest.raises(NativeCapabilityError) as exc:e.anthropic(body(e))
    assert exc.value.status==400 and not sent and not e.poisoned
    assert 'SECRET' not in str(exc.value)


def test_client_structured_switch_is_explicit_not_a_gateway_schema_drop(rig,monkeypatch):
    e,_,_,_=rig
    monkeypatch.setenv('CLAUDE_CODE_DISABLE_STRUCTURED_OUTPUTS','0')
    monkeypatch.setenv('CLAUDE_CODE_SIMPLE','1')
    monkeypatch.setattr('llmstack.m4.claude.get_key',lambda cfg:'local-test-key')
    config_before=Path(e.cfg['_path']).read_bytes();env=claude_env(e.cfg,e.alias)
    assert env['CLAUDE_CODE_DISABLE_STRUCTURED_OUTPUTS']=='1'
    assert 'CLAUDE_CODE_SIMPLE' not in env
    assert Path(e.cfg['_path']).read_bytes()==config_before


def test_capture_requires_supported_request_after_capability_rejection():
    check_calls=[]
    def check(p):
        check_calls.append(deepcopy(p));return {'input_tokens':42,'native_input_tokens':42,'native_tokens_match':True}
    server=build_capture_server('z'*64,'bonsai-ternary',native_check=check)
    fake=SimpleNamespace(alias='bonsai-ternary')
    b=body(fake,late=True)
    b['tools']=[{'name':n,'input_schema':{'type':'object'}} for n in ['Read','Edit','Write','Glob']]
    with serving(server):
        with pytest.raises(urllib.error.HTTPError) as exc:post(server,b)
        assert exc.value.code==400 and not check_calls and not server.captures
        assert not protocol_checks_passed(server.protocol_checks)
        b['messages']=b['messages'][:1]
        with post(server,b) as r:
            value=json.load(r)
            assert value['content']==[{'type':'text','text':SENTINEL}]
        assert protocol_checks_passed(server.protocol_checks)
    assert len(check_calls)==1 and len(server.captures)==1 and not server.capture_errors
    assert server.protocol_checks[1]['native_template_check']['native_tokens_match']

@pytest.mark.parametrize('checks,expected',[
    ([],False),
    ([{'endpoint':'/v1/messages/count_tokens','passed':True}],False),
    ([{'endpoint':'/v1/messages','passed':False,'capability_rejected':'mid_conversation_system'}],False),
    ([{'endpoint':'/v1/messages','passed':False,'capability_rejected':'mid_conversation_system'},
      {'endpoint':'/v1/messages','passed':True}],True),
    ([{'endpoint':'/v1/messages','passed':True},
      {'endpoint':'/v1/messages','passed':False,'capability_rejected':'mid_conversation_system'}],False),
    ([{'endpoint':'/v1/messages','passed':False,'capability_rejected':'other'},
      {'endpoint':'/v1/messages','passed':True}],False),
])
def test_negotiation_report_is_not_false_success(checks,expected):
    assert protocol_checks_passed(checks)==expected


def test_native_template_check_uses_configured_runtime_no_model(rig,monkeypatch):
    e,_,_,_=rig
    if e.model['type']!='mlx_packed':pytest.skip('Bonsai tokenizer-only check')
    seen=[]
    def fake(cmd,**kw):
        seen.append((cmd,json.loads(kw['input'])))
        return subprocess.CompletedProcess(cmd,0,json.dumps({'input_tokens':22,'native_input_tokens':22,
            'native_tokens_match':True,'token_ids_sha256':'stub'}),'')
    monkeypatch.setattr('llmstack.tools.check_claude_tools.subprocess.run',fake)
    payload=anthropic_to_openai(body(e),alias=e.alias,api_model=e.model['api_model'])
    report=check_local_template(e.cfg,payload)
    assert report['native_tokens_match'] and seen[0][0][0]==e.model['runtime_python']
    assert '-I' in seen[0][0] and 'token_count.py' in seen[0][0][-1]
    assert seen[0][1]['compare_native'] is True
    assert seen[0][1]['messages']==payload['messages']
