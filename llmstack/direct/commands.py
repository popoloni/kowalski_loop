"""CLI commands for one configured direct experiment, not another config file."""
from __future__ import annotations
import argparse
import json
from pathlib import Path
import sys
from llmstack.managed_config import read_raw,normalize,configuration_lock,write_config,digest
from llmstack.m4.common import LocalError,stamp,write_json
from llmstack.profiles import prepare_snapshot,snapshot
from .artifacts import exclusive_text,safe_new_directory
from .taskpack import plan_markdown,TASK_ID,task_digest


def settings():
    return {'enabled':True,'task':TASK_ID,'attempts_per_stage':2,'region_max_bytes':8192,'artifact_max_bytes':49152,
            'browser_timeout_seconds':45,'run_timeout_seconds':2400,'temperature':0.2,
            'native_rss_limit_gib':12.0,'min_available_gib':2.0,'max_swap_growth_gib':0.25}


def configure(path,*,apply=False,disable=False):
    def build():
        p,raw=read_raw(path);normalize(raw,p);updated=snapshot(raw)
        if disable:
            if 'direct' not in updated:raise LocalError('Direct mode was not configured.')
            updated['direct']['enabled']=False
        else:
            updated['direct']=settings()
            updated['session']['context_tokens']=4096;updated['session']['output_tokens']=1536
        normalize(updated,p)
        return p,raw,prepare_snapshot(raw,updated)
    def report(p,raw,new):return {'configuration':str(p),'applied':False,'before':{'direct':raw.get('direct'),'context_tokens':raw['session']['context_tokens'],'output_tokens':raw['session']['output_tokens']},
                    'after':{'direct':new['direct'],'context_tokens':new['session']['context_tokens'],'output_tokens':new['session']['output_tokens']},
                    'scope':'Only common configuration; does not change models, approvals, workspace, compaction, or OS memory. Stop the session first.'}
    if not apply:
        p,raw,new=build();return report(p,raw,new)
    with configuration_lock(path):
        p,raw,new=build();r=report(p,raw,new)
        if raw==new:return dict(r,applied=True,status='already configured')
        from llmstack.workflows.stale import ensure_ports_clear_for_configuration
        ensure_ports_clear_for_configuration(normalize(raw,p))
        ensure_ports_clear_for_configuration(normalize(new,p))
        original=p.read_text();backup=p.with_name('llmstack_config.before-direct-'+stamp()+'.json.bak')
        exclusive_text(backup,original)
        if json.loads(p.read_text())!=raw:raise LocalError('Configuration changed; no update made.')
        write_config(p,new)
        return dict(r,applied=True,backup=str(backup),config_sha256=digest(new))


def compare(cfg):
    rows=[]
    for p in sorted((Path(cfg['state_dir'])/'direct-results').glob('*/result.json')):
        if p.is_symlink():continue
        try:r=json.loads(p.read_text())
        except (OSError,ValueError):continue
        if r.get('task')!=TASK_ID:continue
        rows.append({'model':r.get('model'),'run_id':r.get('run_id'),'task_sha256':r.get('task_sha256'),
                     'host_ram_gib':r.get('hardware',{}).get('system_total_bytes',0)/2**30,
                     'capacity_scope':r.get('hardware',{}).get('capacity_scope'),
                     'context_tokens':r.get('context_tokens'),'output_tokens':r.get('output_tokens'),'settings':r.get('settings'),
                     'passed_milestones':r.get('passed_milestones'), 'requested_milestones':r.get('requested_milestones'),
                     'full_application_checks_passed':r.get('full_application_checks_passed'),
                     'wall_seconds':r.get('wall_seconds'),'native_peak_rss_bytes':r.get('memory',{}).get('native_process_peak_rss_bytes'),
                     'max_swap_growth_bytes':r.get('memory',{}).get('maximum_swap_growth_bytes'),
                     'measured_16gb_success':r.get('measured_16gb_success',False),
                     'manual_gameplay_review':r.get('manual_gameplay_review'), 'result_file':str(p)})
    return {'task':TASK_ID,'runs':rows,'winner':None,
            'interpretation':'Compare complete cumulative checks on matching task/config/hardware first. No winner inferred from partial stages or RAM on a larger host. Manual browser review remains separate.'}


def dispatch_direct(cfg,extra):
    p=argparse.ArgumentParser(prog='llmstack direct');s=p.add_subparsers(dest='action',required=True)
    c=s.add_parser('configure');c.add_argument('--apply',action='store_true');c.add_argument('--disable',action='store_true')
    s.add_parser('plan');s.add_parser('compare');s.add_parser('doctor')
    run=s.add_parser('run');run.add_argument('--allow-browser-execution',action='store_true');run.add_argument('--through',type=int,choices=range(1,6),default=5)
    args=p.parse_args(extra)
    if args.action=='configure':result=configure(cfg['_path'],apply=args.apply,disable=args.disable)
    elif args.action=='plan':print(plan_markdown());return 0
    elif args.action=='compare':result=compare(cfg)
    elif args.action=='doctor':
        from .runner import verify_process
        folder=safe_new_directory(Path(cfg['state_dir'])/'direct-diagnostics',stamp())
        result=verify_process(None,0,folder,45,doctor=True)
        result['report_directory']=str(folder)
        print(json.dumps(result,indent=2));return 0 if result.get('passed') else 2
    else:
        from .runner import run
        return run(cfg,allow_browser_execution=args.allow_browser_execution,through=args.through)
    print(json.dumps(result,indent=2));return 0
