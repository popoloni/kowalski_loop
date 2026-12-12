"""Real historical response replay and deliberately adverse synthetic inputs.

No inference, MLX, Metal, or real Claude executable is run by these tests.
"""
import copy
import io
import json
import math
import os
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
import psutil
import pytest
from rich.console import Console
from llmstack.managed_config import select_model
from llmstack.managed_state import SessionState
from llmstack.managed_control import attach, session_request, operation, report_evaluation
from llmstack.m4.gateway import Engine
from llmstack.m4.common import LocalError, write_json
from llmstack.native_metrics import extract_metrics
from llmstack.tools.dflash_dashboard import ManagedMonitor
from test_unified import running, standard

FIXTURE = Path(__file__).with_name('fixtures')/'native-response-replay.json'
REPLAY = json.loads(FIXTURE.read_text())['records']


def wired(configured, profile='qwen38-iq2s', response=None):
    cfg=select_model(configured['_path'],profile)
    state=SessionState(cfg,'audit-session')
    cfg=dict(cfg,_telemetry=state,_session_id='audit-session')
    state.update(backend_pid=os.getpid(),backend_create_time=psutil.Process().create_time(),phase='ready',tool_gate_passed=True)
    if response is None:
        response={'model':cfg['models'][profile]['api_model'],'id':'synthetic-1','system_fingerprint':'SYNTHETIC',
           'choices':[{'message':{'role':'assistant','content':'READY'},'finish_reason':'stop'}],
           'usage':{'prompt_tokens':72,'completion_tokens':8,'prompt_tokens_details':{'cached_tokens':68}},
           'timings':{'prompt_ms':444.0,'predicted_ms':870.0,'predicted_per_second':8.064}}
    engine=Engine(cfg,profile,'a'*64,counter=lambda p:72,requester=lambda *a,**kw:copy.deepcopy(response))
    engine.tool_gate_passed=True
    return cfg,state,engine,response


def generate(engine, **extra):
    return engine.generate({'model':engine.alias,'messages':[{'role':'user','content':'Synthetic audit request'}],'max_tokens':64,**extra})


@pytest.mark.parametrize('case',REPLAY,ids=[f"{r['profile']}-{r['source_line']}" for r in REPLAY])
def test_all_18_recorded_responses_through_engine_state_dashboard(configured,case):
    cfg,state,engine,response=wired(configured,case['profile'])
    replay=copy.deepcopy(case['response'])
    replay['model']=engine.model['api_model']  # Only the local-root remapping.
    engine.requester=lambda *a,**kw:replay
    request=dict(case['request'],model=engine.alias)
    out=engine.generate(request)
    assert out==replay
    snap=ManagedMonitor(cfg['_path']).snapshot()
    event=snap['requests'][-1]
    expected=replay['usage']
    assert event['usage']['prompt_tokens']==expected['prompt_tokens']
    assert event['usage']['completion_tokens']==expected['completion_tokens']
    assert event['usage']['prompt_tokens_details']['cached_tokens']==expected['prompt_tokens_details']['cached_tokens']
    assert event['native_model']==engine.model['api_model'] and event['native_identity']=='match'
    assert event['native_fingerprint']==replay['system_fingerprint']
    assert snap['session']['requests']['completion_tokens']==expected['completion_tokens']
    assert event['finish_reason']==replay['choices'][0]['finish_reason']
    if engine.alias=='bonsai-ternary':
        assert ManagedMonitor.native_rate(event) is None
        assert event['metrics']['prefill_seconds'] is None
    else:
        assert ManagedMonitor.native_rate(event)==replay['timings']['predicted_per_second']
        assert event['metrics']['prefill_seconds']==replay['timings']['prompt_ms']/1000
        assert event['metrics']['decode_seconds']==replay['timings']['predicted_ms']/1000
    for width,height in [(160,52),(100,44)]:
        capture=io.StringIO();Console(file=capture,width=width,height=height).print(ManagedMonitor(cfg['_path']).render(snap,width=width,height=height))
        assert 'KOWALSKI' in capture.getvalue()
    assert snap['effective_tool_gate']


@pytest.mark.parametrize('profile',['bonsai-ternary','qwen38-iq2s'])
def test_archived_responses_via_real_http_subprocess_and_common_dashboard(configured,monkeypatch,profile):
    monkeypatch.setenv('KOWALSKI_TEST_REPLAY_FILE',str(FIXTURE))
    cfg=select_model(configured['_path'],profile)
    rows=[r for r in REPLAY if r['profile']==profile]
    with running(cfg):
        sid=attach(cfg,require_tools=True)['session_id']
        for record in rows:
            request=dict(record['request'],model=profile)
            reply=session_request(cfg,'/v1/chat/completions',request)
            assert reply['id']==record['response']['id']
            assert reply['usage']==record['response']['usage']
        mon=ManagedMonitor(cfg['_path']);snap=mon.snapshot()
        assert snap['session']['session_id']==sid
        # Three startup-tool-gate replies have exactly 8 synthetic output tokens each.
        assert snap['session']['requests']['completion_tokens']==24+sum(r['response']['usage']['completion_tokens'] for r in rows)
        assert snap['session']['requests']['cached_tokens']==sum(r['response']['usage']['prompt_tokens_details']['cached_tokens'] for r in rows)
        assert snap['session']['requests']['completed']==3+len(rows)
        verified=mon.verify()
        assert verified['verification']['passed'],verified['verification']
        command=standard(cfg,'dashboard','--verify','--json')
        assert command.returncode==0,command.stderr+command.stdout
        parsed=json.loads(command.stdout)
        assert parsed['verification']['passed'] and parsed['session']['session_id']==sid
        if profile=='bonsai-ternary':assert all(mon.native_rate(r) is None for r in snap['requests'])
        else:assert all(mon.native_rate(r) is not None for r in snap['requests'])


def test_wrong_reported_model_rejected_not_attributed(configured):
    cfg,state,engine,response=wired(configured)
    response['model']='another-model'
    with pytest.raises(LocalError,match='response.model'):generate(engine)
    snap=ManagedMonitor(cfg['_path']).snapshot();event=snap['requests'][-1]
    assert engine.poisoned and not snap['effective_tool_gate']
    assert event['native_identity']=='mismatch' and event['native_model']=='another-model'
    assert state.snapshot()['requests']['completion_tokens']==0
    assert ManagedMonitor.native_rate(event) is None


@pytest.mark.parametrize('value',[None,[],['bad'],'bad',True,42])
def test_malformed_optional_cache_metadata_never_crashes(configured,value):
    cfg,state,engine,response=wired(configured)
    response['usage']['prompt_tokens_details']=value
    generate(engine)
    row=ManagedMonitor(cfg['_path']).snapshot()['requests'][-1]
    assert row['status']=='ok' and row['metrics']['cached_tokens'] is None
    assert row['metrics']['warnings']


@pytest.mark.parametrize('value',[float('inf'),float('-inf'),float('nan'),True,-3,'123',[],{}])
def test_invalid_native_rate_unavailable(configured,value):
    cfg,state,engine,response=wired(configured)
    response['timings']['predicted_per_second']=value
    generate(engine)
    row=ManagedMonitor(cfg['_path']).snapshot()['requests'][-1]
    assert ManagedMonitor.native_rate(row) is None
    assert ManagedMonitor.native_rate({'timings':{'predicted_per_second':value}}) is None


def test_llama_cache_fallback_has_explicit_source(configured):
    cfg,state,engine,response=wired(configured)
    response['usage'].pop('prompt_tokens_details');response['timings']['cache_n']=68
    generate(engine)
    m=state.snapshot()['last_request']['metrics']
    assert m['cached_tokens']==68 and m['cached_tokens_source']=='timings.cache_n'


def test_cached_count_cannot_exceed_input(configured):
    cfg,state,engine,response=wired(configured)
    response['usage']['prompt_tokens_details']['cached_tokens']=999
    generate(engine)
    assert state.snapshot()['last_request']['metrics']['cached_tokens'] is None
    assert state.snapshot()['requests']['cache_reported']==0


def test_mlx_never_inherits_llama_or_other_backend_rate(configured):
    cfg,state,engine,response=wired(configured,'bonsai-ternary')
    response['usage']['generation_tokens_per_second']=999
    generate(engine)
    event=state.snapshot()['last_request']
    assert event['metrics']['decode_tokens_per_second'] is None
    assert event['metrics']['prefill_seconds'] is None


def test_rejected_truncated_tool_retains_evidence(configured):
    cfg,state,engine,response=wired(configured)
    response['choices'][0]['finish_reason']='length'
    response['choices'][0]['message']['tool_calls']=[{'id':'t','type':'function','function':{'name':'lookup','arguments':'{"x":1}'}}]
    tool={'type':'function','function':{'name':'lookup','parameters':{'type':'object'}}}
    with pytest.raises(LocalError,match='Truncated tool'):generate(engine,tools=[tool])
    event=state.snapshot()['last_request'];counters=state.snapshot()['requests']
    assert event['status']=='error' and event['finish_reason']=='length'
    assert counters['errors']==counters['truncated']==1
    assert counters['completion_tokens']==8 and event['metrics']['decode_tokens_per_second']==8.064
    # 2.4 intentionally records advertised/returned tool NAMES for diagnosis;
    # arguments, text and file content remain absent.
    assert 'content' not in json.dumps(event)
    assert event['tool_selection']['selected_tool_names'] == ['lookup']
    assert event['tool_selection']['tool_arguments_recorded'] is False
    assert '{\"x\":1}' not in json.dumps(event) and '"x"' not in json.dumps(event)


def test_plain_truncation_not_shown_as_success(configured):
    cfg,state,engine,response=wired(configured);response['choices'][0]['finish_reason']='length'
    generate(engine)
    assert state.snapshot()['last_request']['status']=='truncated'
    assert state.snapshot()['requests']['truncated']==1


def test_context_reject_preserves_previous_observed_model(configured):
    cfg,state,engine,response=wired(configured);generate(engine);engine.counter_override=lambda p:5000
    with pytest.raises(LocalError) as ex:generate(engine)
    assert ex.value.status==400
    snap=ManagedMonitor(cfg['_path']).snapshot()
    assert snap['last_native_response']['native_model']=='qwen38-iq2s'
    assert state.snapshot()['requests']['completed']==1 and state.snapshot()['requests']['errors']==1
    assert not engine.poisoned


def test_inflight_rejection_recorded_separately(configured):
    cfg,state,engine,response=wired(configured)
    engine.lock.acquire()
    try:
        with pytest.raises(LocalError) as ex:generate(engine)
        assert ex.value.status==429
    finally:engine.lock.release()
    assert state.snapshot()['requests']['rejected']==1
    assert state.snapshot()['requests']['completed']==0


@pytest.mark.parametrize('which',['manager','backend'])
def test_pid_reuse_never_shows_ready_or_foreign_rss(configured,which):
    cfg,state,engine,response=wired(configured)
    state.update(**{which+'_create_time':0})
    snap=ManagedMonitor(cfg['_path']).snapshot()
    assert snap['phase']==which+'_missing'
    assert not snap['effective_tool_gate'] and snap['memory']['backend_rss_bytes'] is None


def test_stale_heartbeat_invalidates_displayed_gate(configured):
    cfg,state,engine,response=wired(configured)
    state.update(heartbeat_at=(datetime.now(timezone.utc)-timedelta(seconds=60)).isoformat())
    snap=ManagedMonitor(cfg['_path']).snapshot()
    assert snap['phase']=='heartbeat_stale' and not snap['effective_tool_gate']


@pytest.mark.parametrize('value',[[],[1],42,'bad',True,{'session_id':'a'}])
def test_invalid_session_record_is_diagnostic_not_crash(configured,value):
    cfg,state,engine,response=wired(configured);write_json(state.path,value)
    snap=ManagedMonitor(cfg['_path']).snapshot()
    assert snap['phase'] in ('state_error','foreign_session') and not snap['effective_tool_gate']
    Console(file=io.StringIO(),width=140,height=50).print(ManagedMonitor(cfg['_path']).render(snap))


def test_old_model_digest_and_incomplete_json_lines_are_ignored(configured):
    cfg,state,engine,response=wired(configured);generate(engine)
    valid=state.snapshot()['last_request']
    foreign=[dict(valid,session_id='other'),dict(valid,model='bonsai-ternary'),dict(valid,config_sha256='other')]
    with state.events_path.open('a') as f:
        for row in foreign:f.write(json.dumps(row)+'\n')
        f.write('[1]\n{unfinished')
    snap=ManagedMonitor(cfg['_path']).snapshot()
    assert len(snap['requests'])==1 and snap['ignored_events']==4


def test_stopped_session_cannot_be_resurrected_by_late_thread(configured):
    cfg,state,engine,response=wired(configured)
    state.update(phase='stopped',ended_at=datetime.now(timezone.utc).isoformat(),tool_gate_passed=False)
    state.update(phase='ready',tool_gate_passed=True)
    state.event('request',status='ok',usage=response['usage'])
    snap=ManagedMonitor(cfg['_path']).snapshot()
    assert snap['phase']=='stopped' and not snap['effective_tool_gate']
    assert state.snapshot()['requests']['completed']==0
    assert not snap['requests']


def test_late_response_cannot_revive_failed_worker(configured):
    cfg,state,engine,response=wired(configured)
    def fail_then_reply(*a,**kw):engine.worker_failed('synthetic concurrent death');return response
    engine.requester=fail_then_reply
    with pytest.raises(LocalError):generate(engine)
    assert state.snapshot()['phase']=='failed' and not engine.tool_gate_passed


def test_verify_not_running_is_failure_without_model_load(configured):
    result=standard(configured,'dashboard','--verify','--json')
    assert result.returncode==1
    assert not json.loads(result.stdout)['verification']['passed']


@pytest.mark.parametrize('progress',[
    {'completed':-1},{'passed':True},{'planned':'5'},{'completed':3,'planned':2},
    {'completed':1,'passed':2},{'completed':1,'not_run':3,'planned':2},
    {'run_id':''},{'stage':'invented'},
])
def test_invalid_evaluation_counts_never_reach_dashboard(configured,progress):
    with running(configured):
        with operation(configured,'reasoning',require_tools=True):
            body={'suite':'reasoning','run_id':'audit','stage':'running','completed':0,'passed':0,'planned':2}
            body.update(progress)
            with pytest.raises(LocalError):session_request(configured,'/control/evaluation',body)
            assert ManagedMonitor(configured['_path']).snapshot()['session']['evaluation'] is None


def test_evaluation_progress_requires_active_matching_operation(configured):
    with running(configured):
        with pytest.raises(LocalError) as ex:
            report_evaluation(configured,suite='reasoning',run_id='audit',stage='running',completed=1,planned=2)
        assert ex.value.status==409


@pytest.mark.parametrize('field',['reasoning','reasoning_content','thinking'])
def test_all_native_reasoning_fields_refused_in_non_thinking_mode(configured,field):
    cfg,state,engine,response=wired(configured,'bonsai-ternary')
    response['choices'][0]['message'][field]='Synthetic internal reasoning, not to be logged.'
    with pytest.raises(LocalError,match='Unexpected reasoning'):generate(engine)
    event=state.snapshot()['last_request']
    assert event['metrics']['reasoning_present'] and field in event['metrics']['reasoning_fields']
    assert event['usage']['completion_tokens']==8
    assert 'Synthetic internal reasoning' not in state.events_path.read_text()
    assert not ManagedMonitor(cfg['_path']).snapshot()['effective_tool_gate']


@pytest.mark.parametrize('profile',['bonsai-ternary','qwen38-iq2s'])
def test_native_process_exit_invalidates_dashboard_and_verification(configured,profile):
    cfg=select_model(configured['_path'],profile)
    with running(cfg) as manager:
        try:
            session_request(cfg,'/v1/messages',{'model':profile,'messages':[{'role':'user','content':'EXIT_PROCESS'}],'max_tokens':64},timeout=8)
        except LocalError:
            pass
        manager.wait(timeout=12)
        snap=ManagedMonitor(cfg['_path']).snapshot()
        assert snap['phase']=='failed' and not snap['effective_tool_gate']
        assert snap['memory']['backend_rss_bytes'] is None
        assert not ManagedMonitor(cfg['_path']).verify()['verification']['passed']


@pytest.mark.parametrize('profile',['bonsai-ternary','qwen38-iq2s'])
def test_all_launch_flags_exist_in_archived_real_runtime_help(configured,profile):
    import re
    from llmstack.models.registry import build_backend
    cfg=select_model(configured['_path'],profile)
    command=build_backend(profile,cfg['models'][profile]).build_serve_cmd()
    filename='bonsai-ternary-runtime-help.txt' if profile=='bonsai-ternary' else 'qwen38-iq2s-runtime-help.txt'
    help_text=(FIXTURE.parent/filename).read_text()
    advertised=set(re.findall(r'(?<!\w)(--?[A-Za-z][A-Za-z0-9_-]*)',help_text))
    flags=[x for x in command if re.fullmatch(r'--?[A-Za-z][A-Za-z0-9_-]*',x)]
    if profile=='bonsai-ternary':flags.remove('-m')  # Python's module argument, not a server flag.
    assert set(flags)<=advertised


def test_read_only_key_access_does_not_create_missing_directory(configured, tmp_path):
    from llmstack.m4.settings import get_key
    cfg=dict(configured,state_dir=str(tmp_path/'missing'/'state'))
    with pytest.raises(LocalError,match='Gateway key missing'):
        get_key(cfg)
    assert not (tmp_path/'missing').exists()


def test_dashboard_reports_nonobject_config_without_traceback(configured,capsys):
    from llmstack.tools.dflash_dashboard import main
    Path(configured['_path']).write_text('[]')
    assert main(['--config',configured['_path'],'--verify','--json'])==2
    assert 'must be a JSON object' in capsys.readouterr().out
