"""Synthetic tool-protocol regressions; no native model or Claude execution."""
import contextlib
import copy
import io
import json
import os
from pathlib import Path
import threading
import urllib.error
import urllib.request

import psutil
import pytest
from rich.console import Console
from llmstack.managed_config import default_config, load_config, write_config
from llmstack.managed_state import SessionState
from llmstack.managed_control import attach
from llmstack.m4.common import LocalError
from llmstack.m4.gateway import Engine, build_server
from llmstack.m4.protocol import (ToolContractError, openai_to_anthropic,
                                 anthropic_to_openai, diagnostic_tool_name)
from llmstack.tools.dflash_dashboard import ManagedMonitor
from llmstack.tools.show_tool_failure import report

TOOL_NAMES = ['Read', 'Write', 'Edit', 'Glob']

def tool(name):
    return {'type': 'function', 'function': {'name': name, 'description':'Synthetic tool', 'parameters': {'type': 'object'}}}

def call(name='Write', ident='c1'):
    return {'id': ident, 'type':'function', 'function': {'name':name, 'arguments':'{"content":"SECRET-CONTENT-DO-NOT-LOG"}'}}

def response(alias, name=None, *, text='READY', finish=None, prompt=1284):
    m={'role':'assistant','content':text if name is None else None}
    if name is not None: m['tool_calls']=[call(name)]
    return {'id':'synthetic','model':alias,'choices':[{'message':m,'finish_reason':finish or ('tool_calls' if name is not None else 'stop')}],
            'usage':{'prompt_tokens':prompt,'completion_tokens':33}}

@pytest.fixture(params=['bonsai-ternary','qwen38-iq2s'])
def rig(tmp_path, request):
    cfgfile=tmp_path/'llmstack_config.json'
    raw=default_config(tmp_path/'lab', tmp_path/'llama')
    raw['active_model']=request.param
    raw['session']['state_dir']=str(tmp_path/'state')
    raw['session']['context_tokens']=8192
    raw['session']['output_tokens']=2048
    raw['log_dir']=str(tmp_path/'logs')
    raw['dashboard']['auto_start']=False
    write_config(cfgfile,raw,exclusive=True)
    cfg=load_config(cfgfile)
    state=SessionState(cfg,'fixture-session')
    cfg.update(_session_id='fixture-session',_telemetry=state)
    state.update(backend_pid=os.getpid(), backend_create_time=psutil.Process().create_time(), phase='ready',tool_gate_passed=True)
    sent=[]
    api=cfg['models'][request.param]['api_model']
    resp=response(api,'write_file')
    def requester(url, payload, **kw):
        sent.append(copy.deepcopy(payload));return copy.deepcopy(resp)
    e=Engine(cfg,request.param,'a'*64,counter=lambda p:1284,requester=requester)
    e.tool_gate_passed=True;e.phase='ready'
    return e,state,resp,sent


def payload(e):
    return {'model': e.alias, 'messages':[{'role':'user','content':'Synthetic file task'}],
            'tools':[tool(n) for n in TOOL_NAMES], 'max_tokens':2048}


def test_completed_unknown_call_pauses_gate_not_native_worker(rig):
    e,s,r,sent=rig
    with pytest.raises(ToolContractError) as err:e.generate(payload(e))
    assert err.value.status==422
    assert not e.poisoned and not e.tool_gate_passed and e.tool_contract_blocked
    snap=s.snapshot()
    assert snap['phase']=='not_ready' and not snap['generation_state_uncertain']
    assert snap['last_tool_error']['selected_tool_names']==['write_file']
    assert snap['last_tool_error']['advertised_tool_names']==sorted(TOOL_NAMES)
    assert snap['last_tool_error']['tool_calls_forwarded'] is False
    assert len(sent)==1
    assert s.snapshot()['requests']['errors']==1
    assert s.snapshot()['last_request']['native_prompt_delta']==0
    assert 'SECRET-CONTENT' not in s.events_path.read_text()
    assert 'SECRET-CONTENT' not in s.path.read_text()
    assert report(Path(e.cfg['_path']))['last_tool_error']['code']=='unadvertised_tool'


def test_repeated_calls_are_422_without_new_inference_until_deliberate_probe(rig):
    e,s,r,sent=rig
    with pytest.raises(ToolContractError):e.generate(payload(e))
    for _ in range(10):
        with pytest.raises(LocalError) as err:e.generate(payload(e))
        assert err.value.status==422
    assert len(sent)==1 and s.snapshot()['requests']['rejected']==10
    assert not e.poisoned
    # Test new, real code paths but model outputs remain explicit fixtures.
    answers=[response(e.model['api_model'],text='READY'),
             response(e.model['api_model'],'lookup_order'),
             response(e.model['api_model'],text='OK-9X4')]
    answers[1]['choices'][0]['message']['tool_calls'][0]['function']['arguments']='{"order_id":"ORD-27A9"}'
    e.requester=lambda *a,**kw:answers.pop(0)
    result=e.probe()
    assert result['passed'] and not result['external_tools_executed']
    assert not e.tool_contract_blocked and e.tool_gate_passed
    assert s.snapshot()['phase']=='ready' and s.snapshot()['last_error'] is None
    e.requester=lambda *a,**kw:response(e.model['api_model'],'Write')
    result=e.generate(payload(e))
    assert result['choices'][0]['message']['tool_calls'][0]['function']['name']=='Write'


def test_probe_failure_does_not_clear_hold_or_grant_gate(rig):
    e,s,r,_=rig
    with pytest.raises(ToolContractError):e.generate(payload(e))
    e.requester=lambda *a,**kw:response(e.model['api_model'],text='WRONG-READY')
    with pytest.raises(LocalError):e.probe()
    assert e.tool_contract_blocked and not e.tool_gate_passed and not e.poisoned


def test_probe_requires_prior_client_exit(rig):
    e,_,_,_=rig;e.activity={'kind':'claude','id':'test'}
    with pytest.raises(LocalError,match='Exit the active'):e.probe()


@pytest.mark.parametrize('bad', ['timeout','wrong-model','reasoning','length','bad-usage','bad-count','bad-type'])
def test_other_unsafe_states_still_require_restart(rig,bad):
    e,_,r,sent=rig
    if bad=='timeout':
        def fail(*a,**k):raise LocalError('transport timeout',502)
        e.requester=fail
    elif bad=='wrong-model':r['model']='different-model'
    elif bad=='reasoning':r['choices'][0]['message']['reasoning']='hidden'
    elif bad=='length':r['choices'][0]['finish_reason']='length'
    elif bad=='bad-usage':r.pop('usage')
    elif bad=='bad-count':r['usage']['prompt_tokens']=3000
    elif bad=='bad-type':r['choices'][0]['message']['tool_calls'][0]['type']='not_function'
    with pytest.raises(LocalError) as err:e.generate(payload(e))
    assert not isinstance(err.value,ToolContractError)
    assert e.poisoned and not e.tool_gate_passed


def test_mixed_allowed_unknown_parallel_calls_nothing_is_returned(rig):
    e,_,r,_=rig
    r['choices'][0]['message']['tool_calls']=[call('Write','good'),call('Bash','bad')]
    with pytest.raises(ToolContractError) as exc:e.generate(payload(e))
    assert exc.value.details['unadvertised_tool_names']==['Bash']
    assert exc.value.details['selected_tool_names']==['Write','Bash']
    assert not exc.value.details['tool_calls_forwarded']


def test_wrong_case_is_not_aliased(rig):
    e,_,r,_=rig
    r['choices'][0]['message']['tool_calls'][0]['function']['name']='write'
    with pytest.raises(ToolContractError) as err:e.generate(payload(e))
    assert err.value.details['selected_tool_names']==['write']
    assert 'Write' in err.value.details['advertised_tool_names']


@pytest.mark.parametrize('value',['\x1b[31mBash','A'*1000,None,{},[],True])
def test_bad_names_have_bounded_non_executable_diagnostics(value):
    name=diagnostic_tool_name(value)
    assert '\x1b' not in name and len(name)<=128
    assert name.startswith('<')


def test_names_preserved_across_anthropic_translation():
    data={'model':'bonsai-ternary','messages':[{'role':'user','content':'file request'}],
          'tools':[{'name':n,'input_schema':{'type':'object'},'description':'file'} for n in TOOL_NAMES]}
    before=copy.deepcopy(data)
    out=anthropic_to_openai(data,alias='bonsai-ternary',api_model='native')
    assert [t['function']['name'] for t in out['tools']]==TOOL_NAMES
    assert data==before


def test_dashboard_shows_names_and_refuses_tool_admission(rig):
    e,s,_,_=rig
    with pytest.raises(ToolContractError):e.generate(payload(e))
    m=ManagedMonitor(e.cfg['_path']);snap=m.snapshot()
    assert snap['phase']=='not_ready' and not snap['effective_tool_gate']
    out=io.StringIO()
    Console(file=out,width=120,height=50).print(m.render(snap,width=120,height=50))
    text=out.getvalue()
    assert 'write_file' in text and 'Write' in text and 'NOT_READY' in text


@contextlib.contextmanager
def server(rig):
    e,_,_,_=rig;e.cfg['gateway_port']=0
    srv=build_server(e);port=srv.server_address[1]
    thread=threading.Thread(target=srv.serve_forever,daemon=True);thread.start()
    try:yield e,port
    finally:srv.shutdown();srv.server_close();thread.join(timeout=5)


def test_anthropic_http_and_sse_never_forward_unadvertised_tools(rig):
    with server(rig) as (e,port):
        body={'model':e.alias,'messages':[{'role':'user','content':'do it'}],
              'tools':[{'name':n,'input_schema':{'type':'object'}} for n in TOOL_NAMES], 'max_tokens':2048}
        headers={'Content-Type':'application/json','Authorization':'Bearer '+e.token,'X-Kowalski-Session':e.session_id}
        req=urllib.request.Request(f'http://127.0.0.1:{port}/v1/messages',data=json.dumps(body).encode(),headers=headers)
        with pytest.raises(urllib.error.HTTPError) as err:urllib.request.urlopen(req,timeout=5)
        assert err.value.code==422 and err.value.headers['x-should-retry']=='false'
        msg=json.loads(err.value.read());assert msg['error']['type']=='invalid_request_error'
        assert not e.poisoned and e.tool_contract_blocked
        body['stream']=True
        req=urllib.request.Request(f'http://127.0.0.1:{port}/v1/messages',data=json.dumps(body).encode(),headers=headers)
        with urllib.request.urlopen(req,timeout=5) as out:stream=out.read().decode()
        assert 'event: error' in stream and 'invalid_request_error' in stream
        assert 'event: content_block_start' not in stream and 'event: message_start' not in stream
        assert len(rig[3])==1


def test_old_failure_report_does_not_invent_unknown_name(rig):
    e,s,_,_=rig
    s.update(last_error='Backend selected an unadvertised tool.')
    result=report(Path(e.cfg['_path']))
    assert result['last_tool_error'] is None and 'cannot be reconstructed' in result['limitation']


@pytest.mark.parametrize('tools',[None,[]])
def test_empty_optional_tools_normalized_without_error(rig,tools):
    e,_,r,sent=rig
    r['choices'][0]['message']={'role':'assistant','content':'READY'}
    r['choices'][0]['finish_reason']='stop'
    p=payload(e);p['tools']=tools
    e.generate(p)
    assert 'tools' not in sent[0]


def test_malformed_tool_type_report_retains_names_without_recoverable_claim(rig):
    e,s,r,_=rig
    r['choices'][0]['message']['tool_calls'][0]['type']='not_function'
    with pytest.raises(LocalError):e.generate(payload(e))
    out=report(Path(e.cfg['_path']))
    assert out['generation_state_uncertain']
    assert out['failure_source_record']=='last_request.tool_selection'
    assert out['last_tool_error']['selected_tool_types']==['not_function']


def test_read_result_then_write_roundtrip_preserves_advertised_tools(rig):
    e,s,r,sent=rig
    definitions=[{'name':n,'description':'Synthetic file tool','input_schema':{'type':'object'}} for n in TOOL_NAMES]
    user={'role':'user','content':'Read the synthetic plan and implement only its first step.'}
    r['choices'][0]['message']['tool_calls']=[call('Read','read-1')]
    r['choices'][0]['message']['tool_calls'][0]['function']['arguments']='{"file_path":"PLAN.md"}'
    one=e.anthropic({'model':e.alias,'messages':[user],'tools':definitions,'max_tokens':2048})
    assert one['content'][0]['name']=='Read'
    r['choices'][0]['message']['tool_calls']=[call('Write','write-1')]
    r['choices'][0]['message']['tool_calls'][0]['function']['arguments']='{"file_path":"index.html","content":"SYNTHETIC-CODE-DO-NOT-LOG"}'
    history=[user,{'role':'assistant','content':one['content']},
             {'role':'user','content':[{'type':'tool_result','tool_use_id':'read-1',
                                       'content':'Synthetic MVP 1: a static page. SYNTHETIC-PLAN-DO-NOT-LOG'}]}]
    two=e.anthropic({'model':e.alias,'messages':history,'tools':definitions,'max_tokens':2048})
    assert two['content'][0]['name']=='Write' and two['content'][0]['input']['file_path']=='index.html'
    assert [t['function']['name'] for t in sent[1]['tools']]==TOOL_NAMES
    assert sent[1]['messages'][-1]['role']=='tool' and sent[1]['messages'][-1]['tool_call_id']=='read-1'
    assert 'SYNTHETIC-CODE-DO-NOT-LOG' not in s.events_path.read_text()
    assert 'SYNTHETIC-PLAN-DO-NOT-LOG' not in s.events_path.read_text()
    assert not e.poisoned and e.tool_gate_passed
