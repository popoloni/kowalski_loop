"""Milestones and acceptance criteria read from the human-owned specification."""
from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class Milestone:
    id: str
    title: str
    body: str
    criteria: tuple[str, ...]


def parse(text: str, heading: str, criterion: str) -> list[Milestone]:
    """A milestone is a heading such as `### M3 — Command line`; its body runs to the next heading of the
    same or a higher level. Criteria are the body lines that match the criterion pattern."""
    h_re, c_re = re.compile(heading, re.M), re.compile(criterion)
    lines = text.splitlines()
    out, seen = [], set()
    for i, line in enumerate(lines):
        m = h_re.match(line)
        if not m:
            continue
        level, mid, title = len(m.group(1)), m.group(2).upper(), m.group(3).strip()
        body = []
        for nxt in lines[i + 1:]:
            hm = re.match(r"^(#{1,6})\s", nxt)
            if hm and len(hm.group(1)) <= level:
                break
            body.append(nxt)
        if mid in seen:
            raise ValueError(f"milestone {mid} defined twice in the spec")
        seen.add(mid)
        criteria = tuple(l.strip() for l in body if c_re.search(l))
        out.append(Milestone(mid, title, "\n".join(body).strip(), criteria))
    return out


def load(cfg) -> list[Milestone]:
    ms = parse(Path(cfg.spec).read_text(encoding="utf-8"), cfg["milestones"]["heading"], cfg["milestones"]["criterion"])
    if not ms:
        raise ValueError("no milestones found in the spec; check milestones.heading in threeloop.json")
    return ms
