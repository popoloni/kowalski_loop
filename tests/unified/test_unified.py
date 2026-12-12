"""Unified lifecycle tests use synthetic local subprocesses, never Mac inference."""
import contextlib
import json
import os
from pathlib import Path
import signal
import socket
import subprocess
import sys
import threading
import time
import uuid
import pytest
from llmstack import cli
from llmstack.managed_config import default_config,write_config,load_config,select_model,configuration_lock,digest
from llmstack.managed_control import attach,session_request,operation,report_evaluation
from llmstack.m4.common import LocalError,request_json,write_json
from llmstack.m4.settings import get_key
from llmstack.m4.gateway import Engine,build_server
from llmstack.m4.claude import claude_env,claude_command
from llmstack.tools.dflash_dashboard import ManagedMonitor

ROOT=Path(__file__).resolve().parents[2]


def free_port():
    with socket.socket() as s:s.bind(('127.0.0.1',0));return s.getsockname()[1]


@pytest.fixture
def configured(tmp_path):
    raw=default_config(tmp_path/'lab',tmp_path/'llama')
    raw['session']['state_dir']=str(tmp_path/'state')
    raw['log_dir']=str(tmp_path/'logs')
    raw['dashboard']['auto_start']=False
    raw['inference_port']=free_port();raw['gateway_port']=free_port()
    raw['evaluations']['repo']=str(tmp_path/'suite')
    path=tmp_path/'llmstack_config.json';write_config(path,raw,exclusive=True)
    return load_config(path)


def standard(cfg,*args):
    env=dict(os.environ,PYTHONPATH=str(ROOT))
    return subprocess.run([sys.executable,'-m','llmstack.cli',*args],cwd=Path(cfg['_path']).parent,
                          env=env,capture_output=True,text=True,timeout=15)


@contextlib.contextmanager
def running(cfg):
    # Use the actual standard CLI and actual manager. Only native preflight/token
    # accounting is replaced, because no real weights, macOS or MLX are present.
    source='''
import sys
from llmstack.m4 import session, gateway
from llmstack import cli
fake=sys.argv[1]
def inspect(cfg,name,accept_code=False):
    return {'model':name,'source':'SYNTHETIC TEST ONLY','target':cfg['models'][name]['target'],
            'command':[sys.executable,fake,'--port',str(cfg['backend_port']),'--alias',cfg['models'][name]['api_model']]}
session.inspect_backend=inspect
gateway.Engine.count=lambda self,payload:50
raise SystemExit(cli.main(['run']))
'''
    out=(Path(cfg['_path']).parent/'controller.log').open('w')
    proc=subprocess.Popen([sys.executable,'-u','-c',source,str(Path(__file__).with_name('fake_native.py'))],
                          cwd=Path(cfg['_path']).parent,env=dict(os.environ,PYTHONPATH=str(ROOT)),stdout=out,stderr=subprocess.STDOUT)
    try:
        until=time.monotonic()+15
        while time.monotonic()<until:
            if proc.poll() is not None:pytest.fail('Controller exited: '+(Path(cfg['_path']).parent/'controller.log').read_text())
            try:
                state=attach(cfg)
                if state['tool_gate_passed']:break
            except LocalError:pass
            time.sleep(.05)
        else:pytest.fail('Controller not ready: '+(Path(cfg['_path']).parent/'controller.log').read_text())
        yield proc
    finally:
        if proc.poll() is None:
            proc.send_signal(signal.SIGINT)
            proc.wait(timeout=15)
        out.close()


def test_only_canonical_config_is_accepted(tmp_path):
    for name in ['m4.json','llmstack_m4_16gb.json','config.json']:
        with pytest.raises(LocalError):write_config(tmp_path/name,default_config())


def test_normal_config_loader_uses_same_values(configured):
    from llmstack.config import load_config as common
    cfg=common(configured['_path'])
    assert cfg['_config_sha256']==configured['_config_sha256']
    assert cfg['backend_port']==configured['inference_port']
    assert 'headroom_port' not in cfg
    assert {'bonsai-ternary','qwen38-iq2s','dflash-qwen35b-moe'} <= set(cfg['models'])
    assert len(cfg['models'])==9


def test_model_selection_changes_only_common_file(configured):
    p=Path(configured['_path']);old=json.loads(p.read_text())
    new=select_model(p,'qwen38-iq2s')
    from llmstack.profiles import snapshot
    raw=json.loads(p.read_text());assert snapshot(raw)==dict(old,active_model='qwen38-iq2s')
    assert raw['configuration_profiles']=={
        'schema_version':1,'active':None,'profiles':{},
        'previous':{'profile':None,'snapshot':old}}
    assert new['active_model']=='qwen38-iq2s'
    assert not (p.parent/'llmstack_m4_16gb.json').exists()


def test_code_approval_hash_is_persisted_and_required(configured):
    custom=Path(configured['models']['bonsai-ternary']['target'])/'ternel_packed_model.py'
    custom.parent.mkdir(parents=True);custom.write_text('# SYNTHETIC')
    cfg=select_model(configured['_path'],'bonsai-ternary',accept_code=True)
    assert cfg['models']['bonsai-ternary']['checkpoint_code_sha256']
    from llmstack.m4.common import sha256
    assert json.loads(Path(cfg['_path']).read_text())['models']['bonsai-ternary']['checkpoint_code_sha256']==sha256(custom)


@pytest.mark.parametrize('section,key,value',[
    ('session','context_tokens',65536),('session','output_tokens',6000),('claude','tools',['Bash']),
    ('dashboard','auto_start','yes'),('evaluations','speed_words',[10000]),('evaluations','remote','https://elsewhere.invalid/repo'),
])
def test_invalid_shared_settings_fail(configured,section,key,value):
    path=Path(configured['_path']);raw=json.loads(path.read_text());raw[section][key]=value
    with pytest.raises(LocalError):write_config(path,raw)


@pytest.mark.parametrize('name',['bonsai-ternary','qwen38-iq2s'])
def test_standard_startup_dashboard_and_client_share_identity(configured,name):
    cfg=select_model(configured['_path'],name)
    with running(cfg) as proc:
        live=attach(cfg,require_tools=True)
        assert live['model']==name and live['config_sha256']==cfg['_config_sha256']
        cli_result=standard(cfg,'chat','--prompt','hello')
        assert cli_result.returncode==0,cli_result.stderr
        monitor=ManagedMonitor(cfg['_path']);snapshot=monitor.snapshot()
        assert snapshot['session']['session_id']==live['session_id']
        assert snapshot['phase']=='ready' and snapshot['configuration_matches']
        assert all(r['model']==name and r['session_id']==live['session_id'] for r in snapshot['requests'])
        assert snapshot['session']['requests']['completed']>=4 # three readiness + chat
        assert snapshot['memory']['gpu_memory_bytes'] is None
        status=standard(cfg,'dashboard','--json');assert status.returncode==0,status.stderr
        assert json.loads(status.stdout)['session']['session_id']==live['session_id']
        command=standard(cfg,'model','use','qwen38-iq2s' if name=='bonsai-ternary' else 'bonsai-ternary')
        assert command.returncode==2 and 'Stop the current session' in command.stderr
        assert load_config(cfg['_path'])['active_model']==name
        with operation(cfg,'reasoning',require_tools=True):
            report_evaluation(cfg,suite='reasoning',run_id='fixture',stage='running',task='fixture-1',completed=1,passed=1,planned=2)
            assert monitor.snapshot()['session']['evaluation']['task']=='fixture-1'
            assert attach(cfg)['activity']['kind']=='reasoning'
        assert attach(cfg)['activity'] is None
        end=standard(cfg,'stop');assert end.returncode==0,end.stderr
        proc.wait(timeout=10)
        assert monitor.snapshot()['phase']=='stopped'


def test_manual_config_edit_never_switches_live_model(configured):
    with running(configured):
        p=Path(configured['_path']);raw=json.loads(p.read_text());raw['active_model']='qwen38-iq2s';p.write_text(json.dumps(raw))
        result=standard(configured,'chat','--prompt','must not run')
        assert result.returncode==2 and 'Configuration changed' in result.stderr
        snap=ManagedMonitor(p).snapshot()
        assert snap['phase']=='configuration_changed'
        assert snap['configured_model']=='qwen38-iq2s' and snap['session']['model']=='bonsai-ternary'


def test_stale_session_header_is_refused(configured):
    with running(configured):
        key=get_key(configured)
        with pytest.raises(LocalError) as e:
            request_json(f"http://127.0.0.1:{configured['gateway_port']}/v1/messages",
                         {'model':'bonsai-ternary','messages':[{'role':'user','content':'hello'}],'max_tokens':64},
                         token=key,session_id='old-session')
        assert e.value.status==409


def test_configuration_drift_blocks_even_direct_gateway_request(configured):
    with running(configured):
        p=Path(configured['_path']);raw=json.loads(p.read_text());raw['session']['output_tokens']=1536;p.write_text(json.dumps(raw))
        with pytest.raises(LocalError) as err:session_request(configured,'/v1/messages',{'model':'bonsai-ternary','messages':[{'role':'user','content':'hi'}]})
        assert err.value.status==409


def test_live_restart_never_reattaches_existing_client(configured):
    with running(configured):old=attach(configured)['session_id']
    fresh=load_config(configured['_path'])
    with running(fresh):
        assert attach(fresh)['session_id']!=old
        with pytest.raises(LocalError,match='session changed'):attach(configured)


def test_dashboard_ignores_stale_and_legacy_metrics(configured):
    with running(configured):
        state=json.loads((Path(configured['state_dir'])/'session.json').read_text())
        with Path(state['events_path']).open('a') as f:f.write(json.dumps({'event':'request','session_id':'previous','model':'dflash','usage':{'completion_tokens':999999}})+'\n')
        Path(configured['log_dir'],'dflash_server.log').write_text('[dflash] 10000 tokens/s')
        snap=ManagedMonitor(configured['_path']).snapshot()
        assert not any(r['session_id']=='previous' for r in snap['requests'])
        assert all(r['model']=='bonsai-ternary' for r in snap['requests'])
        assert ManagedMonitor.native_rate({'usage':{'completion_tokens':20},'wall_seconds':1}) is None


def test_worker_death_is_not_http_readiness(configured):
    with running(configured) as proc:
        try:session_request(configured,'/v1/messages',{'model':'bonsai-ternary','messages':[{'role':'user','content':'FAIL_WORKER'}],'max_tokens':64},timeout=8)
        except LocalError:pass
        proc.wait(timeout=10)
        state=json.loads((Path(configured['state_dir'])/'session.json').read_text())
        assert state['phase']=='failed' and not state['tool_gate_passed']


def test_claude_environment_points_to_exact_managed_session(configured,monkeypatch):
    with running(configured):
        sid=attach(configured,require_tools=True)['session_id']
        monkeypatch.setenv('ANTHROPIC_BASE_URL','https://cloud.invalid')
        monkeypatch.setenv('ANTHROPIC_API_KEY','must-be-removed')
        env=claude_env(configured,'bonsai-ternary')
        assert env['ANTHROPIC_BASE_URL']==f"http://127.0.0.1:{configured['gateway_port']}"
        assert env['ANTHROPIC_CUSTOM_HEADERS']=='X-Kowalski-Session: '+sid
        assert 'ANTHROPIC_API_KEY' not in env
        assert env['ANTHROPIC_MODEL']=='bonsai-ternary'


def test_common_startup_is_not_old_supervisor(configured,monkeypatch):
    from llmstack.m4 import session
    monkeypatch.chdir(Path(configured['_path']).parent)
    calls=[]
    monkeypatch.setattr(session,'serve',lambda cfg,**kw:calls.append(cfg) or 0)
    monkeypatch.setattr(cli,'run_orchestrator',lambda *a:pytest.fail('legacy orchestration must not start'))
    assert cli.main(['run'])==0
    assert calls[0]['_path']==configured['_path']


def test_interactive_cli_uses_real_gateway_with_stub_claude(configured,tmp_path,monkeypatch):
    fake=tmp_path/'bin'/'claude';fake.parent.mkdir()
    fake.write_text('''#!/usr/bin/env python3
import os,sys,json,urllib.request
if '--version' in sys.argv:
    print('2.1.248 (synthetic Claude fixture)');raise SystemExit(0)
assert '--safe-mode' in sys.argv and '--restricted' in sys.argv and '--bare' not in sys.argv
assert sys.argv[sys.argv.index('--tools')+1]=='Read,Edit,Write,Glob'
name=os.environ['ANTHROPIC_MODEL']
sid=os.environ['ANTHROPIC_CUSTOM_HEADERS'].split(': ',1)[1]
body={'model':name,'messages':[{'role':'user','content':'Hello from stub Claude'}],'max_tokens':64}
r=urllib.request.Request(os.environ['ANTHROPIC_BASE_URL']+'/v1/messages',data=json.dumps(body).encode(),headers={'Content-Type':'application/json','Authorization':'Bearer '+os.environ['ANTHROPIC_AUTH_TOKEN'],'X-Kowalski-Session':sid})
with urllib.request.urlopen(r,timeout=10) as response: result=json.load(response)
print(json.dumps({'test_only':True,'model':name,'session_id':sid,'result':result}))
''');fake.chmod(0o755)
    monkeypatch.setenv('PATH',str(fake.parent)+os.pathsep+os.environ['PATH'])
    Path(configured['dev_root']).mkdir(exist_ok=True)
    with running(configured):
        sid=attach(configured,require_tools=True)['session_id']
        done=standard(configured,'interactive')
        assert done.returncode==0,done.stderr
        row=json.loads(next(x for x in done.stdout.splitlines() if x.startswith('{')))
        assert row['session_id']==sid and row['model']==configured['active_model']
        assert attach(configured)['activity'] is None
        assert ManagedMonitor(configured['_path']).snapshot()['session']['requests']['completed']==4


def test_reasoning_results_and_dashboard_share_session(configured,tmp_path,monkeypatch):
    from types import SimpleNamespace
    from llmstack.m4 import evals
    calls=[]
    def score(task,parsed):
        calls.append(task['id'])
        return {'passed':parsed=={'action':'final_answer'},'score':1.0,'reason':'synthetic scorer; not Raschka data'}
    reasoning=SimpleNamespace(load_tasks=lambda path:[{'id':'fixture-1'}],build_prompt=lambda task:'fixture-reasoning',
        extract_json=json.loads,score_response=score,
        build_chat_payload=lambda model,prompt,**kw:{'model':model,'messages':[{'role':'user','content':prompt}],'max_tokens':kw['max_tokens']})
    monkeypatch.setattr(evals,'modules',lambda *a,**kw:(tmp_path,{'resolved_commit':'synthetic','tracked_sha256':{}},reasoning,None,None))
    from llmstack.managed_control import dispatch
    with running(configured):
        sid=attach(configured)['session_id']
        assert dispatch(configured,'eval',['reasoning','--accept-suite-code'])==0
        run=next((Path(configured['state_dir'])/'results').glob('*/run.json'))
        record=json.loads(run.read_text())
        assert record['session_id']==sid and record['config_sha256']==configured['_config_sha256']
        assert calls==['fixture-1']
        snapshot=ManagedMonitor(configured['_path']).snapshot()
        ev=snapshot['session']['evaluation']
        assert ev['stage']=='completed' and ev['passed']==1 and ev['not_run']==0
        assert ev['result_path']==str(run.parent)


def test_no_second_configuration_written_by_init(configured):
    result=standard(configured,'init','--force')
    assert result.returncode==0
    assert load_config(configured['_path'])['runtime_mode']=='managed_local'
    assert len(list(Path(configured['_path']).parent.glob('*config*.json')))==1


def test_cli_scripts_choose_single_interpreter_and_existing_entrypoints():
    for name,cmd in [('launch_kowalski.bash','run'),('launch_dashboard.bash','dashboard'),('launch_claude.bash','interactive')]:
        text=(ROOT/'bin'/name).read_text()
        assert '_python.bash' in text and f'llmstack.cli {cmd}' in text
        assert 'llmstack_m4_16gb' not in text
    text=(ROOT/'bin/launch_llmstack_evals.bash').read_text()
    assert 'llmstack_config.json' in text and 'llmstack.cli eval' in text


def test_occupied_port_still_refused_when_reuse_enabled():
    from llmstack.m4.session import unused_port
    with socket.socket() as s:
        s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1)
        s.bind(('127.0.0.1',0));s.listen()
        with pytest.raises(LocalError):unused_port(s.getsockname()[1])


def test_automatic_tty_dashboard_follows_and_stops_with_owned_session(configured):
    """Actual pseudo-terminal, controller, dashboard process, and HTTP backend."""
    import pty
    import psutil
    path=Path(configured['_path']);raw=json.loads(path.read_text());raw['dashboard']['auto_start']=True
    write_config(path,raw);cfg=load_config(path)
    source='''
import sys
from llmstack.m4 import session,gateway
from llmstack import cli
fake=sys.argv[1]
session.inspect_backend=lambda cfg,name,accept_code=False:{'model':name,'source':'SYNTHETIC','command':[sys.executable,fake,'--port',str(cfg['backend_port']),'--alias',cfg['models'][name]['api_model']]}
gateway.Engine.count=lambda self,payload:50
raise SystemExit(cli.main(['run']))
'''
    master,slave=pty.openpty()
    proc=subprocess.Popen([sys.executable,'-u','-c',source,str(Path(__file__).with_name('fake_native.py'))],
         cwd=path.parent,env=dict(os.environ,PYTHONPATH=str(ROOT),TERM='xterm-256color'),
         stdout=slave,stderr=slave)
    os.close(slave); captured=[]
    def drain():
        while True:
            try:data=os.read(master,8192)
            except OSError:break
            if not data:break
            captured.append(data)
    reader=threading.Thread(target=drain,daemon=True);reader.start()
    children=[]
    try:
        deadline=time.monotonic()+15
        while time.monotonic()<deadline:
            try:
                status=attach(cfg,require_tools=True)
                children=psutil.Process(proc.pid).children()
                dashboards=[p for p in children if 'llmstack.tools.dflash_dashboard' in p.cmdline()]
                if dashboards:break
            except (LocalError,psutil.Error):pass
            time.sleep(.1)
        else:pytest.fail(b''.join(captured).decode(errors='replace'))
        args=dashboards[0].cmdline()
        assert args[args.index('--config')+1]==cfg['_path']
        assert args[args.index('--session')+1]==status['session_id']
        assert len([p for p in children if 'fake_native.py' in ' '.join(p.cmdline())])==1
        result=standard(cfg,'stop');assert result.returncode==0,result.stderr
        proc.wait(timeout=10)
        assert not any(p.is_running() and p.status()!=psutil.STATUS_ZOMBIE for p in children)
        reader.join(timeout=3)
        assert b'KOWALSKI' in b''.join(captured)
    finally:
        if proc.poll() is None:proc.send_signal(signal.SIGINT);proc.wait(timeout=15)
        os.close(master)
