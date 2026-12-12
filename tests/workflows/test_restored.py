from __future__ import annotations
import contextlib,copy,json,os,signal,socket,subprocess,sys,time
from pathlib import Path
from types import SimpleNamespace
import pytest
from llmstack.managed_config import default_config,load_config,write_config,configuration_lock,select_model
from llmstack.managed_control import attach,session_request,operation
from llmstack.m4.common import LocalError
from llmstack.workflows.config import normalize_retry
from llmstack.workflows.resources import policy16,preflight,BudgetMonitor
from llmstack.workflows.native import effective_model,command
from llmstack.workflows.mlx_budget_bootstrap import apply_limits
from llmstack.workflows.policy import next_executor_for
from llmstack.workflows.commands import dispatch_workflow,make_plan
from llmstack.core.executors import Executor
from llmstack.tools.dflash_dashboard import ManagedMonitor
ROOT=Path(__file__).resolve().parents[2]
HERE=Path(__file__).parent

def port():
 with socket.socket() as s:s.bind(('127.0.0.1',0));return s.getsockname()[1]

@pytest.fixture
def cfg(tmp_path):
 raw=default_config(tmp_path/'lab',tmp_path/'llama');raw['session']['state_dir']=str(tmp_path/'state');raw['log_dir']=str(tmp_path/'logs');raw['dashboard']['auto_start']=False
 raw['inference_port']=port();raw['gateway_port']=port();raw['resources']=policy16()
 raw['workflow']={'startup':'serve','allow_verification_code':True,'allow_agent_edits':True,'workspace_approved':True,'task_timeout_seconds':60,'stop_server_on_complete':False}
 raw['headroom']={'enabled':True,'executable':str(HERE/'fake_headroom.py'),'port':port(),'guard_port':port(),'code_aware':True}
 raw['dev_root']=str(tmp_path/'workspace');Path(raw['dev_root']).mkdir()
 raw.update(plan_file=str(tmp_path/'plan.json'),max_retries=2,max_resumes=0,wiring_check=False)
 path=tmp_path/'llmstack_config.json';write_config(path,raw,exclusive=True)
 return load_config(path)

@contextlib.contextmanager
def running(cfg,startup='serve'):
 source='''
import sys
from llmstack.m4 import session,gateway
from llmstack import cli
fake=sys.argv[1]
def inspect(cfg,name,accept_code=False):
 return {'model':name,'target':cfg['models'][name]['target'],'source':'SYNTHETIC ONLY','command':[sys.executable,fake,'--port',str(cfg['backend_port']),'--alias',cfg['models'][name]['api_model']]}
session.inspect_backend=inspect
gateway.Engine.count=lambda self,payload:50
raise SystemExit(cli.main(['run']))
'''
 binary=Path(cfg['_path']).parent/'test-bin';binary.mkdir(exist_ok=True)
 claude=binary/'claude';claude.write_text((HERE/'fake_claude.py').read_text().replace('#!/usr/bin/env python3','#!'+sys.executable));claude.chmod(0o755)
 env=dict(os.environ,PYTHONPATH=str(ROOT),PATH=str(binary)+os.pathsep+os.environ['PATH'])
 log=Path(cfg['_path']).parent/'controller.log';stream=log.open('w')
 proc=subprocess.Popen([sys.executable,'-u','-c',source,str(HERE/'fake_native.py')],cwd=Path(cfg['_path']).parent,env=env,stdout=stream,stderr=subprocess.STDOUT,start_new_session=True)
 try:
  until=time.monotonic()+20
  while time.monotonic()<until:
   if proc.poll() is not None:pytest.fail(log.read_text())
   try:
    status=attach(cfg)
    if status.get('tool_gate_passed') or (startup=='loop' and status.get('direct_text_gate_passed')):break
   except LocalError:pass
   time.sleep(.05)
  else:pytest.fail(log.read_text())
  yield env,proc
 finally:
  if proc.poll() is None:proc.send_signal(signal.SIGINT);proc.wait(timeout=20)
  stream.close()

def test_no_two_name_registry_lock(cfg):
 path=Path(cfg['_path']);raw=json.loads(path.read_text());raw['models']['other-smaller']=dict(raw['models']['bonsai-ternary'])
 write_config(path,raw);other=select_model(path,'other-smaller')
 assert other['active_model']=='other-smaller' and len(other['models'])==10

@pytest.mark.parametrize('typ',['mlx','dflash','turboquant'])
def test_legacy_backend_types_still_selectable(cfg,typ):
 path=Path(cfg['_path']);raw=json.loads(path.read_text());raw['models']['old-model']={'type':typ,'target':'/tmp/old-model','source':'original','runtime_python':sys.executable,'ram_required_gb':48}
 if typ=='dflash':raw['models']['old-model']['draft']='/tmp/draft'
 raw['active_model']='old-model';write_config(path,raw);c=load_config(path)
 with pytest.raises(LocalError,match='target workload'):preflight(c)
 assert c['resources']['target_ram_gib']==16

@pytest.mark.parametrize('task,want',[({'mode':'agent'},'agent'),({},'agent'),({'mode':'direct','strategy':'edit'},'agent'),({'mode':'direct','strategy':'rewrite'},'direct'),({'mode':'direct'},'direct')])
def test_original_executor_selection_exact(tmp_path,task,want):
 e=object.__new__(Executor);e.dev_root=str(tmp_path);e.config={'size_threshold_bytes':12000}
 assert e.choose_executor(task)==want

@pytest.mark.parametrize('first,flag,next_',[('direct','direct_to_agent','agent'),('agent','agent_to_direct','direct')])
def test_retry_is_bounded(first,flag,next_):
 p=normalize_retry({flag:True})
 assert next_executor_for({'file':'x.py'},'VERIFY_FAILED',first,p,0)==next_
 assert next_executor_for({'file':'x.py'},'VERIFY_FAILED',first,p,1)==first
 for fatal in ['SERVER_CRASH','MEMORY_EXCEEDED','TRANSPORT_ERROR']:
  assert next_executor_for({'file':'x.py'},fatal,first,p,0)==first

def test_fixed_limits_do_not_derive_from_64gb_host(cfg):
 m=effective_model(cfg,'qwen38-iq2s');cmd=command(cfg,'qwen38-iq2s',m)
 assert cmd[cmd.index('--fit')+1]=='off' and cmd[cmd.index('-ngl')+1]=='all'
 mlx=command(cfg,'bonsai-ternary');assert int(mlx[mlx.index('--memory-bytes')+1])==9*2**30
 assert str(64*2**30) not in mlx

def test_mlx_limit_callbacks_cannot_raise_caps():
 seen={}
 def setter(k):
  def f(n):seen[k]=n;return 0
  return f
 mx=SimpleNamespace(**{k:setter(k) for k in ['set_memory_limit','set_cache_limit','set_wired_limit']},device_info=lambda:{'max_recommended_working_set_size':48*2**30})
 apply_limits(mx,9*2**30,256*2**20)
 mx.set_memory_limit(64*2**30);mx.set_cache_limit(12*2**30);mx.set_wired_limit(48*2**30)
 assert seen=={'set_memory_limit':9*2**30,'set_cache_limit':256*2**20,'set_wired_limit':9*2**30}

def test_budget_charges_whole_tree_not_host_free(cfg,monkeypatch):
 import llmstack.workflows.resources as r
 class P:
  def __init__(self,pid):self.pid=pid
  def create_time(self):return float(self.pid)
  def children(self,recursive=True):return [P(2)] if self.pid==1 else []
  def memory_info(self):return SimpleNamespace(rss=(3 if self.pid==1 else 10)*2**30)
 monkeypatch.setattr(r.psutil,'Process',P);monkeypatch.setattr(r.psutil,'swap_memory',lambda:SimpleNamespace(used=0))
 monkeypatch.setattr(r.psutil,'virtual_memory',lambda:SimpleNamespace(total=64*2**30,available=48*2**30))
 class S:
  def snapshot(self):return {'manager_pid':1,'manager_create_time':1.,'backend_pid':2,'backend_create_time':2.}
  def update(self,**x):self.x=x
 s=S();v=BudgetMonitor(cfg,s).sample()
 assert v['target_ram_gib']==16 and v['host_total_bytes']==64*2**30
 assert v['workload_charge_bytes']==13*2**30 and v['violation']
 assert v['effective_available_bytes']==0

def test_configure_preserves_models_approval_and_preview(cfg):
 path=Path(cfg['_path']);old=json.loads(path.read_text());old['models']['bonsai-ternary']['checkpoint_code_sha256']='a'*64;write_config(path,old);before=path.read_bytes()
 dispatch_workflow(load_config(path),['configure']);assert path.read_bytes()==before
 dispatch_workflow(load_config(path),['configure','--apply']);new=json.loads(path.read_text())
 assert new['models']==old['models'] and new['active_model']==old['active_model']
 assert new['resources']['target_ram_gib']==16 and new['workflow']['startup']=='serve'

def test_configure_obeys_lifecycle_lock(cfg):
 with configuration_lock(cfg['_path']):
  with pytest.raises(LocalError):dispatch_workflow(cfg,['configure','--apply'])

def test_plan_generation_uses_original_fields(tmp_path):
 p=make_plan(sys.executable,'mixed',tmp_path)
 assert [x['mode'] for x in p['tasks']]==['direct','direct','agent','agent','agent']
 assert all(t['file']=='index.html' and 'verify' in t and 'loop_strategy' in t for t in p['tasks'])
 assert all('scaffold' not in t['prompt'] for t in p['tasks'])

@pytest.mark.parametrize('model',['bonsai-ternary','qwen38-iq2s'])
def test_direct_and_claude_share_actual_proxy_guard_and_dashboard(cfg,model):
 cfg=select_model(cfg['_path'],model)
 with running(cfg) as (env,proc):
  status=attach(cfg);assert status['headroom']['phase']=='ready'
  with operation(cfg,'chat'):
   answer=session_request(cfg,'/v1/chat/completions',{'model':model,'messages':[{'role':'user','content':'plain'}],'max_tokens':32})
  assert answer['model']==cfg['models'][model]['api_model']
  traffic=Path(status['headroom']['traffic_log']).read_text().splitlines();assert len(traffic)>=4
  snap=ManagedMonitor(cfg['_path']).snapshot();assert snap['session']['headroom']['enabled']
  assert snap['session']['resource_budget']['target_ram_gib']==16
  assert snap['session']['model']==model
  verification=ManagedMonitor(cfg['_path']).verify()['verification'];assert verification['passed'],verification

@pytest.mark.parametrize('model',['bonsai-ternary','qwen38-iq2s'])
@pytest.mark.parametrize('first',['direct','agent'])
def test_original_supervisor_cross_executor_fallback(cfg,model,first):
 cfg=select_model(cfg['_path'],model)
 task={'id':'1','mode':first,'file':'value.py','prompt':'BUILD_VALUE '+('AGENT_FIRST_FALLBACK' if first=='agent' else ''),'verify':f'{sys.executable} -c "from value import VALUE; assert VALUE == 1"','status':'pending'}
 Path(cfg['plan_file']).write_text(json.dumps({'tasks':[task]}))
 with running(cfg) as (env,proc):
  r=subprocess.run([sys.executable,'-m','llmstack.cli','loop'],cwd=Path(cfg['_path']).parent,env=env,capture_output=True,text=True,timeout=40)
  assert r.returncode==0,r.stdout+r.stderr+(Path(cfg['_path']).parent/'controller.log').read_text()
  assert (Path(cfg['dev_root'])/'value.py').read_text()=='VALUE = 1\n'
  result=json.loads(next((Path(cfg['state_dir'])/'loop-results').glob('*/result.json')).read_text())
  assert result['success'] and result['model']==model
  types=[e['executor'] for e in result['attempts'] if e['stage']=='attempt']
  assert types==([first,'agent' if first=='direct' else 'direct'])
  status=attach(cfg);assert status['evaluation']['suite']=='loop' and status['evaluation']['passed']==1
  assert status['generation_state_uncertain'] is False

@pytest.mark.parametrize('model',['bonsai-ternary','qwen38-iq2s'])
def test_normal_startup_launches_original_plan_automatically(cfg,model):
 cfg=select_model(cfg['_path'],model);path=Path(cfg['_path']);raw=json.loads(path.read_text());raw['workflow']['startup']='loop';write_config(path,raw);cfg=load_config(path)
 task={'id':'1','mode':'direct','file':'value.py','prompt':'BUILD_VALUE', 'verify':f'{sys.executable} -c "from value import VALUE; assert VALUE == 1"','status':'pending'}
 Path(cfg['plan_file']).write_text(json.dumps({'tasks':[task]}))
 with running(cfg,startup='loop') as (env,proc):
  deadline=time.monotonic()+35
  while time.monotonic()<deadline:
   paths=list((Path(cfg['state_dir'])/'loop-results').glob('*/result.json'))
   if paths and attach(cfg).get('evaluation',{}).get('stage') in ('completed','failed'):break
   time.sleep(.1)
  assert paths,(Path(cfg['_path']).parent/'controller.log').read_text()
  result=json.loads(paths[0].read_text());assert result['success'],result
  status=attach(cfg);assert status['evaluation']['stage']=='completed'
  assert status['loop_pid'] and (Path(cfg['dev_root'])/'value.py').read_text()=='VALUE = 1\n'


def test_headroom_metrics_no_foreign_session_or_fake_zero(cfg):
 from llmstack.workflows.headroom_metrics import read_metrics
 p=Path(cfg['log_dir'])/'headroom-test-traffic.jsonl';p.parent.mkdir(exist_ok=True)
 s={'session_id':'test','headroom':{'enabled':True,'traffic_log':str(p)}}
 assert read_metrics(cfg,s)['original_tokens'] is None
 p.write_text('\n'.join(json.dumps(row) for row in [
  {'model':cfg['active_model'],'input_tokens_original':100,'input_tokens_optimized':70,'tokens_saved':30,'cache_hit':False},
  {'model':'foreign','input_tokens_original':9000,'tokens_saved':9000},
  {'model':cfg['active_model'],'input_tokens_original':True,'tokens_saved':-10},
  {'model':cfg['active_model'],'input_tokens_original':200,'input_tokens_optimized':180,'tokens_saved':20,'cache_hit':True}]))
 m=read_metrics(cfg,s);assert m['original_tokens']==300 and m['saved_tokens']==50 and m['cache_hits']==1
 s['headroom']['traffic_log']=str(p.parent/'other.jsonl');assert not read_metrics(cfg,s)['available']


def test_verifier_process_cancelled_on_budget_health_error(tmp_path):
 from llmstack.m4.common import run_process
 times=[0]
 def health():
  times[0]+=1
  if times[0]>1:raise LocalError('target exceeded',503)
 with pytest.raises(LocalError,match='target exceeded'):
  run_process([sys.executable,'-c','import time;time.sleep(30)'],cwd=tmp_path,env=os.environ.copy(),timeout=60,stdout_path=tmp_path/'out',stderr_path=tmp_path/'err',check=health)
 assert times[0]==2


def test_native_memory_breach_stops_the_owned_server(cfg,monkeypatch):
 # This tests the real session watcher with synthetic measurements, not an OS cap.
 from llmstack.workflows import resources
 from llmstack.m4 import session
 from llmstack.managed_state import SessionState
 from llmstack.m4 import gateway
 native=HERE/'fake_native.py'
 name=cfg['active_model'];sid='budgetstop'
 c=dict(cfg,_session_id=sid);c['_telemetry']=SessionState(c,sid)
 def sample(self):
  result={'violation':'synthetic owned workload exceeded 12 GiB','target_ram_gib':16}
  self.session.update(resource_budget=result);return result
 monkeypatch.setattr(resources.BudgetMonitor,'sample',sample)
 provenance={'command':[sys.executable,str(native),'--port',str(c['backend_port']),'--alias',c['models'][name]['api_model']]}
 with pytest.raises(LocalError):session._run_owned(c,name,provenance,c['_telemetry'])
 status=c['_telemetry'].snapshot();assert status['phase']=='failed'
 import psutil
 with pytest.raises(psutil.NoSuchProcess):psutil.Process(status['backend_pid'])


def test_third_ordinary_mlx_backend_uses_same_original_plan(cfg):
 path=Path(cfg['_path']);raw=json.loads(path.read_text());raw['models']['ordinary-4bit']={'type':'mlx','target':str(path.parent/'model4bit'),'runtime_python':sys.executable,'source':'test/synthetic4bit','ram_required_gb':16};raw['active_model']='ordinary-4bit';write_config(path,raw);cfg=load_config(path)
 Path(cfg['plan_file']).write_text(json.dumps({'tasks':[{'id':'1','mode':'direct','file':'value.py','prompt':'BUILD_VALUE','verify':f'{sys.executable} -c "from value import VALUE; assert VALUE == 1"'}]}))
 with running(cfg) as (env,proc):
  r=subprocess.run([sys.executable,'-m','llmstack.cli','loop'],cwd=path.parent,env=env,capture_output=True,text=True,timeout=40)
  assert r.returncode==0,r.stdout+r.stderr
  result=json.loads(next((Path(cfg['state_dir'])/'loop-results').glob('*/result.json')).read_text())
  assert result['success'] and result['model']=='ordinary-4bit'
  assert attach(cfg)['model']=='ordinary-4bit'


def test_original_modes_preserved_without_replacing_loop_engine(cfg):
 from llmstack.core.supervisor import Supervisor
 from llmstack.modes.plan_mode import PlanMode
 from llmstack.modes.continuous_mode import ContinuousMode
 from llmstack.modes.supervised_mode import SupervisedMode
 s=object.__new__(Supervisor);s.dev_root=cfg['dev_root'];s.git=SimpleNamespace();s.executor=SimpleNamespace();s.services=SimpleNamespace()
 for kind,klass in [('plan',PlanMode),('continuous',ContinuousMode),('supervised',SupervisedMode)]:
  s.config=dict(cfg,loop_mode=kind);m=s._make_mode({'tasks':[]});assert isinstance(m,klass)
  if hasattr(m,'close'):m.close()


def test_budget_access_denied_uses_local_ps_snapshot(cfg,monkeypatch):
 import llmstack.workflows.resources as r
 class P:
  def __init__(self,pid):self.pid=pid
  def create_time(self):return float(self.pid)
  def children(self,recursive=True):return [P(2)] if self.pid==1 else []
  def memory_info(self):
   if self.pid==2:raise r.psutil.AccessDenied(self.pid)
   return SimpleNamespace(rss=1*2**30)
 monkeypatch.setattr(r.psutil,'Process',P)
 monkeypatch.setattr(r.psutil,'swap_memory',lambda:SimpleNamespace(used=0))
 monkeypatch.setattr(r.psutil,'virtual_memory',lambda:SimpleNamespace(total=64*2**30,available=48*2**30))
 monkeypatch.setattr(r.subprocess,'run',lambda *a,**k:SimpleNamespace(returncode=0,stdout='1 0 1048576\n2 1 2097152\n',stderr=''))
 class S:
  def snapshot(self):return {'manager_pid':1,'manager_create_time':1.,'backend_pid':2,'backend_create_time':2.}
  def update(self,**x):self.x=x
 s=S();v=r.BudgetMonitor(cfg,s).sample()
 assert v['violation'] is None
 assert v['observation_complete'] is True and v['capacity_accepted'] is True
 assert v['observation_fallback_used'] is True
 assert v['observation_method']=='ps-process-table-fallback'
 assert v['workload_charge_bytes']==3*2**30
 assert v['native_rss_bytes']==2*2**30


def test_budget_incomplete_observation_has_bounded_grace_then_stops(cfg,monkeypatch):
 import llmstack.workflows.resources as r
 class P:
  def __init__(self,pid):self.pid=pid
  def create_time(self):return float(self.pid)
  def children(self,recursive=True):raise r.psutil.AccessDenied(self.pid)
  def memory_info(self):return SimpleNamespace(rss=1*2**30)
 monkeypatch.setattr(r.psutil,'Process',P)
 monkeypatch.setattr(r.psutil,'swap_memory',lambda:SimpleNamespace(used=0))
 monkeypatch.setattr(r.psutil,'virtual_memory',lambda:SimpleNamespace(total=64*2**30,available=48*2**30))
 monkeypatch.setattr(r.subprocess,'run',lambda *a,**k:SimpleNamespace(returncode=1,stdout='',stderr='denied'))
 class S:
  def snapshot(self):return {'manager_pid':1,'manager_create_time':1.,'backend_pid':None,'backend_create_time':None}
  def update(self,**x):self.x=x
 s=S();m=r.BudgetMonitor(cfg,s)
 first=m.sample()
 assert first['observation_complete'] is False and first['capacity_accepted'] is False
 assert first['violation'] is None and first['observation_grace_remaining']==3
 second=m.sample();third=m.sample()
 assert second['violation'] is None and third['violation'] is None
 fourth=m.sample()
 assert 'memory observation remained incomplete for 4 consecutive samples' in fourth['violation']


def test_budget_numeric_breach_is_immediate_even_during_observation_grace(cfg,monkeypatch):
 import llmstack.workflows.resources as r
 class P:
  def __init__(self,pid):self.pid=pid
  def create_time(self):return float(self.pid)
  def children(self,recursive=True):raise r.psutil.AccessDenied(self.pid)
  def memory_info(self):return SimpleNamespace(rss=13*2**30)
 monkeypatch.setattr(r.psutil,'Process',P)
 monkeypatch.setattr(r.psutil,'swap_memory',lambda:SimpleNamespace(used=0))
 monkeypatch.setattr(r.psutil,'virtual_memory',lambda:SimpleNamespace(total=64*2**30,available=48*2**30))
 monkeypatch.setattr(r.subprocess,'run',lambda *a,**k:SimpleNamespace(returncode=1,stdout='',stderr='denied'))
 class S:
  def snapshot(self):return {'manager_pid':1,'manager_create_time':1.,'backend_pid':None,'backend_create_time':None}
  def update(self,**x):self.x=x
 v=r.BudgetMonitor(cfg,S()).sample()
 assert 'owned workload + fixed OS reserve exceeds target RAM' in v['violation']


def test_budget_ps_fallback_does_not_erase_root_identity_failure(cfg,monkeypatch):
 import llmstack.workflows.resources as r
 class P:
  def __init__(self,pid):
   if pid==3:raise r.psutil.AccessDenied(pid)
   self.pid=pid
  def create_time(self):return float(self.pid)
  def children(self,recursive=True):return []
  def memory_info(self):return SimpleNamespace(rss=1*2**30)
 monkeypatch.setattr(r.psutil,'Process',P)
 monkeypatch.setattr(r.psutil,'swap_memory',lambda:SimpleNamespace(used=0))
 monkeypatch.setattr(r.psutil,'virtual_memory',lambda:SimpleNamespace(total=64*2**30,available=48*2**30))
 monkeypatch.setattr(r.subprocess,'run',lambda *a,**k:SimpleNamespace(returncode=0,stdout='1 0 1048576\n',stderr=''))
 class S:
  def snapshot(self):return {'manager_pid':1,'manager_create_time':1.,'backend_pid':None,'backend_create_time':None,'activity':{'pid':3,'create_time':3.}}
  def update(self,**x):self.x=x
 v=r.BudgetMonitor(cfg,S()).sample()
 assert v['observation_complete'] is False
 assert v['capacity_accepted'] is False
 assert any('activity:AccessDenied' in e for e in v['observation_errors'])
 assert v['violation'] is None  # bounded grace, not silent acceptance or immediate stop
