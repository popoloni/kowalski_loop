"""Process-local MLX limits installed before the selected server loads weights.

Executed with the already installed backend Python. No model or package files
are modified. set_memory_limit is an MLX guideline; controller sampling adds an
independent stop rule. This is NOT an OS hard memory cgroup.
"""
from __future__ import annotations
import argparse
import importlib
import json
import os
from pathlib import Path
import runpy
import sys
import threading
import tempfile
import time


def apply_limits(mx,memory,cache):
    originals={name:getattr(mx,name) for name in ('set_memory_limit','set_cache_limit','set_wired_limit')}
    ceilings={'set_memory_limit':memory,'set_cache_limit':cache,'set_wired_limit':memory}
    for name,fn in originals.items():
        cap=ceilings[name]
        def bounded(limit,*,_fn=fn,_cap=cap,_name=name):
            if type(limit) is not int or limit<0:raise ValueError('Invalid MLX allocation limit')
            # A zero 'unlimited' request must not disable a memory/wired ceiling.
            value = _cap if limit == 0 and _name != 'set_cache_limit' else min(limit,_cap)
            return _fn(value)
        setattr(mx,name,bounded)
        metal=getattr(mx,'metal',None)
        if metal is not None and hasattr(metal,name):setattr(metal,name,bounded)
    mx.set_memory_limit(memory);mx.set_cache_limit(cache)
    # Keep the system cap unchanged; cannot ask for more than recommended.
    info=mx.device_info() if hasattr(mx,'device_info') else mx.metal.device_info()
    mx.set_wired_limit(min(memory,int(info['max_recommended_working_set_size'])))
    return {'memory_guideline_bytes':memory,'cache_limit_bytes':cache,'wired_ceiling_bytes':memory,'os_hard_cap':False}


def main():
    p=argparse.ArgumentParser();p.add_argument('--memory-bytes',type=int,required=True);p.add_argument('--cache-bytes',type=int,required=True)
    p.add_argument('--metrics',type=Path,required=True);group=p.add_mutually_exclusive_group(required=True);group.add_argument('--module');group.add_argument('--entrypoint')
    p.add_argument('argv',nargs=argparse.REMAINDER);a=p.parse_args()
    if not 0<=a.cache_bytes<=a.memory_bytes or a.memory_bytes<=0: p.error('Invalid limits')
    import mlx.core as mx
    limits=apply_limits(mx,a.memory_bytes,a.cache_bytes)
    print('KOWALSKI_TARGET_MEMORY '+json.dumps(limits),flush=True)
    a.metrics.parent.mkdir(parents=True,exist_ok=True)
    stop=threading.Event()
    def sample():
        while not stop.wait(.25):
            try:
                row={'pid':os.getpid(),'time':time.time(),'active_bytes':mx.get_active_memory(),'cache_bytes':mx.get_cache_memory(),'peak_bytes':mx.get_peak_memory()}
                fd, temp = tempfile.mkstemp(prefix='.native-memory-', dir=a.metrics.parent)
                try:
                    with os.fdopen(fd, 'w') as stream: json.dump(row, stream)
                    os.replace(temp, a.metrics)
                finally:
                    if os.path.exists(temp): os.unlink(temp)
            except Exception:pass  # no false zeros; stale/missing data stays unavailable
    threading.Thread(target=sample,daemon=True).start()
    sys.argv=[a.module or a.entrypoint, *(a.argv[1:] if a.argv and a.argv[0]=='--' else a.argv)]
    try:
        if a.module:runpy.run_module(a.module,run_name='__main__')
        else:
            from importlib.metadata import entry_points
            found=list(entry_points(group='console_scripts',name=a.entrypoint))
            if len(found)!=1:raise RuntimeError('Expected one installed console entry point: '+a.entrypoint)
            raise SystemExit(found[0].load()())
    finally:stop.set()

if __name__=='__main__':main()
