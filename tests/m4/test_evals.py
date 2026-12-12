"""Benign synthetic suite fixtures test adapters, not Raschka model capability."""
from pathlib import Path
import json
from types import SimpleNamespace
import pytest
from llmstack.m4 import evals
from llmstack.m4.settings import create_config, load_config, get_key
from llmstack.m4.common import LocalError, write_json


@pytest.fixture
def setup(tmp_path, monkeypatch):
    p=tmp_path/'llmstack_config.json';create_config(p,tmp_path/'lab',tmp_path/'llama')
    raw=json.loads(p.read_text());raw['session']['state_dir']=str(tmp_path/'state');raw['evaluations']['repo']=str(tmp_path/'suite')
    p.write_text(json.dumps(raw));cfg=load_config(p)
    state=Path(cfg['state_dir']);state.mkdir()
    write_json(state/'session.json',{'backend_pid':123456789,'model':'bonsai-ternary','session_id':'synthetic'})
    get_key(cfg,create=True)
    monkeypatch.setattr(evals,'check_session',lambda *a,**k:{'model':'bonsai-ternary','tool_gate_passed':True})
    return cfg,tmp_path


def test_reasoning_uses_loaded_scorer_and_preserves_failures(setup,monkeypatch):
    cfg,tmp=setup;called=[]
    tasks=[{'id':'fixture-a','expected':{'tool':'final_answer'}},{'id':'fixture-b','expected':{'tool':'final_answer'}}]
    def score(task,response):
        called.append(task['id']);return {'passed': response.get('tool')=='final_answer','score':1.0 if response.get('tool')=='final_answer' else 0.0,'reason':'fixture scorer'}
    reasoning=SimpleNamespace(load_tasks=lambda _:tasks,build_prompt=lambda t:t['id'],extract_json=json.loads,score_response=score,
                             build_chat_payload=lambda name,prompt,**kw:{'model':name,'messages':[{'role':'user','content':prompt}],'max_tokens':kw['max_tokens']})
    monkeypatch.setattr(evals,'modules',lambda *a,**k:(tmp,{'resolved_commit':'synthetic','tracked_sha256':{}},reasoning,None,None))
    responses=iter([
        {'choices':[{'message':{'content':'{"tool":"final_answer"}'},'finish_reason':'stop'}]},
        {'choices':[{'message':{'content':'{"tool":"wrong"}'},'finish_reason':'length'}]},
    ])
    monkeypatch.setattr(evals,'call',lambda *a,**k:next(responses))
    assert evals.reasoning_eval(cfg,'bonsai-ternary',accepted=True)==1
    assert called==['fixture-a']
    file=next((Path(cfg['state_dir'])/'results').glob('*/summary.json'))
    result=json.loads(file.read_text());assert result['passed']==1 and result['attempted']==2


def test_transport_failure_stops_without_fabricating_remaining_rows(setup,monkeypatch):
    cfg,tmp=setup
    reasoning=SimpleNamespace(load_tasks=lambda _:[{'id':'a'},{'id':'b'}],build_prompt=lambda t:t['id'],
                              build_chat_payload=lambda *a,**k:{'model':'bonsai-ternary'})
    monkeypatch.setattr(evals,'modules',lambda *a,**k:(tmp,{'resolved_commit':'fixture','tracked_sha256':{}},reasoning,None,None))
    def fail(*a,**k):raise LocalError('timeout',502)
    monkeypatch.setattr(evals,'call',fail)
    assert evals.reasoning_eval(cfg,'bonsai-ternary',accepted=True)==1
    r=json.loads(next((Path(cfg['state_dir'])/'results').glob('*/summary.json')).read_text())
    assert r['attempted']==1 and r['not_run']==1


def test_speed_uses_prompt_generator_and_no_invented_decode(setup,monkeypatch):
    cfg,tmp=setup;seen=[]
    speed=SimpleNamespace(make_synthetic_prompt=lambda n:seen.append(n) or ('word '*n),
                          build_chat_payload=lambda model,prompt,**kw:{'model':model,'messages':[{'role':'user','content':prompt}],'max_tokens':256})
    monkeypatch.setattr(evals,'modules',lambda *a,**k:(tmp,{'resolved_commit':'fixture','tracked_sha256':{}},None,speed,None))
    monkeypatch.setattr(evals,'rss',lambda _:None)
    monkeypatch.setattr(evals,'call',lambda *a,**k:{'choices':[{'message':{'content':'answer'},'finish_reason':'stop'}],'usage':{'completion_tokens':8}})
    assert evals.speed_eval(cfg,'bonsai-ternary',accepted=True)==0
    r=json.loads(next((Path(cfg['state_dir'])/'results').glob('*/summary.json')).read_text())
    assert seen==[128,512,1024]
    assert all(row['native_decode_tokens_per_second'] is None for row in r['rows'])


def test_agent_requires_execution_ack(setup):
    cfg,tmp=setup
    with pytest.raises(LocalError):evals.agent_eval(cfg,'bonsai-ternary',accepted=True)


def test_agent_adapter_with_synthetic_claude_and_real_pytest(setup,monkeypatch):
    cfg,tmp=setup
    repo=tmp/'suite';packroot=repo/'agent-problem-pack';source=packroot/'fixture-problem';source.mkdir(parents=True)
    (source/'app.py').write_text('def add(a,b): return a-b\n')
    (source/'test_app.py').write_text('from app import add\ndef test_add(): assert add(2,3)==5\n')
    (packroot/'pyproject.toml').write_text('[tool.pytest.ini_options]\npythonpath=["."]\n')
    problem=SimpleNamespace(identifier='fixture-problem',title='Fixture',verify_command=('uv','run','pytest'),task_prompt='Fix add',expected_behavior=('Preserve tests','Fix add'))
    pack=SimpleNamespace(PROBLEMS={'fixture-problem':problem},task_prompt_text=lambda p:p.task_prompt)
    monkeypatch.setattr(evals,'modules',lambda *a,**k:(repo,{'resolved_commit':'synthetic','tracked_sha256':{}},None,None,pack))
    def fake_claude(cfg,name,work,*,prompt,artifacts,accept_edits):
        (work/'app.py').write_text('def add(a,b): return a+b\n')
        (work/'AGENT_FINAL_ANSWER.md').write_text('Corrected the operation. Tests are run by the external verifier.\n')
        (artifacts/'claude-stdout.json').write_text('{"type":"result","subtype":"success","is_error":false,"usage":{"output_tokens":3}}')
        return {'returncode':0,'timed_out':False,'wall_seconds':0.0}
    monkeypatch.setattr(evals,'run_claude',fake_claude)
    assert evals.agent_eval(cfg,'bonsai-ternary',accepted=True,allow_execution=True)==0
    r=json.loads(next((Path(cfg['state_dir'])/'results').glob('*/summary.json')).read_text())
    assert r['automated_gate_passes']==1 and not r['rubric_reviews_complete']
    a=next((Path(cfg['state_dir'])/'results').glob('*/fixture-problem/artifacts'))
    assert json.loads((a/'baseline.json').read_text())['returncode']==1
    assert json.loads((a/'result.json').read_text())['verification']['returncode']==0


def test_checked_suite_refuses_missing_source_record(setup):
    cfg,tmp=setup
    with pytest.raises(LocalError):evals.checked_suite(cfg,accepted=True)
