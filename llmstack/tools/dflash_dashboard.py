import csv
import json
import os
import re
import time
import threading
import urllib.request
import uuid
from collections import deque
from datetime import datetime, timezone

import psutil
from llmstack.native_metrics import BACKENDS, mapping, finite_number, nonnegative_int, metric_capabilities, telemetry_metrics
from llmstack.config import DEFAULT_CONFIG, apply_runtime_network_defaults
from llmstack.services.inference_probe import detect_running_model
from llmstack.tools import power_sampler
from llmstack.tools.power_sampler import get_battery_info
from rich.align import Align
from rich.layout import Layout
from rich.live import Live
from rich.panel import Panel
from rich.table import Table

CONFIG_PATH = "llmstack_config.json"
START_AT_END = True
RECENT_KEEP = 12
DECODE_BAR_CAP = 8192

CSV_HEADER = [
    "backend",
    "served_target",
    "timestamp",
    "req",
    "prompt_tokens",
    "cached_tokens",
    "cache_hit_pct",
    "prefill_time_s",
    "decode_tokens",
    "decode_tps",
    "decode_time_s",
    "total_time_s",
    "accept_pct",
    "prefill_real_tps",
    "mlx_active_gb",
    "mlx_peak_gb",
    "gpu_power_w",
    "cpu_power_w",
    "thermal_throttled",
    "wall_start_s",
    "wall_end_s",
    "session_id",
    "accepted_tokens",
]

RE_TS = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2})")

# DFlash patterns
RE_DF_CACHE = re.compile(r"\[dflash\]\s+prefix cache hit\s+(\d+)/(\d+)\s+tokens")
RE_DF_PREFILL = re.compile(r"\[dflash\]\s+prefill:\s+(\d+)/(\d+)\s+tokens\s+\|\s+([\d.]+)s")
RE_DF_PROG = re.compile(
    r"\[dflash\]\s+(?P<tps>[\d.]+)\s+tok/s\s+\|\s+(?P<acc>[\d.]+)%\s+accepted\s+\|\s+"
    r"(?P<tok>\d+)\s+tokens\s+\|\s+(?P<tot>[\d.]+)s\s+\|\s+prompt:\s+(?P<prompt>\d+)"
)
RE_DF_END = re.compile(
    r"\[dflash\]\s+decode\s+(?P<tps>[\d.]+)\s+tok/s\b.*?prefill real\s+(?P<real>[\d.]+)\s+tok/s"
    r".*?(?P<acc>[\d.]+)%\s+accepted\s+\|\s+(?P<tok>\d+)\s+tokens\s+\|\s+(?P<tot>[\d.]+)s\s+\|"
    r"\s+prompt:\s+(?P<prompt>\d+)"
)
RE_DF_MEM = re.compile(
    r"req#(?P<req>\d+)\s+mlx_active=(?P<act>[\d.]+)\s+mlx_cache=(?P<cache>[\d.]+)\s+"
    r"mlx_peak=(?P<peak>[\d.]+)\s+rss_now=(?P<rss>[\d.]+)"
)

# TurboQuant / mlx_lm.server patterns
RE_TQ_PREFILL = re.compile(r"Prompt processing progress:\s+(\d+)/(\d+)")
RE_TQ_POST = re.compile(r'"POST /v1/chat/completions HTTP/1\.1" 200')
RE_TQ_CACHE = re.compile(r"Prompt Cache:\s+(\d+)\s+sequences,\s+([\d.]+)\s+GB")


def _bar(frac, width=22):
    frac = max(0.0, min(1.0, frac))
    n = int(frac * width)
    return "█" * n + "░" * (width - n)


def _fmt(v, nd=1):
    if v is None or v == "":
        return "N/A"
    if isinstance(v, float):
        return f"{v:.{nd}f}"
    return str(v)


def _parse_ts(line):
    m = RE_TS.match(line)
    return m.group(1) if m else ""


def _load_runtime_config(config_path=CONFIG_PATH):
    cfg = dict(DEFAULT_CONFIG)
    if os.path.exists(config_path):
        try:
            with open(config_path, encoding="utf-8") as f:
                cfg.update(json.load(f))
        except (OSError, json.JSONDecodeError):
            cfg = dict(DEFAULT_CONFIG)

    apply_runtime_network_defaults(cfg)

    base_dir = os.path.dirname(os.path.abspath(config_path))
    log_dir = cfg.get("log_dir", "logs")
    log_dir = log_dir if os.path.isabs(log_dir) else os.path.normpath(os.path.join(base_dir, log_dir))

    def resolve(key, filename):
        value = cfg.get(key, os.path.join(log_dir, filename))
        return value if os.path.isabs(value) else os.path.normpath(os.path.join(base_dir, value))

    active_name = cfg.get("active_model") or "dflash-qwen27b"
    active_target = None
    active_type = None
    models = cfg.get("models")
    if not isinstance(models, dict):
        models = {}
    model_cfg = models.get(active_name)
    if isinstance(model_cfg, dict):
        active_target = model_cfg.get("target")
        active_type = model_cfg.get("type")

    return {
        "log_file": resolve("dflash_log", "dflash_server.log"),
        "headroom_log": resolve("headroom_traffic_log", "headroom_traffic.jsonl"),
        "timings_csv": resolve("timings_csv", "dflash_timings.csv"),
        "active_model_name": active_name,
        "active_target": active_target,
        "active_type": active_type,
        "inference_health_url": cfg["inference_health_url"],
        "headroom_health_url": cfg["headroom_health_url"],
        "inference_port": cfg["inference_port"],
        "enable_power_sampling": cfg.get("enable_power_sampling", False),
        "hardware": cfg.get("hardware", {}),
    }
def detect_active_backend(cfg):
    probe = detect_running_model(port=cfg.get("inference_port", DEFAULT_CONFIG["inference_port"]), health_url=cfg["inference_health_url"], timeout=1.0, expected_target=cfg.get("active_target"))
    served = probe.get("model_id")
    backend = probe.get("backend_name")
    confidence = probe.get("confidence", "low")

    # A configured model is not evidence about the listener currently serving.
    if backend not in BACKENDS:
        backend = "unknown"
        confidence = "low"

    active_target = cfg.get("active_target")
    mismatch = bool(served and active_target and served != active_target)

    return {
        "backend_name": backend,
        "active_model_name": cfg.get("active_model_name") or "n/a",
        "active_target": active_target,
        "served_target": served,
        "confidence": confidence,
        "mismatch": mismatch,
    }


class BaseInferenceParser:
    name = "unknown"

    def on_backend_switch(self, monitor):
        pass

    def parse_line(self, monitor, line):
        return  # Unsupported backend/log format: no fabricated measurements.


class DFlashParser(BaseInferenceParser):
    name = "dflash"

    def parse_line(self, monitor, line):
        ts = _parse_ts(line)
        if "[dflash]" in line:
            monitor.last_log_wall = time.time()
            # This must happen before the cache/prefill branches return.
            if ("prefill:" in line or "prefix cache hit" in line) and monitor._request_start_wall is None:
                monitor._request_start_wall = time.time()

        m = RE_DF_CACHE.search(line)
        if m:
            monitor.cached = int(m.group(1))
            monitor.prompt = int(m.group(2))
            monitor.pf_cur, monitor.pf_total, monitor.pf_time = 0, max(monitor.prompt, 1), 0.0
            monitor.phase = "PREFILLING"
            return

        m = RE_DF_PREFILL.search(line)
        if m:
            monitor.pf_cur = int(m.group(1))
            monitor.pf_total = max(int(m.group(2)), 1)
            monitor.pf_time = float(m.group(3))
            monitor.phase = "DECODING" if monitor.pf_cur >= monitor.pf_total else "PREFILLING"
            return

        if "tok/s" in line and "accepted" in line and "decode " not in line:
            m = RE_DF_PROG.search(line)
            if m:
                monitor.dec_tps = float(m.group("tps"))
                monitor.dec_acc = float(m.group("acc"))
                monitor.dec_tok = int(m.group("tok"))
                monitor.prompt = int(m.group("prompt"))
                monitor.dec_time = monitor.dec_tok / monitor.dec_tps if monitor.dec_tps else 0.0
                monitor.phase = "DECODING"
            return

        m = RE_DF_END.search(line)
        if m:
            tps = float(m.group("tps"))
            tok = int(m.group("tok"))
            tot = float(m.group("tot"))
            prompt = int(m.group("prompt"))
            real = float(m.group("real"))
            dec_time = tok / tps if tps else 0.0
            pf_time = monitor.pf_time if monitor.pf_time > 0 else max(tot - dec_time, 0.0)
            if monitor.pending:
                monitor.commit(monitor.pending)
            # Build pending record with energy columns
            wall_start = monitor._request_start_wall if monitor._request_start_wall else time.time()
            wall_end = time.time()
            gpu_power, cpu_power, thermal_throttled = monitor.capture_power_sample(wall_start, wall_end)

            mlx_active_val = float(monitor.mlx_active) if monitor.mlx_active != "N/A" else None
            mlx_peak_val = None
            if monitor.pending and "mlx_peak_gb" in monitor.pending:
                mlx_peak_val = monitor.pending["mlx_peak_gb"]

            monitor.pending = {
                "backend": self.name,
                "served_target": monitor.runtime.get("served_target"),
                "timestamp": ts or "",
                "prompt_tokens": prompt,
                "cached_tokens": monitor.cached,
                "cache_hit_pct": round(100 * monitor.cached / prompt, 1) if prompt else None,
                "prefill_time_s": round(pf_time, 1),
                "decode_tokens": tok,
                "decode_tps": tps,
                "decode_time_s": round(dec_time, 1),
                "total_time_s": round(tot, 1),
                "accept_pct": round(float(m.group("acc")), 1),
                "prefill_real_tps": real,
                "mlx_active_gb": mlx_active_val,
                "mlx_peak_gb": mlx_peak_val,
                "gpu_power_w": gpu_power,
                "cpu_power_w": cpu_power,
                "thermal_throttled": thermal_throttled,
                "wall_start_s": round(wall_start, 3) if wall_start else "",
                "wall_end_s": round(wall_end, 3),
                "session_id": monitor.session_id,
                "accepted_tokens": tok,
            }
            monitor.phase = "IDLE"
            monitor.dec_tok, monitor.dec_tps, monitor.dec_time = tok, tps, dec_time
            monitor.pf_time = 0.0
            monitor.cached = 0
            monitor._request_start_wall = None
            return

        m = RE_DF_MEM.search(line)
        if m:
            monitor.mlx_active = m.group("act")
            monitor.mlx_cache = m.group("cache")
            monitor.rss_now = m.group("rss")
            if monitor.pending:
                monitor.pending["req"] = int(m.group("req"))
                monitor.pending["mlx_active_gb"] = float(m.group("act"))
                monitor.pending["mlx_peak_gb"] = float(m.group("peak"))
                monitor.commit(monitor.pending)
                monitor.pending = None
            return


class TurboQuantParser(BaseInferenceParser):
    def __init__(self, backend_name="turboquant"):
        self.name = backend_name
        self.req_counter = 0
        self.req_start_wall = None
        self.req_ts = ""
        self.inflight = False
        self.post_queue = 0
        self.post_ts = ""

    def on_backend_switch(self, monitor):
        self.req_start_wall = None
        self.req_ts = ""
        self.inflight = False
        self.post_queue = 0
        self.post_ts = ""
        monitor.pending = None
        monitor.mlx_active = "N/A"
        monitor.mlx_cache = "N/A"
        monitor.rss_now = "N/A"

    def _commit_request(self, monitor, ts_hint=""):
        now = time.time()
        self.req_counter += 1
        elapsed = (now - self.req_start_wall) if self.req_start_wall else 0.0

        # Energy columns for TurboQuant
        gpu_power, cpu_power, thermal_throttled = monitor.capture_power_sample(self.req_start_wall, now)

        rec = {
            "backend": self.name,
            "served_target": monitor.runtime.get("served_target"),
            "timestamp": self.req_ts or self.post_ts or ts_hint or "",
            "req": self.req_counter,
            "prompt_tokens": monitor.pf_total if monitor.pf_total > 1 else monitor.prompt,
            "cached_tokens": None,
            "cache_hit_pct": None,
            "prefill_time_s": None,  # Tail-reader wall time is not native prefill time.
            "decode_tokens": None,
            "decode_tps": None,
            "decode_time_s": None,
            "total_time_s": None,  # Neither native latency nor gateway end-to-end timing.
            "accept_pct": None,
            "prefill_real_tps": None,
            "mlx_active_gb": None,
            "mlx_peak_gb": None,
            "gpu_power_w": gpu_power,
            "cpu_power_w": cpu_power,
            "thermal_throttled": thermal_throttled,
            "wall_start_s": round(self.req_start_wall, 3) if self.req_start_wall else round(now, 3),
            "wall_end_s": round(now, 3),
            "session_id": monitor.session_id,
            "accepted_tokens": None,
        }
        monitor.commit(rec)
        monitor.phase = "IDLE"
        monitor.dec_tok = 0
        monitor.dec_tps = 0.0
        monitor.dec_acc = 0.0
        monitor.dec_time = 0.0
        monitor.pf_cur = 0
        monitor.pf_total = 1
        monitor.pf_time = 0.0
        monitor.prompt = 0
        self.req_start_wall = None
        self.req_ts = ""
        self.inflight = False
        if self.post_queue > 0:
            self.post_queue -= 1
        self.post_ts = ""

    def parse_line(self, monitor, line):
        ts = _parse_ts(line)

        m = RE_TQ_CACHE.search(line)
        if m:
            monitor.mlx_cache = m.group(2)

        m = RE_TQ_PREFILL.search(line)
        if m:
            cur = int(m.group(1))
            total = max(int(m.group(2)), 1)
            now = time.time()
            if cur == 0 or self.req_start_wall is None:
                self.req_start_wall = now
                self.req_ts = ts or ""
                self.inflight = True
            monitor.last_log_wall = now
            monitor.cached = 0
            monitor.prompt = total
            monitor.pf_cur = cur
            monitor.pf_total = total
            monitor.pf_time = (now - self.req_start_wall) if self.req_start_wall else 0.0
            monitor.phase = "DECODING" if cur >= total else "PREFILLING"
            if self.post_queue > 0 and cur >= total:
                self._commit_request(monitor, ts)
            return

        if RE_TQ_POST.search(line):
            monitor.last_log_wall = time.time()
            self.post_queue += 1
            self.post_ts = ts or self.post_ts
            if self.inflight and self.post_queue > 0 and monitor.pf_total > 1 and monitor.pf_cur >= monitor.pf_total:
                self._commit_request(monitor, ts)
            return


class Monitor:
    def __init__(self):
        self.status = "OFFLINE"
        self.inference_status = "[bold red]OFFLINE[/bold red]"
        self.headroom_status = "[bold red]OFFLINE[/bold red]"
        self.last_hb = 0.0

        self.cfg = _load_runtime_config(CONFIG_PATH)
        self.log_file = self.cfg["log_file"]
        self.headroom_log = self.cfg["headroom_log"]
        self.csv_file = self.cfg["timings_csv"]

        self.runtime = detect_active_backend(self.cfg)

        self._buf = ""
        self._fpos = os.path.getsize(self.log_file) if (START_AT_END and os.path.exists(self.log_file)) else 0

        self._hr_buf = ""
        self._hr_fpos = os.path.getsize(self.headroom_log) if (START_AT_END and os.path.exists(self.headroom_log)) else 0

        self.hr_recent = deque(maxlen=RECENT_KEEP)
        self.hr_count = 0
        self.hr_in_orig = 0
        self.hr_in_opt = 0
        self.hr_out = 0
        self.hr_saved = 0
        self.hr_cache_hits = 0
        self.hr_compressed = 0

        self.phase = "IDLE"
        self.prompt = 0
        self.cached = 0
        self.pf_cur = 0
        self.pf_total = 1
        self.pf_time = 0.0
        self.dec_tok = 0
        self.dec_tps = 0.0
        self.dec_acc = 0.0
        self.dec_time = 0.0
        self.last_log_wall = 0.0

        self.mlx_active = "N/A"
        self.mlx_cache = "N/A"
        self.rss_now = "N/A"

        self.pending = None
        self.recent = deque(maxlen=RECENT_KEEP)
        self.total_calls = 0

        self.parser = self._make_parser(self.runtime["backend_name"])

        # Power/energy tracking
        self.session_id = str(uuid.uuid4())
        self._is_laptop = power_sampler.is_laptop()
        self._battery_info = None
        self._power_sampling_enabled = self.cfg.get("enable_power_sampling", False)
        self._hardware = self.cfg.get("hardware", {})
        self._request_start_wall = None
        self._power_samples = deque(maxlen=7200)
        self._power_lock = threading.Lock()
        self._power_stop = threading.Event()
        self._power_thread = None

        os.makedirs(os.path.dirname(self.csv_file), exist_ok=True)

        # The dashboard must both inspect/rewrite the header and append new rows.
        # "a" is write-only, while "a+" still forces every write to EOF even
        # after seek(0), so use an update mode and explicitly seek to EOF once
        # header maintenance is complete.
        csv_mode = "r+" if os.path.exists(self.csv_file) else "w+"
        self.csv_fp = open(self.csv_file, csv_mode, newline="", encoding="utf-8")
        self.csv_w = csv.writer(self.csv_fp)

        # Always ensure the header matches CSV_HEADER.
        # Never delete data — replace only the stale first header row.
        self.csv_fp.seek(0)
        existing_header = self.csv_fp.readline().strip()
        needs_header = existing_header != ",".join(CSV_HEADER)

        if needs_header:
            # Rewrite file: new header + all existing data rows. An empty file
            # has no old header, so there are no rows to preserve.
            self.csv_fp.seek(0)
            lines = self.csv_fp.readlines()
            self.csv_fp.seek(0)
            self.csv_w.writerow(CSV_HEADER)
            for line in lines[1:]:  # skip the old/stale header
                stripped = line.strip()
                if stripped:
                    self.csv_fp.write(stripped + "\n")
            self.csv_fp.truncate()
            self.csv_fp.flush()

        # r+/w+ do not have append semantics. Keep the writer at EOF so calls
        # to commit() append records instead of overwriting existing rows.
        self.csv_fp.seek(0, os.SEEK_END)

        if self._power_sampling_enabled:
            self._power_thread = threading.Thread(
                target=self._power_sampling_loop,
                name="kowalski-power-sampler",
                daemon=True,
            )
            self._power_thread.start()

    def _power_sampling_loop(self):
        """Continuously sample power while the dashboard is running."""
        log_dir = os.path.dirname(self.csv_file) or "logs"
        while not self._power_stop.is_set():
            sample = {}
            error = ""
            try:
                sample = power_sampler.sample_powermetrics()
                error = power_sampler.get_last_power_error()
            except Exception as exc:
                error = f"unexpected sampling error: {exc}"

            captured_at = time.time()
            try:
                power_sampler.write_power_sample(log_dir=log_dir, sample=sample, error=error)
            except Exception:
                pass

            if sample and any(value is not None for value in sample.values()):
                record = dict(sample)
                record["epoch_s"] = captured_at
                with self._power_lock:
                    self._power_samples.append(record)
                # A successful powermetrics call already consumes roughly the
                # one-second sampling interval, so start the next sample now.
                continue

            # Avoid flooding the diagnostic CSV when sudo is unavailable.
            self._power_stop.wait(5.0)

    def capture_power_sample(self, wall_start=None, wall_end=None):
        """Return average power measured during a request window."""
        if not self._power_sampling_enabled:
            return "", "", ""

        end_s = float(wall_end or time.time())
        start_s = float(wall_start or end_s)
        with self._power_lock:
            samples = [
                sample for sample in self._power_samples
                if start_s <= float(sample.get("epoch_s", 0.0)) <= end_s
            ]
            # A powermetrics sample represents the preceding interval and may
            # be timestamped just after the request ended. Include one nearby
            # sample as a fallback for very short requests.
            if not samples and self._power_samples:
                latest = self._power_samples[-1]
                if abs(float(latest.get("epoch_s", 0.0)) - end_s) <= 2.0:
                    samples = [latest]

        if not samples:
            return "", "", ""

        def average(key):
            values = [float(item[key]) for item in samples if item.get(key) is not None]
            return round(sum(values) / len(values), 4) if values else ""

        thermal_states = [str(item.get("thermal_state") or "") for item in samples]
        known_thermal = [state for state in thermal_states if state]
        if any("thrott" in state.lower() for state in known_thermal):
            thermal_throttled = "yes"
        elif known_thermal:
            thermal_throttled = "no"
        else:
            thermal_throttled = ""

        return average("gpu_power_w"), average("cpu_power_w"), thermal_throttled

    def _make_parser(self, backend_name):
        if backend_name in ("turboquant", "mlx"):
            return TurboQuantParser(backend_name)
        if backend_name == 'dflash':
            return DFlashParser()
        parser = BaseInferenceParser()
        parser.name = backend_name
        return parser

    def refresh_runtime_context(self):
        old_runtime = self.runtime
        self.cfg = _load_runtime_config(CONFIG_PATH)
        self.runtime = detect_active_backend(self.cfg)

        if self.cfg["log_file"] != self.log_file:
            self.log_file = self.cfg["log_file"]
            self._fpos = os.path.getsize(self.log_file) if os.path.exists(self.log_file) else 0
            self._buf = ""
        if self.cfg["headroom_log"] != self.headroom_log:
            self.headroom_log = self.cfg["headroom_log"]
            self._hr_fpos = os.path.getsize(self.headroom_log) if os.path.exists(self.headroom_log) else 0
            self._hr_buf = ""

        if (self.parser.name != self.runtime["backend_name"]
                or old_runtime.get('served_target') != self.runtime.get('served_target')):
            # Do not carry old progress/rates or unread log lines into a new backend.
            self._fpos = os.path.getsize(self.log_file) if os.path.exists(self.log_file) else 0
            self._buf = ''
            self.pending = None
            self._request_start_wall = None
            self.recent.clear()
            self.phase = 'IDLE'
            self.prompt = self.cached = self.pf_cur = self.dec_tok = 0
            self.pf_total = 1
            self.pf_time = self.dec_tps = self.dec_acc = self.dec_time = 0.0
            self.mlx_active = self.mlx_cache = self.rss_now = 'N/A'
            self.parser = self._make_parser(self.runtime["backend_name"])
            self.parser.on_backend_switch(self)

    def heartbeat(self):
        now = time.time()
        if now - self.last_hb < 2.0:
            return
        self.last_hb = now
        self.refresh_runtime_context()

        inference_ok = False
        headroom_ok = False
        try:
            inference_ok = urllib.request.urlopen(self.cfg["inference_health_url"], timeout=1).getcode() == 200
        except Exception:
            inference_ok = False

        try:
            headroom_ok = urllib.request.urlopen(self.cfg["headroom_health_url"], timeout=1).getcode() == 200
        except Exception:
            headroom_ok = False

        self.inference_status = "[bold green]ONLINE[/bold green]" if inference_ok else "[bold red]OFFLINE[/bold red]"
        self.headroom_status = "[bold green]ONLINE[/bold green]" if headroom_ok else "[bold red]OFFLINE[/bold red]"

        if inference_ok and headroom_ok:
            self.status = "[bold green]ONLINE & HEALTHY[/bold green]"
        elif inference_ok or headroom_ok:
            self.status = "[bold yellow]DEGRADED[/bold yellow]"
        else:
            self.status = "[bold red]OFFLINE / UNREACHABLE[/bold red]"

    def read_new_lines(self):
        if not os.path.exists(self.log_file):
            return []
        size = os.path.getsize(self.log_file)
        if size < self._fpos:
            self._fpos, self._buf = 0, ""
        with open(self.log_file, "r", errors="ignore") as f:
            f.seek(self._fpos)
            data = f.read()
            self._fpos = f.tell()
        self._buf += data
        parts = self._buf.split("\n")
        self._buf = parts.pop()
        return parts

    def ingest(self):
        for line in self.read_new_lines():
            if not line:
                continue
            if "GET /v1/models" in line:
                continue
            self.parser.parse_line(self, line)

    def commit(self, rec):
        if "backend" not in rec:
            rec["backend"] = self.runtime.get("backend_name")
        if "served_target" not in rec:
            rec["served_target"] = self.runtime.get("served_target")
        row = [rec.get(k, "") for k in CSV_HEADER]
        self.csv_w.writerow(row)
        self.csv_fp.flush()
        self.recent.appendleft(rec)
        self.total_calls += 1

    def read_new_hr(self):
        if not os.path.exists(self.headroom_log):
            return []
        size = os.path.getsize(self.headroom_log)
        if size < self._hr_fpos:
            self._hr_fpos, self._hr_buf = 0, ""
        with open(self.headroom_log, "r", errors="ignore") as f:
            f.seek(self._hr_fpos)
            data = f.read()
            self._hr_fpos = f.tell()
        self._hr_buf += data
        parts = self._hr_buf.split("\n")
        self._hr_buf = parts.pop()
        return parts

    def ingest_headroom(self):
        for line in self.read_new_hr():
            line = line.strip()
            if not line:
                continue
            try:
                rec = json.loads(line)
            except Exception:
                continue
            self.hr_count += 1
            self.hr_in_orig += int(rec.get("input_tokens_original") or 0)
            self.hr_in_opt += int(rec.get("input_tokens_optimized") or 0)
            self.hr_out += int(rec.get("output_tokens") or 0)
            self.hr_saved += int(rec.get("tokens_saved") or 0)
            if rec.get("cache_hit"):
                self.hr_cache_hits += 1
            if int(rec.get("tokens_saved") or 0) > 0:
                self.hr_compressed += 1
            self.hr_recent.appendleft(rec)

    def panel_hardware(self):
        t = Table(show_header=False, expand=True, box=None)
        t.add_column("k", style="yellow", no_wrap=True)
        t.add_column("v", justify="left")
        cpu = psutil.cpu_percent(interval=None)
        vm = psutil.virtual_memory()
        ru, rt = vm.used / 1024**3, vm.total / 1024**3
        t.add_row("CPU:", f"{_bar(cpu/100, 16)} {cpu:.0f}%")
        t.add_row("RAM:", f"{_bar(ru/rt, 16)} {ru:.1f}/{rt:.1f} GB")
        t.add_row("", "")
        t.add_row("MLX active:", f"{_fmt(self.mlx_active)} GB" if self.mlx_active != "N/A" else "N/A")
        t.add_row("MLX cache:", f"{_fmt(self.mlx_cache)} GB" if self.mlx_cache != "N/A" else "N/A")
        t.add_row("RSS:", f"{_fmt(self.rss_now)} GB" if self.rss_now != "N/A" else "N/A")
        return Panel(t, title="[bold]Hardware[/bold]", border_style="cyan")

    def panel_battery(self):
        """Show battery info on laptops, skip on desktops."""
        if not self._is_laptop:
            return None
        self._battery_info = get_battery_info()
        if self._battery_info is None:
            return None
        bat = self._battery_info
        pct = bat.get("percent", 0)
        plugged = bat.get("plugged", False)
        secs = bat.get("secsleft", -1)

        if plugged:
            est = "Plugged"
        elif secs and secs > 0:
            hours = secs // 3600
            mins = (secs % 3600) // 60
            est = f"{hours}h {mins}m"
        else:
            est = "Calculating..."

        btext = f"🔋 {pct}% | Plugged: {'Yes' if plugged else 'No'} | Est: {est}"
        return Panel(btext, title="[bold]Battery[/bold]", border_style="green")

    def panel_current(self):
        c = {"IDLE": "bold green", "PREFILLING": "bold yellow blink", "DECODING": "bold cyan blink"}.get(
            self.phase, "white"
        )
        ago = ""
        if self.last_log_wall:
            ago = f"  [dim](+{time.time()-self.last_log_wall:.0f}s)[/dim]"
        cache_pct = (100 * self.cached / self.prompt) if self.prompt else 0

        t = Table(show_header=False, expand=True, box=None)
        t.add_column("k", style="yellow", no_wrap=True)
        t.add_column("v", justify="left")
        t.add_row("Backend:", self.runtime.get("backend_name", "unknown"))
        t.add_row("Phase:", f"[{c}]{self.phase}[/{c}]{ago}")
        if type(self.parser) is BaseInferenceParser:
            t.add_row('Native metrics:', 'N/D — no verified log parser for this backend')
            return Panel(t, title='Current Call (legacy log source)', border_style='yellow')
        cache_label = f'{cache_pct:.0f}%' if self.runtime.get('backend_name') == 'dflash' else 'N/D'
        t.add_row("Prompt:", f"{self.prompt} tok   [dim]cache {cache_label}[/dim]" if self.prompt else "N/A")

        t.add_row("", "")
        pf_frac = self.pf_cur / self.pf_total if self.pf_total else 0
        pf_style = "yellow" if self.phase == "PREFILLING" else "dim"
        t.add_row("Prefill:", f"[{pf_style}]{_bar(pf_frac)}[/{pf_style}] {pf_frac*100:4.0f}%")
        clock_label = 'native s' if self.runtime.get('backend_name') == 'dflash' else 'log-observer s (not native)'
        t.add_row("", f"[dim]{self.pf_cur}/{self.pf_total} tok · {_fmt(self.pf_time)} {clock_label}[/dim]")

        t.add_row("", "")
        if self.runtime.get("backend_name") == "dflash":
            dec_frac = self.dec_tok / DECODE_BAR_CAP if DECODE_BAR_CAP else 0
            dec_style = "cyan" if self.phase == "DECODING" else "dim"
            t.add_row("Decode:", f"[{dec_style}]{_bar(dec_frac)}[/{dec_style}] {self.dec_tok} tok")
            t.add_row("", f"[dim]{self.dec_time:.1f}s · {self.dec_tps:.1f} tok/s · {self.dec_acc:.0f}% acc[/dim]")
        else:
            t.add_row("Decode:", "[dim]N/A (not provided by MLX server logs)[/dim]")

        if self.phase == "IDLE" and self.recent:
            r = self.recent[0]
            t.add_row("", "")
            t.add_row(
                "Last call:",
                f"[green]pf {_fmt(r.get('prefill_time_s'))}s · tot {_fmt(r.get('total_time_s'))}s"
                f" · dec {_fmt(r.get('decode_tokens'))}[/green]",
            )

        return Panel(t, title="[bold]Current Call[/bold]", border_style="yellow")

    def panel_hr_summary(self):
        t = Table(show_header=False, expand=True, box=None)
        t.add_column("k", style="magenta", no_wrap=True)
        t.add_column("v", justify="right")
        pct = (100 * self.hr_saved / self.hr_in_orig) if self.hr_in_orig else 0.0
        chr_ = (100 * self.hr_cache_hits / self.hr_count) if self.hr_count else 0.0
        t.add_row("Status:", self.headroom_status)
        t.add_row("Requests:", f"{self.hr_count}")
        t.add_row("In orig:", f"{self.hr_in_orig:,}")
        t.add_row("In sent:", f"{self.hr_in_opt:,}")
        t.add_row("Saved:", f"[green]{self.hr_saved:,} ({pct:.1f}%)[/green]")
        t.add_row("Output:", f"{self.hr_out:,}")
        t.add_row("Compressed:", f"{self.hr_compressed}/{self.hr_count}")
        t.add_row("HR cache hit:", f"{chr_:.0f}%")
        return Panel(t, title="[bold]🗜️ Headroom[/bold]", border_style="magenta")

    def panel_hr_requests(self):
        t = Table(expand=True, box=None, header_style="bold white")
        t.add_column("time", justify="left")
        t.add_column("in→sent", justify="right")
        t.add_column("saved", justify="right", style="green")
        t.add_column("%", justify="right", style="green")
        t.add_column("out", justify="right", style="cyan")
        t.add_column("transform", justify="left", style="dim")
        t.add_column("hit", justify="center")
        for rec in self.hr_recent:
            ts = str(rec.get("timestamp", ""))[11:19]
            xf = ",".join(s.replace("router:", "") for s in (rec.get("transforms_applied") or [])) or "—"
            if len(xf) > 24:
                xf = xf[:23] + "…"
            t.add_row(
                ts,
                f"{rec.get('input_tokens_original', 0)}→{rec.get('input_tokens_optimized', 0)}",
                str(rec.get("tokens_saved", 0)),
                f"{float(rec.get('savings_percent', 0)):.1f}",
                str(rec.get("output_tokens", 0)),
                xf,
                "✓" if rec.get("cache_hit") else "·",
            )
        return Panel(t, title="[bold]Headroom Requests[/bold]", border_style="magenta")

    def panel_recent(self):
        if self.runtime.get("backend_name") == "dflash":
            t = Table(expand=True, box=None, header_style="bold white")
            for col, just, style in [
                ("#", "right", "dim"),
                ("time", "left", None),
                ("prompt", "right", None),
                ("c%", "right", None),
                ("pf s", "right", "yellow"),
                ("dec", "right", None),
                ("t/s", "right", "cyan"),
                ("dec s", "right", "cyan"),
                ("tot s", "right", "green"),
                ("acc%", "right", None),
            ]:
                t.add_column(col, justify=just, style=style) if style else t.add_column(col, justify=just)
            for r in self.recent:
                t.add_row(
                    _fmt(r.get("req"), 0),
                    str(r.get("timestamp", ""))[-8:],
                    _fmt(r.get("prompt_tokens"), 0),
                    _fmt(r.get("cache_hit_pct")),
                    _fmt(r.get("prefill_time_s")),
                    _fmt(r.get("decode_tokens"), 0),
                    _fmt(r.get("decode_tps")),
                    _fmt(r.get("decode_time_s")),
                    _fmt(r.get("total_time_s")),
                    _fmt(r.get("accept_pct")),
                )
            title = f"[bold]Inference Completed ({self.runtime.get('backend_name')})[/bold] (logged {self.total_calls})"
            return Panel(t, title=title, border_style="white")

        t = Table(expand=True, box=None, header_style="bold white")
        t.add_column("#", justify="right", style="dim")
        t.add_column("time", justify="left")
        t.add_column("prompt", justify="right")
        t.add_column("pf s", justify="right", style="yellow")
        t.add_column("tot s", justify="right", style="green")
        t.add_column("dec", justify="right")
        for r in self.recent:
            t.add_row(
                _fmt(r.get("req"), 0),
                str(r.get("timestamp", ""))[-8:],
                _fmt(r.get("prompt_tokens"), 0),
                _fmt(r.get("prefill_time_s")),
                _fmt(r.get("total_time_s")),
                _fmt(r.get("decode_tokens"), 0),
            )
        title = f"[bold]Inference Completed ({self.runtime.get('backend_name')})[/bold] (logged {self.total_calls})"
        return Panel(t, title=title, border_style="white")

    def render(self):
        self.heartbeat()
        self.ingest()
        self.ingest_headroom()

        backend = self.runtime.get("backend_name", "unknown")
        served_target = self.runtime.get("served_target") or "n/a"

        header_text = (
            f"⚡ Inference Monitor   |   engine={backend}   |   inference {self.inference_status}   |   "
            f"served {served_target}   |   headroom {self.headroom_status}"
        )

        layout = Layout()
        layout.split_column(
            Layout(name="header", size=3),
            Layout(name="battery", size=1),
            Layout(name="main", size=12),
            Layout(name="bottom"),
        )
        layout["main"].split_row(
            Layout(self.panel_hardware(), name="hw"),
            Layout(self.panel_current(), name="cur"),
            Layout(self.panel_hr_summary(), name="hrs"),
        )
        layout["bottom"].split_row(
            Layout(self.panel_recent(), name="inf"),
            Layout(self.panel_hr_requests(), name="hrr"),
        )
        layout["header"].update(Panel(Align.center(header_text), style="bold white on blue"))

        # Battery panel (laptop only)
        bat_panel = self.panel_battery()
        if bat_panel:
            layout["battery"].update(bat_panel)
        else:
            layout["battery"].update("")

        return layout

    def close(self):
        self._power_stop.set()
        if self._power_thread and self._power_thread.is_alive():
            self._power_thread.join(timeout=3.0)
        try:
            self.csv_fp.close()
        except Exception:
            pass
        # Write session summary
        self._write_session_summary()

    def _write_session_summary(self):
        """Write aggregated energy/cost data to logs/session_summary.jsonl."""
        try:
            log_dir = os.path.dirname(self.csv_file) or "logs"
            summary_path = os.path.join(log_dir, "session_summary.jsonl")

            energy_data = power_sampler.compute_session_energy(
                timings_csv=self.csv_file,
                power_csv=os.path.join(log_dir, "power_metrics.csv")
                if self._power_sampling_enabled
                else None,
                hardware=self._hardware,
            )

            if not energy_data:
                return

            summary = {
                "session_id": self.session_id,
                "start": str(self.recent[-1].get("timestamp", "")) if self.recent else "",
                "end": datetime.now(timezone.utc).isoformat(),
                "total_calls": self.total_calls,
            }
            summary.update(energy_data)

            with open(summary_path, "a") as f:
                f.write(json.dumps(summary) + "\n")
                f.flush()
        except Exception:
            pass


class ManagedMonitor:
    """The existing dashboard's native-session source. Never parses stale DFlash logs."""
    def __init__(self, config_path=CONFIG_PATH, session_id=None):
        self.config_path = config_path
        self.pinned_session = session_id

    @staticmethod
    def _process(pid, born):
        """PID alone is not process identity: OSes reuse it after process exit."""
        if type(pid) is not int or pid <= 0 or finite_number(born) is None:
            return None
        try:
            proc = psutil.Process(pid)
            if not proc.is_running() or proc.status() == psutil.STATUS_ZOMBIE:
                return None
            return proc if abs(proc.create_time() - born) < 0.01 else None
        except psutil.Error:
            return None

    def snapshot(self):
        from pathlib import Path
        from llmstack.managed_config import load_config
        try:
            cfg = load_config(self.config_path)
        except Exception as e:
            return {'phase': 'configuration_error', 'error': str(e), 'session': None, 'requests': [], 'effective_tool_gate': False}
        result = {'phase': 'stopped', 'configured_model': cfg['active_model'], 'config_path': cfg['_path'],
                  'configured_sha256': cfg['_config_sha256'], 'session': None, 'requests': [],
                  'refresh_seconds': cfg['dashboard']['refresh_seconds'], 'memory': {},
                  'effective_tool_gate': False, 'ignored_events': 0}
        # System observations are independent of a model and never added to RSS/VRAM.
        try:
            vm, swap = psutil.virtual_memory(), psutil.swap_memory()
            result['memory'] = {'system_total_bytes': vm.total, 'system_available_bytes': vm.available,
                                'swap_used_bytes': swap.used, 'backend_rss_bytes': None,
                                'gpu_memory_bytes': None, 'power_watts': None}
        except (psutil.Error, OSError):
            pass
        path = Path(cfg['state_dir']) / 'session.json'
        try:
            state = json.loads(path.read_text())
        except FileNotFoundError:
            return result
        except (OSError, ValueError) as e:
            result.update(phase='state_error', error=str(e))
            return result
        if not isinstance(state, dict) or not isinstance(state.get('session_id'), str) or not state['session_id']:
            result.update(phase='state_error', error='Session record is not a valid session object.')
            return result
        if state.get('config_path') != cfg['_path']:
            result.update(phase='foreign_session', error='Session belongs to another configuration file.')
            return result
        if self.pinned_session and state.get('session_id') != self.pinned_session:
            result.update(phase='session_replaced', error='This dashboard was pinned to the previous session.')
            return result
        if not isinstance(state.get('model'), str) or state.get('backend') not in BACKENDS:
            result.update(phase='state_error', error='Session has no supported recorded model/backend identity.')
            return result
        result['session'] = state
        result['configuration_matches'] = (state.get('config_sha256') == cfg['_config_sha256']
                                            and state.get('model') == cfg['active_model'])
        if (result['configuration_matches'] and
                state['backend'] != cfg['models'][cfg['active_model']]['type']):
            result.update(phase='state_error', error='Session backend conflicts with its configuration identity.')
            return result
        result['backend_capabilities'] = metric_capabilities(state['backend'])
        result['metric_binding'] = {
            'session_id': state['session_id'], 'model': state['model'], 'backend': state['backend'],
            'backend_pid': state.get('backend_pid'), 'backend_create_time': state.get('backend_create_time'),
            'backend_namespace': state.get('backend_namespace', 'controller-host'),
            'host_backend_identity': state.get('host_backend_identity'), 'relay_epoch': state.get('relay_epoch'),
            'source': 'gateway events pinned to session/model/configuration; native response fields only',
            'native_log_parsed': False,
        }
        # Older records lack policy snapshots. Current configuration is usable
        # only while its digest still identifies this exact running session.
        components = mapping(state.get('component_policy'))
        if not components and result['configuration_matches']:
            components = {'headroom_enabled': bool(cfg.get('headroom', {}).get('enabled')),
                          'direct_enabled': bool(cfg.get('direct', {}).get('enabled')),
                          'startup': cfg.get('workflow', {}).get('startup'), 'auto_probe': cfg.get('auto_probe'),
                          'claude_compaction': cfg.get('claude_compaction'),
                          'resources_enabled': cfg.get('resources', {}).get('enabled')}
        result['running_components'] = components
        result['running_profile'] = state.get('running_profile')
        result['context_profile'] = state.get('context_profile') or (cfg.get('context_profile', 'legacy') if result['configuration_matches'] else None)
        result['resource_policy'] = mapping(state.get('resource_policy')) or (cfg.get('resources', {}) if result['configuration_matches'] else {})
        result['phase'] = state.get('phase', 'unknown') if result['configuration_matches'] else 'configuration_changed'
        manager = self._process(state.get('manager_pid'), state.get('manager_create_time'))
        result['manager_identity_verified'] = manager is not None
        proc = self._process(state.get('backend_pid'), state.get('backend_create_time'))
        remote = state.get('backend_transport') == 'host-relay-v1'
        host_identity = mapping(state.get('host_backend_identity'))
        host_sample = finite_number(state.get('host_relay_sampled_at'))
        remote_verified = bool(remote and host_identity.get('namespace') == 'macos-host'
                               and type(host_identity.get('pid')) is int and host_identity['pid'] > 0
                               and finite_number(host_identity.get('create_time')) is not None
                               and host_sample is not None and -1 <= time.time() - host_sample <= 10
                               and state.get('relay_epoch'))
        backend_verified = remote_verified if remote else proc is not None
        result['backend_identity_verified'] = backend_verified
        terminal = result['phase'] in ('stopped', 'failed', 'configuration_changed')
        if not terminal:
            if manager is None:
                result.update(phase='manager_missing', error='Manager PID/create-time no longer matches. Stale readiness is not valid.')
            elif remote and not remote_verified:
                result.update(phase='backend_missing', error='Mac host relay identity/observation is unavailable or stale.')
            elif state.get('backend_pid') is not None and proc is None:
                result.update(phase='backend_missing', error='Native process is missing or its PID was reused.')
            elif state.get('generation_state_uncertain'):
                result.update(phase='failed', error=state.get('last_error') or 'Generation state is uncertain.')
            elif state.get('heartbeat_at') and state.get('phase') != 'loading':
                try:
                    age = (datetime.now(timezone.utc) - datetime.fromisoformat(state['heartbeat_at'])).total_seconds()
                    result['heartbeat_age_seconds'] = max(0, age)
                    if age > max(10, 3 * cfg['dashboard']['refresh_seconds']):
                        result.update(phase='heartbeat_stale', error='Manager heartbeat is stale; do not interpret its last READY as live.')
                except (ValueError, TypeError):
                    result.update(phase='state_error', error='Invalid session heartbeat.')
        live = result['phase'] not in ('stopped', 'failed', 'configuration_changed', 'manager_missing', 'backend_missing', 'heartbeat_stale', 'state_error')
        result['effective_tool_gate'] = bool(live and manager and backend_verified and state.get('tool_gate_passed') and not state.get('generation_state_uncertain'))
        result['effective_direct_gate'] = bool(live and manager and backend_verified and state.get('direct_text_gate_passed') and not state.get('generation_state_uncertain'))
        if live and remote_verified:
            result['memory']['backend_rss_bytes'] = nonnegative_int(mapping(state.get('host_memory')).get('native_rss_bytes'))
        if live and proc:
            try: result['memory']['backend_rss_bytes'] = proc.memory_info().rss
            except psutil.Error: pass
        events_value = state.get('events_path')
        if isinstance(events_value, str):
            events = Path(events_value)
            if events.is_file() and events.resolve().is_relative_to(Path(cfg['log_dir']).resolve()):
                try:
                    with events.open('rb') as f:
                        f.seek(0, 2); size = f.tell(); f.seek(max(0, size-262144))
                        lines = f.read().decode('utf-8', errors='replace').splitlines()
                    for line in lines:
                        try: event = json.loads(line)
                        except ValueError: continue  # Includes an incomplete final or clipped first line.
                        if not isinstance(event, dict):
                            result['ignored_events'] += 1
                            continue
                        if event.get('event') not in ('request', 'request_rejected'):
                            continue
                        if (event.get('session_id') != state['session_id']
                            or event.get('model') != state['model']
                            or event.get('config_sha256') != state.get('config_sha256')
                            or event.get('backend') not in (None, state['backend'])
                            or mapping(event.get('metrics')).get('backend') not in (None, state['backend'])
                            or ('backend_pid' in event and event['backend_pid'] != state.get('backend_pid'))
                            or ('backend_create_time' in event and event['backend_create_time'] != state.get('backend_create_time'))
                            or (remote and (event.get('host_backend_identity') != state.get('host_backend_identity')
                                            or event.get('relay_epoch') != state.get('relay_epoch')))
                            or event.get('late_after_shutdown')):
                            result['ignored_events'] += 1
                            continue
                        event['dashboard_metrics'] = telemetry_metrics(event, state['backend'])
                        result['requests'].append(event)
                    result['requests'] = result['requests'][-8:]
                except OSError as e:
                    result['telemetry_error'] = str(e)
        last = mapping(state.get('last_native_response')) or mapping(state.get('last_request'))
        result['last_native_response'] = {k: last.get(k) for k in ('native_model', 'native_identity', 'native_fingerprint', 'native_response_id')}
        from llmstack.workflows.headroom_metrics import read_metrics
        result['headroom_metrics'] = (read_metrics(cfg, state) if result['configuration_matches'] else
            {'available': False, 'reason': 'Configuration changed; do not read another profile\'s Headroom log.'})
        return result

    @staticmethod
    def native_rate(row, backend=None):
        return telemetry_metrics(row, backend).get('decode_tokens_per_second')

    def verify(self):
        """Read-only live check. No model start, inference, tool execution, or mutation."""
        from llmstack.managed_config import load_config
        from llmstack.m4.settings import get_key
        from llmstack.m4.common import request_json, LocalError
        snap = self.snapshot()
        checks = {}
        errors = []
        try:
            cfg = load_config(self.config_path)
            local = mapping(snap.get('session'))
            checks['configuration_matches'] = snap.get('configuration_matches') is True
            checks['manager_identity'] = snap.get('manager_identity_verified') is True
            checks['backend_identity'] = snap.get('backend_identity_verified') is True
            if not all(checks.values()):
                raise LocalError('No live matching session identity; verification will not query a different configured backend.')
            live = request_json(f"http://127.0.0.1:{cfg['gateway_port']}/status", token=get_key(cfg), timeout=5)
            live = mapping(live)
            checks['shared_session'] = bool(local.get('session_id') and live.get('session_id') == local['session_id'])
            checks['shared_configuration'] = live.get('config_sha256') == cfg['_config_sha256'] and live.get('config_path') == cfg['_path']
            checks['selected_model'] = live.get('model') == cfg['active_model'] == local.get('model')
            checks['shared_limits'] = all(live.get(k) == cfg[k] for k in ('context_tokens', 'output_tokens'))
            direct = cfg.get('direct', {}).get('enabled', False)
            if cfg.get('workflow', {}).get('restored'):
                direct = cfg['workflow']['startup'] == 'loop' and mapping(local.get('activity')).get('kind') != 'claude'
            checks['generation_ready'] = ((live.get('direct_text_gate_passed') if direct else live.get('tool_gate_passed')) is True
                                         and not live.get('generation_state_uncertain')
                                         and snap.get('effective_direct_gate' if direct else 'effective_tool_gate') is True)
            selected = cfg['models'][cfg['active_model']]
            if selected['type'] == 'omlx':
                from llmstack.omlx import OMLXClient
                client = OMLXClient(selected)
                if selected.get('transport') == 'host-relay-v1':
                    attestation = client.attestation(timeout=5)
                    checks['host_relay_identity'] = (attestation['identity'] == local.get('host_backend_identity')
                                                     and attestation['epoch'] == local.get('relay_epoch'))
                    checks['host_relay_settings'] = (attestation['settings'].get('settings_fingerprint_sha256')
                                                    == mapping(local.get('external_settings')).get('settings_fingerprint_sha256'))
                    catalogue = {'data': [attestation['model']]}
                else:
                    catalogue = {'data': client.models(timeout=5)}
            else:
                catalogue = request_json(f"http://127.0.0.1:{cfg['backend_port']}/v1/models", timeout=5)
            data = mapping(catalogue).get('data')
            ids = [m.get('id') for m in data if isinstance(m, dict)] if isinstance(data, list) else []
            expected = cfg['models'][cfg['active_model']]['api_model']
            checks['native_catalogue_contains_expected_id'] = expected in ids
            observation = mapping(live.get('last_native_response')) or mapping(live.get('last_request'))
            checks['last_observed_native_model_matches'] = observation.get('native_model') == expected and observation.get('native_identity') == 'match'
            checks['telemetry_request_seen'] = any(r.get('native_identity') == 'match' for r in snap.get('requests', []))
            if cfg.get('headroom', {}).get('enabled'):
                hr = mapping(live.get('headroom'))
                checks['headroom_process_identity'] = self._process(hr.get('pid'),hr.get('create_time')) is not None
                checks['headroom_shared_ports'] = hr.get('port') == cfg['headroom']['port'] and hr.get('guard_port') == cfg['headroom']['guard_port']
                checks['headroom_ready'] = hr.get('phase') == 'ready'
                checks['headroom_route_verified'] = hr.get('route_verified') is True
                checks['headroom_local_upstream'] = hr.get('upstream_url') == f"http://127.0.0.1:{cfg['headroom']['guard_port']}"
                request_json(f"http://127.0.0.1:{cfg['headroom']['port']}/health",timeout=3)
                checks['headroom_http_liveness'] = True
            if cfg.get('resources',{}).get('enabled'):
                budget = mapping(live.get('resource_budget'))
                checks['target_memory_policy'] = budget.get('target_ram_gib') == cfg['resources']['target_ram_gib'] and budget.get('os_reserve_gib') == cfg['resources']['os_reserve_gib']
                checks['target_memory_no_observed_breach'] = (budget.get('enabled') is True and not budget.get('violation')
                                                              and budget.get('capacity_accepted') is True)

        except (LocalError, OSError, TypeError, ValueError) as e:
            errors.append(str(e))
        snap['verification'] = {'passed': bool(checks) and all(checks.values()) and not errors,
                                'checks': checks, 'errors': errors,
                                'scope': 'Read-only controller/gateway/native-catalogue consistency plus previous live tool gate; no new inference or model-quality test.'}
        return snap

    def render(self, snapshot=None, *, width=None, height=None):
        from rich.text import Text
        from pathlib import Path
        import shutil
        terminal=shutil.get_terminal_size((140,48))
        width=width or terminal.columns; height=height or terminal.lines
        top_height=23 if width<130 else 20
        notes_height=11 if width<130 else 9
        state = snapshot if snapshot is not None else self.snapshot()
        session = mapping(state.get('session'))
        workflow_engine = session.get('workflow_engine', 'supervisor')
        if workflow_engine == 'three_loop':
            top_height += 8
        backend = session.get('backend')
        capabilities = metric_capabilities(backend)
        components = mapping(state.get('running_components'))
        def enabled(value): return 'ON' if value is True else ('OFF' if value is False else 'N/D')
        name = session.get('model') or state.get('configured_model','unknown')
        phase = state.get('phase','unknown')
        identity = str(session.get('session_id','no session'))[:12]
        header = Text(f"KOWALSKI  |  {name}  |  {phase.upper()}  |  session {identity}")
        body=Layout()
        body.split_column(Layout(name='header',size=3),Layout(name='top',size=top_height),Layout(name='bottom'))
        body['header'].update(Panel(header,style='bold white on blue'))
        body['top'].split_row(Layout(name='session'),Layout(name='memory'),Layout(name='evaluation'))
        info=Table.grid(padding=(0,1));info.add_column();info.add_column(overflow='fold')
        for key,value in [('Configured',state.get('configured_model')),('Serving',session.get('model')),
                          ('Backend',session.get('backend')),('Native / gateway',f"{session.get('backend_port','—')} / {session.get('gateway_port','—')}"),
                          ('Context / output',f"{session.get('context_tokens','—')} / {session.get('output_tokens','—')}"),
                          ('Text gate' if session.get('execution_mode') == 'direct' else 'Tool gate', ('PASS (direct; no tools)' if state.get('effective_direct_gate') else 'NOT ADMITTED') if session.get('execution_mode') == 'direct' else ('PASS' if state.get('effective_tool_gate') else 'NOT ADMITTED')),
                          ('Configuration','MATCH' if state.get('configuration_matches') else ('NOT RUNNING' if not session else 'RESTART REQUIRED'))]:
            info.add_row(Text(str(key)),Text(str(value or 'N/A')))
        config_name=state.get('config_path')
        config_label='/'.join(Path(config_name).parts[-2:]) if config_name else 'N/A'
        info.add_row(Text('Config file'),Text(config_label))
        profile = state.get('running_profile')
        if not profile:
            profile = 'custom / unsaved' if 'running_profile' in session else 'N/D (historical record)'
        info.add_row(Text('Profile / context'), Text(str(profile)+' / '+str(state.get('context_profile') or 'N/D')))
        host_identity = mapping(session.get('host_backend_identity'))
        remote = session.get('backend_transport') == 'host-relay-v1'
        pid_label = (str(host_identity.get('pid') or 'N/D')+' @ macos-host') if remote else str(session.get('backend_pid') or 'N/D')
        info.add_row(Text('Owner / PID'), Text(str(session.get('backend_ownership') or 'N/D')+' / '+pid_label))
        if remote:
            observed_at = finite_number(session.get('host_relay_sampled_at'))
            verified_at = finite_number(session.get('host_contract_verified_at'))
            observed_age = 'N/D' if observed_at is None else f'{max(0, time.time() - observed_at):.1f}s'
            verified_age = 'N/D' if verified_at is None else f'{max(0, time.time() - verified_at):.1f}s'
            info.add_row(Text('Mac sample / contract age'), Text(observed_age+' / '+verified_age))
            if session.get('host_relay_recovery'):
                info.add_row(Text('Relay recovery'), Text('Explicit durable idle predecessor'))
        info.add_row(Text('HR / Pacman policy'), Text(enabled(components.get('headroom_enabled'))+' / '+enabled(components.get('direct_enabled'))))
        info.add_row(Text('Startup / probe policy'), Text(str(components.get('startup') or 'N/D')+' / '+enabled(components.get('auto_probe'))))
        info.add_row(Text('Claude compaction'), Text(str(components.get('claude_compaction') or session.get('claude_compaction') or 'N/D')))
        if session.get('execution_mode')=='mixed':
            executor_policy = ('Ordered milestones; L2 owns retries' if workflow_engine == 'three_loop'
                               else 'Original task mode / strategy + bounded switches')
            info.add_row(Text('Executor policy'),Text(executor_policy))
            info.add_row(Text('Text / tool gates'),Text(str(session.get('direct_text_gate_passed',False))+' / '+str(session.get('tool_gate_passed',False))))
        hr=mapping(session.get('headroom'))
        if hr.get('enabled'):
            info.add_row(Text('Headroom / guard'),Text(f"{hr.get('port')} / {hr.get('guard_port')} · {hr.get('phase')}"))
            info.add_row(Text('Local route'),Text('VERIFIED' if hr.get('route_verified') is True else 'NOT VERIFIED'))
            info.add_row(Text('Route errors'),Text(str(session.get('headroom_route_errors',0))+' (not model responses)'))
        hm=mapping(state.get('headroom_metrics'))
        if hr.get('enabled'):
            vals=[str(hm[k]) if hm.get(k) is not None else 'N/A' for k in ('original_tokens','optimized_tokens','saved_tokens')]
            info.add_row(Text('HR orig / sent / saved'),Text(' / '.join(vals)+' (reported tail)'))
        body['top']['session'].update(Panel(info,title='One managed session (history when stopped)'))
        mem=state.get('memory',{})
        def gib(value):return 'N/A' if value is None else f'{value/2**30:.2f} GiB'
        memory=Table.grid(padding=(0,1));memory.add_column();memory.add_column()
        budget=mapping(session.get('resource_budget'))
        if remote:
            memory.add_row(Text('Scope'), Text('Split host/container; total Mac workload NOT certified'))
            memory.add_row(Text('Container tree RSS'), Text(gib(budget.get('container_rss_bytes'))))
            cgroup = mapping(budget.get('container_cgroup'))
            memory.add_row(Text('Container cgroup / cap'), Text(gib(cgroup.get('memory_current_bytes'))+' / '+gib(cgroup.get('memory_max_bytes'))))
            memory.add_row(Text('Mac host total / available'), Text(gib(budget.get('host_total_bytes'))+' / '+gib(budget.get('host_available_bytes'))))
        policy=mapping(state.get('resource_policy'))
        memory.add_row(Text('Capacity monitoring'), Text(enabled(budget.get('enabled', policy.get('enabled')))))
        nominal=finite_number(budget.get('native_limit_nominal_gib', policy.get('native_limit_gib')))
        tolerance=finite_number(budget.get('native_limit_tolerance_percent', policy.get('native_limit_tolerance_percent', 0)))
        effective=finite_number(budget.get('native_limit_effective_gib'))
        if effective is None and nominal is not None and tolerance is not None:
            effective=nominal*(100+tolerance)/100
        if nominal is not None:
            memory.add_row(Text('Native cap (policy)'), Text(f'{nominal:g} GiB + {_fmt(tolerance)}% = {_fmt(effective)} GiB'))
        if budget.get('enabled'):
            for key,value in [('Target RAM',str(budget.get('target_ram_gib'))+' GiB'),('Reserved OS',str(budget.get('os_reserve_gib'))+' GiB'),('Workload charged',gib(budget.get('workload_charge_bytes'))),('Target remaining',gib(budget.get('effective_available_bytes'))),('Peak workload',gib(budget.get('peak_workload_charge_bytes')))]:memory.add_row(Text(key),Text(value))
            if budget.get('observation_complete') is True:
                accounting='COMPLETE · '+str(budget.get('observation_method') or 'unknown')
            elif budget.get('violation'):
                accounting='INCOMPLETE · STOP'
            else:
                accounting='PENDING · grace '+str(budget.get('observation_grace_remaining','?'))
            memory.add_row(Text('Accounting'),Text(accounting))
        for key,value in [('Container VM RAM' if remote else 'Installed RAM',gib(mem.get('system_total_bytes'))),
                          ('Container VM available' if remote else 'System available',gib(mem.get('system_available_bytes'))),
                          ('Container VM swap' if remote else 'Swap used',gib(mem.get('swap_used_bytes'))),
                          ('Mac native RSS' if remote else 'Native-process RSS',gib(mem.get('backend_rss_bytes'))),
                          ('GPU/unified allocation','N/A'),('Power / thermal','N/A')]: memory.add_row(Text(key),Text(value))
        memory.add_row(Text('Scope'),Text('RSS is not GPU/total. Do not sum these counters.'))
        body['top']['memory'].update(Panel(memory,title='Observed memory (no invented VRAM)'))
        ev=mapping(session.get('evaluation')); act=mapping(session.get('activity'))
        dashboard=mapping(session.get('dashboard'))
        evaluation=Table.grid(padding=(0,1));evaluation.add_column();evaluation.add_column(overflow='fold')
        evaluation.add_row(Text('Auto TUI process'), Text(str(dashboard.get('phase') or 'N/D')))
        if dashboard.get('reason'):
            evaluation.add_row(Text('Auto TUI reason'), Text(str(dashboard['reason'])))
        for key,value in [('Client',act.get('kind','none')),('Suite',ev.get('suite','not run')),('Stage',ev.get('stage','—')),
                          ('Task',ev.get('task','—')),('Executor',ev.get('executor','—')),('Attempt',ev.get('attempt','—')),('Switch from',ev.get('previous_executor','—')),('Outcome',ev.get('outcome','—')),('Attempted / planned',f"{ev.get('completed','—')} / {ev.get('planned','—')}"),
                          ('Pass / fail',f"{ev.get('passed','—')} / {ev.get('failed','—')}"),('Not run',ev.get('not_run','—')),
                          ('Rubric','Human review separate from automated gates')]: evaluation.add_row(Text(key),Text(str(value)))
        if workflow_engine == 'three_loop':
            policy = mapping(session.get('three_loop_policy'))
            incoming, outgoing = nonnegative_int(ev.get('input_tokens')), nonnegative_int(ev.get('output_tokens'))
            total = incoming + outgoing if incoming is not None and outgoing is not None else '—'
            for key, value in [('Engine / phase', 'three_loop / ' + str(ev.get('phase') or '—')),
                               ('Milestone', ev.get('milestone') or '—'),
                               ('Memory store', ev.get('memory_store') or '—'),
                               ('Native calls / cap', f"{ev.get('native_calls', '—')} / {policy.get('max_native_calls', '—')}"),
                               ('Input / output tokens', f"{incoming if incoming is not None else '—'} / {outgoing if outgoing is not None else '—'}"),
                               ('Total tokens / cap', f"{total} / {policy.get('max_total_tokens', '—')}"),
                               ('Attempt cap / run s', f"{policy.get('max_attempts', '—')} / {policy.get('max_run_seconds', '—')}"),
                               ('Stop reason', ev.get('stop_reason') or '—')]:
                evaluation.add_row(Text(key), Text(str(value)))
        body['top']['evaluation'].update(Panel(evaluation,title='Direct task: this session only' if session.get('execution_mode') == 'direct' else 'Task / Claude / evaluation: this session'))
        body['bottom'].split_column(Layout(name='requests',ratio=3),Layout(name='notes',size=notes_height))
        rows=Table(expand=True)
        for col in ('Time','Result','In','Out','Cached','Gateway s','Prefill s','Decode/s','Stop'):
            rows.add_column(col,justify='right' if col in ('In','Out','Cached','Gateway s','Prefill s','Decode/s') else 'left')
        visible=max(1,min(8,height-3-top_height-notes_height-5))
        for r in state.get('requests',[])[-visible:]:
            metrics=telemetry_metrics(r, backend)
            cached=metrics.get('cached_tokens')
            prefill=finite_number(metrics.get('prefill_seconds'))
            rate=metrics.get('decode_tokens_per_second')
            rows.add_row(Text(str(r.get('at',''))[11:19]), Text(str(r.get('status','unknown'))),
                         Text(str(metrics['prompt_tokens']) if metrics.get('prompt_tokens') is not None else 'N/D'),
                         Text(str(metrics['completion_tokens']) if metrics.get('completion_tokens') is not None else 'N/D'),
                         Text(str(cached) if cached is not None else 'N/D'),
                         Text('N/D' if finite_number(r.get('wall_seconds')) is None else _fmt(r['wall_seconds'],2)),
                         Text('N/D' if prefill is None else _fmt(prefill,3)),
                         Text('N/D' if rate is None else _fmt(rate,2)),Text(str(r.get('finish_reason') or r.get('http_status') or '—')))
        source = capabilities['decode_rate_source'] or 'native timings N/D; response usage only'
        body['bottom']['requests'].update(Panel(rows,title=f'Requests · {backend or "N/D"} · {source}'))
        error=state.get('error') or state.get('telemetry_error') or session.get('last_error') or 'No recorded error.'
        observation=mapping(state.get('last_native_response'))
        fingerprint=observation.get('native_fingerprint') or 'N/A (no reported runtime fingerprint)'
        observed=observation.get('native_model') or 'N/A (native identity unreported)'
        metric_warnings=mapping(mapping(session.get('last_request')).get('metrics')).get('warnings',[])
        warning_text=' '.join(metric_warnings) if isinstance(metric_warnings,list) else ''
        counters=mapping(session.get('requests'))
        request=mapping(session.get('last_request'))
        counted=nonnegative_int(request.get('input_tokens_counted'))
        actual=nonnegative_int(mapping(request.get('usage')).get('prompt_tokens'))
        margin=nonnegative_int(request.get('token_margin'))
        # Put actionable errors FIRST: long native paths/fingerprints must never
        # push the reason for a refused Claude launch off a narrow dashboard.
        notes=Text()
        if budget.get('violation'):
            stop_label = 'RESOURCE OBSERVATION STOP: ' if budget.get('violation_kind') == 'observation' else 'TARGET MEMORY STOP: '
            notes.append(stop_label+str(budget['violation'])+'\n',style='bold red')
        if budget.get('enabled'):
            if remote:
                notes.append('Host native cap, host available memory and swap are observed separately from container RSS/cgroup. Neither total Mac capacity nor a 16-GiB machine is certified.\n')
            else:
                notes.append(str(budget.get('target_ram_gib', 'N/D'))+'-GiB capacity policy; total RAM/OS reserve do not gain the native-process tolerance. Sampled limits may overshoot.\n')
            if budget.get('observation_complete') is False and not budget.get('violation'):
                errs=budget.get('observation_errors') or []
                notes.append('Memory accounting temporarily incomplete; retrying within bounded grace. ' +
                             ('; '.join(str(x) for x in errs[:3]) if isinstance(errs,list) else str(errs)) + '\n', style='yellow')
            if budget.get('observation_fallback_used'):
                notes.append('Memory accounting used the local process-table fallback for this sample.\n')
        if error != 'No recorded error.':
            notes.append('ERROR: '+str(error)+'\n', style='bold red')
        protocol_failure=mapping(session.get('last_protocol_error'))
        if protocol_failure and error == protocol_failure.get('error'):
            shape=mapping(protocol_failure.get('request_shape'))
            roles=shape.get('message_roles',[])
            if isinstance(roles,list):
                notes.append('Incoming roles: '+', '.join(str(x) for x in roles[:12])+'\n')
            notes.append('Request rejected before inference; no role was changed or permissions relaxed.\n')
        tool_failure=mapping(session.get('last_tool_error'))
        if session.get('tool_contract_blocked'):
            selected=tool_failure.get('selected_tool_names') or ['<not recorded>']
            advertised=tool_failure.get('advertised_tool_names') or ['<none>']
            notes.append('Tools selected: '+', '.join(str(x) for x in selected[:4])+'\n')
            notes.append('Tools advertised: '+', '.join(str(x) for x in advertised[:8])+'\n')
            notes.append('Tool response rejected; no call forwarded. Exit client, inspect, then run kowalski probe.\n')
        if counted is not None:
            notes.append(f'Input tokens: counted={counted}, native={actual if actual is not None else "N/A"}, '
                         f'margin={margin if margin is not None else "N/A"}.\n')
        if hr.get('enabled'):
            notes.append('Headroom upstream: '+str(hr.get('upstream_url') or 'not recorded')+' · '+
                         ('route verified' if hr.get('route_verified') is True else 'route NOT verified')+'\n')
        notes.append(f"Requests: {counters.get('completed',0)} responses (including startup probes);  {counters.get('errors',0)} errors; {counters.get('truncated',0)} truncated.\n"
                     f"Rejected before inference: {counters.get('rejected',0)}. Metrics are not coding/quality passes.\n")
        if warning_text:
            notes.append(warning_text+'\n')
        notes.append(f"Observed native model: {observed}\nRuntime fingerprint: {fingerprint}\n")
        if backend == 'omlx':
            notes.append('External oMLX: API response evidence only; no native log parsing or server termination.\n')
            if remote:
                notes.append('Mac sample freshness covers identity/RSS. Contract metadata has its own timestamp and is checked before/after native operations.\n')
        else:
            notes.append(f"Native log (diagnostic only): {session.get('backend_log') or 'N/D'}\n")
        notes.append('Gateway s includes token counting + request + validation; not native decode or client TTFT.\n'
                     'Native rates are backend-reported only. N/D means unavailable, not zero; SSE heartbeat is not TTFT.')
        body['bottom']['notes'].update(Panel(notes,title='Evidence / diagnostics'))
        return body


def main(argv=None):
    import argparse
    from rich.console import Console
    parser=argparse.ArgumentParser(description='Kowalski monitoring: same configuration and selected session.')
    parser.add_argument('--config',default=CONFIG_PATH)
    parser.add_argument('--session',help='Pin automatic dashboard to its owning session.')
    parser.add_argument('--once',action='store_true')
    parser.add_argument('--verify',action='store_true',help='Read-only live session/gateway/native identity check; no inference. Exit 1 when not verified.')
    parser.add_argument('--json',action='store_true')
    args=parser.parse_args(argv)
    try:
        with open(args.config,encoding='utf-8') as f:raw=json.load(f)
    except (OSError,ValueError) as e:
        print(f'Cannot read configuration: {e}');return 2
    if not isinstance(raw, dict):
        print('Configuration must be a JSON object.');return 2
    if raw.get('runtime_mode')=='managed_local':
        mon=ManagedMonitor(args.config,args.session)
        if args.verify:
            checked=mon.verify()
            if args.json: print(json.dumps(checked,indent=2))
            else:
                Console().print(mon.render(checked))
                print(json.dumps(checked['verification'],indent=2))
            return 0 if checked['verification']['passed'] else 1
        if args.json:
            print(json.dumps(mon.snapshot(),indent=2));return 0
        if args.once:
            Console().print(mon.render());return 0
        try:
            with Live(mon.render(),refresh_per_second=4,screen=True) as live:
                while True:
                    snapshot=mon.snapshot()
                    live.update(mon.render(snapshot))
                    if args.session and snapshot.get('phase')=='session_replaced':break
                    time.sleep(snapshot.get('refresh_seconds',0.5))
        except KeyboardInterrupt:pass
        return 0
    # The old dashboard source remains usable only with an explicitly legacy config.
    if args.session or args.json or args.once or args.verify:
        print('Session/JSON/snapshot options apply to managed_local configuration.');return 2
    mon=Monitor()
    try:
        with Live(mon.render(),refresh_per_second=4,screen=True) as live:
            while True:
                live.update(mon.render());time.sleep(.5)
    except KeyboardInterrupt:pass
    finally:mon.close()
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
