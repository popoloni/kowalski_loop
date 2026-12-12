"""Preview an oMLX model/profile in the common configuration; never start inference."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

from llmstack.context_budget import PROFILES, claude_context_policy
from llmstack.managed_config import config_path, configuration_lock, normalize, write_config
from llmstack.m4.common import LocalError, stamp
from llmstack.workflows.resources import policy16, policy64
from llmstack.profiles import prepare_saved_profile, prepare_snapshot, snapshot


def configure(path='llmstack_config.json', *, profile, target=None,
              base_url='http://127.0.0.1:8000/v1', api_model='qwen38-mlx3',
              api_key_file=None, no_auth=False, native_tolerance_percent=10,
              save_as=None, replace=False, apply=False):
    if profile not in ('local-16g', 'local-64g'):
        raise LocalError('Choose an explicit local-16g or local-64g profile.')
    if replace and save_as is None:
        raise LocalError('--replace requires --save-as.')

    def proposal():
        actual = config_path(path)
        original = actual.read_bytes()
        # The proposal and backup must come from the same byte snapshot.
        raw = json.loads(original)
        if not isinstance(raw, dict):
            raise LocalError('Configuration must be a JSON object.')
        normalize(raw, actual)
        changed = snapshot(raw)
        alias = 'qwen38-mlx3-omlx'
        model_path = Path(target).expanduser().absolute() if target else actual.parent.parent/'qwen-bonsai-lab/models/qwen38-mlx3'
        model = {'type': 'omlx', 'ownership': 'external', 'base_url': base_url,
                 'api_model': api_model, 'target': str(model_path),
                 'tokenizer_path': str(model_path), 'auth': 'none' if no_auth else 'bearer',
                 'source': 'lukaskremla/Qwen3.8-27B-3bit-MLX-TextOnly',
                 'description': 'Qwen3.8 MLX 3-bit via externally managed oMLX; live acceptance pending.',
                 'temp': .7, 'top_p': .8, 'top_k': 20}
        if no_auth and api_key_file:
            raise LocalError('Choose a private key file or explicit no-auth, not both.')
        if not no_auth:
            model['api_key_file'] = str(Path(api_key_file or '~/.config/local-llm/omlx.key').expanduser().absolute())
        changed['models'][alias] = model
        changed['active_model'] = alias
        changed['resources'] = policy64() if profile == 'local-64g' else policy16()
        changed['resources']['native_limit_tolerance_percent'] = native_tolerance_percent
        changed['hardware'] = {'target_description': profile + ' explicit capacity policy; no hardware emulation',
                               'ram_gb': changed['resources']['target_ram_gib']}
        limits = PROFILES[profile]
        changed['session'].update(context_profile=profile, context_tokens=limits['context'],
                                  output_tokens=limits['output'], auto_probe=False)
        changed['claude']['compaction'] = 'auto'
        # Establish the native model contract before testing optional prompt
        # compression, which would otherwise alter the tool-result evidence.
        if changed.get('headroom'):
            changed['headroom']['enabled'] = False
        changed.setdefault('workflow', {}).update(startup='serve', allow_agent_edits=False,
                                                  allow_verification_code=False, workspace_approved=False)
        if changed.get('direct'):
            changed['direct']['enabled'] = False
        checked = normalize(changed, actual)
        # Saved profiles are complete configurations. Registering one does not
        # activate it; direct activation always records the preceding snapshot.
        document = (prepare_saved_profile(raw, save_as, changed, replace=replace)
                    if save_as is not None else prepare_snapshot(raw, changed))
        normalize(document, actual)
        keys = ('active_model', 'resources', 'hardware', 'session', 'claude', 'workflow', 'direct', 'headroom')
        report = {'configuration': str(actual), 'applied': False,
                  'before': {k: raw.get(k) for k in keys},
                  'after': {k: changed.get(k) for k in keys},
                  'model_alias': alias, 'model': model,
                  'context_policy': claude_context_policy(checked, alias),
                  'operation': 'save_profile' if save_as is not None else 'activate_configuration',
                  'saved_profile': save_as,
                  'active_configuration_changed': False,
                  'would_change_active_configuration': snapshot(document) != snapshot(raw),
                  'restore_command': 'llmstack profile back --apply' if save_as is None else None,
                  'inference_started': False, 'server_settings_modified': False,
                  'live_acceptance': 'Pending review; explicit tool probe required later.',
                  'capacity_acceptance': 'Not checked by this preview. Explicit native-process tolerance only; total RAM and OS reserve remain unchanged.'}
        return actual, original, document, report

    if not apply:
        return proposal()[-1]
    with configuration_lock(path):
        actual, original, changed, report = proposal()
        from llmstack.workflows.stale import ensure_ports_clear_for_configuration
        ensure_ports_clear_for_configuration(normalize(json.loads(original), actual))
        ensure_ports_clear_for_configuration(normalize(changed, actual))
        if actual.read_bytes() != original:
            raise LocalError('Configuration changed during preparation; no replacement made.')
        backup = actual.with_name('llmstack_config.before-omlx-' + stamp() + '.json.bak')
        descriptor = os.open(backup, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'wb') as stream:
            stream.write(original)
        write_config(actual, changed)
        report.update(applied=True, backup=str(backup),
                      active_configuration_changed=report['would_change_active_configuration'])
        return report


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--config', default='llmstack_config.json')
    parser.add_argument('--profile', required=True, choices=('local-16g', 'local-64g'))
    parser.add_argument('--target')
    parser.add_argument('--base-url', default='http://127.0.0.1:8000/v1')
    parser.add_argument('--api-model', default='qwen38-mlx3')
    parser.add_argument('--api-key-file')
    parser.add_argument('--no-auth', action='store_true')
    parser.add_argument('--native-tolerance-percent', type=float, default=10,
                        help='Explicit native-process threshold margin, 0..10%% (default 10%%); does not raise total RAM.')
    parser.add_argument('--save-as', help='Save a complete named profile without activating it (preview unless --apply).')
    parser.add_argument('--replace', action='store_true', help='Explicitly replace an existing named profile.')
    parser.add_argument('--apply', action='store_true')
    args = parser.parse_args(argv)
    try:
        result = configure(args.config, profile=args.profile, target=args.target,
                           base_url=args.base_url, api_model=args.api_model,
                           api_key_file=args.api_key_file, no_auth=args.no_auth,
                           native_tolerance_percent=args.native_tolerance_percent,
                           save_as=args.save_as, replace=args.replace, apply=args.apply)
    except (LocalError, OSError, ValueError) as exc:
        parser.exit(2, str(exc) + '\n')
    print(json.dumps(result, indent=2))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
