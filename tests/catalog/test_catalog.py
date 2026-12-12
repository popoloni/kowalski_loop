import copy,json,os
from pathlib import Path
import pytest

from llmstack.managed_config import default_config,write_config,load_config,restore_official_models
from llmstack.models.official_catalog import OFFICIAL_LIBRARY_MODELS
from llmstack.workflows.native import resolve_cached_ref
from llmstack.m4.common import LocalError

ALIASES=[
'dflash-qwen27b-dense','dflash-ornith35b-moe','dflash-qwen35b-moe',
'dflash-gemma4-12b','mlx-gemma4-12b','mlx-ornith35b','turboquant-qwen35b-moe'
]

def test_verified_catalog_aliases_and_qwen35():
    assert list(OFFICIAL_LIBRARY_MODELS)==ALIASES
    q=OFFICIAL_LIBRARY_MODELS['dflash-qwen35b-moe']
    assert q['target']=='mlx-community/Qwen3.6-35B-A3B-4bit'
    assert q['draft']=='z-lab/Qwen3.6-35B-A3B-DFlash'
    assert q['type']=='dflash' and q['ram_required_gb']==56
    assert not any('empero' in json.dumps(v).lower() for v in OFFICIAL_LIBRARY_MODELS.values())

def test_default_registry_contains_official_plus_16gb(tmp_path):
    raw=default_config(str(tmp_path/'lab'),'/opt/homebrew/bin/llama-server')
    assert list(raw['models'])==ALIASES+['bonsai-ternary','qwen38-iq2s']

def test_restore_preserves_existing_models_and_settings(tmp_path):
    lab=tmp_path/'lab';(lab/'models/bonsai-ternary').mkdir(parents=True);(lab/'models/qwen38-iq2s').mkdir(parents=True)
    (lab/'venv-ternary/bin').mkdir(parents=True);(lab/'venv-ternary/bin/python').write_text('')
    (lab/'models/qwen38-iq2s/Qwen3.8-27B-UD-IQ2_S.gguf').write_text('x')
    p=tmp_path/'llmstack_config.json'
    raw=default_config(str(lab),str(tmp_path/'llama-server'))
    raw['models']={k:v for k,v in raw['models'].items() if k in ('bonsai-ternary','qwen38-iq2s')}
    raw['resources']={'enabled':True,'target_ram_gib':64,'os_reserve_gib':8,'native_limit_gib':50,'mlx_memory_gib':46,'mlx_cache_mib':512,'poll_seconds':.25,'max_swap_growth_gib':1,'min_host_available_gib':4}
    raw['headroom']={'enabled':True,'executable':str(tmp_path/'headroom'),'port':8789,'guard_port':8788,'code_aware':True}
    raw['workflow']={'startup':'serve','task_timeout_seconds':900,'allow_agent_edits':False,'allow_verification_code':False,'workspace_approved':False,'stop_server_on_complete':False}
    write_config(p,raw)
    before=json.loads(p.read_text());report=restore_official_models(p,apply=True);after=json.loads(p.read_text())
    assert report['added']==ALIASES and not report['conflicts']
    assert after['active_model']==before['active_model']=='bonsai-ternary'
    assert after['resources']==before['resources']
    assert after['models']['bonsai-ternary']==before['models']['bonsai-ternary']
    assert after['models']['qwen38-iq2s']==before['models']['qwen38-iq2s']
    for k in ALIASES: assert after['models'][k]==OFFICIAL_LIBRARY_MODELS[k]
    assert len(load_config(p)['models'])==9

def test_restore_refuses_to_overwrite_conflict_without_explicit_flag(tmp_path):
    p=tmp_path/'llmstack_config.json';raw=default_config(str(tmp_path/'lab'),str(tmp_path/'llama'))
    raw['models']['dflash-qwen35b-moe']['target']='custom/local/path'
    raw['resources']={'enabled':True,'target_ram_gib':64,'os_reserve_gib':8,'native_limit_gib':50,'mlx_memory_gib':46,'mlx_cache_mib':512,'poll_seconds':.25,'max_swap_growth_gib':1,'min_host_available_gib':4}
    raw['headroom']={'enabled':True,'executable':str(tmp_path/'headroom'),'port':8789,'guard_port':8788,'code_aware':True}
    raw['workflow']={'startup':'serve','task_timeout_seconds':900,'allow_agent_edits':False,'allow_verification_code':False,'workspace_approved':False,'stop_server_on_complete':False}
    write_config(p,raw)
    report=restore_official_models(p,apply=True)
    assert 'dflash-qwen35b-moe' in report['conflicts']
    assert json.loads(p.read_text())['models']['dflash-qwen35b-moe']['target']=='custom/local/path'

def test_hub_ref_resolves_refs_main_without_network(tmp_path,monkeypatch):
    cache=tmp_path/'hub';repo=cache/'models--mlx-community--Qwen3.6-35B-A3B-4bit';snap=repo/'snapshots'/'abc123';snap.mkdir(parents=True);(repo/'refs').mkdir();(repo/'refs/main').write_text('abc123\n')
    monkeypatch.setenv('HF_HUB_CACHE',str(cache))
    assert resolve_cached_ref('mlx-community/Qwen3.6-35B-A3B-4bit')==str(snap.resolve())

def test_missing_hub_ref_fails_without_download(tmp_path,monkeypatch):
    monkeypatch.setenv('HF_HUB_CACHE',str(tmp_path/'empty'))
    with pytest.raises(LocalError,match='No network request was attempted'):
        resolve_cached_ref('mlx-community/Qwen3.6-35B-A3B-4bit')
