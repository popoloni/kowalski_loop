"""Project configuration (threeloop.json): one file that adapts the controller to a project.

Paths in the file are relative to the file's folder. Unknown keys are rejected so that a typo
cannot silently disable a safeguard.
"""
from __future__ import annotations

import copy
import json
import re
from dataclasses import dataclass
from pathlib import Path

from .util import DEFAULT_IGNORE, digest, tree_hash

DREAM_INSTRUCTIONS = (
    "Focus on lessons that would let a coding agent implement the NEXT milestones of this same spec in this "
    "same codebase with fewer failed attempts: where things live in the code (files, functions, entry points), "
    "mistakes that made the verifier fail and how they were fixed, spec details that were easy to misread, and "
    "checks the agent ran that caught problems. Ignore one-off chatter and details of a single test that will "
    "not recur. Keep every entry short, general and actionable."
)

DEFAULTS = {
    "project": "project",
    "context": "the software project",
    "spec": "SPEC.md",
    "spec_extra": [],
    "seed": None,
    "workspace_ignore": list(DEFAULT_IGNORE),
    "milestones": {
        "heading": r"^(#{2,4})\s+(M\d+)\s*(?:—|–|-|:)\s*(.+?)\s*$",
        "criterion": r"^\s*[-*]\s+\*\*(AC-[\w.]+)\*\*",
    },
    "verify": {
        "tests": "hidden_tests",
        "command": ["{python}", "{unittest_runner}", "--tests", "{tests}", "--out", "{report}"],
        "report": "junit",
        "milestone_from": r"(?i)(?:^|[^a-z0-9])(m\d+)(?:[^a-z0-9]|$)",
        "timeout_s": 600,
        "in_place": False,
        "env": {},
    },
    "agent": {
        "command": "claude",
        "model": "haiku",
        "tools": "Read,Write,Edit,Glob,Grep,Bash",
        "allowed_bash": ["Bash(python3:*)", "Bash(ls:*)", "Bash(mkdir:*)"],
        "permission_mode": "acceptEdits",
        "per_call_budget_usd": 0.5,
        "per_call_timeout_s": 900,
        "rules": [],
        "work_items": [],
        "execution_mode": "claude",
        "patch_files": [],
        "patch_prompt_format": "json",
    },
    "budget": {"total_usd": 5.0, "max_attempts_per_milestone": 4},
    "progress": {
        "repeat_limit": 2,
        "plateau_limit": 2,
        "strategy_switches": 1,
        "feedback_detail_lines": 12,
        "max_feedback_items": 20,
    },
    "memory": {
        "enabled": True,
        "command": None,
        "model": "haiku",
        "dream_budget_usd": 0.5,
        "max_store_chars": 50000,
        "target_store_chars": 8000,
        "max_store_files": 6,
        "spec_check": True,
        "check_budget_usd": 0.3,
        "forbidden": [],
        "instructions": DREAM_INSTRUCTIONS,
    },
}


def _merge(base: dict, over: dict, where: str = "") -> dict:
    out = copy.deepcopy(base)
    for k, v in over.items():
        if k.startswith("_"):  # comments such as "_note" are allowed and ignored
            continue
        # Optional and absent by default, so configurations (and their digests) that never set it are unchanged.
        if k not in base and not (where == "agent." and k in ("embed_spec", "workspace_map")):
            raise ValueError(f"unknown configuration key: {where}{k}")
        if k in base and isinstance(base[k], dict) and isinstance(v, dict):
            out[k] = _merge(base[k], v, f"{where}{k}.")
        else:
            out[k] = v
    return out


def validate_work_items(items) -> list[dict]:
    """Validate optional prompt scopes; these never define verification scopes."""
    if not isinstance(items, list):
        raise ValueError("agent.work_items must be a list")
    fields = {"id", "title", "milestone", "criteria", "instructions"}
    seen = set()
    for item in items:
        if not isinstance(item, dict) or set(item) != fields:
            raise ValueError("agent.work_items entries require exactly id, title, milestone, criteria, instructions")
        for field in ("id", "title", "milestone"):
            if not isinstance(item[field], str) or not item[field].strip():
                raise ValueError(f"agent.work_items.{field} must be a nonempty string")
        if not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.-]*", item["id"]):
            raise ValueError("agent.work_items.id must be a simple identifier")
        if item["id"] in seen:
            raise ValueError(f"duplicate agent.work_items id: {item['id']}")
        seen.add(item["id"])
        for field in ("criteria", "instructions"):
            values = item[field]
            if not isinstance(values, list) or not values or any(
                not isinstance(value, str) or not value.strip() for value in values
            ):
                raise ValueError(f"agent.work_items.{field} must be a nonempty list of nonempty strings")
        if len(set(item["criteria"])) != len(item["criteria"]):
            raise ValueError("agent.work_items.criteria must not contain duplicates")
    return items


def criterion_lines(cfg, milestone) -> dict[str, str]:
    """Use the configured criterion capture, rather than guessing an ID prefix."""
    pattern = re.compile(cfg["milestones"]["criterion"])
    if not pattern.groups:
        raise ValueError("agent.work_items requires milestones.criterion to capture the criterion ID")
    found = {}
    for line in milestone.criteria:
        match = pattern.search(line)
        identifier = match.group(1) if match else None
        if not identifier or identifier in found:
            raise ValueError(f"ambiguous criterion ID in milestone {milestone.id}")
        found[identifier] = line
    return found


def validate_work_item_criteria(cfg, items: list[dict], milestones) -> None:
    by_id = {milestone.id: milestone for milestone in milestones}
    for item in items:
        milestone = by_id.get(item["milestone"])
        if milestone is None:
            raise ValueError(f"unknown work item milestone: {item['milestone']}")
        criteria = criterion_lines(cfg, milestone)
        for identifier in item["criteria"]:
            if identifier not in criteria:
                raise ValueError(f"work item {item['id']}: criterion {identifier} does not belong to {milestone.id}")


@dataclass
class Config:
    path: Path
    raw: dict

    @property
    def base(self) -> Path:
        return self.path.parent

    def p(self, rel: str | None) -> Path | None:
        return (self.base / rel).resolve() if rel else None

    @property
    def spec(self) -> Path:
        return self.p(self.raw["spec"])

    @property
    def spec_files(self) -> list[Path]:
        return [self.spec] + [self.p(x) for x in self.raw["spec_extra"]]

    @property
    def tests(self) -> Path:
        return self.p(self.raw["verify"]["tests"])

    @property
    def seed(self) -> Path | None:
        return self.p(self.raw["seed"])

    @property
    def ignore(self) -> tuple[str, ...]:
        return tuple(self.raw["workspace_ignore"])

    def __getitem__(self, key):
        return self.raw[key]

    def frozen(self) -> dict:
        """What must not change while a run is in progress."""
        return {"spec": tree_hash(*self.spec_files), "tests": tree_hash(self.tests), "config": digest(self.raw)}


def load(path: Path, overrides: dict | None = None) -> Config:
    path = Path(path).resolve()
    raw = _merge(DEFAULTS, json.loads(path.read_text(encoding="utf-8")))
    if overrides:
        raw = _merge(raw, overrides)
    progress = raw["progress"]
    if (not isinstance(progress, dict)
            or type(progress.get("plateau_limit")) is not int or progress["plateau_limit"] <= 0):
        raise ValueError("progress.plateau_limit must be a positive integer")
    cfg = Config(path, raw)
    for label, p in (("spec", cfg.spec), ("verify.tests", cfg.tests)):
        if not p.exists():
            raise ValueError(f"{label} not found: {p}")
    for p in cfg.spec_files:
        if not p.exists():
            raise ValueError(f"spec file not found: {p}")
    if cfg.seed and not cfg.seed.is_dir():
        raise ValueError(f"seed must be a folder: {cfg.seed}")
    if raw["verify"]["report"] not in ("junit", "json"):
        raise ValueError("verify.report must be 'junit' or 'json'")
    items = validate_work_items(raw["agent"]["work_items"])
    agent = raw["agent"]
    if agent["execution_mode"] not in ("claude", "direct_patch"):
        raise ValueError("agent.execution_mode must be 'claude' or 'direct_patch'")
    if agent["patch_prompt_format"] not in ("json", "literal"):
        raise ValueError("agent.patch_prompt_format must be 'json' or 'literal'")
    patch_files = agent["patch_files"]
    if not isinstance(patch_files, list) or any(not isinstance(p, str) or not p.strip() for p in patch_files):
        raise ValueError("agent.patch_files must be a list of nonempty paths")
    if len(set(patch_files)) != len(patch_files) or len(patch_files) > 12:
        raise ValueError("agent.patch_files must contain at most 12 unique paths")
    if agent["execution_mode"] == "direct_patch" and not patch_files:
        raise ValueError("direct_patch requires explicit agent.patch_files")
    if items:
        from . import spec
        validate_work_item_criteria(cfg, items, spec.load(cfg))
    return cfg
