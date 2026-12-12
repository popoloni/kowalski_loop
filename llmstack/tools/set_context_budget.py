"""Deliberately update one common configuration while the managed session is stopped.

No installation, native model load, memory override, or new model configuration.
Defaults to a read-only plan. --apply acquires the same lifecycle lock as startup.
"""
from __future__ import annotations
import argparse
import json
import os
from pathlib import Path
import stat
import sys
from llmstack.managed_config import config_path, configuration_lock, normalize, write_config, digest
from llmstack.m4.common import LocalError, stamp
from llmstack.context_budget import PROFILES, claude_context_policy
from llmstack.profiles import prepare_snapshot, snapshot


def update(path='llmstack_config.json', *, context=None, output=None,
           compaction=None, profile=None, apply=False):
    path=config_path(path)
    if profile is not None and (not isinstance(profile,str) or profile not in PROFILES):
        raise LocalError('Choose profile legacy, local-16g or local-64g.')
    # Existing invocations retain 8k/2k/disabled. Profile defaults are used only
    # when the operator explicitly chooses a profile, never from host RAM.
    defaults=PROFILES[profile or 'legacy']
    context=defaults['context'] if context is None else context
    output=defaults['output'] if output is None else output
    compaction=defaults['compaction'] if compaction is None else compaction
    if compaction not in ('auto','disabled'):
        raise LocalError('Choose compaction auto or disabled.')
    def proposal():
        original=path.read_bytes()
        raw=json.loads(original)
        normalize(raw,path)
        changed=snapshot(raw)
        changed['session']['context_tokens']=context
        changed['session']['output_tokens']=output
        if profile is not None:
            changed['session']['context_profile']=profile
        changed['claude']['compaction']=compaction
        proposed=normalize(changed,path)
        policy=claude_context_policy(proposed, proposed['active_model'])
        changed=prepare_snapshot(raw,changed)
        report={
            'configuration':str(path), 'applied':False,
            'before':{'context_tokens':raw['session']['context_tokens'],
                      'output_tokens':raw['session']['output_tokens'],
                      'compaction':raw['claude'].get('compaction','auto')},
            'after':{'context_tokens':context,'output_tokens':output,'compaction':compaction},
            'token_margin_unchanged':raw['session']['token_margin'],
            'max_rendered_input_at_full_output_budget':context-output-raw['session']['token_margin'],
            'scope':'Common configuration only. No model, environment, key, checkpoint approval or OS memory change.',
            'requires_new_session':True,
            'context_policy':policy,
            'resources_unchanged':True,
        }
        if profile is not None:
            report['before']['context_profile']=raw['session'].get('context_profile','legacy')
            report['after']['context_profile']=profile
        return original,raw,changed,report
    if not apply:
        return proposal()[-1]
    with configuration_lock(path):
        original,raw,changed,report=proposal()
        if raw==changed:
            report.update(applied=True,status='already configured',backup=None)
            return report
        from llmstack.workflows.stale import ensure_ports_clear_for_configuration
        ensure_ports_clear_for_configuration(normalize(raw,path))
        ensure_ports_clear_for_configuration(normalize(changed,path))
        backup=path.with_name('llmstack_config.before-context-'+stamp()+'.json.bak')
        mode=stat.S_IMODE(path.stat().st_mode)
        fd=os.open(backup,os.O_WRONLY|os.O_CREAT|os.O_EXCL,0o600)
        with os.fdopen(fd,'wb') as f:
            f.write(original);f.flush();os.fsync(f.fileno())
        if path.read_bytes()!=original:
            raise LocalError('Configuration changed during preparation. Backup saved; no replacement made.')
        write_config(path,changed)
        path.chmod(mode)
        report.update(applied=True,status='updated',backup=str(backup),config_sha256=digest(changed))
        return report


def main(argv=None):
    p=argparse.ArgumentParser(description=__doc__)
    p.add_argument('--config',default='llmstack_config.json')
    p.add_argument('--profile',choices=tuple(PROFILES),help='Explicit profile; never changes memory limits. local-16g requires a 16-GiB target policy; local-64g requires >=64 GiB.')
    p.add_argument('--context',type=int,choices=(4096,8192,16384,32768),default=None)
    p.add_argument('--output',type=int,default=None)
    p.add_argument('--compaction',choices=('disabled','auto'),default=None)
    p.add_argument('--apply',action='store_true')
    a=p.parse_args(argv)
    try:
        result=update(a.config,context=a.context,output=a.output,compaction=a.compaction,profile=a.profile,apply=a.apply)
    except (LocalError,OSError,ValueError,KeyError,TypeError) as e:
        print('CONFIGURATION NOT UPDATED:',e,file=sys.stderr)
        return 2
    print(json.dumps(result,indent=2))
    if not a.apply: print('PLAN ONLY. Stop Claude and Kowalski, then repeat with --apply.')
    return 0


if __name__=='__main__': raise SystemExit(main())
