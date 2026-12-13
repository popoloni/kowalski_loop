"""Session evidence and telemetry, never a writable configuration source."""
from __future__ import annotations
import copy
import json
import os
from pathlib import Path
import threading
import psutil
from .native_metrics import mapping, nonnegative_int, finite_number
from .m4.common import append_json, now, write_json


CONTROLLER_REVISION = '2.15-work-item-rotation'


def runtime_configuration(cfg):
    """Immutable policy evidence from the configuration this process started with."""
    from .generation_policy import reasoning_policy, sampler_defaults
    model = cfg['models'][cfg['active_model']]
    return {
        'running_profile': cfg.get('_active_profile'),
        'context_profile': cfg.get('context_profile', 'legacy'),
        'reasoning_policy': reasoning_policy(model, output_tokens=cfg['output_tokens']),
        'configured_sampling': sampler_defaults(model),
        'native_api_model': cfg['models'][cfg['active_model']]['api_model'],
        'workflow_engine': cfg.get('workflow', {}).get('engine', 'supervisor'),
        'three_loop_policy': copy.deepcopy(cfg.get('workflow', {}).get('three_loop', {})),
        'backend_transport': cfg['models'][cfg['active_model']].get('transport', 'local'),
        'backend_namespace': ('macos-host' if cfg['models'][cfg['active_model']].get('transport') == 'host-relay-v1' else 'controller-host'),
        'component_policy': {
            'headroom_enabled': bool(cfg.get('headroom', {}).get('enabled')),
            'direct_enabled': bool(cfg.get('direct', {}).get('enabled')),
            'startup': cfg.get('workflow', {}).get('startup', 'serve'),
            'auto_probe': bool(cfg.get('auto_probe')),
            'claude_compaction': cfg.get('claude_compaction', 'auto'),
            'dashboard_auto_start': bool(cfg.get('dashboard', {}).get('auto_start')),
            'resources_enabled': bool(cfg.get('resources', {}).get('enabled')),
            'allow_agent_edits': bool(cfg.get('workflow', {}).get('allow_agent_edits')),
            'allow_verification_code': bool(cfg.get('workflow', {}).get('allow_verification_code')),
            'review_enabled': bool(cfg.get('review_enabled')),
        },
        'resource_policy': copy.deepcopy(cfg.get('resources', {})),
    }


class SessionState:
    def __init__(self, cfg, session_id):
        self.cfg = cfg
        self.lock = threading.RLock()
        self.path = Path(cfg['state_dir']) / 'session.json'
        self.events_path = Path(cfg['log_dir']) / ('kowalski-' + session_id + '.jsonl')
        try:
            manager_born = psutil.Process(os.getpid()).create_time()
        except psutil.Error:
            manager_born = None
        self.data = {
            'schema_version': 2, 'controller_revision': CONTROLLER_REVISION, 'session_id': session_id, 'model': cfg['active_model'],
            'config_path': cfg['_path'], 'config_sha256': cfg['_config_sha256'],
            'manager_pid': os.getpid(), 'manager_create_time': manager_born, 'pid': os.getpid(), 'backend_pid': None,
            'backend': cfg['models'][cfg['active_model']]['type'],
            'backend_ownership': cfg['models'][cfg['active_model']].get('ownership', 'owned'),
            **runtime_configuration(cfg),
            'target': cfg['models'][cfg['active_model']]['target'],
            'backend_port': cfg['backend_port'], 'gateway_port': cfg['gateway_port'],
            'context_tokens': cfg['context_tokens'], 'output_tokens': cfg['output_tokens'],
            'claude_compaction': cfg.get('claude_compaction', 'auto'),
            'started_at': now(), 'updated_at': now(), 'phase': 'preflight',
            'tool_gate_passed': False, 'direct_text_gate_passed': False, 'execution_mode': 'mixed' if cfg.get('workflow',{}).get('restored') else ('direct' if cfg.get('direct', {}).get('enabled') else 'claude'), 'generation_state_uncertain': False,
            'tool_contract_blocked': False, 'last_tool_error': None,
            'last_protocol_error': None, 'last_request_shape': None,
            'events_path': str(self.events_path), 'backend_log': None,
            'activity': None, 'evaluation': None, 'last_error': None, 'headroom_route_errors': 0,
            'transport': 'buffered completion; SSE heartbeat is not first-token latency',
            'requests': {'completed': 0, 'errors': 0, 'truncated': 0, 'prompt_tokens': 0,
                         'completion_tokens': 0, 'cached_tokens': 0, 'wall_seconds': 0.0,
                         'rejected': 0, 'usage_reported': 0, 'cache_reported': 0},
        }
        self.persist()

    def persist(self):
        self.data['updated_at'] = now()
        write_json(self.path, self.data)

    def update(self, **values):
        with self.lock:
            if self.data.get('ended_at'):
                return  # A late worker must never resurrect a stopped/failed session.
            self.data.update(values)
            self.persist()

    def snapshot(self):
        with self.lock:
            return json.loads(json.dumps(self.data))

    def event(self, event, **values):
        with self.lock:
            record = {'at': now(), 'session_id': self.data['session_id'], 'model': self.data['model'],
                      'config_sha256': self.data['config_sha256'], 'event': event, **values,
                      'backend': self.data['backend'], 'backend_pid': self.data.get('backend_pid'),
                      'backend_create_time': self.data.get('backend_create_time'),
                      'host_backend_identity': self.data.get('host_backend_identity'),
                      'relay_epoch': self.data.get('relay_epoch')}
            if self.data.get('ended_at'):
                record['late_after_shutdown'] = True
                append_json(self.events_path, record)
                return
            append_json(self.events_path, record)
            counters = self.data['requests']
            if event == 'headroom_route_error':
                self.data['headroom_route_errors'] = self.data.get('headroom_route_errors', 0) + 1
                self.data['last_error'] = values.get('error')
            if event == 'request_rejected':
                counters['rejected'] += 1
                if values.get('stage') == 'message_conversion':
                    self.data['last_protocol_error'] = record
                    self.data['last_request'] = record
                    self.data['last_error'] = record.get('error')
            if event == 'request':
                # Tokenization can reject a request after request_start, before generation.
                # Count it once as an error and once in the pre-inference subset.
                if values.get('submitted') is False:
                    counters['rejected'] += 1
                status = values.get('status')
                counters['errors' if status == 'error' else 'completed'] += 1
                counters['truncated'] += int(values.get('finish_reason') == 'length')
                usage = mapping(values.get('usage'))
                # Do not attribute an explicitly different model's tokens to this model.
                if values.get('native_identity') != 'mismatch':
                    for key in ('prompt_tokens', 'completion_tokens'):
                        value = nonnegative_int(usage.get(key))
                        if value is not None: counters[key] += value
                    if all(nonnegative_int(usage.get(k)) is not None for k in ('prompt_tokens', 'completion_tokens')):
                        counters['usage_reported'] += 1
                    cached = nonnegative_int(mapping(usage.get('prompt_tokens_details')).get('cached_tokens'))
                    if cached is not None:
                        counters['cached_tokens'] += cached
                        counters['cache_reported'] += 1
                counters['wall_seconds'] += finite_number(values.get('wall_seconds')) or 0.0
                self.data['last_request'] = record
                if values.get('response_received'):
                    self.data['last_native_response'] = record
            self.persist()
