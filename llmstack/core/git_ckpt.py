import hashlib
import json
import os
import re
import subprocess


class GitManager:
    def __init__(self, dev_root: str):
        self.dev_root = dev_root
        self._task_baseline = None

    def git(self, *args):
        return subprocess.run(["git", *args], cwd=self.dev_root,
                              capture_output=True, text=True)

    def ensure_git(self):
        if not os.path.isdir(os.path.join(self.dev_root, ".git")):
            self.git("init", "-q")
        gi = os.path.join(self.dev_root, ".gitignore")
        needed = [".claude/", "node_modules/", "*.log"]
        existing = {l.strip() for l in open(gi, encoding="utf-8")} if os.path.exists(gi) else set()
        missing = [l for l in needed if l not in existing]
        if missing:
            with open(gi, "a", encoding="utf-8") as f:
                f.write("\n".join(missing) + "\n")
        self.git("rm", "-r", "--cached", "-q", "--ignore-unmatch", ".claude")
        self.git("add", ".gitignore")
        if self.git("rev-parse", "--verify", "-q", "HEAD").returncode != 0:
            self.git("add", "-A")
            self.git("commit", "-q", "-m", "Kowalski baseline")
        else:
            self.git("commit", "-q", "-m", "Kowalski: protect runtime state")
        print("📦 [Kowalski] Git ready (last verified state protected).")

    def changed_files(self):
        out = self.git("status", "--porcelain", "--untracked-files=all").stdout
        files = set()
        for line in out.splitlines():
            p = line[3:].strip()
            if "->" in p:
                p = p.split("->")[-1].strip()
            files.add(p.strip('"'))
        return files

    def _task_fingerprint(self, task, plan_file):
        # Runtime feedback and completion status do not change task identity.
        specification = {key: value for key, value in task.items()
                         if key != "status" and not key.startswith("_")}
        payload = {"plan": os.path.realpath(plan_file), "task": specification}
        return hashlib.sha256(json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()).hexdigest()

    def _head(self):
        result = self.git("rev-parse", "--verify", "HEAD")
        if result.returncode:
            raise RuntimeError("Cannot determine the task checkpoint: " + result.stderr)
        return result.stdout.strip()

    def _head_message(self):
        result = self.git("show", "-s", "--format=%B", "HEAD")
        if result.returncode:
            raise RuntimeError("Cannot inspect the task checkpoint: " + result.stderr)
        return result.stdout

    def begin_task(self, task, plan_file):
        """Pin the last verified state, recovering only this task's own WIP."""
        head = self._head()
        key = self._task_fingerprint(task, plan_file)
        baseline = head
        owned_wip = None
        message = self._head_message()
        expected_subject = f"Kowalski: task {task.get('id')} WIP (resumable)"
        key_match = re.search(r"^Kowalski-Task-Key: ([0-9a-f]{64})$", message, re.M)
        if message.splitlines()[:1] == [expected_subject] and key_match and key_match.group(1) == key:
            base_match = re.search(r"^Kowalski-Task-Baseline: ([0-9a-f]{40}|[0-9a-f]{64})$", message, re.M)
            if not base_match:
                raise RuntimeError("Owned WIP checkpoint has no valid task baseline.")
            baseline = base_match.group(1)
            if self.git("merge-base", "--is-ancestor", baseline, head).returncode:
                raise RuntimeError("Owned WIP baseline is not an ancestor of its checkpoint.")
            owned_wip = head
        self._task_baseline = {"key": key, "plan": plan_file, "commit": baseline, "wip": owned_wip}

    def _baseline_for(self, task):
        state = self._task_baseline
        if not state or state["key"] != self._task_fingerprint(task, state["plan"]):
            return None
        return state

    def task_changed_files(self, task):
        """Include progress saved in WIP, not only changes since its commit."""
        state = self._baseline_for(task)
        if not state:
            return self.changed_files()
        tracked = self.git("diff", "--name-only", "--no-renames", "-z", state["commit"], "--")
        untracked = self.git("ls-files", "--others", "--exclude-standard", "-z")
        if tracked.returncode or untracked.returncode:
            raise RuntimeError("Cannot inspect task changes against the verified baseline.")
        return set(filter(None, (tracked.stdout + untracked.stdout).split("\0")))

    def has_owned_wip(self, task):
        state = self._baseline_for(task)
        return bool(state and state["wip"] and state["wip"] == self._head())

    def finish_task(self, task, label="verified"):
        # A fully verified, already-complete WIP may have no new working diff.
        # Seal it explicitly so a later unrelated run cannot adopt that WIP.
        if self.has_owned_wip(task):
            result = self.git("commit", "--allow-empty", "-q", "-m",
                              f"Kowalski: task {task.get('id')} {label}")
            if result.returncode:
                raise RuntimeError("Cannot seal the verified WIP checkpoint: " + result.stderr)
        self._task_baseline = None

    def restore_to_checkpoint(self, task=None):
        if self.git("rev-parse", "--verify", "-q", "HEAD").returncode == 0:
            self.git("reset", "--hard", "-q", "HEAD")
            self.git("clean", "-fdq")
        elif task and task.get("file"):
            p = os.path.join(self.dev_root, task["file"])
            if os.path.exists(p):
                os.remove(p)
                print(f"🗑️  [Kowalski] No checkpoint yet — removed partial {task['file']}.")

    def git_checkpoint(self, task, label="verified"):
        self.git("add", "-A")
        self.git("commit", "-q", "-m", f"Kowalski: task {task.get('id')} {label}")

    def wip_commit(self, task):
        state = self._baseline_for(task)
        label = "WIP (resumable)"
        if state:
            label += f"\n\nKowalski-Task-Key: {state['key']}\nKowalski-Task-Baseline: {state['commit']}"
        self.git_checkpoint(task, label=label)
        if state:
            message = self._head_message()
            if f"Kowalski-Task-Key: {state['key']}\n" in message:
                state["wip"] = self._head()
        print(f"💾 [Kowalski] Progress on task {task.get('id')} saved (WIP commit).")
