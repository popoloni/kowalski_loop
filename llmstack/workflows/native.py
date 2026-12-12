"""Adapt registered native backends; enforce target presets before startup.

The restored July-2026 catalog keeps its original Hugging Face repository IDs in
``llmstack_config.json``. Managed mode remains local-only: before an official
legacy backend starts, those IDs are resolved to an already-present snapshot in
the local HF cache. No download is attempted by this module.
"""
from __future__ import annotations
import copy
import json
import os
from pathlib import Path
import subprocess
import sys
from llmstack.models.registry import build_backend
from llmstack.m4.common import LocalError,offline_env

LEGACY_TYPES={'mlx','dflash','turboquant'}


def _hub_ref(value):
    if not isinstance(value,str):return False
    v=value.strip()
    if not v or v.startswith(('/', './', '../', '~/')):return False
    return v.count('/')==1 and all(part and part not in ('.','..') for part in v.split('/'))


def _hub_cache_root():
    if os.environ.get('HF_HUB_CACHE'):
        return Path(os.environ['HF_HUB_CACHE']).expanduser()
    if os.environ.get('HUGGINGFACE_HUB_CACHE'):
        return Path(os.environ['HUGGINGFACE_HUB_CACHE']).expanduser()
    if os.environ.get('HF_HOME'):
        return Path(os.environ['HF_HOME']).expanduser()/'hub'
    return Path.home()/'.cache'/'huggingface'/'hub'


def resolve_cached_ref(value, label='model'):
    """Resolve a local path or a Hub repo ID without network access."""
    if not isinstance(value,str) or not value.strip():
        raise LocalError(f'{label} reference is empty.')
    raw=value.strip()
    if not _hub_ref(raw):
        p=Path(raw).expanduser()
        if not p.is_absolute():p=p.absolute()
        if not p.exists():
            raise LocalError(f'Existing {label} checkpoint not found: {p}. No model download was attempted.')
        return str(p.resolve())
    org,repo=raw.split('/',1)
    base=_hub_cache_root()/('models--'+org+'--'+repo)
    if not base.is_dir():
        raise LocalError(f'{label} {raw} is not present in the local Hugging Face cache ({base}). '
                         f'Download/review it explicitly first (for example: hf download {raw}). No network request was attempted.')
    snapshots=base/'snapshots'
    preferred=None
    ref=base/'refs'/'main'
    try:
        sha=ref.read_text().strip()
        if sha and (snapshots/sha).is_dir():preferred=snapshots/sha
    except OSError:
        pass
    if preferred is None:
        choices=sorted([p for p in snapshots.iterdir() if p.is_dir()]) if snapshots.is_dir() else []
        if len(choices)==1:preferred=choices[0]
        elif not choices:
            raise LocalError(f'Local cache entry for {raw} has no snapshot directory. No download was attempted.')
        else:
            raise LocalError(f'Local cache for {raw} contains multiple snapshots and no unambiguous refs/main. '
                             'Set this model target to the exact local snapshot path before startup.')
    return str(preferred.resolve())


def _runtime_candidates(cfg, model):
    seen=set();out=[]
    def add(value):
        if not value:return
        p=Path(value).expanduser()
        if not p.is_absolute():p=p.absolute()
        key=str(p)
        if key not in seen:
            seen.add(key);out.append(p)
    add(model.get('runtime_python'))
    add(cfg.get('legacy_runtime_python'))
    add(os.environ.get('KOWALSKI_LEGACY_RUNTIME_PYTHON'))
    add(sys.executable)
    root=Path(cfg.get('_path') or cfg.get('config_path') or '.').expanduser().absolute().parent
    add(root/'env'/'bin'/'python')
    # The official README's default installation folder. This is only a
    # discovery candidate; compatibility is verified before it is used.
    add(Path.home()/'local-llm-workspace'/'env'/'bin'/'python')
    return out


def _runtime_works(python, typ):
    if not python.is_file():return False
    if typ=='dflash':return (python.parent/'dflash').is_file()
    if typ=='turboquant':return (python.parent/'turboquant-serve').is_file()
    if typ=='mlx':
        try:
            result=subprocess.run([str(python),'-I','-c','import mlx_lm'],capture_output=True,text=True,timeout=15,env=offline_env())
            return result.returncode==0
        except (OSError,subprocess.SubprocessError):return False
    return False


def _bound_console_entrypoint(python, typ):
    if typ=='dflash': name='dflash'
    elif typ=='turboquant': name='turboquant-serve'
    else: return None
    exe=python.parent/name
    if not exe.is_file():
        raise LocalError(f'Bound legacy runtime is missing {name}: {exe}')
    return str(exe.absolute())


def resolve_legacy_model(cfg,name,model=None):
    """Return a runtime copy with cached checkpoints and a compatible Python."""
    m=copy.deepcopy(model or cfg['models'][name])
    typ=m.get('type')
    if typ not in LEGACY_TYPES:return m
    m['source']=m.get('source') or m.get('target') or name
    m['target']=resolve_cached_ref(m['target'],name+'.target')
    if m.get('draft'):m['draft']=resolve_cached_ref(m['draft'],name+'.draft')
    if m.get('tokenizer_path'):m['tokenizer_path']=resolve_cached_ref(m['tokenizer_path'],name+'.tokenizer_path')
    chosen=next((p for p in _runtime_candidates(cfg,m) if _runtime_works(p,typ)),None)
    if chosen is None:
        raise LocalError(f'No compatible existing {typ} runtime was found for {name}. '
                         'Set models.'+name+'.runtime_python to the Python from the original Kowalski environment. '
                         'No package was installed or upgraded automatically.')
    m['runtime_python']=str(chosen.absolute())
    # Native servers are launched with the resolved local path, so use that as
    # the native request/response identity while retaining source in provenance.
    m['api_model']=m['target']
    return m


def effective_model(cfg,name):
    m=copy.deepcopy(cfg['models'][name])
    if cfg.get('resources',{}).get('enabled'):
        m.update(_bounded_profile=True,max_tokens=cfg['output_tokens'],context_window=cfg['context_tokens'],
                 prompt_concurrency=1,prefill_step_size=min(m.get('prefill_step_size',128),128),
                 cache_max_entries=1,cache_max_bytes='256MB',max_snapshot_tokens=cfg['context_tokens'])
        # Prevent large-machine stability overrides from replacing these values.
        m['stability_overrides']={k:m[k] for k in ('max_tokens','prompt_concurrency','prefill_step_size','cache_max_entries','cache_max_bytes','max_snapshot_tokens')}
    return m


def command(cfg,name,model=None):
    m=model or effective_model(cfg,name)
    cmd=build_backend(name,m).build_serve_cmd()
    if m.get('type') in ('dflash','turboquant') and m.get('runtime_python'):
        cmd[0]=_bound_console_entrypoint(Path(m['runtime_python']),m['type'])
    r=cfg.get('resources',{})
    if not r.get('enabled') or m['type']=='llamacpp_iq2':return cmd
    python=m['runtime_python'];bootstrap=Path(__file__).with_name('mlx_budget_bootstrap.py')
    prefix=[python,'-I',str(bootstrap),'--memory-bytes',str(int(r['mlx_memory_gib']*2**30)),
            '--cache-bytes',str(r['mlx_cache_mib']*2**20),'--metrics',str(Path(cfg['state_dir'])/'native-memory.json')]
    if '-m' in cmd[:3]:
        pos=cmd.index('-m');return prefix+['--module',cmd[pos+1],'--',*cmd[pos+2:]]
    # Reuse the installed console entry point after importing/configuring MLX,
    # not another interpreter's executable or a shell wrapper.
    return prefix+['--entrypoint',Path(cmd[0]).name,'--',*cmd[1:]]


def inspect_generic(cfg,name,provenance):
    """Restored MLX/DFlash/TurboQuant profiles use their existing local runtime.

    Hub IDs from the official catalog are resolved *only* from the local cache.
    Unsupported version/flag combinations fail explicitly. This does not claim
    all old model revisions were measured under the currently selected resource
    envelope.
    """
    original=effective_model(cfg,name)
    m=resolve_legacy_model(cfg,name,original)
    python=Path(m['runtime_python'])
    cmd=build_backend(name,m).build_serve_cmd()
    if m['type'] in ('dflash','turboquant'):
        cmd[0]=_bound_console_entrypoint(python,m['type'])
    if m['type']=='mlx':help_cmd=[str(python),'-m','mlx_lm','server','--help']
    elif m['type']=='dflash':help_cmd=[cmd[0],'serve','--help']
    else:help_cmd=[cmd[0],'--help']
    result=subprocess.run(help_cmd,env=offline_env(),capture_output=True,text=True,timeout=45)
    help_text=result.stdout+result.stderr
    flags={x for x in cmd if x.startswith('--')}
    if result.returncode or any(x not in help_text for x in flags):
        raise LocalError('Configured '+m['type']+' runtime does not advertise every required flag. Keep its original compatible environment; no automatic flag removal or upgrade.')
    meta=subprocess.run([str(python),'-I','-c','import importlib.metadata as m,json; print(json.dumps({x:m.version(x) for x in ("mlx","mlx-lm","transformers") if True}))'],capture_output=True,text=True,timeout=20,env=offline_env())
    if meta.returncode:raise LocalError('Cannot read native environment metadata: '+meta.stderr[-500:])
    provenance['runtime_versions']=json.loads(meta.stdout)
    provenance['runtime_python']=str(python.absolute())
    provenance['runtime_binding']='model' if original.get('runtime_python') else ('legacy_runtime_python' if cfg.get('legacy_runtime_python') and Path(cfg['legacy_runtime_python']).expanduser().absolute()==python.absolute() else 'discovered')
    provenance['source']=original.get('source') or original.get('target')
    provenance['target']=m['target']
    if m.get('draft'):provenance['draft']=m['draft']
    # Make the resolved runtime model authoritative for this in-memory session.
    # The persistent config retains the original catalog references.
    cfg['models'][name]=m
    from llmstack.workflows.resources import preflight as budget_preflight
    provenance['target_capacity']=budget_preflight(cfg)
    provenance['command']=command(cfg,name,m)
    provenance['context_tokens']=cfg['context_tokens'];provenance['working_memory_guaranteed']=False
    return provenance
