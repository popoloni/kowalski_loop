"""Regression fixtures model the Transformers 5 API shape, not model inference."""
from collections import UserDict
from copy import deepcopy
import io
import json
from pathlib import Path
import sys
from types import SimpleNamespace, ModuleType
import pytest
from rich.console import Console
from llmstack.m4 import token_count
from llmstack.m4.common import LocalError
from llmstack.m4.gateway import Engine
from llmstack.managed_state import SessionState
from llmstack.tools.dflash_dashboard import ManagedMonitor
from llmstack.tools.check_bonsai_tokens import check, synthetic_requests
from llmstack.m4.protocol import anthropic_to_openai


class HF5Shape:
    """Default dictionary mimics Transformers 5; token IDs are SYNTHETIC."""
    init_kwargs = {}
    def __init__(self, size=307): self.size=size; self.calls=[]
    def apply_chat_template(self, messages, **kw):
        self.calls.append((deepcopy(messages),deepcopy(kw)))
        ids=list(range(self.size))
        return ids if kw.get('return_dict', True) is False else UserDict(input_ids=ids, attention_mask=[1]*self.size)


def data():
    _, r = synthetic_requests()[1]
    p=anthropic_to_openai(r,alias='bonsai-ternary',api_model='local')
    return {'model_path':'/local/checkpoint','messages':p['messages'],'tools':p['tools'],
            'chat_template_kwargs':{'enable_thinking':False}}


def test_reproduces_original_2_fields_versus_307_tokens():
    tokenizer=HF5Shape()
    encoded=tokenizer.apply_chat_template(data()['messages'],tools=data()['tools'],tokenize=True)
    assert len(encoded)==2 and len(encoded['input_ids'])==307
    assert 19<=len(encoded)+128 and 307>len(encoded)+128
    report,ids=token_count.count_prompt(tokenizer,dict(data(),diagnose_default=True))
    assert report['input_tokens']==307 and report['legacy_len_result']==2
    assert report['default_tokens_equal_explicit'] is True and len(ids)==307
    assert tokenizer.calls[1][1]['return_dict'] is False


@pytest.mark.parametrize('shape', [list(range(307)), tuple(range(307)),
    UserDict(input_ids=list(range(307)),attention_mask=[1]*307),
    {'input_ids':[list(range(307))]},[list(range(307))]])
def test_input_ids_extracts_one_sequence(shape):
    assert len(token_count.input_ids(shape))==307


@pytest.mark.parametrize('shape', [None,{}, {'attention_mask':[1]}, 'tokens',42,True,[],
    [True],[-1],[1.2],['2'], [[1],[2]], [[[1]]], {'input_ids':None}])
def test_invalid_shapes_never_become_counts(shape):
    with pytest.raises(ValueError):token_count.input_ids(shape)


def test_counter_preserves_tools_and_template_options():
    tokenizer=HF5Shape();d=data();d['chat_template_kwargs']['preserve_thinking']=False
    token_count.count_prompt(tokenizer,d)
    args=tokenizer.calls[0][1]
    assert args['tools']==d['tools'] and args['enable_thinking'] is False
    assert args['preserve_thinking'] is False and args['add_generation_prompt'] is True
    assert args['return_dict'] is False and args['truncation'] is False and args['padding'] is False


def test_history_normalization_keeps_original_wire_unchanged():
    _,r=synthetic_requests()[2];p=anthropic_to_openai(r,alias='bonsai-ternary',api_model='local')
    original=deepcopy(p['messages']);out=token_count.normalize_messages(p['messages'])
    assert p['messages']==original
    assert out[1]['tool_calls'][0]['function']['arguments']=={'order_id':'ORD-27A9'}
    assert out[1]['content']==''
    assert out[2]['content']=='{"status":"OK-9X4"}'


@pytest.mark.parametrize('options',[{'tokenize':False},{'enable_thinking':True},{'preserve_thinking':1}])
def test_unsupported_template_options_rejected(options):
    with pytest.raises(ValueError):token_count.count_prompt(HF5Shape(),dict(data(),chat_template_kwargs=options))


def test_unknown_mlx_python_template_is_not_silently_counted_as_jinja():
    tok=HF5Shape();tok.init_kwargs={'chat_template_type':'other'}
    with pytest.raises(ValueError,match='matching counter'):token_count.count_prompt(tok,data())


def test_worker_main_with_transformers5_shaped_module(monkeypatch,capsys):
    mod=ModuleType('transformers'); tok=HF5Shape()
    def load(path,**kw):
        assert path=='/local/checkpoint' and kw=={'local_files_only':True,'trust_remote_code':False}
        return tok
    mod.AutoTokenizer=SimpleNamespace(from_pretrained=load)
    monkeypatch.setitem(sys.modules,'transformers',mod)
    monkeypatch.setattr(sys,'stdin',io.StringIO(json.dumps(data())))
    assert token_count.main()==0
    assert json.loads(capsys.readouterr().out)['input_tokens']==307


def response(model,prompt=307):
    return {'model':model,'choices':[{'message':{'role':'assistant','content':None,'tool_calls':[
     {'id':'synth','type':'function','function':{'name':'lookup_order','arguments':'{"order_id":"ORD-27A9"}'}}]},
     'finish_reason':'tool_calls'}], 'usage':{'prompt_tokens':prompt,'completion_tokens':33}}


def request():
    return dict(anthropic_to_openai(synthetic_requests()[1][1],alias='bonsai-ternary',api_model='bonsai-ternary'),stream=False)


def test_count_fix_allows_valid_tool_response_without_margin_change(configured):
    state=SessionState(configured,'count-pass');cfg=dict(configured,_telemetry=state)
    e=Engine(cfg,'bonsai-ternary','x',counter=lambda p:token_count.count_prompt(HF5Shape(),data())[0]['input_tokens'],
             requester=lambda *a,**k:response(cfg['models']['bonsai-ternary']['api_model']))
    assert cfg['token_margin']==128
    e.generate(request())
    s=state.snapshot()['last_request']
    assert s['status']=='ok' and s['input_tokens_counted']==307 and s['native_prompt_delta']==0
    assert not e.poisoned and cfg['token_margin']==128


def test_real_mismatch_still_fails_and_records_all_counts(configured):
    state=SessionState(configured,'count-fail');cfg=dict(configured,_telemetry=state)
    e=Engine(cfg,'bonsai-ternary','x',counter=lambda p:2,
             requester=lambda *a,**k:response(cfg['models']['bonsai-ternary']['api_model']))
    with pytest.raises(LocalError,match='counted=2, native=307, delta=305, margin=128'):e.generate(request())
    s=state.snapshot()['last_request']
    assert s['input_tokens_counted']==2 and s['native_prompt_delta']==305
    assert s['usage']['prompt_tokens']==307 and s['finish_reason']=='tool_calls'
    assert s['token_margin']==128 and e.poisoned and not e.tool_gate_passed


def test_true_context_overflow_still_rejected_before_inference(configured):
    state=SessionState(configured,'too-large');cfg=dict(configured,_telemetry=state);calls=[]
    e=Engine(cfg,'bonsai-ternary','x',counter=lambda p:4096,requester=lambda *a,**k:calls.append(a))
    with pytest.raises(LocalError,match='Context budget exceeded'):e.generate(request())
    assert calls==[] and state.snapshot()['last_request']['input_tokens_counted']==4096


def test_bonsai_engine_subprocess_uses_template_parameters_and_safe_metadata(configured,monkeypatch):
    e=Engine(configured,'bonsai-ternary','x')
    def run(cmd,**kw):
        assert cmd[0].endswith('/venv-ternary/bin/python') and cmd[1]=='-I'
        d=json.loads(kw['input']);assert d['chat_template_kwargs']=={'enable_thinking':False}
        assert d['tools']==data()['tools']
        return SimpleNamespace(returncode=0,stderr='',stdout=json.dumps({'input_tokens':307,
             'method':'return-dict-false','counter_revision':'2.2-token-count','result_type':'list'}))
    monkeypatch.setattr('llmstack.m4.gateway.subprocess.run',run)
    normalized,_=e.normalize(request())
    assert e.count(normalized)==307 and e.last_count_details['result_type']=='list'


@pytest.mark.parametrize('width,height',[(80,42),(100,44),(160,52)])
def test_dashboard_prioritizes_error_and_token_counts(configured,width,height):
    state=SessionState(configured,'visible-error')
    error='Backend prompt count exceeds tokenizer estimate plus margin: counted=2, native=307, delta=305, margin=128.'
    state.update(phase='failed',last_error=error,generation_state_uncertain=True)
    state.event('request',status='error',error=error,input_tokens_counted=2,token_margin=128,
                usage={'prompt_tokens':307,'completion_tokens':33},finish_reason='tool_calls',
                native_model='/Users/'+'very-long-home-path/'*10,native_identity='match',response_received=True)
    mon=ManagedMonitor(configured['_path']);snap=mon.snapshot()
    f=io.StringIO();Console(file=f,width=width,height=height).print(mon.render(snap,width=width,height=height))
    rendered=f.getvalue()
    assert 'ERROR:' in rendered and 'counted=2' in rendered and 'native=307' in rendered
    assert rendered.index('ERROR:') < rendered.find('Observed native model:') if 'Observed native model:' in rendered else True


def test_read_only_diagnostic_uses_configured_runtime_and_no_generation(configured):
    config_path=Path(configured['_path']);before=config_path.read_bytes();calls=[]
    def run(cmd,**kw):
        calls.append(cmd);d=json.loads(kw['input'])
        assert cmd[0]==configured['models']['bonsai-ternary']['runtime_python'] and cmd[1]=='-I'
        assert d['compare_native'] and d['diagnose_default']
        return SimpleNamespace(returncode=0,stderr='',stdout=json.dumps({'input_tokens':307,
           'native_input_tokens':307,'legacy_len_result':2,'native_tokens_match':True,
           'default_tokens_equal_explicit':True}))
    report=check(configured,runner=run)
    assert report['passed'] and len(calls)==3 and config_path.read_bytes()==before


def test_diagnostic_stops_on_parity_failure(configured):
    def run(*a,**k):return SimpleNamespace(returncode=1,stderr='native mismatch',stdout='{}')
    with pytest.raises(LocalError,match='parity check failed'):check(configured,runner=run)


def test_synthetic_full_startup_gate_counts_all_three_prompts(configured,monkeypatch):
    state=SessionState(configured,'full-counter-gate');cfg=dict(configured,_telemetry=state)
    observed=[]
    def count_subprocess(cmd,**kw):
        d=json.loads(kw['input'])
        size=19 if not d['tools'] else (380 if len(d['messages'])>1 else 307)
        report,_=token_count.count_prompt(HF5Shape(size),d)
        observed.append(report['input_tokens'])
        return SimpleNamespace(returncode=0,stderr='',stdout=json.dumps(report))
    model=cfg['models']['bonsai-ternary']['api_model']
    outputs=[{'model':model,'choices':[{'message':{'role':'assistant','content':'READY'},'finish_reason':'stop'}],
               'usage':{'prompt_tokens':19,'completion_tokens':2}}, response(model),
             {'model':model,'choices':[{'message':{'role':'assistant','content':'OK-9X4'},'finish_reason':'stop'}],
               'usage':{'prompt_tokens':380,'completion_tokens':7}}]
    monkeypatch.setattr('llmstack.m4.gateway.subprocess.run',count_subprocess)
    e=Engine(cfg,'bonsai-ternary','x',requester=lambda *a,**kw:outputs.pop(0))
    assert e.probe()['passed'] is True and e.tool_gate_passed
    assert observed==[19,307,380] and cfg['token_margin']==128
    assert state.snapshot()['last_request']['native_prompt_delta']==0


def test_native_parity_diagnostic_calls_only_tokenizer_and_unbound_method(monkeypatch):
    seen=[]
    class NativeGenerator:
        def __init__(self,*a,**k):raise AssertionError('Must never instantiate a generation worker')
        def _tokenize(self,tok,req,args):
            assert isinstance(self,SimpleNamespace)
            assert req.request_type=='chat' and req.tools==data()['tools']
            assert args.chat_template_kwargs=={'enable_thinking':False}
            seen.append('tokenize')
            return list(range(307)),[],[],'normal'
    tk=ModuleType('mlx_lm.tokenizer_utils');srv=ModuleType('mlx_lm.server')
    def load(path,**kw):
        assert str(path)=='/local/checkpoint'
        assert kw=={'tokenizer_config_extra':{'local_files_only':True,'trust_remote_code':False}}
        seen.append('tokenizer_load');return object()
    tk.load=load;srv.ResponseGenerator=NativeGenerator
    monkeypatch.setitem(sys.modules,'mlx_lm.tokenizer_utils',tk)
    monkeypatch.setitem(sys.modules,'mlx_lm.server',srv)
    monkeypatch.setattr(token_count,'version',lambda name:'0.31.3')
    report=token_count.compare_native_tokens(data(),list(range(307)))
    assert report['native_tokens_match'] is True and seen==['tokenizer_load','tokenize']


def test_native_diagnostic_rejects_unreviewed_mlx_version(monkeypatch):
    monkeypatch.setattr(token_count,'version',lambda name:'0.32.0')
    with pytest.raises(ValueError,match='0.31.3 only'):token_count.compare_native_tokens(data(),[1,2])
