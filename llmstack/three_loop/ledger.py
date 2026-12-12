"""Role accounting and a durable no-replay boundary for the three-loop engine.

This ledger attributes usage to roles. The gateway's native_budget additionally
admits *each* native request, including CLI tool turns invisible to this layer.
An interrupted role is never assumed cancelled or retried on resume.
"""
from __future__ import annotations

import math
import time
import uuid
from pathlib import Path

from llmstack.m4.common import LocalError, write_json
from .reference.util import read_json


DEFAULT_LIMITS = {
    "max_run_seconds": 7200,
    "max_native_calls": 200,
    "max_total_tokens": 2_000_000,
    "max_attempts": 4,
}


def validate_limits(limits: dict) -> dict:
    if set(limits) - set(DEFAULT_LIMITS):
        raise LocalError("Unknown three-loop budget limit.")
    policy = {**DEFAULT_LIMITS, **limits}
    for name, value in policy.items():
        if type(value) is not int or value <= 0:
            raise LocalError(f"{name} must be a positive integer.")
    if policy["max_attempts"] > 8:
        raise LocalError("At most eight attempts per milestone are supported.")
    return policy


class Ledger:
    def __init__(self, path: Path, limits: dict):
        self.path, self.limits = path, validate_limits(limits)
        if path.is_symlink():
            raise LocalError("Symlinked role ledger is refused.")
        if path.exists():
            self.state = read_json(path)
            if self.state.get("schema_version") != 1 or self.state.get("limits") != self.limits:
                raise LocalError("Run budget changed; use a new run directory.", 409)
        else:
            self.state = {"schema_version": 1, "limits": self.limits,
                          "started_at": time.time(), "input_tokens": 0,
                          "output_tokens": 0, "native_calls": 0,
                          "role_calls": 0, "duration_s": 0.0,
                          "pending": None, "entries": []}
            self.save()

    def save(self):
        write_json(self.path, self.state)

    def check_safe(self):
        if self.state.get("pending"):
            raise LocalError("An unresolved role prevents resume; generation is not replayed.", 503)

    def remaining_seconds(self) -> float:
        # Persisted wall time includes downtime; restarting cannot renew a budget.
        return self.limits["max_run_seconds"] - max(0.0, time.time() - self.state["started_at"])

    def begin(self, role: str, out: Path, timeout_s=None) -> dict:
        self.check_safe()
        if self.remaining_seconds() <= 0:
            raise LocalError("Three-loop duration budget exhausted.", 429)
        if self.state["native_calls"] >= self.limits["max_native_calls"]:
            raise LocalError("Three-loop native-call budget exhausted.", 429)
        if self.state["input_tokens"] + self.state["output_tokens"] >= self.limits["max_total_tokens"]:
            raise LocalError("Three-loop token budget exhausted.", 429)
        cap = self.remaining_seconds()
        if timeout_s is not None:
            if isinstance(timeout_s, bool) or not isinstance(timeout_s, (int, float)) or not math.isfinite(timeout_s) or timeout_s <= 0:
                raise LocalError("Role timeout must be positive and finite.")
            cap = min(cap, timeout_s)
        record = {"id": uuid.uuid4().hex, "role": role, "out": str(out),
                  "started_at": time.time(), "timeout_s": cap}
        self.state["pending"] = record
        self.state["role_calls"] += 1
        self.save()
        return record

    def finish(self, record: dict, result: dict):
        if self.state.get("pending", {}).get("id") != record["id"]:
            raise LocalError("Role reservation mismatch.", 503)
        usage = result.get("usage") if isinstance(result, dict) else None
        if not isinstance(usage, dict) or any(type(usage.get(k)) is not int or usage[k] < 0
                                             for k in ("input_tokens", "output_tokens", "native_calls")):
            raise LocalError("Role result has no trustworthy usage; reservation remains unresolved.", 503)
        if type(result.get("ok")) is not bool or not isinstance(result.get("summary"), str) or not isinstance(result.get("stop"), str):
            raise LocalError("Malformed role result; reservation remains unresolved.", 503)
        duration = result.get("duration_s")
        if isinstance(duration, bool) or not isinstance(duration, (int, float)) or duration < 0 or not math.isfinite(duration):
            raise LocalError("Invalid role duration; reservation remains unresolved.", 503)
        for key in ("input_tokens", "output_tokens", "native_calls"):
            self.state[key] += usage[key]
        self.state["duration_s"] += duration
        self.state["entries"].append({**record, "finished_at": time.time(), "usage": usage,
                                      "duration_s": duration, "ok": result["ok"], "stop": result["stop"]})
        self.state["pending"] = None
        self.save()
        if (self.state["native_calls"] > self.limits["max_native_calls"]
                or self.state["input_tokens"] + self.state["output_tokens"] > self.limits["max_total_tokens"]
                or self.remaining_seconds() <= 0):
            raise LocalError("Actual role usage exceeded the run budget.", 429)

    def failed(self, record: dict, exc: BaseException):
        pending = self.state.get("pending")
        if pending and pending["id"] == record["id"]:
            # Definitive preflight rejection can end the role, but uncertain
            # transport, malformed results and process interruption cannot.
            if isinstance(exc, LocalError) and exc.status < 500:
                self.state["entries"].append({**record, "finished_at": time.time(),
                                              "ok": False, "stop": "rejected",
                                              "status": exc.status, "usage": None})
                self.state["pending"] = None
            else:
                pending["uncertain"] = True
                pending["error_type"] = type(exc).__name__
            self.save()

    def settled(self, out: Path) -> bool:
        return any(e["out"] == str(out) and e.get("usage") is not None for e in self.state["entries"])

    def exhausted(self) -> bool:
        return (self.remaining_seconds() <= 0
                or self.state["native_calls"] >= self.limits["max_native_calls"]
                or self.state["input_tokens"] + self.state["output_tokens"] >= self.limits["max_total_tokens"])

    def summary(self) -> dict:
        return {k: self.state[k] for k in ("started_at", "input_tokens", "output_tokens",
                                          "native_calls", "role_calls", "duration_s", "pending")}
