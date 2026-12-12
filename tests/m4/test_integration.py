"""Model-free integration tests. All inference answers below are synthetic fixtures."""
import copy
import contextlib
import json
from pathlib import Path
import socket
import subprocess
import sys
import threading
import time
from types import SimpleNamespace
import urllib.error
import urllib.request
import pytest
from llmstack.m4.common import LocalError, loopback_url, request_json
from llmstack.m4.settings import create_config, load_config, get_key
from llmstack.m4.gateway import Engine, build_server
from llmstack.m4.protocol import anthropic_to_openai, openai_to_anthropic, sse_events
from llmstack.m4.token_count import normalize_messages
from llmstack.m4.evals import verify_candidate, tree_hashes, protected, pytest_command
from llmstack.models.registry import build_backend


def answer(text='READY', *, calls=None, finish='stop', prompt=50):
    msg = {'role': 'assistant', 'content': text}
    if calls:
        msg['tool_calls'] = calls
    return {'choices': [{'message': msg, 'finish_reason': finish}],
            'usage': {'prompt_tokens': prompt, 'completion_tokens': 8}}


def toolcall(name='lookup_order', args=None, ident='call_1'):
    return {'id': ident, 'type': 'function', 'function': {'name': name, 'arguments': json.dumps(args or {'order_id': 'ORD-27A9'})}}


@pytest.fixture
def cfg(tmp_path):
    path = tmp_path/'llmstack_config.json'
    create_config(path, tmp_path/'lab', Path('/opt/homebrew/bin/llama-server'))
    config = json.loads(path.read_text())
    config['session']['state_dir'] = str(tmp_path/'state')
    config['gateway_port'] = 19090
    path.write_text(json.dumps(config))
    return load_config(path)


def payload(name='bonsai-ternary'):
    return {'model': name, 'messages': [{'role': 'user', 'content': 'Hi'}], 'max_tokens': 64}


def test_only_two_profiles(cfg):
    assert {'bonsai-ternary', 'qwen38-iq2s', 'dflash-qwen35b-moe'} <= set(cfg['models'])
    assert len(cfg['models']) == 9
    assert cfg['models']['bonsai-ternary']['api_model'].endswith('/models/bonsai-ternary')
    assert cfg['context_tokens'] == 4096


@pytest.mark.parametrize('name', ['bonsai-ternary', 'qwen38-iq2s'])
def test_native_commands(cfg, name):
    cmd = build_backend(name, cfg['models'][name]).build_serve_cmd()
    assert cmd[cmd.index('--port')+1] == '8787'
    assert '--host' in cmd and '127.0.0.1' in cmd
    assert not any('sysctl' in s or 'draft' in s for s in cmd)
    if name == 'bonsai-ternary':
        assert cmd[0].endswith('venv-ternary/bin/python')
        assert cmd[cmd.index('--prefill-step-size')+1] == '128'
        assert '--kv-bits' not in cmd and '--cache-ram' not in cmd
    else:
        assert cmd[cmd.index('--alias')+1] == name
        assert cmd[cmd.index('--cache-ram')+1] == '256'
        assert cmd[cmd.index('-c')+1] == '4096'


def test_config_does_not_overwrite(tmp_path):
    p = tmp_path/'llmstack_config.json'
    create_config(p, tmp_path, tmp_path/'llama')
    with pytest.raises(FileExistsError):
        create_config(p, tmp_path, tmp_path/'llama')


@pytest.mark.parametrize('key,value', [('context_tokens',32768), ('output_tokens',-1),('token_margin',0),('gateway_port',80)])
def test_config_invalid(cfg, key, value):
    p=Path(cfg['_path']); raw=json.loads(p.read_text());(raw if key=='gateway_port' else raw['session'])[key]=value;p.write_text(json.dumps(raw))
    with pytest.raises(LocalError): load_config(p)


def test_key_permissions_and_idempotence(cfg):
    key=get_key(cfg,create=True)
    assert key==get_key(cfg)
    p=Path(cfg['state_dir'])/'gateway.key'
    assert p.stat().st_mode & 0o777 == 0o600
    p.chmod(0o644)
    with pytest.raises(LocalError): get_key(cfg)


@pytest.mark.parametrize('url',['https://127.0.0.1:5','http://api.anthropic.com','http://evil@127.0.0.1:4','file:///tmp/x','http://127.0.0.1:3?url=x'])
def test_loopback_boundary(url):
    with pytest.raises(LocalError): loopback_url(url)


def test_text_translation():
    p=payload();p['system']=[{'type':'text','text':'Rules','cache_control':{'type':'ephemeral'}}]
    out=anthropic_to_openai(p,alias='bonsai-ternary',api_model='/local/model')
    assert out['model']=='/local/model' and out['messages'][0]['content']=='Rules'
    assert out['messages'][1]['content']=='Hi'


@pytest.mark.parametrize('extra', [
    {'thinking':{'type':'enabled','budget_tokens':200}},
    {'thinking':{'type':'adaptive'}},
    {'context_management':{'edits':[{}]}},
    {'output_config':{'format':{'type':'json_schema'}}},
    {'tools':[{'type':'web_search_20250305','name':'web_search'}]},
    {'messages':[{'role':'user','content':[{'type':'image','source':{}}]}]},
    {'model':'claude-cloud'},
])
def test_unsupported_semantics_refused(extra):
    p=payload();p.update(extra)
    with pytest.raises(LocalError): anthropic_to_openai(p,alias='bonsai-ternary',api_model='/local')


def test_tool_roundtrip_translation():
    request=payload()
    request['messages']=[{'role':'user','content':'Lookup'},
       {'role':'assistant','content':[{'type':'tool_use','id':'t1','name':'lookup_order','input':{'order_id':'ORD-27A9'}}]},
       {'role':'user','content':[{'type':'tool_result','tool_use_id':'t1','content':'OK-9X4'},{'type':'text','text':'Use this'}]}]
    out=anthropic_to_openai(request,alias='bonsai-ternary',api_model='/local')
    assert [x['role'] for x in out['messages']]==['user','assistant','tool','user']
    assert out['messages'][2]['tool_call_id']=='t1'
    tokenized=normalize_messages(copy.deepcopy(out['messages']))
    assert tokenized[1]['content']==''
    assert tokenized[1]['tool_calls'][0]['function']['arguments']=={'order_id':'ORD-27A9'}
    assert isinstance(out['messages'][1]['tool_calls'][0]['function']['arguments'],str)


def test_unknown_tool_result_rejected():
    p=payload();p['messages'][0]['content']=[{'type':'tool_result','tool_use_id':'bad','content':'OK'}]
    with pytest.raises(LocalError): anthropic_to_openai(p,alias='bonsai-ternary',api_model='/local')


def test_native_tool_response_and_sse():
    out=openai_to_anthropic(answer(None,calls=[toolcall()],finish='tool_calls'),alias='bonsai-ternary',allowed_tools={'lookup_order'})
    assert out['stop_reason']=='tool_use'
    assert out['content'][0]['input']=={'order_id':'ORD-27A9'}
    ev=list(sse_events(out))
    assert [x[0] for x in ev]==['message_start','content_block_start','content_block_delta','content_block_stop','message_delta','message_stop']
    assert ev[2][1]['delta']['type']=='input_json_delta'


@pytest.mark.parametrize('response',[
    answer(None,calls=[toolcall('unadvertised')],finish='tool_calls'),
    answer(None,calls=[toolcall()],finish='length'),
    answer('',finish='stop'),
    answer('hi',finish=None),
    {'choices':[]},
    {'choices':[{'message':{'content':'hi'},'finish_reason':'stop'}]},
])
def test_malformed_backend_refused(response):
    with pytest.raises(LocalError): openai_to_anthropic(response,alias='bonsai-ternary',allowed_tools={'lookup_order'})


def test_no_text_tool_repair():
    r=openai_to_anthropic(answer('<tool_call>{"name":"lookup_order"}</tool_call>'),alias='x',allowed_tools={'lookup_order'})
    assert r['content'][0]['type']=='text' and r['stop_reason']=='end_turn'


def test_truncation_preserved():
    r=openai_to_anthropic(answer('half a reply',finish='length'),alias='x',allowed_tools=set())
    assert r['stop_reason']=='max_tokens'


def test_unexpected_reasoning():
    r=answer();r['choices'][0]['message']['reasoning_content']='reasoning'
    with pytest.raises(LocalError): openai_to_anthropic(r,alias='x',allowed_tools=set())


def test_budget_blocks_before_inference(cfg):
    called=[]
    engine=Engine(cfg,'bonsai-ternary','a'*64,counter=lambda p:4000,requester=lambda *a,**k:called.append(a))
    with pytest.raises(LocalError) as e: engine.generate(payload())
    assert e.value.status==400 and not called and not engine.poisoned


def test_output_cap_logged_not_context_increase(cfg):
    calls=[]
    def request(url,p,**kwargs): calls.append(p);return answer()
    e=Engine(cfg,'bonsai-ternary','a'*64,counter=lambda p:50,requester=request)
    p=payload();p['max_tokens']=12000;e.generate(p)
    assert calls[0]['max_tokens']==1024
    assert calls[0]['model']==cfg['models']['bonsai-ternary']['target']
    assert json.loads(e.log.read_text().splitlines()[-1])['requested_output_tokens']==12000


def test_timeout_poisons_no_retry(cfg):
    calls=[]
    def fail(*a,**k): calls.append(a);raise LocalError('timeout',502)
    e=Engine(cfg,'bonsai-ternary','a'*64,counter=lambda p:50,requester=fail)
    with pytest.raises(LocalError): e.generate(payload())
    with pytest.raises(LocalError): e.generate(payload())
    assert len(calls)==1 and e.poisoned


def test_busy_rejected(cfg):
    e=Engine(cfg,'bonsai-ternary','a'*64,counter=lambda p:50)
    e.lock.acquire()
    try:
        with pytest.raises(LocalError) as err:e.generate(payload())
        assert err.value.status==429
    finally:e.lock.release()


def test_count_mismatch_stops_session(cfg):
    e=Engine(cfg,'bonsai-ternary','a'*64,counter=lambda p:20,requester=lambda *a,**k:answer(prompt=900))
    with pytest.raises(LocalError):e.generate(payload())
    assert e.poisoned


def test_post_validated_tool_selection_on_mlx(cfg):
    sent=[]
    def req(url,body,**kw): sent.append(body);return answer('not a tool')
    e=Engine(cfg,'bonsai-ternary','a'*64,counter=lambda p:50,requester=req)
    p=payload();p['tool_choice']='required'
    with pytest.raises(LocalError) as err:e.generate(p)
    assert err.value.status==422
    assert 'tool_choice' not in sent[0]


def test_probe_has_no_real_tool_execution(cfg):
    answers=[answer(),answer(None,calls=[toolcall()],finish='tool_calls'),answer('OK-9X4')]
    e=Engine(cfg,'bonsai-ternary','a'*64,counter=lambda p:50,requester=lambda *a,**k:answers.pop(0))
    result=e.probe()
    assert result['passed'] and not result['external_tools_executed'] and e.tool_gate_passed



@pytest.mark.parametrize('output_limit', [64, 192, 512, 1024, 4096])
def test_probe_tool_output_allowance_respects_session_limit(cfg, output_limit):
    cfg['output_tokens'] = output_limit
    sent = []
    answers = [answer(), answer(None, calls=[toolcall()], finish='tool_calls'), answer('OK-9X4')]
    def requester(url, body, **kw):
        sent.append(copy.deepcopy(body))
        return answers.pop(0)
    e = Engine(cfg, 'bonsai-ternary', 'a'*64, counter=lambda p:50, requester=requester)
    result = e.probe()
    assert result['passed'] and e.tool_gate_passed
    assert not result['external_tools_executed']
    assert [body['max_tokens'] for body in sent] == [64, min(1024, output_limit), 64]
    assert sent[1]['tools'][0]['function']['name'] == 'lookup_order'
    assert sent[2]['messages'][-2]['content'] == '{"status":"OK-9X4"}'
    assert not answers


@pytest.mark.parametrize('failure', ['truncated', 'wrong-name', 'wrong-arguments', 'duplicate', 'wrong-result'])
def test_larger_probe_does_not_relax_contract_or_retry(cfg, failure):
    cfg['output_tokens'] = 4096
    selected = answer(None, calls=[toolcall()], finish='tool_calls')
    last = answer('OK-9X4')
    if failure == 'truncated':
        selected = answer('<tool_call><function=lookup_order>', finish='length')
    elif failure == 'wrong-name':
        selected = answer(None, calls=[toolcall(name='other_tool')], finish='tool_calls')
    elif failure == 'wrong-arguments':
        selected = answer(None, calls=[toolcall(args={'order_id':'WRONG'})], finish='tool_calls')
    elif failure == 'duplicate':
        selected = answer(None, calls=[toolcall(), toolcall(ident='call_2')], finish='tool_calls')
    else:
        last = answer('WRONG-RESULT')
    answers = [answer(), selected, last]
    sent = []
    def requester(url, body, **kw):
        sent.append(copy.deepcopy(body))
        return answers.pop(0)
    e = Engine(cfg, 'bonsai-ternary', 'a'*64, counter=lambda p:50, requester=requester)
    with pytest.raises(LocalError):
        e.probe()
    assert not e.tool_gate_passed and not e.direct_text_gate_passed
    assert len(sent) == (3 if failure == 'wrong-result' else 2)
    assert sent[1]['max_tokens'] == 1024
    assert not (Path(cfg['state_dir'])/'tool-gates.jsonl').exists()


def test_failed_probe_no_gate(cfg):
    e=Engine(cfg,'bonsai-ternary','a'*64,counter=lambda p:50,requester=lambda *a,**k:answer('No'))
    with pytest.raises(LocalError):e.probe()
    assert not e.tool_gate_passed


@contextlib.contextmanager
def running_http(cfg):
    cfg['gateway_port']=0
    engine=Engine(cfg,'bonsai-ternary','a'*64,counter=lambda p:50,requester=lambda *a,**k:answer())
    srv=build_server(engine);thread=threading.Thread(target=srv.serve_forever,daemon=True);thread.start()
    try:yield engine,f'http://127.0.0.1:{srv.server_port}'
    finally:srv.shutdown();srv.server_close();thread.join(timeout=2)


import contextlib

def test_http_auth_and_loopback(cfg):
    with running_http(cfg) as (engine,url):
        with pytest.raises(LocalError) as err:request_json(url+'/status')
        assert err.value.status==401
        assert request_json(url+'/status',token='a'*64)['model']=='bonsai-ternary'
        assert request_json(url+'/v1/models',token='a'*64)['data']==[{'id':'bonsai-ternary','object':'model'}]


def test_http_message_and_count(cfg):
    with running_http(cfg) as (engine,url):
        assert request_json(url+'/v1/messages/count_tokens',payload(),token='a'*64)=={'input_tokens':50}
        r=request_json(url+'/v1/messages',payload(),token='a'*64)
        assert r['content']==[{'type':'text','text':'READY'}]
        assert r['stop_reason']=='end_turn'


def test_http_sse(cfg):
    with running_http(cfg) as (engine,url):
        body=payload();body['stream']=True
        req=urllib.request.Request(url+'/v1/messages',data=json.dumps(body).encode(),headers={'Authorization':'Bearer '+'a'*64,'Content-Type':'application/json'})
        with urllib.request.urlopen(req,timeout=10) as response:
            text=response.read().decode()
        assert 'event: ping' in text and 'event: message_start' in text and 'event: message_stop' in text
        assert 'text_delta' in text and 'READY' in text


def test_http_host_and_origin_protection(cfg):
    with running_http(cfg) as (_,url):
        for headers in ({'Host':'evil.invalid'},{'Origin':'https://evil.invalid'}):
            req=urllib.request.Request(url+'/status',headers={'Authorization':'Bearer '+'a'*64,**headers})
            with pytest.raises(urllib.error.HTTPError) as err:urllib.request.urlopen(req,timeout=10)
            assert err.value.code==403


@pytest.mark.parametrize('field,value', [('model','other'), ('stream',True),('n',2),('max_tokens',-1),('response_format',{'type':'json_object'})])
def test_gateway_unaccepted_requests(cfg,field,value):
    e=Engine(cfg,'bonsai-ternary','a'*64,counter=lambda p:50)
    p=payload();p[field]=value
    with pytest.raises(LocalError):e.normalize(p)


@pytest.mark.parametrize('name',['tests/test_x.py','test_x.py','conftest.py','src/conftest.py','pyproject.toml','.env','data.json','x.so','tests/helper.py'])
def test_protected_paths(name):assert protected(name)


@pytest.mark.parametrize('name',['src/app.py','module.py','AGENT_FINAL_ANSWER.md'])
def test_candidate_paths(name):assert not protected(name)


def test_verifier_accepts_only_source_changes(tmp_path):
    import shutil
    work=tmp_path/'work';work.mkdir();(work/'app.py').write_text('x=1\n');(work/'test_app.py').write_text('assert True\n')
    before=tree_hashes(work);ver=tmp_path/'ver';shutil.copytree(work,ver)
    (work/'app.py').write_text('x=2\n')
    assert verify_candidate(before,work,ver)==['app.py']
    assert (ver/'app.py').read_text()=='x=2\n'
    (work/'test_app.py').write_text('assert False\n')
    with pytest.raises(LocalError):verify_candidate(before,work,ver)
    assert (ver/'test_app.py').read_text()=='assert True\n'


def test_verifier_refuses_symlink(tmp_path):
    work=tmp_path/'work';work.mkdir();(work/'bad.py').symlink_to('/etc/passwd')
    with pytest.raises(LocalError):tree_hashes(work)


def test_pytest_command_uses_same_args_no_uv_network():
    problem=SimpleNamespace(verify_command=('uv','run','pytest','tests'))
    assert pytest_command(problem)==[sys.executable,'-m','pytest','tests']
    with pytest.raises(LocalError):pytest_command(SimpleNamespace(verify_command=('bash','-c','evil')))


def test_claude_command_restricts_tools(cfg,monkeypatch):
    import llmstack.m4.claude as module
    monkeypatch.setattr(module.shutil,'which',lambda _: '/opt/bin/claude')
    cmd=module.claude_command(cfg,'bonsai-ternary',headless=True,prompt='Fix')
    assert '--safe-mode' in cmd and '--restricted' in cmd and '--bare' not in cmd
    assert '--dangerously-skip-permissions' not in cmd
    assert cmd[cmd.index('--tools')+1]=='Read,Edit,Write,Glob'
    assert cmd[cmd.index('--max-turns')+1]=='12'
    assert cmd[cmd.index('--permission-mode')+1]=='acceptEdits'
    assert cmd[cmd.index('--mcp-config')+1]=='{"mcpServers":{}}'


def test_claude_environment_no_cloud_fallback(cfg,monkeypatch):
    from llmstack.m4.claude import claude_env
    get_key(cfg,create=True)
    monkeypatch.setenv('ANTHROPIC_API_KEY','remote-secret')
    monkeypatch.setenv('ANTHROPIC_BASE_URL','https://api.anthropic.com')
    monkeypatch.setenv('CLAUDE_CODE_USE_BEDROCK','1')
    monkeypatch.setenv('HTTPS_PROXY','https://proxy.invalid')
    env=claude_env(cfg,'bonsai-ternary')
    assert 'ANTHROPIC_API_KEY' not in env and 'CLAUDE_CODE_USE_BEDROCK' not in env and 'HTTPS_PROXY' not in env
    for field in ['ANTHROPIC_MODEL','ANTHROPIC_DEFAULT_SONNET_MODEL','ANTHROPIC_DEFAULT_OPUS_MODEL','ANTHROPIC_DEFAULT_HAIKU_MODEL','ANTHROPIC_DEFAULT_FABLE_MODEL']:
        assert env[field]=='bonsai-ternary'
    assert env['ANTHROPIC_BASE_URL'].startswith('http://127.0.0.1:')
    assert env['CLAUDE_CONFIG_DIR'].endswith('claude-isolated')


def test_cli_dispatch_does_not_load_legacy_config(monkeypatch):
    from llmstack import cli
    monkeypatch.setattr(cli,'load_config',lambda:pytest.fail('legacy config loaded'))
    assert cli.main(['m4','--help']) == 0


def test_fetch_requires_exact_reviewed_remote(cfg):
    from llmstack.m4.evals import fetch_suite
    cfg['eval_remote']='https://evil.invalid/repo'
    with pytest.raises(LocalError):fetch_suite(cfg)


def test_native_count_missing_tools_is_refused(cfg):
    def req(url,body,**kw):
        if url.endswith('input_tokens'):raise LocalError('not found',404)
        return {'prompt':'tool declarations missing'}
    engine=Engine(cfg,'qwen38-iq2s','a'*64,requester=req)
    p=payload('qwen38-iq2s');p['tools']=[{'type':'function','function':{'name':'lookup_order'}}]
    with pytest.raises(LocalError):engine.count(p)


def test_native_count_endpoint(cfg):
    engine=Engine(cfg,'qwen38-iq2s','a'*64,requester=lambda *a,**k:{'input_tokens':75})
    assert engine.count(payload('qwen38-iq2s'))==75


def test_native_count_template_fallback(cfg):
    seen=[]
    def req(url,body,**kw):
        seen.append(url)
        if url.endswith('input_tokens'):raise LocalError('not found',404)
        if url.endswith('apply-template'):return {'prompt':'lookup_order example'}
        return {'tokens':list(range(50))}
    engine=Engine(cfg,'qwen38-iq2s','a'*64,requester=req)
    assert engine.count(payload('qwen38-iq2s'))==50 and len(seen)==3


def test_status_not_automatically_tool_ready(cfg):
    e=Engine(cfg,'bonsai-ternary','a'*64,counter=lambda p:50)
    assert not e.status()['tool_gate_passed']

@pytest.mark.parametrize('extra',[
    {'messages':[{'role':'user','content':[None]}]},
    {'tools':['not-an-object']},
    {'output_config':'wrong-type'},
    {'tools':[{'name':'x','input_schema':{}},{'name':'x','input_schema':{}}]},
])
def test_malformed_shapes_rejected_before_inference(extra):
    p=payload();p.update(extra)
    with pytest.raises(LocalError): anthropic_to_openai(p,alias='bonsai-ternary',api_model='/local')

@pytest.mark.parametrize('name',['.claude/helpers.py','src/.hidden/runner.py','other/AGENT_FINAL_ANSWER.md'])
def test_hidden_or_nested_non_source_changes_protected(name):
    assert protected(name)
