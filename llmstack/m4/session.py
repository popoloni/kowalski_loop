from __future__ import annotations
import fcntl
import json
import os
from pathlib import Path
import shlex
import signal
import sys
import contextlib
import socket
import subprocess
import threading
import time
import uuid
from llmstack.models.registry import build_backend
from .common import LocalError, now, offline_env, request_json, sha256, stop_owned_process, write_json
from .gateway import Engine, build_server
from .settings import get_key
from llmstack.managed_config import configuration_lock, unchanged
from llmstack.managed_state import SessionState


def unused_port(port):
    with socket.socket() as s:
        # TIME_WAIT is not a live owner. Never use SO_REUSEPORT.
        s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            s.bind(('127.0.0.1', port))
        except OSError as e:
            raise LocalError(
                f'Port {port} is already occupied after stale-owned cleanup. ' 
                'Kowalski never kills an unverified listener. Run `bash bin/kowalski.bash cleanup-stale` ' 
                'for ownership evidence, then stop the named owner deliberately.'
            ) from e


def inspect_backend(cfg, name, accept_code=False):
    model = cfg['models'][name]
    from llmstack.workflows.resources import preflight as budget_preflight
    from llmstack.workflows.native import command,inspect_generic,LEGACY_TYPES
    if model['type'] == 'omlx':
        from llmstack.omlx import inspect_model_assets
        if model.get('transport') == 'host-relay-v1':
            from llmstack.omlx import OMLXClient
            client = OMLXClient(model)
            evidence = client.attestation()
            cfg['_host_relay_client'] = client
            cfg['_host_relay_attestation'] = evidence
            return {'model': name, 'source': model['source'], 'checked_at': now(),
                    'ownership': 'external', 'base_url': model['base_url'],
                    'transport': 'host-relay-v1', 'api_model': model['api_model'], 'command': [],
                    'assets': evidence['assets'], 'host_backend_identity': evidence['identity'],
                    'relay_epoch': evidence['epoch'], 'target_capacity': budget_preflight(cfg),
                    'context_tokens': cfg['context_tokens'], 'working_memory_guaranteed': False,
                    'contract': 'omlx-tokenize-v1', 'live_contract_verified': False,
                    'scope': 'Authenticated host metadata and memory observation only; no tokenization or model loading.'}
        return {'model': name, 'source': model['source'], 'checked_at': now(),
                'ownership': 'external', 'base_url': model['base_url'],
                'api_model': model['api_model'], 'command': [],
                'assets': inspect_model_assets(model),
                'target_capacity': budget_preflight(cfg),
                'context_tokens': cfg['context_tokens'],
                'working_memory_guaranteed': False,
                'contract': 'omlx-tokenize-v1', 'live_contract_verified': False,
                'scope': 'Local assets/policy only; no HTTP requests or model loading.'}
    if model['type'] in LEGACY_TYPES:
        # Preserve the official catalog reference in persistent config, but run
        # only an already-cached local snapshot through an existing compatible
        # runtime. A clearly oversized declared model is rejected before cache
        # resolution under a constrained target policy.
        r=cfg.get('resources',{})
        requirement=model.get('ram_required_gb')
        if r.get('enabled') and requirement is not None and requirement>r['target_ram_gib']:
            raise LocalError('Selected model declares more host RAM than the target workload policy allows. Change the explicit resource profile while stopped; the physical host does not waive it.')
        provenance={'model':name,'source':model.get('source') or model.get('target'),'catalog_target':model.get('target'),'checked_at':now()}
        return inspect_generic(cfg,name,provenance)
    target = Path(model['target'])
    if not target.exists():
        raise LocalError(f'Existing checkpoint not found: {target}. No model download was attempted.')
    provenance = {'model': name, 'source': model['source'], 'target': str(target), 'checked_at': now()}
    snapshot = (target if target.is_dir() else target.parent) / '_SNAPSHOT.json'
    if snapshot.exists():
        provenance['snapshot'] = json.loads(snapshot.read_text())
    else:
        provenance['snapshot'] = None
        print('WARNING: no _SNAPSHOT.json. Record the exact revision before interpreting benchmark results.')
    provenance['target_capacity'] = budget_preflight(cfg)
    if model['type'] == 'mlx_packed':
        custom = target / 'ternel_packed_model.py'
        manifest = target / 'ternel_manifest.json'
        if not custom.is_file() or not manifest.is_file():
            raise LocalError('Expected packed-Bonsai loader/manifest is missing.')
        provenance['checkpoint_code_sha256'] = sha256(custom)
        if model.get('checkpoint_code_sha256') != provenance['checkpoint_code_sha256'] and not accept_code:
            raise LocalError('Packed Bonsai code needs hash-bound approval in llmstack_config.json. Review it, then run: llmstack model use bonsai-ternary --accept-checkpoint-code')
        executable = Path(model['runtime_python'])
        if not executable.is_file():
            raise LocalError(f'Dedicated existing runtime missing: {executable}')
        metadata = subprocess.run([str(executable), '-I', '-c',
                                  'import json,importlib.metadata as m; print(json.dumps({x:m.version(x) for x in ["mlx","mlx-lm","transformers"]}))'],
                                 capture_output=True, text=True, timeout=30, env=offline_env())
        if metadata.returncode:
            raise LocalError('Cannot inspect the packed-Bonsai environment: ' + metadata.stderr[-1500:])
        versions = json.loads(metadata.stdout)
        if versions['mlx-lm'] != '0.31.3':
            raise LocalError(f'This adapter targets the working MLX-LM 0.31.3 loader, found {versions["mlx-lm"]}. Do not upgrade the working environment blindly.')
        provenance['runtime_versions'] = versions
        help_cmd = [str(executable), '-m', 'mlx_lm.server', '--help']
        required = ['--model', '--prompt-concurrency', '--decode-concurrency', '--chat-template-args', '--prefill-step-size', '--prompt-cache-size']
    else:
        if target.suffix.lower() != '.gguf':
            raise LocalError('llama.cpp profile requires an explicitly selected local GGUF.')
        executable = Path(model['runtime_executable'])
        if not executable.is_file():
            raise LocalError(f'llama-server missing: {executable}. Install separately; no auto-install performed.')
        help_cmd = [str(executable), '--help']
        required = ['--alias', '--jinja', '--cache-ram', '--offline'] + (['--fit'] if cfg.get('resources',{}).get('enabled') else [])
        ver = subprocess.run([str(executable), '--version'], capture_output=True, text=True, timeout=30)
        provenance['runtime_version_output'] = ver.stdout + ver.stderr
        provenance['weight_file_bytes'] = target.stat().st_size
    help_result = subprocess.run(help_cmd, capture_output=True, text=True, timeout=45, env=offline_env())
    help_text = help_result.stdout + help_result.stderr
    if help_result.returncode or any(flag not in help_text for flag in required):
        raise LocalError('Installed native server help does not match this adapter. Review its version; no missing flag was removed.')
    backend = build_backend(name, model)
    provenance['command'] = command(cfg,name)
    provenance['context_tokens'] = cfg['context_tokens']
    provenance['working_memory_guaranteed'] = False
    return provenance


def read_tail(path, limit=16384):
    try:
        with Path(path).open('rb') as f:
            f.seek(0, 2)
            f.seek(max(0, f.tell()-limit))
            return f.read().decode('utf-8', errors='replace')
    except OSError:
        return ''


def serve(cfg, name=None, accept_code=False, preflight_only=False):
    """Normal Kowalski run owns native server, gateway, and automatic dashboard."""
    name = name or cfg['active_model']
    if name != cfg['active_model']:
        raise LocalError('Select the model in llmstack_config.json with llmstack model use; no one-off model override.')
    with configuration_lock(cfg['_path']):
        if not unchanged(cfg):
            raise LocalError('Configuration changed before startup. Reload it.')
        provenance = inspect_backend(cfg, name, accept_code)
        print(('Attach external oMLX: ' + provenance['base_url']) if provenance.get('ownership') == 'external'
              else shlex.join(provenance['command']), flush=True)
        state_dir = Path(cfg['state_dir'])
        state_dir.mkdir(parents=True, exist_ok=True, mode=0o700)
        write_json(state_dir / (name+'-preflight.json'), provenance)
        if preflight_only:
            print('Preflight passed. No model loaded or listener started. Tool calling still needs the live startup probe.')
            return 0
        # A controller crash can leave its start_new_session native/Headroom child
        # alive after the lifecycle flock disappears.  Reclaim only processes
        # that match the previous session's PID create-time AND command markers.
        # Unknown listeners remain a hard error.
        from llmstack.workflows.stale import cleanup as cleanup_stale
        stale = cleanup_stale(cfg, apply=True, automatic=True)
        for action in stale.get('actions', []):
            print(f"Recovered stale owned {action['kind']} PID {action['pid']}: {action['result']}", flush=True)
        if provenance.get('ownership') != 'external':
            unused_port(cfg['backend_port'])
        unused_port(cfg['gateway_port'])
        if provenance.get('ownership') == 'external':
            from llmstack.omlx_runtime import assert_safe_reattach, listener_identity
            from llmstack.workflows.stale import _load_last
            # Check before replacing the previous session record: otherwise a
            # failed reattachment could erase evidence of an unfinished request.
            if cfg['models'][name].get('transport') == 'host-relay-v1':
                from llmstack.omlx_relay import assert_safe_remote_reattach
                cfg['_host_relay_recovery'] = assert_safe_remote_reattach(cfg['_host_relay_client'].attestation(), _load_last(cfg))
            else:
                assert_safe_reattach(listener_identity(cfg['models'][name]), _load_last(cfg))
        sid = uuid.uuid4().hex
        cfg = dict(cfg, _session_id=sid)
        telemetry = SessionState(cfg, sid)
        cfg['_telemetry'] = telemetry
        return _run_owned(cfg, name, provenance, telemetry)


def _run_owned(cfg, name, provenance, telemetry):
    backend = server = dashboard = stream = engine = route = budget = loop_process = None
    stop_event = threading.Event()
    monitor = probe_worker = budget_thread = None
    log_path = Path(cfg['log_dir']) / f"{name}-{cfg['_session_id']}-backend.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    old_handlers = {}
    exit_code = 0
    failure = None
    external = provenance.get('ownership') == 'external'
    remote = external and cfg['models'][name].get('transport') == 'host-relay-v1'
    external_client = external_identity = None

    def stop():
        stop_event.set()
        if server is not None:
            server.shutdown()

    def interrupted(signum, frame):
        # Managed process only. Cleanup in finally also stops its native child.
        raise KeyboardInterrupt

    try:
        if threading.current_thread() is threading.main_thread():
            for signum in (signal.SIGTERM, signal.SIGINT):
                old_handlers[signum] = signal.signal(signum, interrupted)
        key = get_key(cfg, create=True)
        telemetry.update(phase='loading', provenance=provenance, backend_log=str(log_path))
        telemetry.event('session_start', config_path=cfg['_path'], backend=name)
        if external:
            from llmstack.omlx import OMLXClient
            from llmstack.omlx_runtime import listener_identity
            external_client = cfg.get('_host_relay_client') if remote else None
            if external_client is None:
                external_client = OMLXClient(cfg['models'][name])
            external_client.check_contract()
            external_client.check_server_tools()
            external_settings = external_client.check_server_settings()
            cfg['_omlx_settings_fingerprint'] = external_settings['settings_fingerprint_sha256']
            item = external_client.check_model()
            advertised = item.get('max_model_len')
            if type(advertised) is int and advertised < cfg['context_tokens']:
                raise LocalError('Configured context exceeds the oMLX model catalogue limit.')
            if remote:
                from llmstack.omlx_relay import observation_fields
                evidence = external_client.attestation()
                cfg['_host_relay_client'] = external_client
                cfg['_host_relay_attestation'] = evidence
                external_identity = evidence['identity']
                telemetry.update(host_backend_identity=external_identity, relay_epoch=evidence['epoch'],
                                 **observation_fields(evidence),
                                 backend_namespace='macos-host', backend_transport='host-relay-v1',
                                 host_relay_recovery=cfg.get('_host_relay_recovery'))
                if cfg.get('_host_relay_recovery'):
                    telemetry.event('host_relay_reconciled', **cfg['_host_relay_recovery'])
            else:
                external_identity = listener_identity(cfg['models'][name])
                cfg['_external_backend_identity'] = external_identity
            telemetry.update(backend_pid=None if remote else external_identity['pid'],
                             backend_create_time=None if remote else external_identity['create_time'],
                             backend_ownership='external', backend_log=None,
                             external_contract='omlx-tokenize-v1',
                             external_settings=external_settings,
                             external_memory_enforcement='observe and detach; oMLX process is never terminated')
        if cfg.get('resources',{}).get('enabled'):
            from llmstack.workflows.resources import BudgetMonitor, violation_message
            budget=BudgetMonitor(cfg,telemetry)
            def check_budget():
                while not stop_event.wait(cfg['resources']['poll_seconds']):
                    record=budget.sample()
                    if record['violation']:
                        failure_message = violation_message(record['violation'], record.get('violation_kind'))
                        telemetry.update(phase='failed',last_error=failure_message)
                        telemetry.event('resource_violation',**record)
                        if engine:engine.worker_failed(failure_message)
                        # Terminate the owned native process; the normal watcher
                        # completes session shutdown. No process-wide pkill.
                        if backend:stop_owned_process(backend)
                        stop()
                        return
            budget_thread=threading.Thread(target=check_budget,daemon=True)
        if not external:
            stream = log_path.open('w')
            backend = subprocess.Popen(provenance['command'], stdout=stream, stderr=subprocess.STDOUT,
                                       env=offline_env(), start_new_session=True)
            try:
                import psutil
                born = psutil.Process(backend.pid).create_time()
            except Exception:
                born = None
            telemetry.update(backend_pid=backend.pid, backend_create_time=born)
        if budget:
            initial_budget = budget.sample()
            if initial_budget['violation']:
                raise LocalError(violation_message(initial_budget['violation'], initial_budget.get('violation_kind'), before_startup=True))
            budget_thread.start()
        # Same existing dashboard entry point; no second dashboard/config file.
        if cfg.get('dashboard', {}).get('auto_start') and sys.stdout.isatty():
            dashboard = subprocess.Popen([sys.executable, '-m', 'llmstack.tools.dflash_dashboard',
                                          '--config', cfg['_path'], '--session', cfg['_session_id']],
                                         cwd=Path(cfg['_path']).parent, start_new_session=True)
            telemetry.update(dashboard={'configured_auto_start': True, 'phase': 'running',
                                        'pid': dashboard.pid, 'reason': None})
        else:
            automatic = bool(cfg.get('dashboard', {}).get('auto_start'))
            telemetry.update(dashboard={'configured_auto_start': automatic,
                                        'phase': 'not_started' if automatic else 'disabled',
                                        'pid': None, 'reason': 'no_tty' if automatic else 'configuration'})
            print('Dashboard: bash bin/launch_dashboard.bash (automatic display is disabled or output is not a TTY)', flush=True)
        deadline = time.monotonic() + cfg['startup_timeout_seconds']
        while time.monotonic() < deadline:
            if budget and budget.violation:
                raise LocalError(violation_message(budget.violation, getattr(budget, 'violation_kind', None)))
            if external:
                break  # Authenticated discovery was checked without loading a model.
            if backend.poll() is not None:
                raise LocalError(f'Native server exited ({backend.returncode}). Inspect {log_path}')
            tail = read_tail(log_path)
            if 'Traceback (most recent call last)' in tail or 'generation thread died' in tail:
                raise LocalError(f'Native worker failed. Inspect {log_path}; HTTP discovery is not readiness.')
            if not unchanged(cfg): raise LocalError('Configuration changed during loading. Restart Kowalski.')
            try:
                info = request_json(f"http://127.0.0.1:{cfg['backend_port']}/v1/models", timeout=2)
                if cfg['models'][name]['api_model'] in [x.get('id') for x in info.get('data', [])]:
                    break
            except LocalError:
                pass
            time.sleep(0.25)
        else:
            raise LocalError(f'Native startup timed out. Inspect {log_path}')
        engine = Engine(cfg, name, key)
        if cfg.get('headroom',{}).get('enabled'):
            from llmstack.workflows.headroom import HeadroomRoute
            route=HeadroomRoute(cfg,engine)
            route.start();engine.headroom_route=route
        server = build_server(engine)
        engine.stop_callback = stop
        telemetry.update(phase='listening')

        def watch():
            while not stop_event.wait(0.5):
                if dashboard and dashboard.poll() is not None:
                    telemetry.update(dashboard={'configured_auto_start': True, 'phase': 'stopped',
                                                'pid': dashboard.pid, 'reason': 'process_exited'})
                if route and route.process.poll() is not None:
                    engine.worker_failed('Configured Headroom process exited; route not bypassed.');stop();return
                if external:
                    try:
                        if remote:
                            evidence = external_client.attestation()
                            telemetry.update(**observation_fields(evidence))
                        else:
                            from llmstack.omlx_runtime import assert_listener
                            assert_listener(cfg['models'][name], external_identity)
                    except LocalError as exc:
                        engine.worker_failed(str(exc)); stop(); return
                elif backend.poll() is not None:
                    engine.worker_failed(f'Native process exited: {backend.returncode}')
                    stop()
                    return
                if not external and ('generation thread died' in read_tail(log_path) or 'Traceback (most recent call last)' in read_tail(log_path)):
                    engine.worker_failed('Native worker traceback; inspect the session backend log.')
                    stop()
                    return
                if not unchanged(cfg):
                    try: engine.assert_current()
                    except LocalError: pass
                telemetry.update(heartbeat_at=now())
        monitor = threading.Thread(target=watch, daemon=True)
        monitor.start()

        def auto_probe():
            try:
                engine.probe(tools=(cfg['workflow']['startup']=='serve') if cfg.get('workflow',{}).get('restored') else None)
                if cfg.get('workflow',{}).get('startup')=='loop':
                    nonlocal loop_process
                    loop_log=(Path(cfg['log_dir'])/('loop-'+cfg['_session_id']+'.log')).open('w')
                    try:
                        loop_process=subprocess.Popen([sys.executable,'-m','llmstack.cli','loop'],cwd=Path(cfg['_path']).parent,stdout=loop_log,stderr=subprocess.STDOUT,start_new_session=True)
                        telemetry.update(loop_pid=loop_process.pid,loop_log=str(loop_log.name))
                    finally:loop_log.close()
                if not dashboard: print('READY: original plan loop and interactive clients use the same managed model.' if cfg.get('workflow',{}).get('restored') else ('READY: direct text gate passed. Use bash bin/launch_direct.bash.' if cfg.get('direct',{}).get('enabled') else 'READY: tool round trip passed. Use llmstack interactive or llmstack eval.'),flush=True)
            except Exception as e:
                if not isinstance(e, LocalError): engine.worker_failed('Startup probe failed: '+str(e))
                if not dashboard: print('NOT READY: '+str(e)+'; see llmstack status/dashboard. No automatic retry.', flush=True)
        if cfg.get('auto_probe', True):
            probe_worker = threading.Thread(target=auto_probe, daemon=True)
            probe_worker.start()
        if not dashboard:
            print(f"Kowalski session {cfg['_session_id']}: {name}; gateway 127.0.0.1:{cfg['gateway_port']}", flush=True)
            print('External oMLX is observed, never started/stopped by Kowalski.' if external else f"Native log: {log_path}", flush=True)
            print('Keep this terminal running. Ctrl+C stops only this owned session.', flush=True)
        server.serve_forever(poll_interval=0.2)
        if engine.poisoned: exit_code = 1
    except KeyboardInterrupt:
        exit_code = 0
    except (LocalError, OSError, subprocess.SubprocessError) as e:
        failure = str(e)
        exit_code = 2
        telemetry.update(phase='failed', last_error=failure)
        telemetry.event('startup_error', error=failure)
    finally:
        stop_event.set()
        external_uncertain = bool(external and engine and
                                  (getattr(engine, 'in_flight', False) or engine.poisoned))
        if external_uncertain:
            exit_code = max(exit_code, 1)
        if engine:
            engine.poisoned = True
            engine.tool_gate_passed = False
        if loop_process:stop_owned_process(loop_process)
        if route:route.close()
        if backend: stop_owned_process(backend)
        if server: server.server_close()
        if dashboard:
            stop_owned_process(dashboard)
            telemetry.update(dashboard={'configured_auto_start': True, 'phase': 'stopped',
                                        'pid': dashboard.pid, 'reason': 'session_end'})
        if stream: stream.close()
        telemetry.update(phase='failed' if failure or exit_code else 'stopped', ended_at=now(),
                         tool_gate_passed=False, in_flight=False,
                         external_state_uncertain=external_uncertain,
                         generation_state_uncertain=bool(exit_code), exit_code=exit_code)
        telemetry.event('session_end', exit_code=exit_code)
        for signum, handler in old_handlers.items(): signal.signal(signum, handler)
    if failure: raise LocalError(failure)
    return exit_code
