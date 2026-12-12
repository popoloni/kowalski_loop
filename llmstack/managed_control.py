"""Normal Kowalski commands attach to one config-pinned managed session."""
from __future__ import annotations
import argparse
import contextlib
import fcntl
import json
import os
import psutil
from pathlib import Path
import subprocess
import sys
import uuid
from .managed_config import CHOICES, load_config, select_model, unchanged, restore_official_models, bind_legacy_runtime
from .m4.common import LocalError, request_json
from .m4.settings import get_key


def attach(cfg, name=None, *, require_tools=False, allow_changed=False):
    name = name or cfg['active_model']
    status = request_json(f"http://127.0.0.1:{cfg['gateway_port']}/status", token=get_key(cfg), timeout=10)
    try:
        disk = json.loads((Path(cfg['state_dir'])/'session.json').read_text())
    except (OSError, ValueError) as e:
        detail = type(e).__name__
        if isinstance(e, OSError):
            detail += f' errno={e.errno}'
        elif isinstance(e, json.JSONDecodeError):
            detail += f' pos={e.pos} document_chars={len(e.doc)}'
        raise LocalError('No readable owned session record (' + detail + '). '
                         'Start Kowalski normally; do not adopt another listener.') from e
    sid = status.get('session_id')
    if not sid or sid != disk.get('session_id') or status.get('config_path') != cfg['_path'] or disk.get('config_path') != cfg['_path']:
        raise LocalError('Listener and local session/config identities do not match. No foreign session adopted.', 409)
    if cfg.get('_expected_session_id') not in (None, sid):
        raise LocalError('The managed session changed during this operation. Stop; no automatic reattachment.', 409)
    if not allow_changed:
        if not unchanged(cfg) or status.get('config_sha256') != cfg['_config_sha256'] or not status.get('configuration_current'):
            raise LocalError('Configuration changed since startup. Stop and restart Kowalski.', 409)
        if name != cfg['active_model'] or status.get('model') != name:
            raise LocalError('Requested, configured, and active models must match. Use llmstack model use while stopped.', 409)
        if status.get('generation_state_uncertain'):
            raise LocalError('Generation state is uncertain. Inspect the dashboard and restart deliberately.', 503)
        if require_tools and status.get('tool_contract_blocked'):
            raise LocalError('Agent tool gate is blocked after a rejected tool selection. '
                             'Inspect the dashboard or run env/bin/python -m llmstack.tools.show_tool_failure; '
                             'then run bash bin/kowalski.bash probe before restarting Claude. '
                             'No model reload or permission bypass is implied.', 422)
        if require_tools and not status.get('tool_gate_passed'):
            raise LocalError('The running session has not passed the tool round trip. Inspect the startup probe; no Claude/evaluation bypass.', 409)
    cfg['_expected_session_id'] = sid
    return status


def session_request(cfg, path, payload, *, timeout=None):
    if not cfg.get('_expected_session_id'):
        attach(cfg)
    return request_json(f"http://127.0.0.1:{cfg['gateway_port']}"+path, payload,
                        token=get_key(cfg), session_id=cfg['_expected_session_id'],
                        timeout=timeout or cfg['request_timeout_seconds']+60)


@contextlib.contextmanager
def operation(cfg, kind, *, require_tools=False):
    """One CLI/agent/eval operation per live session. No automatic model switch."""
    attach(cfg, require_tools=require_tools)
    path = Path(cfg['state_dir'])/'client.lock'
    if path.is_symlink(): raise LocalError('Refusing symlinked client lock.')
    lock = path.open('a+')
    ident = uuid.uuid4().hex
    claimed = False
    success = False
    try:
        try: fcntl.flock(lock, fcntl.LOCK_EX|fcntl.LOCK_NB)
        except BlockingIOError as e: raise LocalError('Another managed client/evaluation is running.', 409) from e
        attach(cfg, require_tools=require_tools)
        session_request(cfg, '/control/activity', {'id':ident,'kind':kind,'state':'started','pid':os.getpid(),'create_time':psutil.Process().create_time()}, timeout=10)
        claimed=True
        yield
        success=True
    finally:
        if claimed:
            try:
                session_request(cfg, '/control/activity', {'id':ident,'kind':kind,'state':'finished' if success else 'failed'}, timeout=10)
            except LocalError:
                pass  # the original failure remains primary; no retry of inference
        lock.close()


def report_evaluation(cfg, **values):
    if not cfg.get('_expected_session_id'):
        return  # isolated model-free unit tests have no running managed session
    session_request(cfg, '/control/evaluation', values, timeout=10)


def dispatch(cfg, command, extra):
    """Called by the existing llmstack CLI and its existing shell launchers."""
    name = cfg['active_model']
    p = argparse.ArgumentParser(prog='llmstack '+command)
    if command == 'reasoning':
        from .generation_policy import set_reasoning
        p.add_argument('mode', choices=('on', 'off'))
        p.add_argument('--budget-tokens', type=int, help='Explicit reasoning allowance included in output tokens; required when on.')
        p.add_argument('--output-tokens', type=int, help='Optional total reasoning plus final-answer allowance.')
        p.add_argument('--apply', action='store_true', help='Apply while the managed session is stopped; otherwise preview.')
        args = p.parse_args(extra)
        print(json.dumps(set_reasoning(cfg['_path'], args.mode, budget_tokens=args.budget_tokens,
                                      output_tokens=args.output_tokens, apply=args.apply), indent=2))
        return 0
    if command == 'three-loop':
        from .three_loop.commands import dispatch as dispatch_three_loop
        return dispatch_three_loop(cfg, extra)
    if command in ('profile', 'component'):
        from . import profiles
        sub = p.add_subparsers(dest='action', required=True)
        if command == 'profile':
            sub.add_parser('list')
            show = sub.add_parser('show'); show.add_argument('name', nargs='?')
            diff = sub.add_parser('diff'); diff.add_argument('name'); diff.add_argument('--from', dest='other')
            save = sub.add_parser('save'); save.add_argument('name'); save.add_argument('--replace', action='store_true')
            use = sub.add_parser('use'); use.add_argument('name'); use.add_argument('--apply', action='store_true')
            back = sub.add_parser('back'); back.add_argument('--apply', action='store_true')
        else:
            sub.add_parser('list')
            toggle = sub.add_parser('set'); toggle.add_argument('name', choices=tuple(profiles.COMPONENTS))
            toggle.add_argument('state', choices=('on', 'off')); toggle.add_argument('--apply', action='store_true')
        args = p.parse_args(extra)
        path = cfg['_path']
        if command == 'component':
            report = profiles.list_components(path) if args.action == 'list' else profiles.set_component(path, args.name, args.state == 'on', apply=args.apply)
        elif args.action == 'list': report = profiles.list_profiles(path)
        elif args.action == 'show': report = profiles.show_profile(path, args.name)
        elif args.action == 'diff': report = profiles.diff_profile(path, args.name, args.other)
        elif args.action == 'save': report = profiles.save_profile(path, args.name, replace=args.replace)
        elif args.action == 'use': report = profiles.use_profile(path, args.name, apply=args.apply)
        else: report = profiles.back_profile(path, apply=args.apply)
        print(json.dumps(report, indent=2))
        if args.action in ('use', 'back', 'set') and not args.apply:
            print('Preview only. Add --apply to replace the complete active configuration while stopped.')
        return 0
    if command == 'workflow':
        from .workflows.commands import dispatch_workflow
        return dispatch_workflow(cfg,extra)
    if command == 'loop':
        p.parse_args(extra)
        from .workflows.runner import run_loop
        return run_loop(cfg)
    if command == 'direct':
        from .direct.commands import dispatch_direct
        return dispatch_direct(cfg, extra)
    if command == 'model':
        sub=p.add_subparsers(dest='action',required=True)
        sub.add_parser('list')
        use=sub.add_parser('use');use.add_argument('name');use.add_argument('--accept-checkpoint-code',action='store_true')
        restore=sub.add_parser('restore-official');restore.add_argument('--apply',action='store_true');restore.add_argument('--replace-conflicts',action='store_true')
        bind=sub.add_parser('bind-legacy-runtime');bind.add_argument('--python',required=True);bind.add_argument('--apply',action='store_true')
        args=p.parse_args(extra)
        if args.action=='list':
            print('Configuration:',cfg['_path'])
            for key, spec in cfg['models'].items():
                print(f"{'*' if key==name else ' '} {key} [{spec['type']}] {spec['target']}")
        elif args.action=='restore-official':
            report=restore_official_models(cfg['_path'],apply=args.apply,replace_conflicts=args.replace_conflicts)
            print(json.dumps(report,indent=2))
            if report['conflicts'] and not args.replace_conflicts:
                print('Conflicting aliases were left unchanged. Review them before using --replace-conflicts.',file=sys.stderr)
        elif args.action=='bind-legacy-runtime':
            report=bind_legacy_runtime(cfg['_path'],args.python,apply=args.apply)
            print(json.dumps(report,indent=2))
            if not args.apply:
                print('Preview only. Re-run with --apply to store legacy_runtime_python without changing model catalog entries.')
        else:
            updated=select_model(cfg['_path'],args.name,accept_code=args.accept_checkpoint_code)
            print(f"Selected {updated['active_model']} in {updated['_path']}. Start: bash bin/launch_kowalski.bash")
        return 0
    if command in ('run','serve'):
        p.add_argument('--preflight-only',action='store_true')
        p.add_argument('--accept-checkpoint-code',action='store_true')
        args=p.parse_args(extra)
        if args.accept_checkpoint_code:
            cfg=select_model(cfg['_path'],name,accept_code=True)
        from .m4.session import serve
        return serve(cfg,preflight_only=args.preflight_only)
    if command in ('interactive','claude'):
        if cfg.get('direct', {}).get('enabled') and not cfg.get('workflow',{}).get('restored'):
            raise LocalError('Direct mode is enabled in llmstack_config.json. Use bash bin/launch_direct.bash; no Claude process is used. Disable direct mode while stopped before returning to Claude.')
        p.add_argument('--workspace',type=Path,default=Path(cfg['dev_root']))
        args=p.parse_args(extra)
        from .m4.claude import run_claude
        with operation(cfg,'claude',require_tools=True):
            return run_claude(cfg,name,args.workspace)
    if command=='dashboard':
        return subprocess.call([sys.executable,'-m','llmstack.tools.dflash_dashboard','--config',cfg['_path'],*extra])
    if command=='status':
        p.parse_args(extra)
        try: status=attach(cfg,allow_changed=True)
        except LocalError as e:
            path=Path(cfg['state_dir'])/'session.json'
            record=json.loads(path.read_text()) if path.exists() else None
            print(json.dumps({'live':False,'error':str(e),'last_record':record},indent=2))
            return 1
        print(json.dumps(status,indent=2)); return 0
    if command=='stop':
        p.parse_args(extra)
        attach(cfg,allow_changed=True)
        print(json.dumps(session_request(cfg,'/control/stop',{},timeout=10),indent=2));return 0
    if command=='cleanup-stale':
        p.add_argument('--apply',action='store_true')
        args=p.parse_args(extra)
        from .workflows.stale import cleanup as cleanup_stale
        from .managed_config import configuration_lock
        with configuration_lock(cfg['_path']):
            report=cleanup_stale(cfg,apply=args.apply,automatic=False)
        print(json.dumps(report,indent=2))
        if args.apply and report.get('remaining_occupied_ports'):
            raise LocalError('Some managed ports remain occupied by unverified processes. No unknown process was killed.',409)
        return 0
    if command=='doctor':
        p.parse_args(extra)
        from .m4.session import inspect_backend
        print('Configuration:',cfg['_path']); print('Active model:',name)
        print(json.dumps(inspect_backend(cfg,name),indent=2));return 0
    if command=='probe':
        p.add_argument('--text',action='store_true');p.add_argument('--tools',action='store_true')
        args=p.parse_args(extra)
        if args.text and args.tools:raise LocalError('Choose a text or tools probe, not both.')
        with operation(cfg,'probe'):
            result=session_request(cfg,'/probe',({'tools':not args.text} if args.text or args.tools else {}),timeout=cfg['request_timeout_seconds']*3+150)
        print(json.dumps(result,indent=2)); return 0
    if command=='chat':
        p.add_argument('--prompt',required=True); args=p.parse_args(extra)
        with operation(cfg,'chat'):
            result=session_request(cfg,'/v1/messages',{'model':name,'messages':[{'role':'user','content':args.prompt}],
                                    'max_tokens':cfg['output_tokens'],'stream':False})
        print(json.dumps(result,ensure_ascii=False,indent=2));return 0
    if command=='fetch-evals':
        p.parse_args(extra)
        from .m4.evals import fetch_suite
        fetch_suite(cfg,cfg['eval_ref']);return 0
    if command=='eval':
        p.add_argument('suite',choices=('list','reasoning','speed','agent-pack'))
        p.add_argument('--accept-suite-code',action='store_true')
        p.add_argument('--allow-code-execution',action='store_true')
        p.add_argument('--problem')
        args=p.parse_args(extra)
        from .m4.evals import modules,reasoning_eval,speed_eval,agent_eval
        if args.suite=='list':
            _,prov,reasoning,_,pack=modules(cfg,args.accept_suite_code)
            print('Suite commit:',prov['resolved_commit'])
            for ident, problem in pack.PROBLEMS.items(): print(ident+': '+problem.title)
            return 0
        with operation(cfg,args.suite,require_tools=True):
            if args.suite=='reasoning': return reasoning_eval(cfg,name,accepted=args.accept_suite_code)
            if args.suite=='speed': return speed_eval(cfg,name,accepted=args.accept_suite_code)
            return agent_eval(cfg,name,accepted=args.accept_suite_code,allow_execution=args.allow_code_execution,selected=args.problem)
    raise LocalError(f'{command} is not used by the managed local stack. Gateway, backend and dashboard start together with llmstack run.')
