from __future__ import annotations
import json, os, signal, socket, subprocess, sys, time
from pathlib import Path
import psutil
import pytest

from llmstack.managed_config import default_config, write_config, load_config
from llmstack.m4.common import LocalError
from llmstack.workflows.stale import cleanup, inspect, ensure_ports_clear_for_configuration


def free_port():
    with socket.socket() as s:
        s.bind(('127.0.0.1', 0)); return s.getsockname()[1]


def wait_open(port, want=True, timeout=5):
    deadline=time.monotonic()+timeout
    while time.monotonic()<deadline:
        with socket.socket() as s:
            s.settimeout(.1); opened=s.connect_ex(('127.0.0.1',port))==0
        if opened==want:return
        time.sleep(.05)
    raise AssertionError((port,want))


@pytest.fixture
def cfg(tmp_path):
    lab=tmp_path/'lab'; target=lab/'models'/'bonsai-ternary'; target.mkdir(parents=True)
    (target/'ternel_packed_model.py').write_text('# synthetic')
    (target/'ternel_manifest.json').write_text('{}')
    runtime=lab/'venv-ternary'/'bin'/'python'; runtime.parent.mkdir(parents=True); runtime.write_text('')
    raw=default_config(lab,tmp_path/'llama')
    raw['models']['bonsai-ternary']['target']=str(target)
    raw['models']['bonsai-ternary']['runtime_python']=str(runtime)
    raw['session']['state_dir']=str(tmp_path/'state')
    raw['log_dir']=str(tmp_path/'logs')
    raw['inference_port']=free_port();raw['gateway_port']=free_port()
    path=tmp_path/'llmstack_config.json';write_config(path,raw,exclusive=True)
    return load_config(path)


def start_listener(port,target, *, include_target=True):
    code='''import socket,sys,time\np=int(sys.argv[-1]);s=socket.socket();s.setsockopt(socket.SOL_SOCKET,socket.SO_REUSEADDR,1);s.bind(("127.0.0.1",p));s.listen();time.sleep(60)'''
    args=[sys.executable,'-c',code]
    if include_target:args += ['--model',str(target),'--port']
    args += [str(port)]
    p=subprocess.Popen(args,start_new_session=True)
    wait_open(port,True)
    return p


def record(cfg, proc, *, manager_pid=99999999, manager_born=1.0):
    state=Path(cfg['state_dir']);state.mkdir(parents=True,exist_ok=True)
    row={'session_id':'old','config_path':cfg['_path'],'config_sha256':'old','model':'bonsai-ternary',
         'manager_pid':manager_pid,'manager_create_time':manager_born,
         'backend_pid':proc.pid,'backend_create_time':psutil.Process(proc.pid).create_time(),
         'backend_port':cfg['backend_port'],'gateway_port':cfg['gateway_port'],
         'target':cfg['models']['bonsai-ternary']['target'],'phase':'failed','ended_at':'old'}
    (state/'session.json').write_text(json.dumps(row))


def terminate(proc):
    if proc.poll() is None:
        try:os.killpg(proc.pid,signal.SIGTERM)
        except ProcessLookupError:pass
        try:proc.wait(timeout=3)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid,signal.SIGKILL);proc.wait(timeout=3)


def test_verified_stale_native_is_reclaimed(cfg):
    p=start_listener(cfg['backend_port'],cfg['models']['bonsai-ternary']['target'])
    try:
        record(cfg,p)
        before=inspect(cfg)
        assert before['occupied_ports']['native']==cfg['backend_port']
        assert [x['pid'] for x in before['verified_stale_owned']]==[p.pid]
        assert 'native' not in before['unknown_occupied_ports']
        result=cleanup(cfg,apply=True)
        assert result['cleanup_complete'] is True
        p.wait(timeout=3);wait_open(cfg['backend_port'],False)
    finally:terminate(p)


def test_unknown_listener_is_never_killed(cfg):
    p=start_listener(cfg['backend_port'],cfg['models']['bonsai-ternary']['target'],include_target=False)
    try:
        record(cfg,p)
        before=inspect(cfg)
        assert not before['verified_stale_owned']
        assert before['unknown_occupied_ports']['native']==cfg['backend_port']
        result=cleanup(cfg,apply=True)
        assert result['cleanup_complete'] is False
        assert p.poll() is None
        with pytest.raises(LocalError,match='unverified process'):
            ensure_ports_clear_for_configuration(cfg)
    finally:terminate(p)


def test_live_manager_is_not_cleaned(cfg):
    p=start_listener(cfg['backend_port'],cfg['models']['bonsai-ternary']['target'])
    try:
        me=psutil.Process()
        record(cfg,p,manager_pid=me.pid,manager_born=me.create_time())
        view=inspect(cfg);assert view['manager_alive']
        with pytest.raises(LocalError,match='manager is still alive'):
            cleanup(cfg,apply=True)
        assert p.poll() is None
    finally:terminate(p)


def test_workflow_guard_reports_verified_stale(cfg):
    p=start_listener(cfg['backend_port'],cfg['models']['bonsai-ternary']['target'])
    try:
        record(cfg,p)
        with pytest.raises(LocalError,match='cleanup-stale --apply'):
            ensure_ports_clear_for_configuration(cfg)
    finally:terminate(p)
