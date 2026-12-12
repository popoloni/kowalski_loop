from __future__ import annotations
import contextlib
import copy
from email.message import Message
import io
import json
import os
from pathlib import Path
import secrets
import socket
import subprocess
import sys
import textwrap
import time
import urllib.error
from types import SimpleNamespace
import pytest
from llmstack.m4.common import LocalError, request_json
from llmstack.managed_config import default_config, load_config, write_config
from llmstack.workflows.headroom import HeadroomRoute, route_environment, headroom_python
from llmstack.tools.check_headroom_route import check, DiagnosticEngine

ROOT=Path(__file__).resolve().parents[2]
BOOT=ROOT/'llmstack/workflows/headroom_local_bootstrap.py'
FAKE=ROOT/'tests/workflows/fake_headroom.py'

def port():
    with socket.socket() as s:
        s.bind(('127.0.0.1',0)); return s.getsockname()[1]

@pytest.fixture
def cfg(tmp_path):
    raw=default_config(tmp_path/'lab',tmp_path/'llama')
    raw['log_dir']=str(tmp_path/'logs');raw['session']['state_dir']=str(tmp_path/'state')
    raw['inference_port']=port();raw['gateway_port']=port();raw['dashboard']['auto_start']=False
    raw['headroom']={'enabled':True,'executable':str(FAKE),'port':port(),'guard_port':port(),'code_aware':True}
    path=tmp_path/'llmstack_config.json';write_config(path,raw,exclusive=True)
    return load_config(path)

def test_environment_does_not_select_litellm_or_inherit_external_target():
    old={'OPENAI_BASE_URL':'https://invalid.example/v1','OPENAI_API_KEY':'SECRET',
         'OPENROUTER_API_KEY':'SECRET','HEADROOM_BACKEND':'openai','HEADROOM_HTTP_PROXY':'https://invalid.example',
         'https_proxy':'https://invalid.example','PYTHONPATH':'/untrusted','PATH':os.environ['PATH']}
    new=route_environment(8788,'LOCAL',old)
    assert new['HEADROOM_BACKEND']=='anthropic'
    assert new['OPENAI_TARGET_API_URL']=='http://127.0.0.1:8788'
    assert new['OPENAI_BASE_URL']==new['OPENAI_API_BASE']=='http://127.0.0.1:8788/v1'
    assert new['OPENAI_API_KEY']=='LOCAL'
    assert new['HEADROOM_NO_CCR_INJECT_TOOL']==new['HEADROOM_NO_CCR_MARKER']=='1'
    assert 'OPENROUTER_API_KEY' not in new and 'PYTHONPATH' not in new and 'https_proxy' not in new
    assert 'SECRET' not in json.dumps(new)

@pytest.mark.parametrize('alias',['bonsai-ternary','qwen38-iq2s'])
def test_no_model_route_verification_uses_real_subprocess_and_guard(cfg,alias):
    cfg['active_model']=alias
    before=Path(cfg['_path']).read_bytes()
    report=check(cfg)
    assert report['passed'] and report['route_verified'] and report['processes_stopped']
    assert report['native_inference'] is False
    h=report['headroom'];assert h['phase']=='ready' and h['forwarding_mode']=='direct-http-no-litellm'
    assert '--no-ccr-inject-tool' in h['command'] and '--no-ccr-marker' in h['command']
    assert h['ccr_tool_injection_disabled'] and h['ccr_retrieval_markers_disabled']
    assert '--no-read-lifecycle' in h['command'] and h['read_lifecycle_disabled']
    assert h['upstream_url'].endswith(':'+str(cfg['headroom']['guard_port']))
    assert Path(cfg['_path']).read_bytes()==before
    assert not Path(cfg['state_dir']).exists()  # No live session or ready flag is fabricated.
    for p in (cfg['headroom']['port'],cfg['headroom']['guard_port']):
        with socket.socket() as s: assert s.connect_ex(('127.0.0.1',p)) != 0

@pytest.mark.parametrize('backend_type',['mlx_packed','llamacpp_iq2'])
def test_actual_call_reaches_guard_once_and_preserves_reply(cfg,backend_type):
    e=DiagnosticEngine(cfg);e.count=0;e.poisoned=False
    e.normalize=lambda p: (p,64)
    def generate(body,internal_headroom=False):
        assert internal_headroom; e.count+=1
        return {'id':'native-'+str(e.count),'model':'native-'+backend_type,
                'choices':[{'message':{'role':'assistant','content':'OK'},'finish_reason':'stop'}],
                'usage':{'prompt_tokens':19,'completion_tokens':2}}
    e.generate=generate
    r=HeadroomRoute(cfg,e)
    try:
        r.start();assert e.count==0
        got=r.call({'model':cfg['active_model'],'messages':[{'role':'user','content':'Synthetic local task'}],'max_tokens':64})
        assert got['model']=='native-'+backend_type and e.count==1
        assert e.events[-1]['guard_reached']
        with pytest.raises(LocalError,match='unused'):r.handle_private({'model':cfg['active_model']})
    finally:r.close()


def test_route_health_alone_is_not_success(cfg,tmp_path):
    source=FAKE.read_text().replace("if a.backend != 'anthropic':", "if True:")
    exe=tmp_path/'bad.py';exe.write_text(source);exe.chmod(0o755)
    cfg['headroom']['executable']=str(exe)
    report=check(cfg)
    assert not report['passed'] and report['processes_stopped']
    assert 'HTTP 401' in report['error']
    assert 'provider-path' not in report['error'] # raw upstream text withheld


def test_missing_flags_fail_before_proxy_start(cfg,tmp_path):
    exe=tmp_path/'no_flags.py';exe.write_text('#!/usr/bin/env python3\nprint("--port --no-telemetry")\n');exe.chmod(0o755)
    cfg['headroom']['executable']=str(exe)
    report=check(cfg)
    assert not report['passed'] and 'missing' in report['error']
    assert 'pid' not in report['headroom']


@pytest.mark.parametrize('flag',['--no-ccr-inject-tool','--no-ccr-marker','--no-read-lifecycle'])
def test_missing_compression_only_flag_fails_without_fallback(cfg,tmp_path,flag):
    source=FAKE.read_text().replace(' '+flag, '', 1)
    exe=tmp_path/'unsupported_ccr.py';exe.write_text(source);exe.chmod(0o755)
    cfg['headroom']['executable']=str(exe)
    report=check(cfg)
    assert not report['passed'] and flag in report['error']
    assert 'pid' not in report['headroom']


def test_swapping_response_cannot_be_accepted(cfg,monkeypatch):
    e=DiagnosticEngine(cfg);e.normalize=lambda p:(p,64);e.worker_failed=lambda m:e.update(failed=m)
    r=HeadroomRoute(cfg,e);r.verified=True
    import llmstack.workflows.headroom as module
    monkeypatch.setattr(module,'request_json',lambda *a,**kw:{'id':'fake','choices':[]})
    with pytest.raises(LocalError):r.call({'model':cfg['active_model'],'messages':[{'role':'user','content':'x'}]})
    assert not r.verified and not e.tool_gate_passed
    assert any(x['event']=='headroom_route_error' for x in e.events)


def test_private_one_use_blocks_hidden_retry(cfg):
    e=DiagnosticEngine(cfg);e.generate=lambda *a,**kw:{'id':'once','model':'test','choices':[]}
    r=HeadroomRoute(cfg,e);r.pending={'kind':'inference','claimed':False,'completed':False, 'model':'test','output_limit':64,'tool_contract':'{}'}
    assert r.handle_private({'model':'test','max_tokens':64})['id']=='once'
    with pytest.raises(LocalError,match='Proxy retries'):r.handle_private({})


def test_auth_error_is_sanitized():
    exc=LocalError('Local HTTP 401: invalid API key secret-key-should-not-leak',401)
    out=HeadroomRoute.safe_error(exc)
    assert 'HTTP 401' in out and 'secret-key' not in out


def test_headroom_roundtrip_keeps_reasoning_history_and_response(cfg):
    e = DiagnosticEngine(cfg)
    e.normalize = lambda payload: (payload, 4096)
    seen = []
    thought = 'synthetic local reasoning'
    def generate(body, internal_headroom=False):
        assert internal_headroom
        seen.append(copy.deepcopy(body))
        return {'id': 'reasoning-test', 'model': 'native',
                'choices': [{'message': {'role': 'assistant', 'content': 'answer', 'reasoning_content': thought},
                             'finish_reason': 'stop'}], 'usage': {'prompt_tokens': 20, 'completion_tokens': 10}}
    e.generate = generate
    payload = {'model': cfg['active_model'], 'max_tokens': 4096, 'temperature': .6, 'top_p': .95,
               'messages': [{'role': 'user', 'content': 'fixture'},
                            {'role': 'assistant', 'content': 'earlier answer', 'reasoning_content': thought},
                            {'role': 'user', 'content': 'followup'}]}
    route = HeadroomRoute(cfg, e)
    try:
        route.start()
        result = route.call(payload)
        assert seen == [payload]
        assert result['choices'][0]['message']['reasoning_content'] == thought
        assert thought not in json.dumps(e.events)
    finally:
        route.close()


@pytest.mark.parametrize('change', ['remove_reasoning', 'change_reasoning', 'change_sampler', 'add_sampler'])
def test_headroom_cannot_change_generation_policy_before_native(cfg, monkeypatch, change):
    e = DiagnosticEngine(cfg)
    e.normalize = lambda payload: (payload, 4096)
    e.generate = lambda *a, **k: pytest.fail('A changed contract must not reach native generation')
    route = HeadroomRoute(cfg, e)
    route.verified = True
    def proxy(url, payload, **kw):
        body = copy.deepcopy(payload)
        if change == 'remove_reasoning':
            body['messages'][1].pop('reasoning_content')
        elif change == 'change_reasoning':
            body['messages'][1]['reasoning_content'] = 'changed'
        elif change == 'change_sampler':
            body['temperature'] = 1
        else:
            body['top_k'] = 100
        return route.handle_private(body)
    import llmstack.workflows.headroom as module
    monkeypatch.setattr(module, 'request_json', proxy)
    payload = {'model': cfg['active_model'], 'max_tokens': 4096, 'temperature': .6,
               'messages': [{'role': 'user', 'content': 'x'},
                            {'role': 'assistant', 'content': 'a', 'reasoning_content': 'synthetic history'},
                            {'role': 'user', 'content': 'next'}]}
    with pytest.raises(LocalError, match='changed explicit sampling or assistant reasoning') as caught:
        route.call(payload)
    assert caught.value.status == 400


@pytest.mark.parametrize('status',[200,503])
def test_compression_failure_header_rejected_before_reading_body(monkeypatch,status):
    from llmstack.m4 import common
    class Response(io.BytesIO):
        def __init__(self):
            super().__init__(b'PRIVATE_RESPONSE_BODY');self.reads=0
            self.headers=Message();self.headers['X-Headroom-Compression-Failed']=' TRUE '
        def read(self,*args):
            self.reads+=1
            return super().read(*args)
    response=Response()
    def open_response(*args,**kwargs):
        if status!=200:
            raise urllib.error.HTTPError('http://127.0.0.1:8789/v1/chat/completions',status,
                                         'PRIVATE_REASON',response.headers,response)
        return response
    monkeypatch.setattr(common.urllib.request,'build_opener',lambda *args:SimpleNamespace(open=open_response))
    with pytest.raises(LocalError,match='Headroom reported compression failure') as caught:
        request_json('http://127.0.0.1:8789/v1/chat/completions',{},
                     reject_headroom_compression_failure=True)
    assert caught.value.status==502 and response.reads==0
    assert 'may already have been forwarded' in str(caught.value)
    assert 'Do not retry automatically' in str(caught.value)
    assert 'PRIVATE' not in str(caught.value)


@pytest.mark.parametrize('enabled,header',[(False,'true'),(True,'false'),(True,None)])
def test_compression_failure_detection_is_opt_in_and_accepts_nonfailure(monkeypatch,enabled,header):
    from llmstack.m4 import common
    response=io.BytesIO(b'{"ok":true}')
    response.headers=Message()
    if header is not None:response.headers['x-headroom-compression-failed']=header
    monkeypatch.setattr(common.urllib.request,'build_opener',lambda *args:SimpleNamespace(open=lambda *a,**kw:response))
    assert request_json('http://127.0.0.1:8789/v1/chat/completions',{},
                        reject_headroom_compression_failure=enabled)=={'ok':True}


def test_startup_probe_rejects_forwarded_compression_failure(cfg,tmp_path):
    source=FAKE.read_text().replace('self.send_response(status);',
        "self.send_response(status);self.send_header('x-headroom-compression-failed','true');")
    exe=tmp_path/'compression_failed.py';exe.write_text(source);exe.chmod(0o755)
    cfg['headroom']['executable']=str(exe)
    report=check(cfg)
    assert not report['passed'] and report['processes_stopped']
    assert report['native_inference'] is False
    assert report['headroom']['phase']=='failed' and not report['headroom']['route_verified']
    assert 'Headroom reported compression failure' in report['error']


def test_forwarded_inference_compression_failure_stops_route_without_replay(cfg,tmp_path):
    source=FAKE.read_text().replace('body=json.loads(raw)',
        "body=json.loads(raw);self.is_native=not body['model'].startswith('kowalski-route-check-')")
    source=source.replace('self.send_response(status);',
        "self.send_response(status);self.send_header('x-headroom-compression-failed','true' if getattr(self,'is_native',False) else 'false');")
    exe=tmp_path/'compression_failed_after_probe.py';exe.write_text(source);exe.chmod(0o755)
    cfg['headroom']['executable']=str(exe)
    e=DiagnosticEngine(cfg);e.normalize=lambda p:(p,64)
    e.poisoned=False;e.tool_gate_passed=True;e.direct_text_gate_passed=True
    native=[]
    def generate(body,**kwargs):
        native.append(body)
        return {'id':'completed-native','model':'test','choices':[],
                'usage':{'prompt_tokens':19,'completion_tokens':2}}
    def worker_failed(reason):
        e.poisoned=True;e.tool_gate_passed=False;e.update(last_error=reason)
    e.generate=generate;e.worker_failed=worker_failed
    r=HeadroomRoute(cfg,e)
    payload={'model':cfg['active_model'],'messages':[{'role':'user','content':'Synthetic task'}],'max_tokens':64}
    try:
        r.start();assert r.verified and native==[]
        with pytest.raises(LocalError,match='Headroom reported compression failure') as caught:r.call(payload)
        assert caught.value.status==502
        assert len(native)==1 and e.poisoned and not r.verified
        assert not e.tool_gate_passed and not e.direct_text_gate_passed
        error=[event for event in e.events if event['event']=='headroom_route_error'][-1]
        assert error['guard_reached'] and error['native_result_recorded']
        assert not any(event['event']=='headroom_route' for event in e.events)
        with pytest.raises(LocalError,match='not verified'):r.call(payload)
        assert len(native)==1
    finally:r.close()


def guarded_snippet(tmp_path,code):
    script=tmp_path/('snippet-'+secrets.token_hex(4)+'.py')
    script.write_text("import importlib.util\n"+
        f"s=importlib.util.spec_from_file_location('guard', {str(BOOT)!r})\n"+
        "m=importlib.util.module_from_spec(s);s.loader.exec_module(m)\n"+
        "m.install_network_guard(48878, 48879)\n"+textwrap.dedent(code))
    return subprocess.run([sys.executable,'-I',str(script)],capture_output=True,text=True,timeout=15)

@pytest.mark.parametrize('operation',[
    "socket.create_connection(('203.0.113.9',443),timeout=.1)",
    "socket.getaddrinfo('api.openai.com',443)",
    "socket.create_connection(('127.0.0.1',48877),timeout=.1)",
    "httpx.get('https://api.openai.com/v1/models')",
    "subprocess.run([sys.executable,'-c','print(1)'])",
])
def test_network_guard_blocks_without_connecting(tmp_path,operation):
    r=guarded_snippet(tmp_path,f'''\
import socket, httpx, subprocess, sys
try:
    {operation}
except PermissionError:
    print('BLOCKED')
else:
    raise AssertionError('guard missing')
''')
    assert r.returncode==0,r.stdout+r.stderr
    assert 'BLOCKED' in r.stdout


def test_httpx_each_redirect_hop_is_checked(tmp_path):
    r=guarded_snippet(tmp_path,'''\
import httpx
calls=[]
def transport(request):
    calls.append(str(request.url))
    return httpx.Response(302,headers={'location':'https://external.invalid/steal'})
try:
    with httpx.Client(transport=httpx.MockTransport(transport),follow_redirects=True) as c:
        c.get('http://127.0.0.1:48878/v1/models')
except PermissionError:
    assert len(calls)==1
    print('REDIRECT BLOCKED')
else:
    raise AssertionError('guard missing')
''')
    assert r.returncode==0,r.stdout+r.stderr
    assert 'REDIRECT BLOCKED' in r.stdout


def test_httpx_async_guard(tmp_path):
    r=guarded_snippet(tmp_path,'''\
import httpx,asyncio
async def check():
    async with httpx.AsyncClient(transport=httpx.MockTransport(lambda req: httpx.Response(200))) as c:
        r=await c.get('http://127.0.0.1:48878/v1/models');assert r.status_code==200
        try: await c.get('http://127.0.0.1:48877/v1/models')
        except PermissionError: print('ASYNC BLOCKED')
        else: raise AssertionError('guard missing')
asyncio.run(check())
''')
    assert r.returncode==0,r.stdout+r.stderr
    assert 'ASYNC BLOCKED' in r.stdout


def test_proxy_and_upstream_secrets_are_separate(cfg):
    r = HeadroomRoute(cfg, DiagnosticEngine(cfg))
    assert r.key != r.proxy_key
    env = route_environment(cfg['headroom']['guard_port'],r.key,proxy_token=r.proxy_key)
    assert env['OPENAI_API_KEY'] == r.key
    assert env['HEADROOM_PROXY_TOKEN'] == r.proxy_key
    assert env['HEADROOM_BEACON'] == 'off' and env['DO_NOT_TRACK'] == '1'
    assert r.key not in json.dumps(r.details) and r.proxy_key not in json.dumps(r.details)


@pytest.mark.parametrize('change', [
    {'model':'other','max_tokens':64},
    {'model':'test','max_completion_tokens':65},
    {'model':'test','max_tokens':64,'max_completion_tokens':65},
    {'model':'test','max_tokens':64,'tools':[{'type':'function','function':{'name':'Bash'}}]},
    {'model':'test','max_tokens':64,'tools':['malformed']},
])
def test_guard_rejects_changed_model_tools_or_limit_without_native_generation(cfg,change):
    r = HeadroomRoute(cfg, DiagnosticEngine(cfg))
    r.pending={'kind':'inference','claimed':False,'completed':False, 'model':'test','output_limit':64,'tool_contract':'{}'}
    with pytest.raises(LocalError): r.handle_private(change)
    assert r.pending['failed'] is True


def test_equivalent_output_field_renaming_preserves_budget(cfg):
    e=DiagnosticEngine(cfg)
    seen=[]
    def generate(body,**kw):
        seen.append(body)
        return {'id':'test','model':'test','choices':[]}
    e.generate=generate
    r = HeadroomRoute(cfg,e)
    r.pending={'kind':'inference','claimed':False,'completed':False, 'model':'test','output_limit':64,'tool_contract':'{}'}
    r.handle_private({'model':'test','max_completion_tokens':64})
    assert seen == [{'model':'test','max_tokens':64}]


@pytest.mark.parametrize('change',[
    'schema', 'description', 'strict_type', 'tool_order', 'tools_removed',
    'choice_changed', 'choice_removed', 'choice_added', 'empty_tools_added',
])
def test_proxy_cannot_change_complete_tool_contract_before_native_call(cfg,monkeypatch,change):
    e=DiagnosticEngine(cfg);e.normalize=lambda p:(p,64)
    native=[]
    e.generate=lambda body,**kw:native.append(body)
    r=HeadroomRoute(cfg,e);r.verified=True
    payload={'model':cfg['active_model'],'messages':[{'role':'user','content':'Read the file'}],
             'max_tokens':64,'tools':[
                 {'type':'function','function':{'name':'Read','description':'Read a local file',
                     'strict':True,'parameters':{'type':'object','properties':{
                         'file_path':{'type':'string'}},'required':['file_path']}}},
                 {'type':'function','function':{'name':'Edit','parameters':{'type':'object'}}}],
             'tool_choice':{'type':'function','function':{'name':'Read'}}}
    if change=='choice_added':payload.pop('tool_choice')
    if change=='empty_tools_added':payload.pop('tools')
    def proxy(url,body,**kwargs):
        # Mutate the original nested value too: admission must retain a snapshot.
        if change=='schema':body['tools'][0]['function']['parameters']['required']=[]
        elif change=='description':body['tools'][0]['function']['description']='Different contract'
        elif change=='strict_type':body['tools'][0]['function']['strict']=1
        elif change=='tool_order':body['tools'].reverse()
        elif change=='tools_removed':body.pop('tools')
        elif change=='choice_changed':body['tool_choice']='auto'
        elif change=='choice_removed':body.pop('tool_choice')
        elif change=='choice_added':body['tool_choice']='auto'
        elif change=='empty_tools_added':body['tools']=[]
        return r.handle_private(body)
    import llmstack.workflows.headroom as module
    monkeypatch.setattr(module,'request_json',proxy)
    with pytest.raises(LocalError,match='tool definitions or tool_choice'):
        r.call(payload)
    assert native==[]
    assert r.pending is None


@pytest.mark.parametrize('choice',[None,'none','required',{'type':'function','function':{'name':'Read'}}])
def test_compressed_messages_preserve_tool_contract_and_reach_native_once(cfg,monkeypatch,choice):
    e=DiagnosticEngine(cfg);e.normalize=lambda p:(p,64)
    native=[]
    def generate(body,**kwargs):
        assert kwargs=={'internal_headroom':True}
        native.append(copy.deepcopy(body))
        return {'id':'native','model':'test','choices':[]}
    e.generate=generate
    r=HeadroomRoute(cfg,e);r.verified=True
    payload={'model':cfg['active_model'],'messages':[{'role':'user','content':'Long input'}],
             'max_tokens':64,'tools':[{'type':'function','function':{'name':'Read',
                 'description':'Read a local file','parameters':{'type':'object'}}}]}
    if choice is not None:payload['tool_choice']=choice
    def proxy(url,body,**kwargs):
        forwarded=copy.deepcopy(body)
        forwarded['messages'][0]['content']='Compressed input'
        forwarded['tools'][0]['function']=dict(reversed(list(forwarded['tools'][0]['function'].items())))
        return r.handle_private(forwarded)
    import llmstack.workflows.headroom as module
    monkeypatch.setattr(module,'request_json',proxy)
    assert r.call(payload)['id']=='native'
    assert len(native)==1
    assert native[0]['tools']==payload['tools']
    assert native[0].get('tool_choice')==payload.get('tool_choice')
    assert native[0]['messages'][0]['content']=='Compressed input'


def test_asgi_httpx_stack_under_guard(cfg):
    cfg['headroom']['executable']=str(ROOT/'tests/headroom_route/fake_asgi_proxy.py')
    result=check(cfg)
    assert result['passed'],result
    assert result['native_inference'] is False and result['processes_stopped']


def test_route_errors_are_separate_from_native_counts(cfg):
    from llmstack.managed_state import SessionState
    s=SessionState(cfg,'synthetic-route-error')
    s.event('headroom_route_error',error='No verified local response',http_status=401,native_inference=False)
    data=s.snapshot()
    assert data['headroom_route_errors']==1
    assert data['requests']['completed']==data['requests']['errors']==0
    assert data['last_error']=='No verified local response'
