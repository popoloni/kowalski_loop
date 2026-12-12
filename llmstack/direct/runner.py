"""Managed direct executor: fresh prompt -> one region -> stage -> verify -> promote.

This is the managed adaptation of Kowalski's raw-code direct workflow. Unlike the
legacy executor it never auto-escalates to an agent, continues truncated output,
or writes partial output over the accepted file. Inference uses the shared
session/gateway and its exact token admission and telemetry.
"""
from __future__ import annotations
import copy
import json
import os
from pathlib import Path
import sys
import time
from llmstack.managed_control import attach,operation,session_request,report_evaluation
from llmstack.m4.common import LocalError,stamp,now,write_json,sha256,run_process
from .taskpack import STAGES,TASK_ID,task_digest,plan_markdown,scaffold,prompt
from .artifacts import region_text,safe_new_directory,exclusive_text,text_hash
from .memory import hardware,Sampler


def verify_process(html,stage,folder,timeout,*,doctor=False):
    """No shell string and no candidate-chosen command or output path."""
    out=folder/'browser-report.json'
    cmd=[sys.executable,'-m','llmstack.direct.verify_browser','--out',str(out)]
    if doctor:cmd.append('--doctor')
    else:cmd+=['--html',str(html),'--stage',str(stage),'--allow-browser-execution']
    # No provider credentials in the browser-verifier subprocess.
    allowed_env={'PATH','HOME','TMPDIR','TMP','TEMP','LANG','LC_ALL','DISPLAY','XDG_RUNTIME_DIR','PLAYWRIGHT_BROWSERS_PATH'}
    env={k:v for k,v in os.environ.items() if k in allowed_env}
    result=run_process(cmd,cwd=Path.cwd(),env=env,timeout=timeout,
                       stdout_path=folder/'browser-stdout.txt',stderr_path=folder/'browser-stderr.txt')
    if result['timed_out']:
        return {'passed':False,'infrastructure_error':'Browser verification exceeded its process timeout; no automatic retry.', 'process':result}
    try:data=json.loads(out.read_text())
    except (OSError,ValueError):data={'passed':False,'infrastructure_error':'Verifier did not return a report.'}
    data['process']=result
    if result['returncode']!=0 and data.get('passed') is True:
        data={'passed':False,'infrastructure_error':'Verifier exit/report disagree.','process':result}
    return data


def run(cfg,*,allow_browser_execution=False,through=5,verifier=verify_process,hardware_fn=hardware,sampler_cls=Sampler):
    settings=cfg.get('direct') or {}
    if not settings.get('enabled'):raise LocalError('Enable the direct experiment in llmstack_config.json with llmstack direct configure --apply first.')
    if not allow_browser_execution:raise LocalError('Direct verification executes generated JavaScript in a fresh sandboxed browser. Review the task, then explicitly supply --allow-browser-execution. No candidate was generated.')
    if type(through) is not int or not 1<=through<=len(STAGES):raise LocalError('through must be 1..5.')
    start=time.monotonic();selected=cfg['active_model']
    with operation(cfg,'direct'):
        session=attach(cfg)
        if session.get('direct_text_gate_passed') is not True:
            raise LocalError('Direct text readiness did not pass in this session. No generation is scheduled.',409)
        ident=stamp()+'-'+selected+'-direct'
        resultdir=safe_new_directory(Path(cfg['state_dir'])/'direct-results',ident)
        print('Direct run:',resultdir,flush=True)
        report={'schema_version':1,'run_id':ident,'task':TASK_ID,'task_sha256':task_digest(),'model':selected,
                'mode':'managed_direct_regions','claude_used':False,'tool_definitions_sent':False,
                'session_id':session['session_id'],'config_sha256':cfg['_config_sha256'],
                'context_tokens':cfg['context_tokens'],'output_tokens':cfg['output_tokens'],
                'settings':settings,'hardware':hardware_fn(),'provenance':session.get('provenance'),
                'requested_milestones':through,'total_task_milestones':5,'stages':[],'passed':False,
                'full_application_checks_passed':False,'manual_gameplay_review':'pending',
                'started_at':now(),'status':'started'}
        exclusive_text(resultdir/'PLAN.md',plan_markdown())
        write_json(resultdir/'provenance.json',report)
        bootstrap=safe_new_directory(resultdir,'verifier-preflight')
        doctor=verifier(None,0,bootstrap,settings['browser_timeout_seconds'],doctor=True)
        write_json(bootstrap/'result.json',doctor)
        if not doctor.get('passed'):
            report.update(status='verifier_unavailable',error=doctor.get('infrastructure_error','Browser preflight failed'),wall_seconds=time.monotonic()-start)
            write_json(resultdir/'result.json',report)
            raise LocalError('Browser verifier preflight failed before model generation. See '+str(bootstrap/'result.json'))
        regions={};failure=None
        completed=passed=failed=0
        report_evaluation(cfg,suite='direct',run_id=ident,stage='started',task=TASK_ID,planned=through,completed=0,passed=0,failed=0,not_run=through,result_path=str(resultdir))
        with sampler_cls(session,settings,resultdir/'memory-samples.jsonl') as memory:
            try:
                for index,stage in enumerate(STAGES[:through],1):
                    if memory.reasons:raise LocalError('Memory observation stop: '+'; '.join(memory.reasons))
                    if time.monotonic()-start>settings['run_timeout_seconds']:raise LocalError('Direct run time budget exhausted before another request.')
                    report_evaluation(cfg,suite='direct',run_id=ident,stage='running',task=stage['title'],planned=through,completed=completed,passed=passed,failed=failed,not_run=through-completed)
                    stage_result={'id':stage['id'],'number':index,'title':stage['title'],'attempts':[],'passed':False}
                    report['stages'].append(stage_result)
                    prior=None;feedback=None
                    for attempt in range(1,settings['attempts_per_stage']+1):
                        if memory.reasons:raise LocalError('Memory stop before repair: '+'; '.join(memory.reasons))
                        if time.monotonic()-start>settings['run_timeout_seconds']:raise LocalError('Direct run time budget exhausted; no repair submitted.')
                        folder=safe_new_directory(resultdir,f'{index:02d}-{stage["id"]}-attempt-{attempt}')
                        body={'model':selected,'messages':prompt(stage,prior,feedback),'stream':False,
                              'max_tokens':min(stage['output_tokens'],cfg['output_tokens']),
                              'temperature':settings['temperature'],'top_p':1.0,'top_k':20}
                        write_json(folder/'request.json',body)
                        request_start=time.monotonic()
                        print(f'{stage["title"]}: attempt {attempt}/{settings["attempts_per_stage"]}',flush=True)
                        entry={'attempt':attempt,'folder':folder.name,'passed':False,'native_submission':None}
                        stage_result['attempts'].append(entry)
                        try:response=session_request(cfg,'/v1/chat/completions',body)
                        except LocalError as e:
                            entry.update(error=str(e),http_status=e.status,wall_seconds=time.monotonic()-request_start)
                            write_json(folder/'failure.json',entry)
                            # Do not replay failed/uncertain transport or capability failures.
                            raise
                        entry['wall_seconds']=time.monotonic()-request_start
                        entry['native_submission']=True
                        write_json(folder/'response.json',response)
                        live=attach(cfg)
                        native_evidence=live.get('last_request') or {}
                        write_json(folder/'gateway-evidence.json',native_evidence)
                        entry.update(usage=response.get('usage'),timings=response.get('timings'),
                                     input_tokens_counted=native_evidence.get('input_tokens_counted'),
                                     metrics=native_evidence.get('metrics'),finish_reason=response.get('choices',[{}])[0].get('finish_reason'))
                        if memory.reasons:raise LocalError('Memory stop observed during completed request: '+'; '.join(memory.reasons))
                        raw=response.get('choices',[{}])[0].get('message',{}).get('content')
                        if isinstance(raw,str):exclusive_text(folder/'raw-region.txt',raw)
                        if entry['finish_reason']!='stop':
                            entry['error']='Truncated or non-text completion: no continuation and no promotion.'
                            raise LocalError(entry['error'],422)
                        try:
                            code=region_text(response,settings['region_max_bytes'])
                            candidate=scaffold({**regions,stage['id']:code})
                            if len(candidate.encode())>settings['artifact_max_bytes']:raise LocalError('Complete HTML exceeds artifact ceiling.',422)
                            exclusive_text(folder/'candidate.html',candidate)
                            verified=verifier(folder/'candidate.html',index,folder,settings['browser_timeout_seconds'])
                            write_json(folder/'verification.json',verified)
                            entry['verification']=verified
                            if verified.get('infrastructure_error'):
                                raise LocalError('Verifier infrastructure failure; no automatic repair: '+verified['infrastructure_error'],503)
                            if not verified.get('passed'):
                                feedback=[c.get('name','check')+': '+c.get('error','failed') for c in verified.get('checks',[]) if not c.get('passed')]
                                raise LocalError('Cumulative browser checks failed: '+'; '.join(feedback)[:1500],422)
                        except LocalError as e:
                            entry['error']=str(e)
                            if e.status>=500:raise
                            prior=None  # Failure feedback only: never grow the next prompt with candidate code.
                            feedback=feedback or [str(e)]
                            # One recorded repair of a COMPLETED response; never replay transport/timeouts.
                            continue
                        if memory.reasons:raise LocalError('Memory stop after verification: '+'; '.join(memory.reasons))
                        regions[stage['id']]=code
                        approved=safe_new_directory(resultdir,f'mvp-{index:02d}-{stage["id"]}')
                        exclusive_text(approved/'index.html',candidate)
                        entry.update(passed=True,region_sha256=text_hash(code),artifact_sha256=text_hash(candidate))
                        stage_result.update(passed=True,artifact=str(approved/'index.html'),artifact_sha256=text_hash(candidate))
                        break
                    completed+=1
                    if stage_result['passed']:passed+=1
                    else:failed+=1;failure='Milestone failed after bounded attempts.'
                    write_json(resultdir/'result.json',dict(report,status='running',completed=completed,passed_milestones=passed,failed_milestones=failed))
                    if failure:break
                report.update(status='completed' if not failure and passed==through else 'failed',
                              passed=not failure and passed==through,
                              full_application_checks_passed=not failure and passed==5,
                              last_accepted_artifact=next((s['artifact'] for s in reversed(report['stages']) if s['passed']),None))
            except (LocalError,OSError,KeyError,TypeError,ValueError) as e:
                failure=str(e);report.update(status='failed',error=failure)
            except KeyboardInterrupt:
                failure='Interrupted by user; inspect live inference before another run.';report.update(status='interrupted',error=failure)
            finally:
                if report['stages'] and not report['stages'][-1]['passed'] and completed<len(report['stages']):
                    completed=len(report['stages']);failed+=1
        if memory.reasons:
            report.update(passed=False,full_application_checks_passed=False,status='memory_stop',error='; '.join(memory.reasons))
        report['last_accepted_artifact']=next((s['artifact'] for s in reversed(report['stages']) if s['passed']),None)
        report.update(completed=completed,passed_milestones=passed,failed_milestones=failed,not_run=through-completed,
                      memory=memory.summary(),wall_seconds=time.monotonic()-start)
        report['measured_16gb_success']=bool(report['full_application_checks_passed'] and report['hardware']['ram_matches_target'] and not memory.reasons and report['memory']['native_process_peak_rss_bytes'] is not None)
        report['measured_16gb_success_scope']='Automated five-stage checks on an observed 16-GiB Mac only; no whole-system memory proof or human playability certification.'
        write_json(resultdir/'result.json',report)
        try:report_evaluation(cfg,suite='direct',run_id=ident,stage='completed' if report['passed'] else 'failed',task=TASK_ID,
                              planned=through,completed=completed,passed=passed,failed=failed,not_run=through-completed,result_path=str(resultdir))
        except LocalError:pass  # A stopped/mismatched session is never silently reattached.
        print(json.dumps({'result':str(resultdir/'result.json'),'passed_milestones':passed,'requested_milestones':through,
                          'status':report['status'],'last_accepted_artifact':report.get('last_accepted_artifact'),
                          'capacity_scope':report['hardware']['capacity_scope']},indent=2),flush=True)
        return 0 if report['passed'] else 2
