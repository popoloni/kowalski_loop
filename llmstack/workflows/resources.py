"""A fixed target-capacity policy, not a CPU/GPU hardware emulator.

Sampled process RSS is a conservative proxy, not total Metal physical footprint.
MLX's memory limit is an allocation guideline, not a kernel-enforced hard cap.
An observed numeric breach fails/stops the owned session even on a larger host.
Transient process-enumeration races are retried and, on Darwin, can fall back to
one ``ps`` process-table snapshot. Persistent incomplete accounting still fails.
"""
from __future__ import annotations
import json
import math
import os
from pathlib import Path
import platform
import subprocess
import time
import psutil
from llmstack.m4.common import LocalError, now
GIB=2**30


def checked_process(pid,born):
    if type(pid) is not int or type(born) not in (int,float):
        raise LocalError('Client process identity is required for target-budget accounting.')
    try:
        p=psutil.Process(pid)
        if abs(p.create_time()-born)>.01 or p.uids().real != os.getuid():
            raise LocalError('Client PID identity/ownership does not match.')
    except psutil.Error as exc:raise LocalError('Client process is no longer observable.') from exc
    return pid,born


def policy16():
    return {"enabled":True,"target_ram_gib":16,"os_reserve_gib":4,
            "native_limit_gib":10,"mlx_memory_gib":9,"mlx_cache_mib":256,
            "poll_seconds":.25,"max_swap_growth_gib":.25,"min_host_available_gib":2}


def policy64():
    return {"enabled": True, "target_ram_gib": 64, "os_reserve_gib": 8,
            "native_limit_gib": 50, "mlx_memory_gib": 46, "mlx_cache_mib": 512,
            "poll_seconds": .25, "max_swap_growth_gib": 1, "min_host_available_gib": 4}


def effective_native_limit_gib(policy):
    """An explicit process-only allowance; never enlarge the total RAM budget."""
    nominal = policy.get('native_limit_gib')
    tolerance = policy.get('native_limit_tolerance_percent', 0)
    if type(nominal) not in (int, float) or not math.isfinite(nominal) or nominal <= 0:
        raise LocalError('native_limit_gib must be a positive finite number.')
    if type(tolerance) not in (int, float) or not math.isfinite(tolerance) or not 0 <= tolerance <= 10:
        raise LocalError('native_limit_tolerance_percent must be an explicit finite percentage between 0 and 10.')
    return nominal * (100 + tolerance) / 100


def _native_limit_evidence(policy):
    return {'native_limit_nominal_gib': policy['native_limit_gib'],
            'native_limit_effective_gib': effective_native_limit_gib(policy),
            'native_limit_tolerance_percent': policy.get('native_limit_tolerance_percent', 0)}


def violation_message(violation, kind=None, *, before_startup=False):
    prefix = 'Resource observation failed' if kind == 'observation' else 'Target capacity exceeded'
    if before_startup:
        prefix += ' before gateway startup'
    return prefix + ': ' + violation


def preflight(cfg):
    r=cfg.get('resources',{})
    if not r.get('enabled'):return None
    spec=cfg['models'][cfg['active_model']]
    requirement=spec.get('ram_required_gb')
    if requirement is not None and requirement>r['target_ram_gib']:
        raise LocalError('Selected model declares more host RAM than the target workload policy allows. The 64-GB host does not waive the 16-GB policy.')
    if spec.get('transport') == 'host-relay-v1':
        from llmstack.omlx import OMLXClient
        from llmstack.omlx_relay import CAPACITY_SCOPE
        client = cfg.get('_host_relay_client') or OMLXClient(spec)
        attestation = client.attestation()
        cfg['_host_relay_client'] = client
        cfg['_host_relay_attestation'] = attestation
        memory = attestation['memory']
        if memory['weight_payload_bytes'] > effective_native_limit_gib(r) * GIB:
            raise LocalError('Host weight payload alone exceeds the configured native-process budget. No inference started.')
        return {**memory, 'policy': r, **_native_limit_evidence(r),
                'host_relay_memory': memory,
                'host_backend_identity': attestation['identity'], 'capacity_accepted': None,
                'capacity_scope': CAPACITY_SCOPE, 'capacity_simulation': None,
                'm4_performance_emulated': False, 'os_hard_cap': False,
                'native_limits_applied_by_kowalski': False,
                'scope': 'Host native RSS/available/swap observed separately from container process RSS/cgroup; no total Mac capacity certification.'}
    target=Path(spec['target'])
    # Payload alone is a lower bound, not a peak estimate. Reject clear oversize.
    files=[target] if target.is_file() else list(target.glob('*.safetensors'))
    if spec.get('draft'):
        draft=Path(spec['draft'])
        files += [draft] if draft.is_file() else list(draft.glob('*.safetensors'))
    size=sum(p.stat().st_size for p in files if p.is_file())
    if size>effective_native_limit_gib(r)*GIB:
        raise LocalError('Weight payload alone exceeds the configured native-process budget. No inference started.')
    external = spec.get('ownership') == 'external'
    host_memory = psutil.virtual_memory()
    return {'policy':r,**_native_limit_evidence(r),'weight_payload_bytes':size,'host_total_bytes':host_memory.total,
            'host_platform':platform.platform(),'host_chip':host_chip(),
            'capacity_simulation':abs(r['target_ram_gib']*GIB-host_memory.total)>1024**2,
            'm4_performance_emulated':False,'os_hard_cap':False,
            'native_limits_applied_by_kowalski': not external,
            'scope': ('external server tree RSS + fixed reserve; detach on breach, no external allocator/cache limit or cancellation'
                      if external else 'fixed target reserve + sampled workload charge + explicit native allocation/cache limits; not physical M4 validation')}


def host_chip():
    if platform.system() != 'Darwin':return platform.machine()
    try:
        r=subprocess.run(['/usr/sbin/sysctl','-n','machdep.cpu.brand_string'],capture_output=True,text=True,timeout=2)
        return r.stdout.strip() if r.returncode == 0 else None
    except (OSError,subprocess.SubprocessError):return None


def _root_process(label,pid,born):
    """Validate a recorded root identity before it participates in accounting."""
    if type(pid) is not int or type(born) not in (int,float):
        return None, f'{label}:identity unavailable'
    try:
        p=psutil.Process(pid)
        if abs(p.create_time()-born)>.01:
            return None, f'{label}:PID identity changed'
        return p, None
    except psutil.NoSuchProcess:
        # The activity process may exit between its final tool call and the next
        # 250 ms sample. That is a normal race; the manager itself is critical.
        return None, None if label == 'activity' else f'{label}:process disappeared'
    except psutil.Error as exc:
        return None, f'{label}:{type(exc).__name__}'


def _collect_psutil(roots):
    """Return pid->RSS plus bounded diagnostic errors for validated roots."""
    observed={}; errors=[]
    for label,p in roots:
        members=[p]
        try:
            members.extend(p.children(recursive=True))
        except psutil.NoSuchProcess:
            if label == 'manager':errors.append('manager:children:NoSuchProcess')
        except psutil.Error as exc:
            errors.append(f'{label}:children:{type(exc).__name__}')
        for member in members:
            try:
                rss=member.memory_info().rss
                if type(rss) is int and rss>=0:
                    observed[member.pid]=max(observed.get(member.pid,0),rss)
            except psutil.NoSuchProcess:
                continue
            except psutil.Error as exc:
                errors.append(f'pid={member.pid}:rss:{type(exc).__name__}')
    return observed,errors


def _collect_ps_table(root_pids):
    """Fallback RSS accounting using one local process-table snapshot.

    macOS can deny psutil's per-process memory_info for a short-lived/hardened
    child even when ``ps`` can still report its resident set. This fallback is
    local-only and never starts or inspects model content.
    """
    executable='/bin/ps'
    if not Path(executable).exists():executable='ps'
    try:
        result=subprocess.run([executable,'-axo','pid=,ppid=,rss='],capture_output=True,text=True,timeout=2,check=False)
    except (OSError,subprocess.SubprocessError) as exc:
        return {},[f'ps-fallback:{type(exc).__name__}']
    if result.returncode!=0:
        return {},[f'ps-fallback:exit={result.returncode}']
    table={};children={}
    try:
        for raw in result.stdout.splitlines():
            bits=raw.split()
            if len(bits)!=3:continue
            pid,ppid,rss=(int(x) for x in bits)
            if pid<=0 or ppid<0 or rss<0:continue
            table[pid]=rss*1024
            children.setdefault(ppid,[]).append(pid)
    except ValueError:
        return {},['ps-fallback:parse-error']
    roots=[pid for pid in root_pids if type(pid) is int and pid>0]
    if not roots:return {},['ps-fallback:no-roots']
    missing=[pid for pid in roots if pid not in table and psutil.pid_exists(pid)]
    if missing:return {},['ps-fallback:root-not-visible:'+','.join(str(p) for p in missing[:4])]
    seen=set();stack=[pid for pid in roots if pid in table]
    while stack:
        pid=stack.pop()
        if pid in seen:continue
        seen.add(pid);stack.extend(children.get(pid,()))
    return {pid:table[pid] for pid in seen if pid in table},[]


class BudgetMonitor:
    def __init__(self,cfg,session):
        self.cfg=cfg;self.session=session;self.policy=cfg['resources']
        self.start_swap=psutil.swap_memory().used;self.peak=0;self.violation=None
        self.violation_kind = None
        self.incomplete_streak=0
        poll=max(.05,float(self.policy.get('poll_seconds',.25)))
        # One second of consecutive incomplete process accounting is enough to
        # stop the simulated 16-GiB workload. A single 250-ms launch race is not.
        self.incomplete_grace_samples=max(2,int(math.ceil(1.0/poll)))
        self.remote = cfg.get('models', {}).get(cfg.get('active_model'), {}).get('transport') == 'host-relay-v1'
        self.host_start_swap = None

    def sample(self):
        if self.remote:
            return self._sample_relay()
        s=self.session.snapshot();r=self.policy
        root_specs=[('manager',s.get('manager_pid'),s.get('manager_create_time'))]
        if s.get('backend_ownership') == 'external':
            root_specs.append(('external-backend', s.get('backend_pid'), s.get('backend_create_time')))
        activity=s.get('activity') or {}
        if activity.get('pid'):root_specs.append(('activity',activity['pid'],activity.get('create_time')))
        roots=[];identity_errors=[]
        for label,pid,born in root_specs:
            proc,error=_root_process(label,pid,born)
            if error:identity_errors.append(error)
            if proc is not None:roots.append((label,proc))
        observed,scan_errors=_collect_psutil(roots)
        method='psutil-tree'
        fallback_used=False
        if scan_errors:
            # Retry accounting using a single process-table snapshot. This is
            # especially useful on Darwin when a newly started Claude helper is
            # temporarily inaccessible through psutil task APIs. Root-identity
            # failures are intentionally NOT cleared by this fallback.
            fallback,fallback_errors=_collect_ps_table([p.pid for _,p in roots])
            if not fallback_errors:
                observed=fallback;scan_errors=[];fallback_used=True;method='ps-process-table-fallback'
            else:
                scan_errors.extend(fallback_errors)
        errors=identity_errors+scan_errors
        native_pid=s.get('backend_pid')
        native_rss=observed.get(native_pid) if type(native_pid) is int else None
        if type(native_pid) is int and native_rss is None:
            try:
                native=psutil.Process(native_pid)
                born=s.get('backend_create_time')
                if type(born) in (int,float) and abs(native.create_time()-born)<=.01:
                    errors.append('native-backend:RSS unavailable')
            except psutil.NoSuchProcess:
                errors.append('native-backend:process disappeared')
            except psutil.Error as exc:
                errors.append('native-backend:'+type(exc).__name__)
        # Do not add Metal counters to RSS: they overlap. Charge at least the
        # allocator's live+cached bytes when that independent counter is larger.
        allocator=None
        try:
            p=Path(self.cfg['state_dir'])/'native-memory.json'
            a=json.loads(p.read_text())
            if (a.get('pid')==native_pid and type(a.get('time')) in (int,float)
                and 0<=time.time()-a['time']<3
                and all(type(a.get(k)) is int and a[k]>=0 for k in ('active_bytes','cache_bytes'))):
                allocator=a['active_bytes']+a['cache_bytes']
        except (OSError,ValueError,KeyError,TypeError):pass
        charged=sum(observed.values())
        if allocator is not None and native_rss is not None:charged+=max(0,allocator-native_rss)
        self.peak=max(self.peak,charged)
        vm=psutil.virtual_memory();growth=max(0,psutil.swap_memory().used-self.start_swap)
        total=r['target_ram_gib']*GIB;reserve=r['os_reserve_gib']*GIB
        numeric=[]
        if charged+reserve>total:numeric.append('owned workload + fixed OS reserve exceeds target RAM')
        if native_rss is not None and native_rss>effective_native_limit_gib(r)*GIB:numeric.append('native RSS exceeds target process budget')
        if allocator is not None and allocator>r['mlx_memory_gib']*GIB:numeric.append('observed MLX live/cache allocation exceeds configured target')
        if growth>r['max_swap_growth_gib']*GIB:numeric.append('host swap grew beyond allowed limit')
        if vm.available<r['min_host_available_gib']*GIB:numeric.append('real host memory availability below safety floor')
        observation_complete=not errors
        if observation_complete:self.incomplete_streak=0
        else:self.incomplete_streak+=1
        reasons=list(numeric)
        if errors and self.incomplete_streak>=self.incomplete_grace_samples:
            reasons.append(f'memory observation remained incomplete for {self.incomplete_streak} consecutive samples')
        if reasons:
            self.violation='; '.join(reasons)
            self.violation_kind = 'capacity' if numeric else 'observation'
        grace_remaining=max(0,self.incomplete_grace_samples-self.incomplete_streak) if errors else 0
        record={'at':now(),'enabled':True,'target_ram_gib':r['target_ram_gib'],**_native_limit_evidence(r),
                'os_reserve_gib':r['os_reserve_gib'],'host_total_bytes':vm.total,
                'host_available_bytes':vm.available,'workload_charge_bytes':charged,
                'peak_workload_charge_bytes':self.peak,'effective_available_bytes':max(0,total-reserve-charged),
                'native_rss_bytes':native_rss,'mlx_active_plus_cache_bytes':allocator,
                'swap_growth_bytes':growth,'process_count':len(observed),'violation':self.violation,
                'violation_kind': self.violation_kind,
                'memory_metric':'deduplicated controller/client/backend tree RSS; max with overlapping MLX allocator',
                'backend_ownership':s.get('backend_ownership','owned'),
                'breach_action':'detach; external server is not terminated' if s.get('backend_ownership')=='external' else 'stop owned processes',
                'sampling_seconds':r['poll_seconds'],'hard_os_limit':False,'m4_performance_emulated':False,
                'observation_complete':observation_complete,'capacity_accepted':observation_complete and not numeric,
                'observation_method':method,'observation_fallback_used':fallback_used,
                'observation_errors':errors[:8],'observation_incomplete_streak':self.incomplete_streak,
                'observation_grace_samples':self.incomplete_grace_samples,'observation_grace_remaining':grace_remaining}
        self.session.update(resource_budget=record)
        return record

    def _sample_relay(self):
        """Observe the two namespaces separately; never invent total Mac usage."""
        from llmstack.omlx_relay import CAPACITY_SCOPE
        state = self.session.snapshot()
        policy = self.policy
        roots = []
        errors = []
        specs = [('manager', state.get('manager_pid'), state.get('manager_create_time'))]
        activity = state.get('activity') or {}
        if activity.get('pid'):
            specs.append(('activity', activity['pid'], activity.get('create_time')))
        for label, pid, born in specs:
            process, error = _root_process(label, pid, born)
            if error:
                errors.append(error)
            if process is not None:
                roots.append((label, process))
        observed, scan_errors = _collect_psutil(roots)
        errors.extend(scan_errors)
        charged = sum(observed.values())
        self.peak = max(self.peak, charged)
        cgroup = _container_cgroup()
        memory = {}
        identity = state.get('host_backend_identity')
        sampled_at = None
        contract_verified_at = None
        observation_recovery = None
        numeric = []
        relay_observation_failed = False
        try:
            client = self.cfg.get('_host_relay_client')
            if client is None:
                raise LocalError('Pinned host relay client is unavailable.', 503)
            evidence = client.attestation()
            identity = evidence['identity']
            sampled_at = evidence['sampled_at']
            contract_verified_at = evidence['contract_verified_at']
            observation_recovery = evidence.get('observation_transport_recovery')
            memory = evidence['memory']
            if self.host_start_swap is None:
                self.host_start_swap = memory['swap_used_bytes']
            growth = max(0, memory['swap_used_bytes'] - self.host_start_swap)
            if memory['native_rss_bytes'] > effective_native_limit_gib(policy) * GIB:
                numeric.append('host native RSS exceeds target process budget')
            if growth > policy['max_swap_growth_gib'] * GIB:
                numeric.append('Mac host swap grew beyond allowed limit')
            if memory['host_available_bytes'] < policy['min_host_available_gib'] * GIB:
                numeric.append('Mac host memory availability below safety floor')
        except LocalError as exc:
            growth = None
            errors.append('host-relay:' + str(exc))
            relay_observation_failed = True
            # Missing/stale/wrong-host evidence must not leave an unobserved
            # request running behind an apparently healthy controller.
        if (type(cgroup['memory_current_bytes']) is int and type(cgroup['memory_max_bytes']) is int
                and cgroup['memory_current_bytes'] > cgroup['memory_max_bytes']):
            numeric.append('container cgroup memory exceeds its hard limit')
        if errors:
            self.incomplete_streak += 1
        else:
            self.incomplete_streak = 0
        reasons = list(numeric)
        if relay_observation_failed:
            reasons.append('host relay observation failed; detach without cancelling external inference')
        if errors and self.incomplete_streak >= self.incomplete_grace_samples:
            reasons.append('container/host memory observation remained incomplete')
        if reasons:
            self.violation = '; '.join(reasons)
            self.violation_kind = 'capacity' if numeric else 'observation'
        record = {'at': now(), 'enabled': True, 'target_ram_gib': policy['target_ram_gib'],
                  **_native_limit_evidence(policy), 'os_reserve_gib': policy['os_reserve_gib'],
                  'backend_ownership': 'external', 'backend_namespace': 'macos-host',
                  'host_backend_identity': identity, 'host_sampled_at': sampled_at,
                  'host_contract_verified_at': contract_verified_at,
                  'observation_transport_recovery': observation_recovery,
                  'host_total_bytes': memory.get('host_total_bytes'),
                  'host_available_bytes': memory.get('host_available_bytes'),
                  'native_rss_bytes': memory.get('native_rss_bytes'),
                  'observer_rss_bytes': memory.get('observer_rss_bytes'),
                  'swap_growth_bytes': growth, 'host_swap_used_bytes': memory.get('swap_used_bytes'),
                  'host_platform': memory.get('host_platform'), 'host_chip': memory.get('host_chip'),
                  'container_rss_bytes': charged, 'container_peak_rss_bytes': self.peak,
                  'container_cgroup': cgroup, 'process_count': len(observed),
                  'workload_charge_bytes': None, 'effective_available_bytes': None,
                  'peak_workload_charge_bytes': None, 'mlx_active_plus_cache_bytes': None,
                  'capacity_accepted': None, 'capacity_scope': CAPACITY_SCOPE,
                  'observation_complete': not errors, 'observation_errors': errors[:8],
                  'observation_method': 'authenticated macos-host observer + container psutil tree/cgroup v2',
                  'memory_metric': 'host native RSS and container RSS are separate scopes; Metal physical footprint unknown',
                  'sampling_seconds': policy['poll_seconds'], 'hard_os_limit': False,
                  'm4_performance_emulated': False, 'violation': self.violation,
                  'violation_kind': self.violation_kind,
                  'breach_action': 'detach; external server is not terminated; timeout is not cancellation',
                  'observation_incomplete_streak': self.incomplete_streak,
                  'observation_grace_samples': self.incomplete_grace_samples}
        self.session.update(resource_budget=record)
        return record


def _container_cgroup(root='/sys/fs/cgroup'):
    """Report actual cgroup-v2 values when readable; unknown is never zero."""
    result = {'version': None, 'memory_current_bytes': None, 'memory_max_bytes': None,
              'memory_swap_current_bytes': None, 'scope': 'container cgroup only'}
    directory = Path(root)
    for filename, key in (('memory.current', 'memory_current_bytes'), ('memory.max', 'memory_max_bytes'),
                          ('memory.swap.current', 'memory_swap_current_bytes')):
        try:
            raw = (directory / filename).read_text().strip()
            if raw == 'max':
                result['version'] = 2
                continue
            value = int(raw)
            if value >= 0:
                result[key] = value
                result['version'] = 2
        except (OSError, ValueError):
            pass
    return result
