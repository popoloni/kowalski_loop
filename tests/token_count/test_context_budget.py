"""Context recovery tests. Counts/responses are synthetic, never model benchmarks."""
from copy import deepcopy
import json
from pathlib import Path
import threading
import urllib.request
import urllib.error
import pytest
from llmstack.managed_config import load_config, read_raw, write_config, configuration_lock
from llmstack.managed_state import SessionState
from llmstack.m4.common import LocalError
from llmstack.m4.gateway import Engine, build_server
from llmstack.m4.claude import claude_env
from llmstack.m4.settings import get_key
from llmstack.tools.set_context_budget import update


def request(cfg, output=1024):
    return {'model':cfg['active_model'],'max_tokens':output,
            'messages':[{'role':'user','content':'Synthetic bounded task.'}]}


def reply(cfg,n=3570,output=40,finish='stop'):
    return {'model':cfg['models'][cfg['active_model']]['api_model'],
        'choices':[{'message':{'role':'assistant','content':'Synthetic answer'},'finish_reason':finish}],
        'usage':{'prompt_tokens':n,'completion_tokens':output}}


def engine(cfg,n=3570,output=40,finish='stop'):
    s=SessionState(cfg,'budget-regression');calls=[]
    def native(*a,**k):calls.append(a);return reply(cfg,n,output,finish)
    e=Engine(dict(cfg,_telemetry=s),cfg['active_model'],'local-test-key',counter=lambda p:n,requester=native)
    e.tool_gate_passed=True
    return e,s,calls


def test_reported_overflow_is_400_before_generation(configured):
    e,s,calls=engine(configured)
    with pytest.raises(LocalError,match='prompt is too long') as err:e.generate(request(configured))
    assert err.value.status==400 and not calls and not e.poisoned and e.tool_gate_passed
    snap=s.snapshot();r=snap['last_request']
    assert r['input_tokens_counted']==3570 and r['effective_output_tokens']==1024
    assert r['context_tokens']==4096 and r['submitted'] is False
    assert snap['requests']['errors']==1 and snap['requests']['rejected']==1
    assert snap['phase']=='ready'


def test_reported_first_request_remains_truncated_not_fake_pass(configured):
    e,s,calls=engine(configured,2497,1024,'length')
    r=e.anthropic(request(configured))
    assert r['stop_reason']=='max_tokens'
    assert s.snapshot()['requests']['truncated']==1 and len(calls)==1


def test_explicit_8k_2k_admits_reported_followup(configured):
    report=update(configured['_path'],apply=True)
    cfg=load_config(configured['_path']);e,s,calls=engine(cfg)
    response=e.generate(request(cfg,2048))
    assert report['max_rendered_input_at_full_output_budget']==6016
    assert response['usage']['prompt_tokens']==3570 and len(calls)==1
    assert s.snapshot()['last_request']['effective_output_tokens']==2048


@pytest.mark.parametrize('tokens,allowed',[(6016,True),(6017,False)])
def test_8k_guard_still_enforced_at_exact_boundary(configured,tokens,allowed):
    update(configured['_path'],apply=True);cfg=load_config(configured['_path'])
    e,s,calls=engine(cfg,tokens)
    if allowed:e.generate(request(cfg,2048))
    else:
        with pytest.raises(LocalError) as err:e.generate(request(cfg,2048))
        assert err.value.status==400 and not e.poisoned
    assert bool(calls)==allowed


def test_plan_does_not_write_or_create_backup(configured):
    p=Path(configured['_path']);before=p.read_bytes()
    r=update(p)
    assert not r['applied'] and p.read_bytes()==before
    assert not list(p.parent.glob('*.bak'))


def test_update_only_requested_three_settings_and_preserves_approval(configured):
    p=Path(configured['_path']);_,raw=read_raw(p)
    raw['models']['bonsai-ternary']['checkpoint_code_sha256']='a'*64
    write_config(p,raw);before=p.read_bytes()
    r=update(p,apply=True);_,after=read_raw(p)
    expected=deepcopy(raw);expected['session'].update(context_tokens=8192,output_tokens=2048)
    expected['claude']['compaction']='disabled'
    from llmstack.profiles import snapshot
    assert snapshot(after)==expected and Path(r['backup']).read_bytes()==before
    assert after['configuration_profiles']=={
        'schema_version':1,'active':None,'profiles':{},
        'previous':{'profile':None,'snapshot':raw}}
    assert not (p.parent/'llmstack_m4_16gb.json').exists()
    again=update(p,apply=True);assert again['status']=='already configured'


def test_update_refuses_running_configuration(configured):
    p=Path(configured['_path']);before=p.read_bytes()
    with configuration_lock(p):
        with pytest.raises(LocalError,match='Stop the current session'):update(p,apply=True)
    assert p.read_bytes()==before


@pytest.mark.parametrize('kwargs',[{'context':16384},{'output':4096},{'context':True},{'compaction':'anything'}])
def test_no_unreviewed_capacity_or_policy_override(configured,kwargs):
    p=Path(configured['_path']);before=p.read_bytes()
    with pytest.raises(LocalError):update(p,apply=True,**kwargs)
    assert p.read_bytes()==before


def test_common_config_controls_compaction_not_shell(configured,monkeypatch):
    update(configured['_path'],apply=True);cfg=load_config(configured['_path'])
    get_key(cfg,create=True)
    monkeypatch.setenv('DISABLE_COMPACT','0');monkeypatch.setenv('CLAUDE_CODE_AUTO_COMPACT_WINDOW','500000')
    env=claude_env(cfg,cfg['active_model'])
    assert env['DISABLE_COMPACT']=='1' and 'CLAUDE_CODE_AUTO_COMPACT_WINDOW' not in env
    assert env['CLAUDE_CODE_MAX_CONTEXT_TOKENS']=='8192' and env['CLAUDE_CODE_MAX_OUTPUT_TOKENS']=='2048'
    assert env['ANTHROPIC_MODEL']==cfg['active_model']
    update(configured['_path'],compaction='auto',apply=True);cfg=load_config(configured['_path'])
    assert 'DISABLE_COMPACT' not in claude_env(cfg,cfg['active_model'])


def test_omitted_compaction_preserves_previous_behavior(configured):
    get_key(configured,create=True)
    assert configured['claude_compaction']=='auto'
    assert 'DISABLE_COMPACT' not in claude_env(configured,configured['active_model'])


@pytest.mark.parametrize('stream',[False,True])
def test_http_and_sse_report_context_as_invalid_request(configured,stream):
    e,s,calls=engine(configured)
    server=build_server(e);thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    body=dict(request(configured),stream=stream)
    req=urllib.request.Request(f'http://127.0.0.1:{server.server_address[1]}/v1/messages',
        data=json.dumps(body).encode(),headers={'Authorization':'Bearer local-test-key','Content-Type':'application/json'})
    try:
        if stream:
            with urllib.request.urlopen(req,timeout=5) as r:text=r.read().decode()
            assert 'event: error' in text and 'invalid_request_error' in text and 'prompt is too long' in text
        else:
            with pytest.raises(urllib.error.HTTPError) as err:urllib.request.urlopen(req,timeout=5)
            assert err.value.code==400
            value=json.loads(err.value.read());assert value['error']['type']=='invalid_request_error'
        assert not calls and s.snapshot()['requests']['rejected']==1
    finally:
        server.shutdown();server.server_close();thread.join(5)


def test_body_byte_limit_remains_413(configured):
    e,_,calls=engine(configured);server=build_server(e)
    thread=threading.Thread(target=server.serve_forever,daemon=True);thread.start()
    req=urllib.request.Request(f'http://127.0.0.1:{server.server_address[1]}/v1/messages',
        data=b'{}',headers={'Authorization':'Bearer local-test-key','Content-Length':str(2*1024*1024+1)})
    try:
        with pytest.raises(urllib.error.HTTPError) as err:urllib.request.urlopen(req,timeout=5)
        assert err.value.code==413 and not calls
    finally:server.shutdown();server.server_close();thread.join(5)
