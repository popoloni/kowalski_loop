"""Explicit, backed-up changes to the single common configuration."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import shlex
import shutil
import sys
from llmstack.managed_config import read_raw,normalize,configuration_lock,write_config
from llmstack.m4.common import LocalError,write_json,stamp
from llmstack.profiles import prepare_snapshot,snapshot
from .resources import policy16


def _apply(path,raw,expected):
    if read_raw(path)[1]!=expected:
        raise LocalError('Configuration changed during preparation; no replacement made.',409)
    backup=path.parent/'.config-backups'/('before-workflows-'+stamp()+'.json')
    backup.parent.mkdir(exist_ok=True);shutil.copy2(path,backup)
    if read_raw(path)[1]!=expected:
        raise LocalError('Configuration changed during preparation; backup saved, no replacement made.',409)
    write_config(path,raw)
    print('Updated only',path,'\nOriginal configuration:',backup)


def dispatch_workflow(cfg,extra):
    p=argparse.ArgumentParser(prog='llmstack workflow')
    sub=p.add_subparsers(dest='action',required=True)
    c=sub.add_parser('configure');c.add_argument('--headroom-executable',type=Path,default=Path.home()/'headroom-env/bin/headroom');c.add_argument('--apply',action='store_true')
    s=sub.add_parser('startup');s.add_argument('mode',choices=['serve','loop']);s.add_argument('--apply',action='store_true')
    a=sub.add_parser('pacman');a.add_argument('--mode',choices=['direct','agent','mixed'],default='mixed');a.add_argument('--apply',action='store_true');a.add_argument('--allow-agent-edits',action='store_true');a.add_argument('--allow-verification-code',action='store_true')
    sub.add_parser('inspect')
    args=p.parse_args(extra)
    if args.action=='inspect':
        print(json.dumps({k:cfg.get(k) for k in ['active_model','models','hardware','resources','headroom','workflow','plan_file','loop_mode','retry_policy']},indent=2));return 0
    with configuration_lock(cfg['_path']):
        path,raw=read_raw(cfg['_path']);new=snapshot(raw)
        if args.action=='configure':
            new['resources']=policy16()
            new['hardware']={'host_description':'User reports M2 Pro with 64 GB; actual hardware sampled at runtime','target_description':'16 GB M4 memory-capacity policy; not performance emulation','ram_gb':16}
            new['headroom']={'enabled':True,'executable':str(args.headroom_executable.expanduser().absolute()),'port':8789,'guard_port':8788,'code_aware':True}
            new['workflow']={'startup':'serve','task_timeout_seconds':900,'allow_agent_edits':False,'allow_verification_code':False,'workspace_approved':False,'stop_server_on_complete':False}
            new['session'].update(context_profile='local-16g',context_tokens=8192,output_tokens=2048)
            new['claude']['compaction']='disabled'
            # The old narrow benchmark is optional, not an executor selector.
            if new.get('direct'):new['direct']['enabled']=False
            new.update(loop_mode=raw.get('loop_mode','plan'),max_retries=3,max_resumes=1,
                       retry_policy={'direct_to_agent':True,'agent_to_direct':True,'outcomes':['VERIFY_FAILED','BAD_OUTPUT','FORMAT_ERROR','OUTPUT_LIMIT','CONTEXT_LIMIT'],'max_switches':1})
        elif args.action=='startup':
            if not cfg.get('workflow',{}).get('restored'):raise LocalError('Run workflow configure first.')
            new['workflow']['startup']=args.mode
        else:
            if not cfg.get('workflow',{}).get('restored'):raise LocalError('Run workflow configure first.')
            if args.apply and not args.allow_verification_code:raise LocalError('Browser verification executes generated JavaScript. Explicit --allow-verification-code is required.')
            if args.mode in ('agent','mixed') and args.apply and not args.allow_agent_edits:raise LocalError('Unattended Claude file edits require --allow-agent-edits.')
            name='pacman-'+raw['active_model']+'-'+args.mode+'-'+stamp()
            directory=path.parent/'experiments'/name;workspace=directory/'workspace'
            new.update(dev_root=str(workspace),plan_file=str(directory/'plan.json'),loop_mode='plan')
            new['workflow'].update(startup='loop',allow_agent_edits=args.allow_agent_edits,
                                   allow_verification_code=args.allow_verification_code,workspace_approved=True)
            # This command builds an original Supervisor task plan, so a
            # previously selected milestone engine must not consume it.
            new['workflow']['engine']='supervisor'
            new['workflow'].pop('three_loop',None)
            new.setdefault('retry_policy',{}).update(direct_to_agent=args.mode=='mixed',agent_to_direct=args.mode=='mixed',max_switches=1)
            plan=make_plan(Path(sys.executable).absolute(),args.mode,workspace)
        normalize(new,path)
        new=prepare_snapshot(raw,new)
        print(json.dumps({k:new.get(k) for k in ['active_model','dev_root','plan_file','workflow','resources','headroom','session','retry_policy']},indent=2))
        if not args.apply:
            print('Preview only. No configuration, plan or workspace written. Add --apply after reviewing.');return 0
        # The configuration lock catches a normal live manager.  Also refuse to
        # rewrite the common file while a child from a crashed manager still
        # owns one of the managed ports.  Cleanup is explicit at configuration
        # time so preparing a plan never terminates a process as a side effect.
        from .stale import ensure_ports_clear_for_configuration
        ensure_ports_clear_for_configuration(normalize(raw,path))
        ensure_ports_clear_for_configuration(normalize(new,path))
        if read_raw(path)[1]!=raw:
            raise LocalError('Configuration changed during preparation; no replacement made.',409)
        if args.action=='pacman':
            workspace.mkdir(parents=True,exist_ok=False)
            (workspace/'PLAN.md').write_text(plan_markdown())
            write_json(directory/'plan.json',plan,exclusive=True)
            write_json(directory/'original-plan.json',plan,exclusive=True)
            print('Created fresh plan and isolated workspace; existing PLAN.md/index.html were not modified.')
        _apply(path,new,raw)
    return 0


def make_plan(python,mode,workspace):
    checker=Path(__file__).with_name('verify_pacman.py').absolute()
    contract='''Build a single index.html with inline HTML/CSS/JavaScript, no libraries or external resources. Keep the entire file compact (prefer under 100 lines). A canvas id="gameCanvas" draws this exact grid, where # is a wall: ["#########","#.......#","#.###.#.#","#...#...#","#.#.###.#","#.......#","#########"]. Start player at x=1,y=1. Expose window.game containing map (array of strings), player ({x,y}), pellets (Set of "x,y", all floor cells except start), score (integer), status ("playing", "won", "lost"), paused (boolean), ghost (null or {x,y}). Expose window.render(), move(dx,dy), tickGhost(), restart(), togglePause() as each milestone introduces them. render redraws the canvas from state. The query string ?test=1 disables only automatic ghost timers, not these public functions or keyboard/button controls, for deterministic verification. Do not detect test code or hard-code PASS results. Preserve all previously implemented behavior.'''
    taskspec=[('scene','Static Grid: draw walls, pellets and player; initialize the state. No movement or ghost yet.'),
              ('movement','Add arrow-key movement and move(dx,dy). Move one adjacent floor cell; block walls and borders. Redraw after moves.'),
              ('pellets','Consume a pellet once when moving onto it, increase score by 10, win when pellets are empty. Stop moving after won/lost.'),
              ('ghost','Add one ghost starting at (7,5), tickGhost() moves one legal adjacent tile toward player. Contact loses. Normal play ticks every 350 ms; no timer when ?test=1.'),
              ('controls','Add restart() and togglePause(), a Restart button id="restart", a Pause button id="pause", R/Space keyboard controls and concise instructions. Pause freezes movement and ghost. Restart resets score, pellets, positions and status.')]
    tasks=[]
    for n,(ident,prompt) in enumerate(taskspec,1):
        selected='direct' if mode=='direct' or (mode=='mixed' and n<=2) else 'agent'
        task={'id':f'{n:02d}-{ident}','title':prompt.split(':')[0], 'mode':selected, 'file':'index.html','context':['index.html'] if n>1 else [],
              'prompt':contract+'\nImplement ONLY milestone '+str(n)+': '+prompt+' Do not implement later milestones. Stop after writing index.html.',
              'verify':shlex.join([str(python),str(checker),'--file','index.html','--stage',str(n)]),
              'expect':['canvas','gameCanvas'], 'require_change':True, 'status':'pending',
              'loop_strategy':{'run_until_done':True,'risk_policy':{'denylist':['PLAN.md','*.py','tests/**','.*','**/.*'],'max_changed_files':1},'budget':{'max_attempts':3,'max_duration_seconds':2400},'context_policy':'full'}}
        if selected=='direct':task['strategy']='rewrite'
        if mode=='mixed':task['on_format_error']='direct_context_fallback'
        tasks.append(task)
    return {'title':'Single-file Pac-Man-style MVP — original Kowalski loop','benchmark_scope':'fixed small functional contract; not autonomous whole-repository capability','tasks':tasks}


def plan_markdown():
    return '''# Pac-Man-style single-file MVP\n\nGenerated plan data for the original Kowalski Supervisor, not a separate runtime configuration.\n\n1. Static grid: walls, pellets and player on a canvas.\n2. Arrow-key movement with walls and border collisions.\n3. Pellet collection, score and win condition.\n4. One moving ghost, collision and loss.\n5. Restart, pause, instructions and cumulative checks.\n\nEach accepted task must leave a working single index.html. The whole file is model-generated; no host-written game implementation is inserted. The verifier is outside the editable workspace. Browser behavior is mechanically checked; manual gameplay/visual review remains necessary.\n'''
