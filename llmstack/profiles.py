"""Complete, reversible configurations inside the one managed JSON document.

Profile snapshots contain the complete raw runtime configuration, including the
model registry. Only the profile catalog and one previous snapshot survive a
switch; no runtime field is merged from the outgoing configuration.
"""
from __future__ import annotations

import copy
import re

from .m4.common import LocalError

KEY = 'configuration_profiles'
NAME = re.compile(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,100}')


def _name(name):
    if not isinstance(name, str) or not NAME.fullmatch(name):
        raise LocalError('Profile name must use 1..101 letters, digits, dots, underscores or hyphens.')
    return name


def snapshot(raw):
    """Copy raw configuration without recursive profile metadata."""
    return copy.deepcopy({key: value for key, value in raw.items() if key != KEY})


def _store(raw):
    return copy.deepcopy(raw.get(KEY, {'schema_version': 1, 'active': None, 'profiles': {}, 'previous': None}))


def _matching_active_profile(raw):
    store = _store(raw)
    name = store.get('active')
    # External supported configuration editors may leave a label behind. Never
    # present a label as exact unless its complete snapshot still matches.
    return name if name in store['profiles'] and store['profiles'][name] == snapshot(raw) else None


def active_profile(raw):
    return _matching_active_profile(raw)


def validate_profiles(raw, path):
    """Validate metadata and every complete snapshot, never inspect model weights."""
    if KEY not in raw:
        return
    from .managed_config import known, normalize
    store = raw[KEY]
    known(store, {'schema_version', 'active', 'profiles', 'previous'}, KEY)
    if set(store) != {'schema_version', 'active', 'profiles', 'previous'} or type(store.get('schema_version')) is not int or store['schema_version'] != 1:
        raise LocalError('configuration_profiles requires schema_version=1, active, profiles and previous.')
    profiles = store['profiles']
    if not isinstance(profiles, dict) or len(profiles) > 100:
        raise LocalError('configuration_profiles.profiles must contain at most 100 full snapshots.')
    def check(value):
        if not isinstance(value, dict) or KEY in value:
            raise LocalError('A profile must be a complete runtime configuration without nested configuration_profiles.')
        normalize(value, path)
    for name, value in profiles.items():
        _name(name)
        check(value)
    if store['active'] is not None and (not isinstance(store['active'], str) or store['active'] not in profiles):
        raise LocalError('Active configuration profile must name a saved profile or be null.')
    previous = store['previous']
    if previous is not None:
        known(previous, {'profile', 'snapshot'}, 'configuration_profiles.previous')
        if set(previous) != {'profile', 'snapshot'}:
            raise LocalError('Previous configuration requires profile and snapshot.')
        if previous['profile'] is not None:
            _name(previous['profile'])
        check(previous['snapshot'])


def prepare_snapshot(raw, proposed, *, active_profile=None):
    """Pure composition for editors already holding the lifecycle lock.

    The caller must validate and atomically write the returned document, after
    checking old and new managed ports. A no-op preserves the previous snapshot.
    """
    changed = snapshot(proposed)
    if changed == snapshot(raw) and active_profile is None:
        return copy.deepcopy(raw)
    store = _store(raw)
    if active_profile is not None:
        _name(active_profile)
        if store['profiles'].get(active_profile) != changed:
            raise LocalError('Selected profile does not match the complete proposed configuration.')
    if changed != snapshot(raw):
        store['previous'] = {'profile': _matching_active_profile(raw), 'snapshot': snapshot(raw)}
    store['active'] = active_profile
    changed[KEY] = store
    return changed


def prepare_saved_profile(raw, name, proposed, *, replace=False):
    """Pure catalog update; keep every active runtime field unchanged."""
    _name(name)
    changed = copy.deepcopy(raw)
    store = _store(raw)
    value = snapshot(proposed)
    if name in store['profiles'] and store['profiles'][name] != value and not replace:
        raise LocalError('Profile already exists with different settings. Use --replace explicitly.')
    store['profiles'][name] = value
    store['active'] = name if value == snapshot(raw) else active_profile(raw)
    # Replacing the currently named profile with a different prepared profile
    # must not leave the active label pointing at unrelated settings.
    if store['active'] == name and value != snapshot(raw):
        store['active'] = None
    changed[KEY] = store
    return changed


def configuration_diff(before, after):
    """Leaf differences distinguish absent values from explicit null/false."""
    result = []
    def walk(left, right, path):
        if isinstance(left, dict) and isinstance(right, dict):
            for key in sorted(set(left) | set(right)):
                location = path + '/' + str(key).replace('~', '~0').replace('/', '~1')
                if key not in left:
                    result.append({'path': location, 'change': 'added', 'after': copy.deepcopy(right[key])})
                elif key not in right:
                    result.append({'path': location, 'change': 'removed', 'before': copy.deepcopy(left[key])})
                else:
                    walk(left[key], right[key], location)
        elif left != right or type(left) is not type(right):
            result.append({'path': path or '/', 'change': 'changed', 'before': copy.deepcopy(left), 'after': copy.deepcopy(right)})
    walk(snapshot(before), snapshot(after), '')
    return result


def _read(path):
    from .managed_config import normalize, read_raw
    path, raw = read_raw(path)
    normalize(raw, path)
    return path, raw


def _commit(path, raw, changed, *, apply, action):
    from .managed_config import digest, normalize, read_raw, write_config
    old_cfg, new_cfg = normalize(raw, path), normalize(changed, path)
    report = {'configuration': str(path), 'action': action, 'applied': False,
              'active_profile': active_profile(changed), 'active_model': changed['active_model'],
              'changes': configuration_diff(raw, changed), 'inference_started': False,
              'catalog_policy': 'Exact model registry from the complete snapshot; saved profile catalog retained.',
              'before_sha256': digest(snapshot(raw)), 'after_sha256': digest(snapshot(changed))}
    if apply:
        from .workflows.stale import ensure_ports_clear_for_configuration
        ensure_ports_clear_for_configuration(old_cfg)
        ensure_ports_clear_for_configuration(new_cfg)
        if read_raw(path)[1] != raw:
            raise LocalError('Configuration changed during preparation; no replacement made.', 409)
        write_config(path, changed)
        report['applied'] = True
    return report


def list_profiles(path=None):
    _, raw = _read(path)
    store = _store(raw)
    from .managed_config import digest
    previous = store['previous']
    return {'active_profile': active_profile(raw), 'active_model': raw['active_model'],
            'profiles': [{'name': name, 'active_model': value['active_model'], 'sha256': digest(value),
                          'matches_active': value == snapshot(raw)} for name, value in sorted(store['profiles'].items())],
            'previous': None if previous is None else {'profile': previous['profile'],
                         'active_model': previous['snapshot']['active_model'], 'sha256': digest(previous['snapshot'])}}


def show_profile(path=None, name=None):
    _, raw = _read(path)
    if name is None:
        return snapshot(raw)
    _name(name)
    try:
        return _store(raw)['profiles'][name]
    except KeyError as exc:
        raise LocalError('Unknown configuration profile: ' + name) from exc


def diff_profile(path, name, other=None):
    return configuration_diff(show_profile(path, other), show_profile(path, name))


def save_profile(path, name, *, replace=False, proposed=None, apply=True):
    from .managed_config import configuration_lock
    # Saving changes the config digest too, so all writes need a stopped session.
    with configuration_lock(path):
        path, raw = _read(path)
        changed = prepare_saved_profile(raw, name, raw if proposed is None else proposed, replace=replace)
        report = _commit(path, raw, changed, apply=apply, action='save')
        report['saved_profile'] = name
        return report


def use_profile(path, name, *, apply=False):
    from .managed_config import configuration_lock
    with configuration_lock(path):
        path, raw = _read(path)
        _name(name)
        if name not in _store(raw)['profiles']:
            raise LocalError('Unknown configuration profile: ' + name)
        changed = prepare_snapshot(raw, _store(raw)['profiles'][name], active_profile=name)
        return _commit(path, raw, changed, apply=apply, action='use')


def back_profile(path, *, apply=False):
    from .managed_config import configuration_lock
    with configuration_lock(path):
        path, raw = _read(path)
        previous = _store(raw)['previous']
        if previous is None:
            raise LocalError('No previous complete configuration is recorded.')
        label = previous['profile']
        if _store(raw)['profiles'].get(label) != previous['snapshot']:
            label = None
        changed = prepare_snapshot(raw, previous['snapshot'], active_profile=label)
        return _commit(path, raw, changed, apply=apply, action='back')


COMPONENTS = {
    'headroom': ('headroom.enabled', 'Optional prompt compression proxy; requires its configured executable and ports.'),
    'dashboard': ('dashboard.auto_start', 'Start the dashboard with the managed session; telemetry collection remains active.'),
    'probe': ('session.auto_probe', 'Run the startup probe automatically; manual tool gates remain mandatory.'),
    'resources': ('resources.enabled', 'Monitor target-capacity limits; required by restored workflows and local-16g/local-64g contexts.'),
    'direct': ('direct.enabled', 'Enable the configured standalone Pac-Man direct benchmark; not a loop executor selector.'),
    'agent-loop': ('workflow.startup', 'Automatically start the restored direct/agent loop after the startup probe; off keeps manual loop invocation available. Agent tasks separately require agent-edits.'),
    'agent-edits': ('workflow.allow_agent_edits', 'Allow the restored agent executor to edit the approved workspace.'),
    'verification': ('workflow.allow_verification_code', 'Allow configured verification commands; required for loop startup.'),
    'review': ('review_enabled', 'Original advisory LLM review, including its existing fail-open error behavior.'),
    'thinking': ('thinking_mode', 'Explicit oMLX reasoning mode and bounded budget; use llmstack reasoning on --budget-tokens N or reasoning off.'),
    'compaction': ('claude.compaction', 'Claude client automatic compaction; native token admission stays mandatory.'),
}


def list_components(path=None):
    path, raw = _read(path)
    from .managed_config import normalize
    cfg = normalize(raw, path)
    result = []
    for name, (field, effect) in COMPONENTS.items():
        parts = field.split('.')
        value = cfg
        for part in parts:
            value = value.get(part) if isinstance(value, dict) else None
        if name == 'compaction':
            value = cfg['claude_compaction']
        enabled = value == ('loop' if name == 'agent-loop' else 'auto' if name == 'compaction' else 'on' if name == 'thinking' else True)
        available = name not in ('headroom', 'direct', 'resources') or bool(raw.get(parts[0]))
        if name in ('agent-loop', 'agent-edits', 'verification'):
            available = 'workflow' in raw
        result.append({'name': name, 'field': field, 'enabled': enabled, 'value': value,
                       'configurable': available and name != 'thinking', 'effect': effect})
    return {'components': result,
            'mandatory': ['Native context/token admission', 'Tool validation and tool gate before agent use',
                          'Lifecycle ownership and one in-flight request', 'Explicit reasoning mode and token budget',
                          'Resources for restored workflows/local contexts; probe, approved workspace and verification for automatic loop; edit approval for agent tasks']}


def set_component(path, name, enabled, *, apply=False):
    from .managed_config import configuration_lock
    if name not in COMPONENTS or type(enabled) is not bool:
        raise LocalError('Choose a listed component and an explicit on/off value.')
    if name == 'thinking':
        if enabled:
            raise LocalError('Use llmstack reasoning on --budget-tokens N to choose an explicit reasoning budget; off remains the default.')
        from .generation_policy import set_reasoning
        return set_reasoning(path, 'off', apply=apply)
    with configuration_lock(path):
        path, raw = _read(path)
        proposed = snapshot(raw)
        field = COMPONENTS[name][0]
        parts = field.split('.')
        if len(parts) == 2:
            if parts[0] not in proposed or not proposed[parts[0]]:
                if not enabled:
                    return _commit(path, raw, raw, apply=apply, action='component')
                raise LocalError('Configure ' + parts[0] + ' completely before enabling this component.')
            value = ('loop' if enabled else 'serve') if name == 'agent-loop' else ('auto' if enabled else 'disabled') if name == 'compaction' else enabled
            proposed[parts[0]][parts[1]] = value
        else:
            proposed[field] = 'off' if name == 'thinking' else enabled
        workflow = proposed.get('workflow', {})
        if name == 'agent-loop' and enabled:
            required = ('workspace_approved', 'allow_verification_code')
            if not all(workflow.get(key) is True for key in required):
                raise LocalError('Automatic loop requires explicit workspace_approved and allow_verification_code. Agent tasks separately require agent-edits on.')
            if not proposed.get('resources', {}).get('enabled'):
                raise LocalError('Automatic agent loop requires enabled resources.')
            if proposed['session'].get('auto_probe') is not True:
                raise LocalError('Automatic agent loop requires probe on; it starts only after the startup probe succeeds.')
        if workflow.get('startup') == 'loop' and name in ('verification', 'probe') and not enabled:
            raise LocalError('Disable agent-loop automatic startup before disabling ' + name + '.')
        changed = prepare_snapshot(raw, proposed)
        report = _commit(path, raw, changed, apply=apply, action='component')
        report.update(component=name, enabled=enabled)
        return report
