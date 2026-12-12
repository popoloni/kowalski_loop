import hashlib
import json
import time
from pathlib import Path

from .plan_mode import PlanMode


class ContinuousMode(PlanMode):
    def __init__(self, config, dev_root, plan, git_manager, executor, services):
        self.queue_file = config.get("continuous_queue_file", "task_queue.json")
        self.poll_seconds = float(config.get("continuous_poll_seconds", 2))
        self._queue_fingerprint = None
        super().__init__(config, dev_root, self._load_queue_plan(plan), git_manager, executor, services)

    def _load_queue_plan(self, fallback_plan=None):
        plan = fallback_plan if isinstance(fallback_plan, dict) else {"tasks": []}
        if not self.queue_file:
            return plan
        try:
            # Queue writers can update within the filesystem timestamp
            # resolution, preserve timestamps, or atomically replace a file.
            # Fingerprint the bytes actually parsed rather than a later stat.
            payload = Path(self.queue_file).read_bytes()
            loaded = json.loads(payload)
            if isinstance(loaded, list):
                plan = {"tasks": loaded}
            elif isinstance(loaded, dict):
                plan = loaded if isinstance(loaded.get("tasks"), list) else {"tasks": []}
            self._queue_fingerprint = hashlib.sha256(payload).digest()
        except FileNotFoundError:
            plan = fallback_plan if isinstance(fallback_plan, dict) else {"tasks": []}
            self._queue_fingerprint = None
        except json.JSONDecodeError:
            print(f"⚠️  [Kowalski] Continuous queue '{self.queue_file}' is invalid JSON — waiting for a valid queue.")
            plan = fallback_plan if isinstance(fallback_plan, dict) else {"tasks": []}
        return plan

    def _refresh_queue_if_needed(self):
        try:
            fingerprint = hashlib.sha256(Path(self.queue_file).read_bytes()).digest()
        except FileNotFoundError:
            fingerprint = None
        if fingerprint != self._queue_fingerprint:
            self.plan = self._load_queue_plan({"tasks": self.tasks})
            self.tasks = self.plan.get("tasks", [])

    def _persist_plan(self):
        if not self.queue_file:
            return super()._persist_plan()
        payload = json.dumps(self.plan, indent=2).encode("utf-8")
        Path(self.queue_file).write_bytes(payload)
        self._queue_fingerprint = hashlib.sha256(payload).digest()

    def _next_available_task(self):
        self._refresh_queue_if_needed()
        return super().next_task()

    def next_task(self):
        while True:
            check=getattr(self.services,"should_stop",None)
            if callable(check) and check():return None
            task = self._next_available_task()
            if task is not None:
                return task
            print(f"⏳ [Kowalski] Continuous queue empty — waiting {self.poll_seconds:.1f}s for new tasks...")
            time.sleep(self.poll_seconds)
