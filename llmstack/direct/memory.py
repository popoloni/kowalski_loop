"""Observed memory, not an artificial 16 GiB machine or a VRAM estimate."""
from __future__ import annotations
import json
import platform
import subprocess
import threading
import time
import psutil
from llmstack.m4.common import now
GIB=2**30


def hardware():
    vm=psutil.virtual_memory()
    info={'platform':platform.platform(),'machine':platform.machine(),'system_total_bytes':vm.total,
          'target_ram_gib':16,'ram_matches_target':platform.system()=='Darwin' and 15.5<=vm.total/GIB<=16.5,
          'emulated_16gb':False,'hard_memory_cap_applied':False}
    if platform.system()=='Darwin':
        info['macos_read_only']={}
        for key in ('hw.memsize','hw.model','machdep.cpu.brand_string','iogpu.wired_limit_mb'):
            try:
                p=subprocess.run(['/usr/sbin/sysctl','-n',key],text=True,capture_output=True,timeout=5)
                info['macos_read_only'][key]=p.stdout.strip() if p.returncode==0 else None
            except (OSError,subprocess.SubprocessError):info['macos_read_only'][key]=None
    info['capacity_scope']='actual 16-GiB Mac observations; workload still requires review' if info['ram_matches_target'] else 'development host only; NOT a 16-GiB validation'
    return info


class Sampler:
    def __init__(self,session,settings,path):
        self.session=session;self.settings=settings;self.path=path;self.rows=[];self.reasons=[]
        self.stop_event=threading.Event();self.worker=None;self.baseline_swap=None
    def sample(self):
        try:
            vm,sw=psutil.virtual_memory(),psutil.swap_memory()
            if self.baseline_swap is None:self.baseline_swap=sw.used
            rss=None
            try:
                p=psutil.Process(self.session['backend_pid'])
                if abs(p.create_time()-self.session['backend_create_time'])<.01:rss=p.memory_info().rss
            except (psutil.Error,TypeError,KeyError):pass
            row={'at':now(),'system_available_bytes':vm.available,'system_total_bytes':vm.total,'swap_used_bytes':sw.used,
                 'swap_growth_bytes':max(0,sw.used-self.baseline_swap),'native_process_rss_bytes':rss,
                 'gpu_allocation_bytes':None}
            reasons=[]
            if vm.available < self.settings['min_available_gib']*GIB:reasons.append('system available memory below floor')
            if row['swap_growth_bytes']>self.settings['max_swap_growth_gib']*GIB:reasons.append('swap growth exceeded limit')
            if rss is not None and rss>self.settings['native_rss_limit_gib']*GIB:reasons.append('native RSS exceeded soft ceiling')
            row['stop_reasons']=reasons
            self.rows.append(row)
            for reason in reasons:
                if reason not in self.reasons:self.reasons.append(reason)
            with self.path.open('a',encoding='utf-8') as f:f.write(json.dumps(row)+'\n')
        except (OSError,psutil.Error) as e:
            self.reasons.append('memory observation failed: '+str(e))
    def __enter__(self):
        self.sample()
        def loop():
            while not self.stop_event.wait(.5):self.sample()
        self.worker=threading.Thread(target=loop,daemon=True);self.worker.start();return self
    def __exit__(self,*exc):
        self.stop_event.set()
        if self.worker:self.worker.join(timeout=3)
        self.sample()
    def summary(self):
        vals=lambda k:[r[k] for r in self.rows if r.get(k) is not None]
        return {'samples':len(self.rows),'stop_reasons':self.reasons,
                'native_process_peak_rss_bytes':max(vals('native_process_rss_bytes'),default=None),
                'minimum_system_available_bytes':min(vals('system_available_bytes'),default=None),
                'maximum_swap_growth_bytes':max(vals('swap_growth_bytes'),default=None),
                'scope':'sampled RSS is not total unified/GPU memory; limits stop scheduling after current request, not a hard memory cap'}
