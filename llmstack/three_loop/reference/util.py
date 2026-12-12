"""Hashing, JSON files, the hash-chained governance log and workspace snapshots."""
from __future__ import annotations

import hashlib
import json
import shutil
import time
from pathlib import Path

DEFAULT_IGNORE = (".git", "__pycache__", ".pytest_cache", ".mypy_cache", ".venv", "venv", "node_modules", ".DS_Store")


def digest(obj) -> str:
    return hashlib.sha256(json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=False).encode()).hexdigest()


def files_under(base: Path, ignore=DEFAULT_IGNORE) -> list[Path]:
    if base.is_file():
        return [base]
    return sorted(p for p in base.rglob("*") if p.is_file() and not set(p.relative_to(base).parts) & set(ignore))


def tree_hash(*paths: Path, ignore=DEFAULT_IGNORE) -> str:
    """Content hash of files and folders (relative names and bytes); missing paths hash as empty."""
    h = hashlib.sha256()
    for base in paths:
        if not base.exists():
            h.update(b"<missing>")
            continue
        for f in files_under(base, ignore):
            h.update(str(f.relative_to(base) if base.is_dir() else f.name).encode())
            h.update(f.read_bytes())
    return h.hexdigest()


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def write_json(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(obj, indent=2, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)


def append_jsonl(path: Path, obj) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        f.write(json.dumps(obj, ensure_ascii=False) + "\n")


class Audit:
    """Append-only, hash-chained JSONL log. It detects accidental edits; it is not authenticated."""

    def __init__(self, path: Path):
        self.path = path
        self.head = "0" * 64
        if path.exists():
            for line in path.read_text(encoding="utf-8").splitlines():
                rec = json.loads(line)
                body = {k: rec[k] for k in ("prev", "event", "data", "time")}
                if rec["prev"] != self.head or rec["hash"] != digest(body):
                    raise ValueError(f"audit chain broken in {path}")
                self.head = rec["hash"]

    def append(self, event: str, **data) -> None:
        body = {"prev": self.head, "event": event, "data": data, "time": time.strftime("%Y-%m-%dT%H:%M:%S")}
        rec = {**body, "hash": digest(body)}
        append_jsonl(self.path, rec)
        self.head = rec["hash"]


def _ignore(names_to_skip):
    def fn(_dir, names):
        return [n for n in names if n in names_to_skip]
    return fn


def snapshot(workspace: Path, dest: Path, ignore=DEFAULT_IGNORE) -> None:
    """Copy the workspace (minus ignored folders) to dest, replacing it."""
    if dest.exists():
        shutil.rmtree(dest)
    shutil.copytree(workspace, dest, ignore=_ignore(set(ignore)))


def restore(src: Path, workspace: Path, ignore=DEFAULT_IGNORE) -> None:
    """Make the workspace equal to a snapshot; ignored folders (dependencies, caches) are left in place."""
    workspace.mkdir(parents=True, exist_ok=True)
    for p in workspace.iterdir():
        if p.name in ignore:
            continue
        shutil.rmtree(p) if p.is_dir() else p.unlink()
    for p in src.iterdir():
        if p.is_dir():
            shutil.copytree(p, workspace / p.name, ignore=_ignore(set(ignore)))
        else:
            shutil.copy2(p, workspace / p.name)
