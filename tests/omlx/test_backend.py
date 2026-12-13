"""No real service/model is used: transports and responses are explicit fixtures."""
import copy
import io
import json
from pathlib import Path
import urllib.error
import urllib.request

import pytest

from llmstack.m4.common import LocalError
from llmstack.models.omlx import OMLXBackend
from llmstack.omlx import OMLXClient, inspect_model_assets, validate_model


@pytest.fixture
def model(tmp_path):
    target = tmp_path / 'weights'
    target.mkdir()
    (target / 'config.json').write_text('{"model_type":"fixture"}')
    (target / 'tokenizer.json').write_text('{"model":{"type":"fixture"}}')
    (target / 'tokenizer_config.json').write_text('{"chat_template":"fixture"}')
    return {'type': 'omlx', 'ownership': 'external', 'base_url': 'http://127.0.0.1:8000/v1',
            'api_model': 'fixture-model', 'target': str(target), 'auth': 'none'}


@pytest.fixture
def payload(model):
    return {'model': model['api_model'], 'messages': [{'role': 'user', 'content': 'fixture'}],
            'chat_template_kwargs': {'enable_thinking': False, 'preserve_thinking': False},
            'stream': False, 'max_tokens': 16}


def server_inventory(model):
    return {'models': [{
        'id': model['api_model'], 'model_path': model['target'], 'source_type': 'local',
        'model_type': 'llm', 'engine_type': 'batched', 'distributed': False, 'exposed_profiles': [],
        'settings': {'model_alias': None, 'max_tool_result_tokens': None,
                     'guided_grammar_enabled': False, 'thinking_budget_enabled': False, 'specprefill_enabled': False, 'force_sampling': False,
                     'chat_template_kwargs': None, 'forced_ct_kwargs': None,
                     'enable_thinking': None, 'preserve_thinking': None,
                     'external_engine': None, 'lora_adapter': None},
    }]}


def test_backend_is_external_and_has_no_launch_command(model):
    backend = OMLXBackend('fixture', model)
    assert backend.model_target() == 'fixture-model'
    assert backend.provider_name() == 'omlx'
    assert backend.health_url() == 'http://127.0.0.1:8000/v1/models'
    assert backend.chat_url() == 'http://127.0.0.1:8000/v1/chat/completions'
    with pytest.raises(LocalError, match='externally owned'):
        backend.build_serve_cmd()


@pytest.mark.parametrize('url', [
    'https://127.0.0.1:8000/v1', 'http://192.168.1.2:8000/v1',
    'http://127.0.0.1:8000/v1?token=secret', 'http://127.0.0.1:8000/v1#fragment',
    'http://secret@127.0.0.1:8000/v1', 'http://127.0.0.1:8000/v1/other',
    'http://127.0.0.1:99999/v1', 'http://localhost.example:8000/v1',
    'http://127.0.0.1:8000/\nv1', 'http://127.0.0.1:8000/v1/../v1',
])
def test_only_explicit_loopback_api_endpoint(model, url):
    with pytest.raises(LocalError, match='loopback'):
        validate_model(dict(model, base_url=url))


@pytest.mark.parametrize(('url', 'expected'), [
    ('http://localhost:8000/v1/', 'http://127.0.0.1:8000/v1'),
    ('http://[::1]:8000/v1', 'http://[::1]:8000/v1'),
])
def test_loopback_normalization_does_not_resolve_dns(model, url, expected):
    assert validate_model(dict(model, base_url=url))['base_url'] == expected


@pytest.mark.parametrize('override', [
    {'ownership': 'managed'}, {'api_model': ''}, {'api_model': 'fixture\nmodel'},
    {'target': 'org/model'}, {'tokenizer_path': 'relative/path'},
    {'auth': 'auto'}, {'auth': 'bearer'}, {'auth': 'none', 'api_key_file': '/tmp/key'},
    {'token_count_contract': 'anthropic-count'}, {'api_key': 'unlogged-secret'},
    {'text_only': 'true'}, {'text_only': 1}, {'text_only': None},
])
def test_invalid_contract_is_rejected_without_network(model, override):
    with pytest.raises(LocalError):
        validate_model(dict(model, **override))


def test_metadata_fingerprint_changes_with_template_but_never_reads_weights(model, monkeypatch):
    target = Path(model['target'])
    weights = target / 'model.safetensors'
    weights.write_bytes(b'not a real model')
    original = Path.open
    def guarded(path, *args, **kwargs):
        assert path != weights, 'weight bytes must never be read for preflight'
        return original(path, *args, **kwargs)
    monkeypatch.setattr(Path, 'open', guarded)
    before = inspect_model_assets(model)
    (target / 'chat_template.jinja').write_text('{{ messages }}')
    after = inspect_model_assets(model)
    assert before['asset_fingerprint_sha256'] != after['asset_fingerprint_sha256']
    assert 'model.safetensors' not in after['model_metadata']
    assert 'not attested' in after['verification_scope']


def test_missing_tokenizer_fails_without_download(model):
    (Path(model['target']) / 'tokenizer.json').unlink()
    with pytest.raises(LocalError, match='no tokenizer was downloaded'):
        inspect_model_assets(model)


def test_discovery_and_contract_never_tokenize_or_generate(model):
    calls = []
    def requester(url, payload=None, **kwargs):
        calls.append(url)
        assert payload is None
        if url.endswith('/models'):
            return {'data': [{'id': 'other'}, {'id': model['api_model'], 'max_model_len': 8192}]}
        if url.endswith('/openapi.json'):
            return {'paths': {'/v1/tokenize': {'post': {}}}}
        assert url.endswith('/health')
        return {'status': 'healthy'}
    client = OMLXClient(model, requester=requester)
    assert client.check_model()['id'] == model['api_model']
    assert client.check_contract()['token_count_contract'] == 'tokenize-v1'
    assert client.health()['status'] == 'healthy'
    assert calls == ['http://127.0.0.1:8000/v1/models', 'http://127.0.0.1:8000/openapi.json', 'http://127.0.0.1:8000/health']


@pytest.mark.parametrize('data', [[], [{'id': 'other'}], [{'id': 'fixture-model'}, {'id': 'fixture-model'}]])
def test_discovery_never_substitutes_default_model(model, data):
    client = OMLXClient(model, requester=lambda *a, **k: {'data': data})
    with pytest.raises(LocalError, match='not uniquely advertised'):
        client.check_model()


def test_old_omlx_schema_fails_explicitly(model):
    client = OMLXClient(model, requester=lambda *a, **k: {'paths': {'/v1/messages/count_tokens': {'post': {}}}})
    with pytest.raises(LocalError, match='no approximate fallback'):
        client.check_contract()


@pytest.mark.parametrize('health', [
    {'status': 'healthy'}, {'status': 'loading', 'mcp': None},
    {'status': 'healthy', 'mcp': {}}, {'status': 'healthy', 'mcp': {'tools': []}},
])
def test_server_tools_must_be_explicitly_disabled(model, health):
    client = OMLXClient(model, requester=lambda *a, **k: health)
    with pytest.raises(LocalError):
        client.check_server_tools()


def test_healthy_server_with_no_mcp_manager_is_accepted(model):
    client = OMLXClient(model, requester=lambda *a, **k: {'status': 'healthy', 'mcp': None})
    assert client.check_server_tools() == {'status': 'healthy', 'mcp': None, 'server_tools_disabled': True}


def test_server_settings_attest_paths_and_options_with_read_only_get(model):
    inventory = server_inventory(model)
    calls = []
    def requester(url, payload=None, **kwargs):
        calls.append((url, payload))
        return inventory
    result = OMLXClient(model, requester=requester).check_server_settings()
    assert calls == [('http://127.0.0.1:8000/admin/api/models', None)]
    assert result['model_path'] == str(Path(model['target']).resolve())
    assert result['effective_chat_template_kwargs'] == {'enable_thinking': False, 'preserve_thinking': False}
    assert len(result['settings_fingerprint_sha256']) == 64
    assert result['tool_result_truncation_disabled']
    assert result['distributed'] is False and result['specprefill_enabled'] is False
    assert 'settings' not in result


def test_server_model_alias_requires_unique_administrative_match(model):
    inventory = server_inventory(model)
    inventory['models'][0]['id'] = 'directory-name'
    inventory['models'][0]['settings']['model_alias'] = model['api_model']
    client = OMLXClient(model, requester=lambda *a, **k: inventory)
    assert client.check_server_settings()['model_id'] == 'directory-name'
    inventory['models'].append(copy.deepcopy(inventory['models'][0]))
    with pytest.raises(LocalError, match='uniquely match'):
        client.check_server_settings()


def test_exposed_profiles_cannot_substitute_for_model_id(model):
    inventory = server_inventory(model)
    inventory['models'][0]['id'] = 'directory-name'
    inventory['models'][0]['exposed_profiles'] = [{'id': model['api_model']}]
    with pytest.raises(LocalError, match='exposed profiles are unsupported'):
        OMLXClient(model, requester=lambda *a, **k: inventory).check_server_settings()


@pytest.mark.parametrize('override', [
    {'source_type': 'remote'}, {'source_type': None}, {'model_type': 'vlm'},
    {'engine_type': 'external'}, {'engine_type': None},
])
def test_only_attested_local_text_mlx_engine_is_supported(model, override):
    inventory = server_inventory(model)
    inventory['models'][0].update(override)
    with pytest.raises(LocalError, match='local text model'):
        OMLXClient(model, requester=lambda *a, **k: inventory).check_server_settings()


@pytest.mark.parametrize('source',['local','hf_cache'])
@pytest.mark.parametrize('native_pair',[('llm','batched'),('vlm','vlm')])
def test_text_only_opt_in_attests_actual_native_labels_without_relabeling(model,source,native_pair):
    inventory=server_inventory(model)
    inventory['models'][0].update(source_type=source,model_type=native_pair[0],engine_type=native_pair[1])
    client=OMLXClient(dict(model,text_only=True),requester=lambda *a,**k:inventory)
    evidence=client.check_server_settings()
    assert (evidence['model_type'],evidence['engine_type'])==native_pair
    assert evidence['source_type']==source and evidence['text_only'] is True
    assert evidence['model_path']==evidence['tokenizer_path']==str(Path(model['target']).resolve())
    assert evidence['token_count_contract']=='tokenize-v1' and evidence['tool_result_truncation_disabled']


@pytest.mark.parametrize('opt_in',[None,False])
@pytest.mark.parametrize('native_pair,source',[(('vlm','vlm'),'local'),(('llm','batched'),'hf_cache')])
def test_vlm_or_hf_cache_remain_rejected_without_explicit_opt_in(model,opt_in,native_pair,source):
    inventory=server_inventory(model)
    inventory['models'][0].update(source_type=source,model_type=native_pair[0],engine_type=native_pair[1])
    configured=model if opt_in is None else dict(model,text_only=opt_in)
    with pytest.raises(LocalError,match='explicit text_only=true'):
        OMLXClient(configured,requester=lambda *a,**k:inventory).check_server_settings()


@pytest.mark.parametrize('change',[
    {'engine_type':'external'}, {'engine_type':'distributed'}, {'engine_type':'batched'},
    {'source_type':'remote'}, {'source_type':None}, {'model_type':'llm'},
])
def test_text_only_opt_in_does_not_allow_other_engines_or_sources(model,change):
    inventory=server_inventory(model)
    inventory['models'][0].update(model_type='vlm',engine_type='vlm',source_type='hf_cache')
    inventory['models'][0].update(change)
    with pytest.raises(LocalError,match='supported native engine'):
        OMLXClient(dict(model,text_only=True),requester=lambda *a,**k:inventory).check_server_settings()


@pytest.mark.parametrize('mismatch',['model_path','tokenizer_path'])
def test_text_only_vlm_still_requires_exact_same_model_and_tokenizer(model,tmp_path,mismatch):
    other=tmp_path/'other';other.mkdir()
    inventory=server_inventory(model)
    inventory['models'][0].update(model_type='vlm',engine_type='vlm',source_type='hf_cache')
    configured=dict(model,text_only=True)
    if mismatch=='model_path':inventory['models'][0]['model_path']=str(other)
    else:configured['tokenizer_path']=str(other)
    with pytest.raises(LocalError,match='paths must match'):
        OMLXClient(configured,requester=lambda *a,**k:inventory).check_server_settings()


@pytest.mark.parametrize('text_only',[False,True])
@pytest.mark.parametrize('control',['distributed','specprefill_enabled'])
@pytest.mark.parametrize('value',[True,None,0,'false','missing'])
def test_native_distributed_and_sparse_prefill_must_be_explicitly_disabled(model,text_only,control,value):
    inventory=server_inventory(model)
    if text_only:inventory['models'][0].update(model_type='vlm',engine_type='vlm',source_type='hf_cache')
    client=OMLXClient(dict(model,text_only=text_only),requester=lambda *a,**k:inventory)
    before=client.check_server_settings()
    assert before['distributed'] is False and before['specprefill_enabled'] is False
    target=inventory['models'][0] if control=='distributed' else inventory['models'][0]['settings']
    if value=='missing':target.pop(control)
    else:target[control]=value
    with pytest.raises(LocalError) as caught:client.check_server_settings()
    assert caught.value.status==503


def test_served_model_path_must_match_local_target(model, tmp_path):
    other = tmp_path / 'other-model'
    other.mkdir()
    inventory = server_inventory(model)
    inventory['models'][0]['model_path'] = str(other)
    with pytest.raises(LocalError, match='paths must match'):
        OMLXClient(model, requester=lambda *a, **k: inventory).check_server_settings()


def test_separate_unattested_tokenizer_is_rejected(model, tmp_path):
    tokenizer = tmp_path / 'different-tokenizer'
    tokenizer.mkdir()
    inventory = server_inventory(model)
    with pytest.raises(LocalError, match='paths must match'):
        OMLXClient(dict(model, tokenizer_path=str(tokenizer)), requester=lambda *a, **k: inventory).check_server_settings()


@pytest.mark.parametrize('override', [
    {'max_tool_result_tokens': 1024}, {'max_tool_result_tokens': False},
    {'guided_grammar_enabled': True}, {'guided_grammar_enabled': None},
    {'thinking_budget_enabled': True}, {'external_engine': 'other-engine'},
    {'lora_adapter': '/another/adapter'},
    {'chat_template_kwargs': {'truncate': 2048}},
    {'chat_template_kwargs': {'enable_thinking': 'false'}},
    {'forced_ct_kwargs': ['unknown-option']}, {'forced_ct_kwargs': 'enable_thinking'},
    {'forced_ct_kwargs': ['enable_thinking'], 'enable_thinking': True},
    {'forced_ct_kwargs': ['preserve_thinking'], 'preserve_thinking': True},
    {'forced_ct_kwargs': ['enable_thinking'], 'enable_thinking': None},
    {'enable_thinking': 'false'},
])
@pytest.mark.parametrize('text_only',[False,True])
def test_hidden_prompt_changes_or_unknown_thinking_are_rejected(model, override, text_only):
    inventory = server_inventory(model)
    model=dict(model,text_only=text_only)
    if text_only:inventory['models'][0].update(model_type='vlm',engine_type='vlm',source_type='hf_cache')
    inventory['models'][0]['settings'].update(override)
    with pytest.raises(LocalError):
        OMLXClient(model, requester=lambda *a, **k: inventory).check_server_settings()


def test_incomplete_server_settings_are_not_filled_with_guessed_defaults(model):
    inventory = server_inventory(model)
    del inventory['models'][0]['settings']['max_tool_result_tokens']
    with pytest.raises(LocalError, match='settings are incomplete'):
        OMLXClient(model, requester=lambda *a, **k: inventory).check_server_settings()


@pytest.mark.parametrize('override', [
    {'max_tool_result_tokens': 0},
    {'enable_thinking': True, 'preserve_thinking': True},
    {'chat_template_kwargs': {'enable_thinking': True, 'preserve_thinking': True}},
    {'chat_template_kwargs': {'enable_thinking': False}, 'forced_ct_kwargs': ['enable_thinking']},
    {'enable_thinking': False, 'preserve_thinking': False, 'forced_ct_kwargs': ['enable_thinking', 'preserve_thinking']},
])
def test_request_false_overrides_nonforced_server_defaults(model, override):
    inventory = server_inventory(model)
    inventory['models'][0]['settings'].update(override)
    result = OMLXClient(model, requester=lambda *a, **k: inventory).check_server_settings()
    assert result['effective_chat_template_kwargs'] == {'enable_thinking': False, 'preserve_thinking': False}


def test_server_settings_fingerprint_tracks_changes_without_exposing_values(model):
    inventory = server_inventory(model)
    client = OMLXClient(model, requester=lambda *a, **k: inventory)
    before = client.check_server_settings()
    inventory['models'][0]['settings']['enable_thinking'] = True
    after = client.check_server_settings()
    assert before['settings_fingerprint_sha256'] != after['settings_fingerprint_sha256']
    assert before['effective_chat_template_kwargs'] == after['effective_chat_template_kwargs']


def test_auth_reads_private_key_on_each_request_without_exposing_it(model, tmp_path):
    key = tmp_path / 'api.key'
    key.write_text('first-test-secret\n')
    key.chmod(0o600)
    bearer = dict(model, auth='bearer', api_key_file=str(key))
    seen = []
    def requester(url, payload=None, **kwargs):
        seen.append(kwargs['token'])
        return {'data': [{'id': model['api_model']}]}
    client = OMLXClient(bearer, requester=requester)
    client.check_model()
    key.write_text('second-test-secret\n')
    client.check_model()
    assert seen == ['first-test-secret', 'second-test-secret']
    assert 'second-test-secret' not in json.dumps(client.model)


def test_key_permissions_are_checked_before_http(model, tmp_path):
    key = tmp_path / 'api.key'
    key.write_text('test-secret')
    key.chmod(0o644)
    def requester(*args, **kwargs):
        pytest.fail('HTTP must not occur with a public key file')
    client = OMLXClient(dict(model, auth='bearer', api_key_file=str(key)), requester=requester)
    with pytest.raises(LocalError, match='private file'):
        client.check_model()


def test_key_symlinks_are_rejected(model, tmp_path):
    key = tmp_path / 'api.key'
    key.write_text('test-secret')
    key.chmod(0o600)
    link = tmp_path / 'linked.key'
    link.symlink_to(key)
    client = OMLXClient(dict(model, auth='bearer', api_key_file=str(link)), requester=lambda *a, **k: {})
    with pytest.raises(LocalError, match='Cannot read'):
        client.check_model()


def test_error_diagnostics_do_not_echo_transport_secrets(model, tmp_path):
    key = tmp_path / 'api.key'
    key.write_text('sensitive-test-secret')
    key.chmod(0o600)
    def requester(*args, **kwargs):
        raise LocalError('server echoed ' + kwargs['token'], 401)
    client = OMLXClient(dict(model, auth='bearer', api_key_file=str(key)), requester=requester)
    with pytest.raises(LocalError) as error:
        client.check_model()
    assert error.value.status == 401
    assert 'sensitive-test-secret' not in str(error.value)


def test_default_transport_disables_proxy_and_redirects(model, monkeypatch):
    observed = {}
    class Opener:
        def open(self, request, timeout):
            observed['request'] = request
            raise urllib.error.HTTPError(request.full_url, 401, 'error', {}, io.BytesIO(b'echoed-sensitive-test-secret'))
    def build_opener(*handlers):
        observed['handlers'] = handlers
        return Opener()
    monkeypatch.setattr(urllib.request, 'build_opener', build_opener)
    with pytest.raises(LocalError) as error:
        OMLXClient(model).check_model()
    assert 'sensitive-test-secret' not in str(error.value)
    assert observed['handlers'][0].proxies == {}
    with pytest.raises(LocalError, match='redirects are refused'):
        observed['handlers'][1].redirect_request(None, None, 302, '', {}, 'https://example.invalid')


@pytest.mark.parametrize('text_only',[False,True])
def test_native_tokenize_uses_same_template_and_tools_without_sampler_overrides(model, payload, text_only):
    model=dict(model,text_only=text_only)
    calls = []
    payload = dict(payload, tools=[{'type': 'function', 'function': {'name': 'fixture_tool'}}], tool_choice='required')
    before = copy.deepcopy(payload)
    def requester(url, data=None, **kwargs):
        calls.append((url, data))
        if url.endswith('/tokenize'):
            return {'count': 3, 'tokens': [10, 20, 30], 'max_model_len': 8192}
        return {'model': model['api_model'], 'choices': [{'message': {'content': 'fixture'}}]}
    client = OMLXClient(model, requester=requester)
    count = client.count_tokens(payload)
    client.chat(payload)
    assert count['input_tokens'] == 3 and count['max_model_len'] == 8192
    assert count['method'] == 'omlx-native-tokenize-v1'
    assert len(count['token_ids_sha256']) == 64
    assert set(calls[0][1]) == {'model', 'messages', 'tools', 'chat_template_kwargs'}
    for field in ('model', 'messages', 'tools', 'chat_template_kwargs'):
        assert calls[0][1][field] == calls[1][1][field]
    assert 'tool_choice' not in calls[1][1]
    assert payload == before


@pytest.mark.parametrize('response', [
    {'count': True, 'tokens': [1], 'max_model_len': 8192},
    {'count': 2, 'tokens': [1], 'max_model_len': 8192},
    {'count': 1, 'tokens': [True], 'max_model_len': 8192},
    {'count': 1, 'tokens': [1], 'max_model_len': None},
    {'count': 1, 'tokens': [1], 'max_model_len': False},
    {'count': 0, 'tokens': [], 'max_model_len': 8192},
    {'count': 1, 'tokens': [1], 'max_model_len': 8192, 'model': 'other'},
])
def test_invalid_native_token_counts_are_not_accepted(model, payload, response):
    with pytest.raises(LocalError):
        OMLXClient(model, requester=lambda *a, **k: response).count_tokens(payload)


def test_no_approximate_count_fallback_or_generation_on_missing_endpoint(model, payload):
    calls = []
    def requester(url, *args, **kwargs):
        calls.append(url)
        raise LocalError('missing endpoint', 404)
    with pytest.raises(LocalError, match='generation was not submitted'):
        OMLXClient(model, requester=requester).count_tokens(payload)
    assert calls == ['http://127.0.0.1:8000/v1/tokenize']


@pytest.mark.parametrize('response', [{'model': 'other'}, {}])
def test_chat_response_requires_exact_model_identity(model, payload, response):
    with pytest.raises(LocalError, match='response.model'):
        OMLXClient(model, requester=lambda *a, **k: response).chat(payload)


@pytest.mark.parametrize('overrides', [
    {'model': 'other'}, {'stream': True}, {'reasoning_effort': 'none'},
    {'response_format': {'type': 'json_object'}},
    {'chat_template_kwargs': {'enable_thinking': False}},
    {'chat_template_kwargs': {'enable_thinking': True, 'preserve_thinking': False}},
    {'chat_template_kwargs': {'enable_thinking': False, 'preserve_thinking': False, 'truncate': True}},
    {'tool_choice': 'none', 'tools': [{'type': 'function', 'function': {'name': 'fixture'}}]},
])
def test_unsupported_request_semantics_fail_before_transport(model, payload, overrides):
    def requester(*args, **kwargs):
        pytest.fail('invalid contract must not reach HTTP')
    client = OMLXClient(model, requester=requester)
    with pytest.raises(LocalError):
        client.count_tokens(dict(payload, **overrides))
    with pytest.raises(LocalError):
        client.chat(dict(payload, **overrides))


@pytest.mark.parametrize('content',[
    [{'type':'image_url','image_url':{'url':'data:image/png;base64,fixture'}}],
    [{'type':'input_audio','input_audio':{'data':'fixture','format':'wav'}}],
    [{'type':'document','source':{'type':'base64','data':'fixture'}}],
    [{'type':'text','text':'Structured parts are outside the contract'}],
])
def test_text_only_rich_content_is_rejected_before_count_or_chat(model,payload,content):
    calls=[]
    client=OMLXClient(dict(model,text_only=True),requester=lambda *a,**k:calls.append(a))
    payload['messages'][0]['content']=content
    for operation in (client.count_tokens,client.chat):
        with pytest.raises(LocalError,match='text_only messages'):operation(payload)
    assert calls==[]


@pytest.mark.parametrize('field',['images','audio','documents','video'])
@pytest.mark.parametrize('location',['payload','message'])
def test_text_only_side_channel_media_fields_are_rejected(model,payload,field,location):
    calls=[]
    client=OMLXClient(dict(model,text_only=True),requester=lambda *a,**k:calls.append(a))
    target=payload if location=='payload' else payload['messages'][0]
    target[field]=['fixture']
    for operation in (client.count_tokens,client.chat):
        with pytest.raises(LocalError,match='text_only'):operation(payload)
    assert calls==[]


def test_text_only_tool_history_keeps_null_assistant_content_and_exact_tool_result(model,payload):
    calls=[]
    def requester(url,body=None,**kwargs):
        calls.append(copy.deepcopy(body))
        if url.endswith('/tokenize'):return {'count':2,'tokens':[1,2],'max_model_len':32768}
        return {'model':model['api_model'],'choices':[]}
    payload['messages'] += [
        {'role':'assistant','content':None,'tool_calls':[{'id':'call-1','type':'function',
            'function':{'name':'Read','arguments':'{"file_path":"main.js"}'}}]},
        {'role':'tool','tool_call_id':'call-1','content':'const score = 0;'}]
    client=OMLXClient(dict(model,text_only=True),requester=requester)
    client.count_tokens(payload);client.chat(payload)
    assert calls[0]['messages']==calls[1]['messages']==payload['messages']


# ---- oMLX keepalive error bodies (HTTP 200 whose body is an error object) -----------------------------------------------

def keepalive_error(code, message="Model output contains an unrecoverable tool call. Previously delivered tool calls must not be executed again on retry."):
    return {'error': {'message': message, 'type': 'server_error', 'param': None, 'code': code}}


@pytest.mark.parametrize('code', ['invalid_tool_call', 'incomplete_tool_call'])
def test_a_tool_call_error_body_is_a_completed_rejection_not_a_model_mismatch(model, payload, code):
    from llmstack.m4.common import CompletedRejection
    with pytest.raises(CompletedRejection, match=code) as info:
        OMLXClient(model, requester=lambda *a, **k: keepalive_error(code)).chat(payload)
    assert info.value.status == 502 and 'response.model' not in str(info.value)


@pytest.mark.parametrize('body', [keepalive_error('some_other_code', 'prefill memory exceeded'),
                                  {'error': {'message': 'boom', 'type': 'server_error'}}])
def test_any_other_error_body_keeps_its_message_and_stays_an_unclassified_failure(model, payload, body):
    from llmstack.m4.common import CompletedRejection
    with pytest.raises(LocalError) as info:
        OMLXClient(model, requester=lambda *a, **k: body).chat(payload)
    assert not isinstance(info.value, CompletedRejection) and info.value.status == 502
    assert body['error']['message'] in str(info.value) and 'response.model' not in str(info.value)


def test_an_error_object_next_to_choices_is_not_mistaken_for_a_rejection(model, payload):
    mixed = {'model': 'fixture-model', 'choices': [], 'error': {'code': 'invalid_tool_call', 'message': 'x'}}
    assert OMLXClient(model, requester=lambda *a, **k: mixed).chat(payload) == mixed
