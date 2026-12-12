"""Conservative recovery of processes provably owned by a dead Kowalski session.

This module never kills an unknown listener.  It only offers automatic cleanup
when the last session record, PID create time and command line all agree that a
live process is the exact native/Headroom child started by this Kowalski
checkout.  A live manager always wins: configuration changes and cleanup are
refused while it exists.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
import signal
import socket
import time
from typing import Any

import psutil

from llmstack.m4.common import LocalError


def _alive(pid: Any, born: Any) -> psutil.Process | None:
    if type(pid) is not int or pid <= 0 or type(born) not in (int, float):
        return None
    try:
        p = psutil.Process(pid)
        if abs(p.create_time() - float(born)) > 0.02:
            return None
        if not p.is_running() or p.status() == psutil.STATUS_ZOMBIE:
            return None
        return p
    except psutil.Error:
        return None


def _cmdline(p: psutil.Process) -> list[str]:
    try:
        return p.cmdline()
    except psutil.Error:
        return []


def _port_open(port: int) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
            s.settimeout(0.15)
            return s.connect_ex(("127.0.0.1", int(port))) == 0
    except OSError:
        return False


def managed_ports(cfg: dict) -> dict[str, int]:
    result = {
        "native": int(cfg["backend_port"]),
        "gateway": int(cfg["gateway_port"]),
    }
    model = cfg.get('models', {}).get(cfg.get('active_model'), {})
    if model.get('ownership') == 'external':
        result.pop('native', None)
    h = cfg.get("headroom") or {}
    if h.get("enabled"):
        if type(h.get("port")) is int:
            result["headroom"] = h["port"]
        if type(h.get("guard_port")) is int:
            result["headroom_guard"] = h["guard_port"]
    return result


def _load_last(cfg: dict) -> dict | None:
    path = Path(cfg["state_dir"]) / "session.json"
    try:
        row = json.loads(path.read_text())
    except (OSError, ValueError, TypeError):
        return None
    if not isinstance(row, dict):
        return None
    try:
        if Path(row.get("config_path", "")).resolve() != Path(cfg["_path"]).resolve():
            return None
    except (OSError, TypeError):
        return None
    return row


def _candidate(label: str, p: psutil.Process | None, *, needles: list[str], port: int | None) -> dict | None:
    if p is None:
        return None
    cmd = _cmdline(p)
    joined = " ".join(cmd)
    if not cmd:
        return None
    # Require all stable ownership markers.  A PID/create-time match is strong,
    # but the command check prevents a malformed/stale record from authorizing
    # termination of a process that was exec'd into something unrelated.
    if any(n and n not in joined for n in needles):
        return None
    if port is not None and str(port) not in cmd and ("--port " + str(port)) not in joined:
        return None
    return {
        "kind": label,
        "pid": p.pid,
        "create_time": p.create_time(),
        "command": cmd[:24],
        "port": port,
    }


def inspect(cfg: dict) -> dict:
    ports = managed_ports(cfg)
    occupied = {name: port for name, port in ports.items() if _port_open(port)}
    state = _load_last(cfg)
    report: dict[str, Any] = {
        "config_path": cfg["_path"],
        "state_record": str(Path(cfg["state_dir"]) / "session.json"),
        "occupied_ports": occupied,
        "manager_alive": False,
        "verified_stale_owned": [],
        "unknown_occupied_ports": dict(occupied),
        "last_session_id": state.get("session_id") if state else None,
    }
    if not state:
        return report
    manager = _alive(state.get("manager_pid"), state.get("manager_create_time"))
    if manager is not None:
        report["manager_alive"] = True
        report["manager_pid"] = manager.pid
        report["unknown_occupied_ports"] = {}
        return report

    # Backend child: target and port are both present in every managed native
    # command assembled by 2.9+ adapters.
    bp = state.get("backend_pid")
    bb = state.get("backend_create_time")
    selected = cfg.get('models', {}).get(cfg.get('active_model'), {})
    external = (state.get('backend_ownership') == 'external'
                or selected.get('ownership') == 'external')
    backend = None if external else _alive(bp, bb)
    backend_port = state.get("backend_port") if type(state.get("backend_port")) is int else ports.get("native")
    target = str(state.get("target") or "")
    c = _candidate("native", backend, needles=[target], port=backend_port)
    if c:
        report["verified_stale_owned"].append(c)
        if occupied.get("native") == backend_port:
            report["unknown_occupied_ports"].pop("native", None)

    # Headroom is recorded by HeadroomRoute.publish() inside session.json.
    hstate = state.get("headroom") if isinstance(state.get("headroom"), dict) else {}
    hp = _alive(hstate.get("pid"), hstate.get("create_time"))
    hport = hstate.get("port") if type(hstate.get("port")) is int else ports.get("headroom")
    headroom = _candidate("headroom", hp, needles=["headroom_local_bootstrap.py"], port=hport)
    if headroom:
        report["verified_stale_owned"].append(headroom)
        if occupied.get("headroom") == hport:
            report["unknown_occupied_ports"].pop("headroom", None)

    return report


def _terminate(candidate: dict, timeout: float = 5.0) -> dict:
    pid = candidate["pid"]
    born = candidate["create_time"]
    p = _alive(pid, born)
    if p is None:
        return dict(candidate, result="already-exited")
    try:
        pgid = os.getpgid(pid)
    except OSError:
        pgid = None
    try:
        if pgid == pid:
            os.killpg(pgid, signal.SIGTERM)
        else:
            p.terminate()
    except ProcessLookupError:
        return dict(candidate, result="already-exited")
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        gone = _alive(pid, born) is None
        port_closed = candidate.get("port") is None or not _port_open(candidate["port"])
        if gone and port_closed:
            return dict(candidate, result="terminated")
        time.sleep(0.1)
    raise LocalError(
        f"Verified stale Kowalski {candidate['kind']} process {pid} did not exit after SIGTERM. "
        "It was not SIGKILLed automatically; inspect and stop that exact process manually."
    )


def cleanup(cfg: dict, *, apply: bool, automatic: bool = False) -> dict:
    report = inspect(cfg)
    report["automatic"] = bool(automatic)
    report["applied"] = bool(apply)
    report["actions"] = []
    if report["manager_alive"]:
        if apply:
            raise LocalError(
                f"A Kowalski manager is still alive (PID {report.get('manager_pid')}). "
                "Use bash bin/kowalski.bash stop or Ctrl+C in its terminal; stale cleanup never kills a live manager."
            )
        return report
    if apply:
        for candidate in report["verified_stale_owned"]:
            report["actions"].append(_terminate(candidate))
        # Recompute only the port state; keep the original evidence above.
        report["remaining_occupied_ports"] = {
            name: port for name, port in managed_ports(cfg).items() if _port_open(port)
        }
        # Anything still bound after verified children are gone is unknown.
        if report["remaining_occupied_ports"]:
            report["cleanup_complete"] = False
        else:
            report["cleanup_complete"] = True
    return report


def ensure_ports_clear_for_configuration(cfg: dict) -> None:
    """Refuse a config/workflow mutation while any managed port is occupied.

    The lifecycle lock already catches a normal live manager.  This additional
    check catches orphaned children left by a previously crashed manager before
    the common configuration is changed underneath them.
    """
    report = inspect(cfg)
    if report["manager_alive"]:
        raise LocalError("Kowalski is still running. Stop the current managed session before changing the workflow.", 409)
    if report["occupied_ports"]:
        if report["verified_stale_owned"]:
            raise LocalError(
                "A previous Kowalski child still owns a managed port. Run "
                "`bash bin/kowalski.bash cleanup-stale --apply` while stopped, then retry the workflow command."
            )
        raise LocalError(
            "A managed port is occupied by an unverified process. Inspect it with "
            "`lsof -nP -iTCP -sTCP:LISTEN | egrep ':(8787|8788|8789|8790)'` and stop its owner deliberately."
        )
