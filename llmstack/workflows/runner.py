"""Attach the ORIGINAL Supervisor/LoopMode/Executor/Git contract to a session.

Configuration is canonical; a plan is task data. There is no Pac-Man-specific
or model-name-specific execution branch in this runner.
"""
from __future__ import annotations
import contextlib
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
from llmstack.core.git_ckpt import GitManager
from llmstack.core.supervisor import Supervisor
from llmstack.core.safety import confined_path
from llmstack.m4.common import LocalError,append_json,write_json,now,stamp,run_process,offline_env
from llmstack.managed_control import attach,operation,session_request,report_evaluation
from llmstack.models.registry import build_backend
from .executor import ManagedExecutor
from .policy import next_executor_for


class CheckedGit(GitManager):
    """Same checkpoint semantics with command errors made visible."""
    def git(self,*args):
        return subprocess.run(['git','-c','user.name=Kowalski','-c','user.email=kowalski@localhost',*args],cwd=self.dev_root,capture_output=True,text=True)
    def ensure_git(self):
        root=Path(self.dev_root)
        if (root/'.git').exists():
            if not (root/'.git').is_dir() or (root/'.git').is_symlink():raise LocalError('Use a normal disposable Git repository, not a linked worktree.')
            if self.changed_files():raise LocalError('Workspace has uncommitted changes. Preserve/commit them yourself before the unattended loop; no automatic reset.')
        super().ensure_git()
        if self.git('rev-parse','--verify','HEAD').returncode:raise LocalError('Could not create the baseline checkpoint.')
    def git_checkpoint(self,task,label='verified'):
        r=self.git('add','-A')
        if r.returncode:raise LocalError('Cannot stage checkpoint: '+r.stderr)
        if self.git('diff','--cached','--quiet').returncode==0:return
        r=self.git('commit','-q','-m',f"Kowalski: task {task.get('id')} {label}")
        if r.returncode:raise LocalError('Cannot commit verified checkpoint: '+r.stderr)
    def restore_to_checkpoint(self,task=None):
        if self.git('rev-parse','--verify','-q','HEAD').returncode==0:
            for args in [('reset','--hard','-q','HEAD'),('clean','-fdq')]:
                r=self.git(*args)
                if r.returncode:raise LocalError('Could not restore workspace checkpoint: '+r.stderr)
        else:super().restore_to_checkpoint(task)


class ManagedServices:
    def __init__(self,cfg):
        self.cfg=cfg;self.active_model_name=cfg['active_model'];self.stopped=False
        self.backend=build_backend(self.active_model_name,cfg['models'][self.active_model_name])
    def is_healthy(self):
        status=attach(self.cfg)
        if status.get('resource_budget',{}).get('violation'):raise LocalError('Target memory violation; no executor fallback.',503)
        if status.get('phase') in ('failed','stopped','configuration_changed'):raise LocalError('Managed session is not healthy; no automatic restart during an uncertain attempt.',503)
        return True
    def check_before_attempt(self,require_tools=False):
        self.is_healthy();status=attach(self.cfg)
        needed='tool_gate_passed' if require_tools else 'direct_text_gate_passed'
        if not status.get(needed) or status.get('tool_contract_blocked'):
            # Explicit scheduled boundary; never recovery from in-flight uncertainty.
            session_request(self.cfg,'/probe',{'tools':require_tools},timeout=self.cfg['request_timeout_seconds']*3+150)
        return attach(self.cfg,require_tools=require_tools)
    def warm_up_cache(self):self.check_before_attempt(False)
    def should_stop(self):
        if self.stopped:return True
        self.is_healthy();return False
    def restart(self):raise LocalError('The original loop requested a service restart. Inspect the owned session; unknown inference is not retried.',503)
    def stop(self):self.stopped=True  # Detach loop; the shared session remains for interactive/eval.


def validate_task(task,root):
    if not isinstance(task,dict) or not isinstance(task.get('prompt'),str) or not task['prompt'].strip():raise LocalError('Every task needs a prompt.')
    if task.get('mode','agent') not in ('agent','direct'):raise LocalError('Task mode must be direct or agent.')
    if task.get('mode')=='direct' and not isinstance(task.get('file'),str):raise LocalError('Direct task needs its whole-file output path.')
    for name in [task.get('file'),*(task.get('context') or [])]:
        if name is None:continue
        if not isinstance(name,str):raise LocalError('Task file/context entries must be paths.')
        p=confined_path(root,name)
        rel=p.relative_to(Path(root))
        if any(part.startswith('.') for part in rel.parts):raise LocalError('Hidden configuration/credential paths are not task outputs or context.')
    from .config import normalize_retry
    if 'retry_policy' in task:normalize_retry(task['retry_policy'])


class WorkflowSupervisor(Supervisor):
    """Only validate plan input and lifetime; actual selection/retry loop is inherited."""
    def load_plan(self):
        plan=super().load_plan()
        if not isinstance(plan,dict) or not isinstance(plan.get('tasks'),list):raise LocalError('Use the original plan object with a tasks list.')
        for task in plan['tasks']:validate_task(task,self.dev_root)
        return plan
    def _make_mode(self,plan):
        mode=super()._make_mode(plan);self._mode=mode;return mode


def run_loop(cfg):
    w=cfg.get('workflow',{})
    if not w.get('restored'):raise LocalError('Configure the restored workflow in llmstack_config.json first.')
    if not w.get('workspace_approved'):raise LocalError('Set workflow.workspace_approved only after reviewing dev_root: the original loop uses Git rollback/clean there.')
    if not w.get('allow_verification_code'):raise LocalError('Review verification commands, then approve workflow.allow_verification_code. This is code execution, not an OS sandbox.')
    if w.get('engine', 'supervisor') == 'three_loop':
        # This runner owns its milestone/retry/memory lifecycle and validates
        # its fresh run_dir/workspace before creating it. Never nest Supervisor.
        from llmstack.three_loop.runner import run_managed
        return run_managed(cfg)
    root=Path(cfg['dev_root']).resolve();project=Path(cfg['_path']).parent
    if not root.is_dir() or root in (Path('/'),Path.home(),project) or root.is_symlink():raise LocalError('Use an existing, disposable task workspace, not home or the controller checkout.')
    if cfg['loop_mode']=='supervised' and not sys.stdin.isatty():raise LocalError('Original supervised mode requires an interactive terminal. Use startup=serve then run loop in Terminal B.')
    with operation(cfg,'loop'):
        services=ManagedServices(cfg);sid=cfg['_expected_session_id']
        folder=Path(cfg['state_dir'])/'loop-results'/(stamp()+'-'+cfg['active_model']);folder.mkdir(parents=True)
        effective=dict(cfg,task_timeout=w['task_timeout_seconds'],_managed_retry_policy=cfg['retry_policy'],
                       _attempt_artifacts=str(folder/'attempts'),inference_chat_url=f"http://127.0.0.1:{cfg['gateway_port']}/v1/chat/completions",
                       headroom_chat_url=f"http://127.0.0.1:{cfg['gateway_port']}/v1/chat/completions")
        planned=0;accepted=set();events=[];supervisor=None
        run_id=folder.name
        def observe(*,task,attempt,executor_type,stage,outcome,**extra):
            validate_task(task,root)
            if stage=='accepted':accepted.add(str(task.get('id')))
            event={'at':now(),'task':task.get('id'),'attempt':attempt,'executor':executor_type,'stage':stage,'outcome':outcome,**extra}
            events.append(event);append_json(folder/'attempt-events.jsonl',event)
            report_evaluation(cfg,suite='loop',run_id=run_id,stage='running',task=str(task.get('id')),attempt=attempt,
                              executor=executor_type,previous_executor=extra.get('previous_executor'),outcome=outcome,
                              completed=len(accepted),passed=len(accepted),failed=0,planned=max(planned,len(accepted)),result_path=str(folder))
        # Original verification commands keep their meaning, but get a finite
        # execution timeout and isolated process group. The source is trusted.
        def verify_command(command,cwd):
            services.is_healthy()
            vf=folder/('verify-'+stamp());vf.mkdir()
            result=run_process(['/bin/sh','-c',command],cwd=Path(cwd),env=verifier_env(),timeout=cfg['evaluations']['verifier_timeout_seconds'],
                               stdout_path=vf/'stdout.txt',stderr_path=vf/'stderr.txt',check=services.is_healthy)
            write_json(vf/'process.json',result)
            services.is_healthy()
            return subprocess.CompletedProcess(command,124 if result['timed_out'] else result['returncode'],
                                               (vf/'stdout.txt').read_text(errors='replace')[-16000:],(vf/'stderr.txt').read_text(errors='replace')[-16000:])
        effective['_verification_runner']=verify_command
        old_term=signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGTERM,lambda *a: (_ for _ in ()).throw(KeyboardInterrupt()))
        success=False;error=None
        try:
            factory=lambda conf,dev_root,**kw:ManagedExecutor(conf,dev_root,kw['git_manager'],services)
            supervisor=WorkflowSupervisor(effective,str(root),services,executor_factory=factory,observer=observe,git_factory=CheckedGit)
            plan=supervisor.load_plan();planned=len([t for t in plan['tasks'] if t.get('status') not in ('completed','skipped')])
            write_json(folder/'provenance.json',{'session_id':sid,'config_sha256':cfg['_config_sha256'],'config_path':cfg['_path'],
                       'model':cfg['active_model'],'backend':cfg['models'][cfg['active_model']]['type'],'plan':plan,
                       'resource_policy':cfg['resources'],'headroom':{k:v for k,v in cfg.get('headroom',{}).items() if k!='executable'},
                       'loop_engine':'llmstack.core.supervisor.Supervisor','selection':'original Executor.choose_executor',
                       'retry_policy':cfg['retry_policy'],'context_tokens':cfg['context_tokens'],'output_tokens':cfg['output_tokens'],
                       'actual_host':attach(cfg).get('resource_budget'),'m4_performance_emulated':False})
            report_evaluation(cfg,suite='loop',run_id=run_id,stage='started',planned=planned,completed=0,passed=0,failed=0,result_path=str(folder))
            success=bool(supervisor.run())
        except BaseException as exc:
            error=str(exc) or type(exc).__name__
            # Do not certify or commit interrupted candidate code. Retain artifacts.
            if supervisor:
                try:supervisor.git.restore_to_checkpoint()
                except Exception as restore_error:error+='; rollback: '+str(restore_error)
            if isinstance(exc,KeyboardInterrupt):print('Loop interrupted. Last committed milestone retained.')
            else:print('Loop stopped:',error)
        finally:
            signal.signal(signal.SIGTERM,old_term)
            if supervisor and getattr(supervisor,'_mode',None):
                close=getattr(supervisor._mode,'close',None)
                if close:close()
            services.stop()
            failed=int(not success and len(accepted)<planned)
            write_json(folder/'result.json',{'success':success,'error':error,'model':cfg['active_model'],'session_id':sid,
                       'config_sha256':cfg['_config_sha256'],'accepted_tasks':sorted(accepted),'attempts':events,
                       'target_ram_gib':cfg['resources']['target_ram_gib'],'memory_simulation':'capacity-policy only; not M4 speed or OS hard isolation'})
            try:report_evaluation(cfg,suite='loop',run_id=run_id,stage='completed' if success else 'failed',
                                  completed=len(accepted)+failed,passed=len(accepted),failed=failed,planned=max(planned,len(accepted)+failed),
                                  not_run=max(0,planned-len(accepted)-failed),result_path=str(folder))
            except LocalError:pass
            print('Loop results:',folder)
    if w.get('stop_server_on_complete'):
        try:session_request(cfg,'/control/stop',{},timeout=10)
        except LocalError:pass
    return 0 if success else 2


def verifier_env():
    env=offline_env()
    for k in list(env):
        if any(x in k for x in ('TOKEN','API_KEY','PASSWORD','SECRET')) or k.startswith(('ANTHROPIC_','OPENAI_','AWS_','OTEL_')):env.pop(k,None)
    env['PYTEST_DISABLE_PLUGIN_AUTOLOAD']='1';env['PYTHONDONTWRITEBYTECODE']='1'
    return env
