"""No model inference: bounded direct protocol and explicit browser test fixtures."""
import contextlib
import copy
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import threading
import time
import pytest
from llmstack.direct.taskpack import STAGES,MAP,scaffold,prompt,task_digest,plan_markdown
from llmstack.direct.artifacts import region_text,safe_new_directory,exclusive_text
from llmstack.direct.commands import configure,settings,compare
from llmstack.direct.verify_browser import route_path,verify,browser_doctor
from llmstack.direct.runner import run
from llmstack.managed_config import default_config,load_config,write_config,configuration_lock
from llmstack.managed_control import attach,session_request
from llmstack.m4.gateway import Engine
from llmstack.m4.common import LocalError
from llmstack.tools.dflash_dashboard import ManagedMonitor
ROOT=Path(__file__).resolve().parents[2]
REFERENCE=Path(__file__).parent/'reference'


def response(text='game.draw();',finish='stop'):
    return {'choices':[{'finish_reason':finish,'message':{'role':'assistant','content':text}}]}


@pytest.mark.parametrize('value,finish',[
    ('','stop'),('text','length'),('```js\nx()\n```','stop'),('</script><script>x()</script>','stop'),
    ('// BEGIN scene\nx()','stop'),('x'*260,'stop'),('\x00','stop'),('x'*9000,'stop')])
def test_region_rejects_invalid(value,finish):
    with pytest.raises(LocalError):region_text(response(value,finish))


def test_region_accepts_raw_javascript_and_preserves_it():
    assert region_text(response('game.move=(dx,dy)=>dx<dy;'))=='game.move=(dx,dy)=>dx<dy;\n'


@pytest.mark.parametrize('field',['thinking','reasoning','reasoning_content','tool_calls'])
def test_no_tool_or_reasoning_outputs(field):
    r=response();r['choices'][0]['message'][field]=['unexpected']
    with pytest.raises(LocalError):region_text(r)


def test_scaffold_and_plan_are_fixed():
    assert len(STAGES)==5
    assert scaffold().count('<script>')==1 and scaffold().count('</script>')==1
    assert all('// BEGIN '+s['id'] in scaffold() for s in STAGES)
    assert 'scaffold' in plan_markdown() and len(task_digest())==64
    one=scaffold({'scene':'game.draw();'})
    assert one.count('game.draw();')==1 and '// Not implemented yet.' in one


def test_no_transcript_accumulation():
    for s in STAGES:
        msgs=prompt(s)
        assert [m['role'] for m in msgs]==['system','user']
        assert 'tools' not in msgs[0]
        assert len(msgs[1]['content'])<3000
    repair=prompt(STAGES[2],'bad();',['pellet count wrong'])
    assert len(repair)==2 and 'bad();' not in repair[1]['content'] and 'pellet count wrong' in repair[1]['content']
    assert 'history' not in repair[1]['content'].lower()


def test_symlink_and_existing_artifact_protection(tmp_path):
    d=safe_new_directory(tmp_path,'run');exclusive_text(d/'index.html','existing')
    with pytest.raises(FileExistsError):exclusive_text(d/'index.html','new')
    (tmp_path/'link').symlink_to(d,target_is_directory=True)
    with pytest.raises(LocalError):safe_new_directory(tmp_path/'link','bad')
    assert (d/'index.html').read_text()=='existing'


def port():
    with socket.socket() as s:s.bind(('127.0.0.1',0));return s.getsockname()[1]


@pytest.fixture
def cfg(tmp_path):
    raw=default_config(tmp_path/'lab',tmp_path/'llama')
    raw['session']['state_dir']=str(tmp_path/'state');raw['log_dir']=str(tmp_path/'logs')
    raw['dashboard']['auto_start']=False;raw['inference_port']=port();raw['gateway_port']=port()
    path=tmp_path/'llmstack_config.json';write_config(path,raw,exclusive=True)
    return load_config(path)


def test_configure_preview_and_apply_preserve_user_settings(cfg):
    path=Path(cfg['_path']);before=path.read_bytes()
    r=configure(path);assert not r['applied'] and path.read_bytes()==before
    r=configure(path,apply=True);assert r['applied'] and Path(r['backup']).read_bytes()==before
    new=json.loads(path.read_text());old=json.loads(before)
    assert new['models']==old['models'] and new['dev_root']==old['dev_root'] and new['claude']==old['claude']
    assert new['session']['context_tokens']==4096 and new['session']['output_tokens']==1536
    assert new['direct']==settings()
    assert configure(path,apply=True)['status']=='already configured'
    configure(path,disable=True,apply=True);assert not load_config(path)['direct']['enabled']


def test_configuration_lock_is_respected(cfg):
    with configuration_lock(cfg['_path']):
        with pytest.raises(LocalError):configure(cfg['_path'],apply=True)


@pytest.mark.parametrize('key,value',[("attempts_per_stage",9),("native_rss_limit_gib",99),("min_available_gib",0),("task","other"),("enabled",1),("temperature",float('nan'))])
def test_invalid_direct_options(cfg,key,value):
    raw=json.loads(Path(cfg['_path']).read_text());raw['direct']=settings();raw['direct'][key]=value
    with pytest.raises((LocalError,ValueError)):write_config(cfg['_path'],raw)


def test_no_execution_without_explicit_consent(cfg):
    configure(cfg['_path'],apply=True);cfg=load_config(cfg['_path'])
    with pytest.raises(LocalError,match='explicitly'):run(cfg)


def test_no_invented_compare_scores(cfg):
    result=compare(cfg);assert result['runs']==[] and result['winner'] is None


@pytest.mark.parametrize('destination',[(1,1),(7,5),(4,3)])
def test_external_map_routes(destination):
    x,y=1,1
    for dx,dy in route_path((1,1),destination):
        x+=dx;y+=dy;assert MAP[y][x]!='#'
    assert (x,y)==destination


def test_direct_rejects_tools_before_counting(cfg):
    configure(cfg['_path'],apply=True);cfg=load_config(cfg['_path'])
    e=Engine(cfg,'bonsai-ternary','test',counter=lambda x:pytest.fail('must not count'))
    with pytest.raises(LocalError,match='no tool'):e.generate({'model':'bonsai-ternary','messages':[{'role':'user','content':'x'}],
      'tools':[{'type':'function','function':{'name':'Write','parameters':{'type':'object'}}}]})


def test_actual_browser_doctor_verifies_canvas():
    if os.geteuid()==0:pytest.skip('Requires a non-root user for sandboxed Chromium')
    result=browser_doctor()
    assert result['passed'],result
    assert result['canvas_verified'] is True
    assert result['canvas_evidence']=={'context_lost':False,'pixel':[33,77,204,255]}
    assert result['chromium_sandbox_requested'] is True and result['model_inference'] is False


@pytest.mark.parametrize('stage',[1,2,3,4,5])
def test_actual_browser_reference(stage,tmp_path):
    if os.geteuid()==0:pytest.skip('Requires a non-root user for sandboxed Chromium')
    regions={s['id']:(REFERENCE/(s['id']+'.js')).read_text() for s in STAGES[:stage]}
    f=tmp_path/'index.html';f.write_text(scaffold(regions))
    r=verify(f,stage,tmp_path)
    assert r['passed'],r
    assert (tmp_path/'render.png').is_file()


def test_actual_browser_rejects_wrong_movement(tmp_path):
    if os.geteuid()==0:pytest.skip('Requires a non-root user for sandboxed Chromium')
    f=tmp_path/'index.html';f.write_text(scaffold({'scene':(REFERENCE/'scene.js').read_text(),'movement':'game.move=()=>true;'}))
    r=verify(f,2,tmp_path);assert not r['passed']
    assert any(not c['passed'] and 'movement' in c['name'] for c in r['checks'])


@contextlib.contextmanager
def managed(cfg,scenario='ok'):
    code='''
import sys
from llmstack.m4 import session,gateway
from llmstack import cli
fake,scenario=sys.argv[1:]
def inspect(cfg,name,accept_code=False):
 return {'model':name,'source':'SYNTHETIC DIRECT FIXTURE','target':cfg['models'][name]['target'],'command':[sys.executable,fake,'--port',str(cfg['backend_port']),'--model',cfg['models'][name]['api_model'],'--scenario',scenario]}
session.inspect_backend=inspect
gateway.Engine.count=lambda self,payload:50
raise SystemExit(cli.main(['run']))
'''
    log=Path(cfg['_path']).parent/'manager.txt'
    with log.open('w') as out:
        p=subprocess.Popen([sys.executable,'-c',code,str(Path(__file__).with_name('fake_direct_native.py')),scenario],cwd=Path(cfg['_path']).parent,env=dict(os.environ,PYTHONPATH=str(ROOT)),stdout=out,stderr=subprocess.STDOUT)
        try:
            until=time.monotonic()+15
            while time.monotonic()<until:
                if p.poll() is not None:pytest.fail(log.read_text())
                try:
                    live=attach(cfg)
                    if live.get('direct_text_gate_passed'):break
                except LocalError:pass
                time.sleep(.05)
            else:pytest.fail(log.read_text())
            yield p
        finally:
            if p.poll() is None:p.send_signal(signal.SIGINT);p.wait(timeout=15)


def instant_verifier(html,stage,folder,timeout,doctor=False):
    return {'passed':True,'synthetic_verifier':True,'checks':[{'name':'SYNTHETIC','passed':True}]}


def real_verifier(html,stage,folder,timeout,doctor=False):
    # Use Playwright's platform-specific installed browser, as production does.
    return browser_doctor() if doctor else verify(html,stage,folder)


@pytest.mark.parametrize('model',['bonsai-ternary','qwen38-iq2s'])
def test_live_managed_direct_full_plan_and_dashboard(cfg,model):
    if os.geteuid()==0:pytest.skip('Requires a non-root user for sandboxed Chromium')
    raw=json.loads(Path(cfg['_path']).read_text());raw['active_model']=model;write_config(cfg['_path'],raw)
    configure(cfg['_path'],apply=True);cfg=load_config(cfg['_path'])
    with managed(cfg):
        s=attach(cfg);assert s['tool_gate_passed'] is False and s['direct_text_gate_passed'] is True
        assert run(cfg,allow_browser_execution=True,verifier=real_verifier)==0
        resultfile=next((Path(cfg['state_dir'])/'direct-results').glob('*/result.json'))
        result=json.loads(resultfile.read_text());assert result['full_application_checks_passed'] and result['passed_milestones']==5
        assert result['claude_used'] is False and result['measured_16gb_success'] is False
        assert result['session_id']==s['session_id'] and result['config_sha256']==cfg['_config_sha256']
        snap=ManagedMonitor(cfg['_path']).snapshot()
        assert snap['session']['evaluation']['suite']=='direct' and snap['session']['evaluation']['passed']==5
        assert snap['effective_direct_gate'] is True and snap['effective_tool_gate'] is False
        assert ManagedMonitor(cfg['_path']).verify()['verification']['passed']
        requests=list(resultfile.parent.glob('??-*-attempt-*/request.json'))
        assert len(requests)==5 and all(len(json.loads(p.read_text())['messages'])==2 for p in requests)
        assert all(not json.loads(p.read_text()).get('tools') for p in requests)
        result=compare(cfg);assert result['runs'][0]['full_application_checks_passed']


@pytest.mark.parametrize('scenario',['truncated','wrong_model'])
def test_incomplete_or_wrong_identity_never_promoted(cfg,scenario):
    configure(cfg['_path'],apply=True);cfg=load_config(cfg['_path'])
    with managed(cfg,scenario):
        assert run(cfg,allow_browser_execution=True,verifier=instant_verifier)==2
        parent=next((Path(cfg['state_dir'])/'direct-results').iterdir())
        assert not list(parent.glob('mvp-*/index.html'))
        r=json.loads((parent/'result.json').read_text());assert not r['passed']
        assert len(list(parent.glob('??-*-attempt-*')))==1


def test_bounded_completed_invalid_repair(cfg):
    configure(cfg['_path'],apply=True);cfg=load_config(cfg['_path'])
    with managed(cfg,'fences_once'):
        assert run(cfg,allow_browser_execution=True,through=1,verifier=instant_verifier)==0
        p=next((Path(cfg['state_dir'])/'direct-results').iterdir());r=json.loads((p/'result.json').read_text())
        assert len(r['stages'][0]['attempts'])==2 and r['passed_milestones']==1
        assert not r['full_application_checks_passed']
        second=json.loads((p/'01-scene-attempt-2/request.json').read_text())
        assert len(second['messages'])==2 and 'previous completed candidate failed' in second['messages'][1]['content']


def test_missing_verifier_stops_before_generation(cfg):
    configure(cfg['_path'],apply=True);cfg=load_config(cfg['_path'])
    with managed(cfg):
        before=attach(cfg)['requests']['completed']
        with pytest.raises(LocalError,match='preflight failed'):run(cfg,allow_browser_execution=True,verifier=lambda *a,**k:{'passed':False,'infrastructure_error':'test missing browser'})
        assert attach(cfg)['requests']['completed']==before

@pytest.mark.parametrize('model',['bonsai-ternary','qwen38-iq2s'])
def test_direct_context_guard_still_prevents_submission(cfg,model):
    configure(cfg['_path'],apply=True);raw=json.loads(Path(cfg['_path']).read_text());raw['active_model']=model;write_config(cfg['_path'],raw);cfg=load_config(cfg['_path'])
    e=Engine(cfg,model,'test',counter=lambda p:3000,requester=lambda *a,**k:pytest.fail('inference forbidden'))
    e.direct_text_gate_passed=True
    with pytest.raises(LocalError,match='Context budget exceeded') as exc:e.generate({'model':model,'messages':[{'role':'user','content':'x'}],'max_tokens':1536})
    assert exc.value.status==400 and not e.poisoned


def test_generated_tool_blocks_direct_gate_without_forwarding(cfg):
    configure(cfg['_path'],apply=True);cfg=load_config(cfg['_path'])
    def native(*a,**k):return {'model':cfg['models']['bonsai-ternary']['api_model'],
       'usage':{'prompt_tokens':50,'completion_tokens':20,'total_tokens':70},
       'choices':[{'finish_reason':'tool_calls','message':{'role':'assistant','content':'','tool_calls':[{'type':'function','id':'x','function':{'name':'Write','arguments':'{}'}}]}}]}
    e=Engine(cfg,'bonsai-ternary','test',counter=lambda p:50,requester=native);e.direct_text_gate_passed=True
    with pytest.raises(LocalError):e.generate({'model':'bonsai-ternary','messages':[{'role':'user','content':'x'}]})
    assert e.tool_contract_blocked and not e.direct_text_gate_passed and not e.poisoned


def test_later_failure_keeps_first_working_stage(cfg):
    configure(cfg['_path'],apply=True);cfg=load_config(cfg['_path'])
    with managed(cfg,'truncated_movement'):
        assert run(cfg,allow_browser_execution=True,verifier=instant_verifier)==2
        p=next((Path(cfg['state_dir'])/'direct-results').iterdir());r=json.loads((p/'result.json').read_text())
        assert r['passed_milestones']==1 and Path(r['last_accepted_artifact']).exists()
        assert len(list(p.glob('mvp-*/index.html')))==1
        assert len(list(p.glob('02-*-attempt-*')))==1


def test_repair_budget_does_not_loop_forever(cfg):
    configure(cfg['_path'],apply=True);cfg=load_config(cfg['_path'])
    with managed(cfg,'fences_always'):
        assert run(cfg,allow_browser_execution=True,verifier=instant_verifier)==2
        p=next((Path(cfg['state_dir'])/'direct-results').iterdir());r=json.loads((p/'result.json').read_text())
        assert len(r['stages'][0]['attempts'])==2 and len(r['stages'])==1
        assert not list(p.glob('mvp-*/index.html'))


@pytest.mark.parametrize('total_gib,expected',[(16,True),(64,False),(32,False)])
def test_real_ram_is_not_configuration_ram(monkeypatch,total_gib,expected):
    from llmstack.direct import memory
    from types import SimpleNamespace
    monkeypatch.setattr(memory.psutil,'virtual_memory',lambda:SimpleNamespace(total=total_gib*2**30))
    monkeypatch.setattr(memory.platform,'system',lambda:'Darwin')
    monkeypatch.setattr(memory.subprocess,'run',lambda *a,**k:SimpleNamespace(returncode=0,stdout='test'))
    r=memory.hardware();assert r['ram_matches_target'] is expected and r['emulated_16gb'] is False


@pytest.mark.parametrize('rss,available,swap,expected',[(13,20,0,'RSS'),(5,1,0,'available'),(5,20,1,'swap')])
def test_observed_memory_stops_are_latched(monkeypatch,tmp_path,rss,available,swap,expected):
    from llmstack.direct import memory
    from types import SimpleNamespace
    monkeypatch.setattr(memory.psutil,'virtual_memory',lambda:SimpleNamespace(total=64*2**30,available=available*2**30))
    monkeypatch.setattr(memory.psutil,'swap_memory',lambda:SimpleNamespace(used=swap*2**30))
    monkeypatch.setattr(memory.psutil,'Process',lambda pid:SimpleNamespace(create_time=lambda:123,memory_info=lambda:SimpleNamespace(rss=rss*2**30)))
    s=memory.Sampler({'backend_pid':22,'backend_create_time':123},settings(),tmp_path/'memory.jsonl');s.baseline_swap=0;s.sample()
    assert any(expected in x for x in s.reasons)
    assert s.summary()['native_process_peak_rss_bytes']==rss*2**30
