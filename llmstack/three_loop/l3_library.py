"""Append-only cross-run L3 library: lessons that outlive one run, stage, round or batch.

Layout: <library>/<project family>/<model label>/vNNNN-<sha12>/ holds the store's flat Markdown files and a
provenance.json. index.jsonl in the same folder is a hash-chained Audit log of every promotion. Versions are never
modified or deleted. The project family is the threeloop `project` name without a trailing "-M<n>", so every
stage of one fixture shares a library while other projects and other models never mix.

Only controller code writes here. A version is a store that already passed the memory pipeline
(dream -> schema review -> full-spec check -> fail-closed adoption); nothing else may be promoted.
"""
from __future__ import annotations

import json
from pathlib import Path
import re
import shutil
import time

from llmstack.m4.common import LocalError, write_json
from .memory import MAX_FILE_CHARS, MAX_FILES, MAX_STORE_CHARS, SAFE_NAME
from .reference.util import Audit, tree_hash

GATES = ("accepted", "failed_round")
_FAMILY_SUFFIX = re.compile(r"-M\d+\Z")
_LABEL = re.compile(r"[A-Za-z0-9][A-Za-z0-9._-]{0,63}\Z")
_VERSION = re.compile(r"v(\d{4,})-([0-9a-f]{12})\Z")


def family(project: str) -> str:
    return _FAMILY_SUFFIX.sub("", project)


def _check_store(store: Path) -> dict:
    if store.is_symlink() or not store.is_dir():
        raise LocalError("L3 library store must be a plain directory.", 409)
    files = {}
    for entry in sorted(store.iterdir()):
        if entry.is_symlink() or not entry.is_file() or not SAFE_NAME.fullmatch(entry.name):
            raise LocalError("L3 library store may only hold flat, safely named Markdown files.", 409)
        text = entry.read_text(encoding="utf-8")
        if not text.strip() or len(text) > MAX_FILE_CHARS:
            raise LocalError("L3 library store file is empty or too large.", 409)
        files[entry.name] = text
    if not 1 <= len(files) <= MAX_FILES or sum(map(len, files.values())) > MAX_STORE_CHARS:
        raise LocalError("L3 library store exceeds the memory limits.", 409)
    return files


class L3Library:
    def __init__(self, root):
        self.root = Path(root)

    def _folder(self, project: str, model: str) -> Path:
        name = family(project)
        if not _LABEL.fullmatch(name) or not _LABEL.fullmatch(model):
            raise LocalError("Unsafe L3 library project or model name.", 409)
        return self.root / name / model

    def versions(self, project: str, model: str) -> list[dict]:
        """Promotions in order, after verifying the hash chain (fail closed on any break)."""
        folder = self._folder(project, model)
        index = folder / "index.jsonl"
        if not index.exists():
            return []
        if index.is_symlink():
            raise LocalError("Symlinked L3 library index is refused.", 409)
        try:
            Audit(index)
        except (ValueError, KeyError, json.JSONDecodeError) as error:
            raise LocalError("L3 library index chain is broken.", 409) from error
        entries = [json.loads(line)["data"] for line in index.read_text(encoding="utf-8").splitlines() if line.strip()]
        return [{**entry, "path": str(folder / entry["version"])} for entry in entries]

    def promote(self, project: str, model: str, store: Path, *, batch: str, job: str, stage: str, round: int,
                gate: str, controller_revision: str, parent_version: str | None = None) -> dict:
        if gate not in GATES:
            raise LocalError("L3 library gate must be accepted or failed_round.", 409)
        store = Path(store)
        files = _check_store(store)
        sha = tree_hash(store)
        folder = self._folder(project, model)
        existing = self.versions(project, model)
        number = len(existing) + 1
        version = f"v{number:04d}-{sha[:12]}"
        target = folder / version
        if target.exists():
            raise LocalError("L3 library version already exists; versions are never replaced.", 409)
        folder.mkdir(parents=True, exist_ok=True)
        staging = folder / f".staging-{version}"
        if staging.exists():
            shutil.rmtree(staging)
        staging.mkdir()
        for name, text in files.items():
            (staging / name).write_text(text, encoding="utf-8")
        provenance = {"version": version, "batch": batch, "job": job, "stage": stage, "round": round,
                      "store_sha": sha, "gate": gate, "parent_version": parent_version,
                      "controller_revision": controller_revision,
                      "created_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())}
        write_json(staging / "provenance.json", provenance)
        staging.rename(target)
        Audit(folder / "index.jsonl").append("promoted", **provenance)
        return {**provenance, "path": str(target)}

    def select(self, project: str, model: str, *, stage: str | None = None, batch: str | None = None,
               round_: int = 1) -> dict | None:
        """Newest accepted version; on a retry (round >= 2) a newer failed-round version of the same stage and batch."""
        entries = self.versions(project, model)
        accepted = [entry for entry in entries if entry["gate"] == "accepted"]
        chosen = accepted[-1] if accepted else None
        if round_ >= 2 and stage is not None and batch is not None:
            floor = entries.index(chosen) if chosen is not None else -1
            for index in range(len(entries) - 1, floor, -1):
                entry = entries[index]
                if entry["gate"] == "failed_round" and entry["stage"] == stage and entry["batch"] == batch:
                    chosen = entry
                    break
        if chosen is None:
            return None
        directory = Path(chosen["path"])
        if (directory.is_symlink() or not directory.is_dir() or not _VERSION.fullmatch(directory.name)
                or tree_hash(directory, ignore=("provenance.json",)) != chosen["store_sha"]):
            raise LocalError("L3 library version is missing or was modified.", 409)
        return chosen

    @staticmethod
    def copy_into(version: dict, destination: Path) -> None:
        """Copy the version's Markdown files (not its provenance) into a new directory."""
        destination.mkdir(parents=True)
        for entry in sorted(Path(version["path"]).glob("*.md")):
            shutil.copy2(entry, destination / entry.name)
