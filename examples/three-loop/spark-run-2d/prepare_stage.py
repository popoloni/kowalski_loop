#!/usr/bin/env python3
"""Prepare one independent Spark stage; never run the model or advance a stage.

Only completed, independently verified products may seed a later stage. Evidence
hashes detect changes; they are local audit records, not cryptographic signatures.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import shutil
import stat
import tempfile
from pathlib import Path


COUNTS = (12, 12, 17, 11, 12, 20)
STAGES = tuple(f"M{i}" for i in range(1, 7))
FIXTURE_ROOT = Path(__file__).resolve().parent
BROWSER_IGNORE = {".git", "node_modules", "__pycache__", ".pytest_cache"}
ENGINE_IGNORE = BROWSER_IGNORE | {".mypy_cache", ".venv", "venv", ".DS_Store"}
HEADING = re.compile(r"^(#{2,4})\s+(M\d+)\s*(?:—|–|-|:)\s*(.+?)\s*$")
CRITERION = re.compile(r"^\s*[-*]\s+\*\*(AC-[\w.]+)\*\*")


class PreparationError(ValueError):
    """The source or predecessor does not establish a safe stage boundary."""


def _require(condition, message):
    if not condition:
        raise PreparationError(message)


def _json(path):
    _require(path.is_file() and not path.is_symlink(), f"Missing regular JSON file: {path}")
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except (ValueError, UnicodeError) as exc:
        raise PreparationError(f"Invalid JSON: {path}") from exc
    _require(isinstance(value, dict), f"Expected JSON object: {path}")
    return value


def _write_json(path, value):
    path.write_text(json.dumps(value, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")


def _sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def expected_criteria(stage):
    _require(stage in STAGES, "Stage must be M1 through M6")
    return {f"AC-{i}.{j}": f"M{i}"
            for i in range(1, STAGES.index(stage) + 2)
            for j in range(1, COUNTS[i - 1] + 1)}


def _plain_tree(root, *, reject_ignored=False):
    _require(root.is_dir() and not root.is_symlink(), f"Missing regular directory: {root}")
    for item in root.rglob("*"):
        mode = item.lstat().st_mode
        _require(stat.S_ISREG(mode) or stat.S_ISDIR(mode), f"Non-regular tree entry: {item}")
        if reject_ignored:
            _require(not (set(item.relative_to(root).parts) & ENGINE_IGNORE),
                     f"Product contains an unverified ignored entry: {item}")


def browser_tree_hash(root):
    """Match acceptance/run.mjs treeDigest, including JS UTF-16 name ordering."""
    result = hashlib.sha256()

    def visit(directory):
        for child in sorted(directory.iterdir(), key=lambda p: p.name.encode("utf-16-be")):
            if child.name in BROWSER_IGNORE:
                continue
            if child.is_dir():
                visit(child)
            elif child.is_file():
                result.update(child.relative_to(root).as_posix().encode())
                result.update(child.read_bytes())

    visit(root)
    return result.hexdigest()


def engine_tree_hash(root):
    """Match reference.util.tree_hash with its default workspace ignore list."""
    result = hashlib.sha256()
    for file in sorted(root.rglob("*")):
        if file.is_file() and not (set(file.relative_to(root).parts) & ENGINE_IGNORE):
            result.update(file.relative_to(root).as_posix().encode())
            result.update(file.read_bytes())
    return result.hexdigest()


def _all_pass(report, stage, allowed=()):
    """Every criterion passed; with allowed (technical debt, 2.14) those ids may fail and nothing else may."""
    expected = expected_criteria(stage)
    prefix = list(STAGES[:STAGES.index(stage) + 1])
    _require(isinstance(report, dict), "Missing final verification object")
    rows = report.get("results")
    _require(isinstance(rows, list) and len(rows) == len(expected),
             "Final verification has the wrong number of criteria")
    seen, failing = set(), set()
    for row in rows:
        _require(isinstance(row, dict), "Invalid verification row")
        criterion = row.get("id")
        _require(isinstance(criterion, str) and criterion in expected and criterion not in seen,
                 "Verification criteria are missing, duplicated or outside the prior stage")
        if criterion in allowed and row.get("pass") is False:
            _require(row.get("milestone") == expected[criterion] and row.get("status", "failure") != "pass",
                     f"Inconsistent technical-debt criterion row: {criterion}")
            failing.add(criterion)
        else:
            _require(row.get("milestone") == expected[criterion] and row.get("pass") is True,
                     f"Prior criterion is not accepted: {criterion}")
            _require(row.get("status", "pass") == "pass", f"Non-pass criterion status: {criterion}")
        seen.add(criterion)
    summary = report.get("summary", {})
    _require(isinstance(summary, dict) and summary.get("passed") == len(expected) - len(failing)
             and summary.get("total") == len(expected) and summary.get("unmapped", 0) == 0,
             "Verification totals do not establish full prior acceptance")
    for field in ("scope", "milestones", "automatic_acceptance_scope"):
        if field in report:
            _require(report[field] == prefix, f"Verification {field} is not the exact prior prefix")
    _require(not report.get("setup_failure") and not report.get("workspace_changed")
             and not report.get("workspace_changed_during_verification")
             and report.get("automatic_acceptance", not failing) is (not failing),
             "Browser evidence does not establish acceptance")
    return sorted(failing)


def _accepted_steps(steps, stage, escalated=False):
    """The accepted prior milestone prefix; with escalated (a technical-debt stage) the stage's own step may be escalated."""
    prefix = STAGES[:STAGES.index(stage) + 1]
    _require(isinstance(steps, dict) and set(steps) == set(prefix),
             "Previous run must contain exactly the accepted prior milestone prefix")
    _require(all(isinstance(step, dict) and not step.get("active_attempt")
                 and (step.get("status") == "accepted" or (escalated and name == stage and step.get("status") == "escalated"))
                 for name, step in steps.items()),
             "Previous run contains an unaccepted or active milestone")


def verify_previous(previous_run, prior_stage, debt=None):
    """Read only the final product and final evidence, never an attempt workspace.

    debt (2.14, technical debt) is {"ids": [criteria that may still fail], "job_status": "completed" | "escalated"}; without
    it the previous run must be completed with every criterion passing."""
    debt = debt or {"ids": (), "job_status": "completed"}
    allowed, job_status = set(debt["ids"]), debt["job_status"]
    _require(job_status in ("completed", "escalated"), "Unsupported previous job status")
    previous_run = Path(previous_run).resolve()
    summary_path = previous_run / "summary.json"
    summary = _json(summary_path)
    _require(summary.get("status") == job_status, "Previous run is not completed" if job_status == "completed"
             else "Previous run did not stop as an escalated technical-debt stage")
    _accepted_steps(summary.get("milestones"), prior_stage, job_status == "escalated")
    _all_pass(summary.get("final_verification"), prior_stage, allowed)
    product = previous_run / "product"
    _plain_tree(product, reject_ignored=True)
    _require((product / "index.html").is_file(), "Previous product has no index.html")
    browser_path = previous_run / "browser" / "report.json"
    if browser_path.exists():
        evidence = _json(browser_path)
        _all_pass(evidence, prior_stage, allowed)
        recorded, actual = evidence.get("workspace_sha256"), browser_tree_hash(product)
        source = "browser/report.json:workspace_sha256"
    else:
        evidence = _json(previous_run / "state.json")
        _require(evidence.get("status") == job_status and isinstance(summary.get("frozen"), dict)
                 and evidence.get("frozen") == summary["frozen"],
                 "Completed engine state does not match the final summary")
        _accepted_steps(evidence.get("steps"), prior_stage, job_status == "escalated")
        recorded, actual = evidence.get("workspace_sha"), engine_tree_hash(product)
        source = "state.json:workspace_sha"
    _require(isinstance(recorded, str) and re.fullmatch(r"[0-9a-f]{64}", recorded)
             and recorded == actual, "Previous product differs from its recorded verification hash")
    return product, {"run": str(previous_run), "stage": prior_stage,
                     "summary_sha256": _sha(summary_path), "integrity_source": source,
                     "product_sha256": actual, "evidence_sha256": _sha(
                         browser_path if browser_path.exists() else previous_run / "state.json")}


def validate_stage(fixture_root, stage):
    source = fixture_root / "stages" / stage
    _plain_tree(source)
    metadata = _json(source / "stage.json")
    prefix = list(STAGES[:STAGES.index(stage) + 1])
    expected = expected_criteria(stage)
    _require(metadata.get("stage") == stage and metadata.get("milestones") == prefix
             and metadata.get("criteria") == list(expected)
             and metadata.get("expected_tests") == len(expected), "Stage metadata has an invalid criterion matrix")
    _require(metadata.get("spec_sha256") == _sha(source / "spec" / "SPEC.md")
             and metadata.get("maze_sha256") == _sha(source / "spec" / "maze.txt"),
             "Stage specification differs from its manifest")
    headings, criteria = [], []
    current = None
    for line in (source / "spec" / "SPEC.md").read_text(encoding="utf-8").splitlines():
        match = HEADING.match(line)
        if match:
            current = match[2]
            headings.append(current)
        match = CRITERION.match(line)
        if match:
            _require(expected.get(match[1]) == current, "Criterion is outside its milestone section")
            criteria.append(match[1])
    _require(headings == prefix and criteria == list(expected), "Stage specification has the wrong milestone/criterion matrix")
    return source, metadata


def _rules(stage, guidance_profile="legacy", embedded=False, aids=False):
    reading = (
        "The complete SPEC.md is included at the end of this prompt and is already in context. Never Read, Glob or search for "
        "SPEC.md, README.md or maze.txt; the maze and every rule are in that text. Spend your turns on the source and on edits."
        if embedded else
        "Read the focused SPEC.md once before implementing M1. It contains the complete foundation contract; "
        "read it in non-overlapping bounded ranges if needed, then implement the foundation."
        if stage == "M1" else
        f"The seed is the independently accepted prior product. Read only the SPEC.md sections relevant to {stage} "
        "and supplied regression evidence, once each; preserve earlier implementation and accepted behaviour."
    )
    rules = [
        f"Implement only {stage} and preserve earlier accepted behaviour. Do not implement or lay groundwork for later milestones.",
        reading + " SPEC.md is authoritative and immutable. Never reread unchanged ranges or search for another specification.",
        "Use only advertised file tools. An independent verifier runs project checks after each attempt. "
        "Use supplied failure evidence for repairs; do not execute commands or claim to have run checks.",
        "If Grep is advertised, locate relevant definitions with a targeted pattern and known workspace path, "
        "output_mode=content, -n=true and head_limit=20, then Read only the needed ranges. "
        "If it is not advertised, use the available file tools without requesting Grep.",
        "Keep every Write or Edit payload to at most 80 lines and about 5000 characters, including replacement text. "
        "Use small coherent modules and focused edits, continuing across calls as necessary. Native output is limited to 4096 tokens per response.",
        "Read relevant existing source once before editing, always with offset and limit of at most 40 lines per Read. "
        "An oversized read may be refused; select a smaller relevant range instead of repeating it. "
        "Reuse known paths; do not spend calls rereading README.md "
        "or maze.txt when the necessary content is already in SPEC.md or context.",
        "Deliver index.html, css/style.css and js/*.js with classic scripts and direct file:// loading, without external resources. "
        "Implement the real simulation and render its state. Never detect the verifier, fabricate state/PASS results or claim human visual approval.",
        "Use the working context for edits rather than repeated explanations: after the bounded changes, stop with a short summary. "
        "Do not reread edited files or narrate imagined test passes; the independent verifier supplies actual results.",
    ]
    if guidance_profile == "independent-spec-v1":
        return rules + [
            "Discover the existing implementation from index.html script references and targeted searches under js/. "
            "Use bounded file-tool reads to identify the relevant state, behavior and rendering owners; do not assume "
            "internal filenames, helper names or defects from another implementation. Reuse the current architecture "
            "and diagnose only the supplied current-run evidence. Public hooks and behavior come from SPEC.md.",
        ] + ([] if not aids else [
            "Drawing code only matters if it runs: after writing a renderer, confirm that the real-time frame loop calls it on every "
            "frame (not only the HUD update) and that it paints the maze, Spark and drones while playing and behind the title overlay.",
        ]) + ([] if stage == "M1" or not aids else [
            "Integration check: new or changed code only takes effect once index.html loads it with a classic script tag "
            "(before any script that uses it) and the existing game loop or step function actually calls it. The workspace "
            "map in this prompt lists what index.html loads and which scripts it does not load. If a checked value never "
            "changes (speed 0, a fixed position, a score that stays 0), first confirm that the code producing it is loaded "
            "and called before editing its internals.",
        ])
    if stage == "M2":
        rules.append(
            "M2 adds Spark movement, collection and level completion to the accepted M1 foundation. "
            "Read the coordinate/walkability/movement rules, relevant hook and state rows, phase/collection rules, "
            "speed table and determinism invariants once. The current acceptance criteria are already in your prompt. "
            "Start with engine.js and the state constructor; preserve the accepted RAF and title/ready clock. "
            "Implement movement at tile centres, buffered turns/reversal and tunnels, then collection with coherent "
            "map/score/counters/events, then level completion with its own timer and preserved score/lives. "
            "Restore the next level from the canonical maze already exposed by the state module or its existing "
            "fresh-state constructor; verify that any saved-maze property actually exists before using it. "
            "Only a new-game reset resets the global tick. Level completion and the following ready phase each "
            "need their own 120-tick duration without resetting global tick. Avoid duplicate phase-transition paths. "
            "The old step calls both processLevelComplete and handlePhaseTransitions: a newly entered ready phase "
            "must not immediately be processed as an old ready phase. Track phase entry against the monotonic tick, "
            "initializing it on reset/new game and every phase entry; a new phase has zero elapsed ticks. "
            "The existing engine alias S refers to SR.state: use its exported S.MAZE and S.countCollectibles, "
            "never a bare countCollectibles call or an uninitialized _originalMaze. "
            "Rendering and HUD already read real state; inspect them only if a required change needs it. "
            "Drone AI, full overload behaviour and sound synthesis remain deferred. SPEC.md wins over this guidance."
        )
    if stage == "M3":
        rules.append(
            "M3 adds drone targets/movement, dock releases, scatter/chase scheduling and lethal collisions. "
            "Begin with SPEC.md lines 183-242 (drone rules) and 245-269 (tables), in ranges of at most 40 lines. "
            "Consult coordinate/walkability lines 71-111, hook/state rows 113-161 and phase rules 164-175 only as needed. "
            "The current acceptance criteria are already in your prompt. Preserve accepted Spark movement, collection "
            "and clocks. Use the supplied verifier failures to choose the earliest failing subsystem for this bounded attempt. "
            "If any of AC-3.1 through AC-3.5 fail, repair only targets/debug contracts and their connections to existing helpers, "
            "then stop for independent verification; do not spend this attempt adding movement or collisions. "
            "Once those criteria pass, prioritise movement/decisions/speeds/walkability; then dock releases and mode scheduling; "
            "then life-loss transitions, according to remaining failures. Finish one coherent group of repairs and stop for "
            "verification instead of scanning or rewriting the entire engine. This bounds work within M3; full acceptance "
            "still requires all 41 cumulative criteria plus learning and image gates. Start with state and bounded engine "
            "sections; use a focused module if needed. Follow existing tile-centre/tunnel conventions. "
            "freezeDrones still computes targets. setDrone must update real positions from tileX/tileY. setMode freezes "
            "the schedule without reversing. Collection and debug.eatBits feed release/idle counters consistently. "
            "Life loss preserves collected maze tiles and score, resetting entities/mode/release timing. Use independent "
            "phase timers, not global tick resets. debug.kill and lethal collisions must share the same dying transition; "
            "do not use the full new-game reset for life loss. Existing engine helpers are private to its IIFE: "
            "a separate drone module needs explicit shared interfaces and classic-script loading before first use. "
            "Full overload activation and frightened scoring are M4. SPEC.md wins."
        )
    if stage == "M6":
        rules.append(
            "When supplied evidence includes an earlier-milestone clock regression, repair that regression first "
            "with one short bounded edit, then stop for independent verification. Preserve unrelated working systems. "
            "The audited M6 title rate above 575 ticks/s means excessive simulation, not a stopped clock. "
            "READY visible=false is the observed failure, not the desired state; READY must be visible during ready. "
            "Recheck the current accumulator addition and consumed-time subtraction across every phase: "
            "time already simulated must not be counted again. Do not broadly rewrite audio, rendering or input "
            "during this clock repair. Use current source and supplied evidence; no other failure is waived."
        )
        rules.append(
            "M6 completes controls, audio, persistence, accessibility and real browser/pixel playtests. "
            "Keep the fixed-step real-time accumulator active in every phase, including paused: global tick "
            "continues while positions, score and gameplay timers stay frozen. Update the frame timestamp "
            "while paused so resuming does not replay paused wall time. Use real DOM controls and real "
            "rendering; never detect tests or fabricate pixel evidence. SPEC.md wins."
        )
    return rules


def _later_work_items(stage):
    """Use each later stage's own specification offsets and subsystem files."""
    common = [
        "Preserve earlier accepted behavior and all already passing criteria. Implement the real game, "
        "not test detection, fabricated state, special verification images or claimed human approval. "
        "SPEC.md and companion data are authoritative and immutable; do not implement later milestones.",
        "Use only advertised file tools. If Grep is advertised, search only the relevant known file with "
        "output_mode=content, -n=true and head_limit=20. Read the indicated SPEC.md ranges and relevant "
        "source bodies once, with explicit offset and limit<=40; never scan whole files or inventory the project. "
        "The selected criteria are already in this prompt. Do not reread README.md, maze.txt or all acceptance criteria.",
        "Keep Write and Edit payloads <=80 lines and about 5000 characters per call. Reuse existing modules "
        "and interfaces; inspect other files only when this item's actual dependency or verifier evidence requires it. "
        "Keep classic scripts, direct file:// loading and no external resources. Do not rewrite working subsystems.",
        "Complete this item with focused edits, then stop with a short summary for independent verification. "
        "You cannot execute commands or tests. Every cumulative criterion, learning and image gate remains required; "
        "completing this item alone does not accept the stage or increase any attempt or native budget.",
    ]
    groups = {
        "M4": [
            ("overload", "Overload activation, clocks and speeds", [1, 2, 4, 5, 10, 11], [
                "Focus on collection, overload state/timing, entity speeds and mode-schedule suspension in "
                "js/engine.js and js/state.js. Inspect js/render.js only for the corresponding frightened/flashing "
                "appearance. Preserve accepted movement, dock releases and phase clocks; defer catching and return routing.",
                "Read SPEC.md lines 177-181, 227-231, 243-248, 252-260 and 270-274 once. "
                "Consult state rows 143-148 and visual rows 26-28 only if needed. Apply the level's overload duration, "
                "playing-tick clock, flashing and state transitions consistently without advancing the mode schedule "
                "during overload or changing unaffected drone states. Use real entity speeds and targets.",
                "Recheck the completed M3 product before editing: the audited seed owns overload in "
                "state.overload.active, while its schedule guard still inspected flags.overload. Its real "
                "checkCollection core path did not start overload; debugEatBits also emits a core event but "
                "must not start overload or sound. Reuse getDroneSpeed's existing frightened, returning and "
                "tunnel rules. Check computeDroneTargets for null frightened targets and the fixed returning "
                "gate target. In rendering, use overload.flashing rather than flashing throughout the entire period.",
            ]),
            ("frightened-movement", "Seeded frightened movement", [3], [
                "Focus on the existing drone decision/movement path and seeded random state in js/engine.js "
                "and js/state.js. Reuse the accepted tile-centre, walkability and tunnel behavior. "
                "Do not rewrite collection, rendering, controls or the active-drone targeting rules.",
                "Read SPEC.md lines 11-18, hook line 119, and lines 214-225 once. "
                "Frightened decisions use the specified candidate order and seeded generator; identical reset seeds "
                "and inputs must give identical real trajectories. Preserve state and timing semantics from the overload item.",
                "If still present in the completed M3 product, replace the frightened decision path's "
                "Math.random dependency with reset-seeded state owned by the engine, using js/state.js for "
                "state initialization as needed. The audited candidate order was already up, left, down, right; "
                "preserve it, legal dead-end reversal and the existing movement integration. Verify reset's "
                "actual seed reaches this path rather than adding an unused random helper.",
                "A recorded frightened trace exposed a movement integration defect: the decision updated "
                "local currentDir but left drone.dir unchanged. The next tick followed the stale heading and "
                "entered a wall. Persist the chosen legal heading consistently with actual movement and tile "
                "coordinates; do not make deterministic trajectories by retaining this invalid motion.",
            ]),
            ("catching", "Frightened collisions and score chains", [6, 8, 9], [
                "Focus on actual collision handling, scoring and core-restart behavior in js/engine.js, with "
                "js/state.js only for state dependencies. Preserve lethal active collisions and "
                "the accepted overload clock. Do not implement the returning path in this item.",
                "Read SPEC.md lines 233-248 and state rows 143-148 once. Catching, nonlethal drone states, "
                "chain scoring, returning target/speed and a second core's duration/chain reset must all describe "
                "the same simulation state. Preserve existing score events and display updates.",
                "Recheck checkCollisions: the audited seed returned immediately for invulnerable before "
                "classifying drone state. Invulnerability prevents lethal active-drone contact, not frightened "
                "catching. Reuse the accepted same-tile-or-near contact and single-life-loss handling; keep "
                "returning contact harmless and reset the score chain when a real second core starts overload.",
            ]),
            ("returning", "Returning, entering and leaving routes", [7], [
                "Focus on the existing drone movement/state-transition path in js/engine.js. Consult js/state.js "
                "only for the gate/dock state definitions. Preserve accepted active/frightened movement and scoring; "
                "do not revisit controls, rendering or the real-time loop.",
                "Read SPEC.md lines 71-104, 183-190 and 214-225 once, each Read limit<=40. "
                "Returning, entering and leaving must traverse the real walkable maze and gate using the specified "
                "targets, speeds and state transitions, without teleporting or fabricating getState results.",
                "Recheck both step and moveDrone in the completed M3 product: the audited seed skipped entering "
                "and leaving drones, and had no returning-arrival transition. Reuse any release path already "
                "repaired in M3. The existing returning speed helper alone is insufficient: the real path must "
                "reach gate (13,10), enter toward (13,13), then leave and become active according to the specification.",
            ]),
        ],
        "M5": [
            ("bonus", "Bonus spawning, collection and expiry", [1, 2, 3, 4, 5], [
                "Focus on collection and debug.eatBits counters, bonus state/timing and scoring in js/engine.js "
                "and js/state.js. Inspect js/render.js for the actual bonus display and js/dom.js only for HUD updates. "
                "Preserve accepted collection, overload and life-loss behavior.",
                "Read SPEC.md hook line 127, lines 250-255 and 301-306 once; consult bonus state row 149 if needed. "
                "The bonus thresholds, level-specific identity/value, lifetime, collection and cleanup must follow "
                "the same real gameplay counters and events. Do not add a separate debug-only bonus path.",
                "Recheck the actual M4 seed: checkCollection and debugEatBits increment collectible counters "
                "independently, and step had no bonus timer. Both collection paths must reach the same bonus "
                "threshold behavior while debug collection still awards no score, sound or overload. The bonus "
                "tile is an empty corridor, so collecting it cannot depend on finding a bit or core there. "
                "killPlayer already clears bonus; also inspect the real levelComplete entry for cleanup.",
                "For a real-collection failure, inspect the observed consecutive ticks and the actual row and "
                "column indices used in maze lookups on each tick. Distinguish continuous positions from integer "
                "maze cells on both axes. The audited M5 candidate forms the next-row lookup from the player's "
                "continuous y position plus direction, while tileChar directly indexes maze rows. After a fractional "
                "step this can ask for a fractional row and classify an open corridor as blocked. Recheck this "
                "mismatch in the current source and repair movement without manipulating collectible counters; "
                "preserve valid horizontal/vertical motion and other accepted behavior. For table-driven mismatches, "
                "compare the selector with every interval in the specification, including values on each boundary.",
            ]),
            ("extra-life", "One extra life per game", [6], [
                "Focus on existing score changes, life state and reset semantics in js/engine.js and js/state.js; "
                "inspect js/dom.js only for lives/HUD synchronization. Preserve the current high-score behavior "
                "rather than expanding this item into the later shell/persistence acceptance work.",
                "Read SPEC.md hook lines 119 and 128, state row 138, and lines 257-265 once. "
                "Award the specified extra life once per game through real scoring, with its event and state flag. "
                "Respect reset options and the distinction between debug.setScore and earning points.",
                "Recheck actual scoring sites: the audited seed changes score separately in checkCollection "
                "and catchDrone; bonus collection adds another earning path. Apply the once-per-game rule "
                "consistently to earned points. freshState already initializes extraLifeAwarded from reset "
                "options, while debugSetScore intentionally does not award a life; preserve those distinct semantics.",
            ]),
            ("speeds-overdrive", "Level speeds and hunter overdrive", [7, 10], [
                "Focus on entity speed selection, the hunter's existing target helper and remaining-collectible "
                "state in js/engine.js; consult js/state.js only for current table/state ownership. "
                "Preserve accepted movement integration, overload and tunnel wrapping.",
                "Read SPEC.md lines 201-212, 269-277 and 308-310 once. Apply level/state speed tables and "
                "overdrive only in their specified conditions; preserve tunnel precedence and the hunter's "
                "scatter-target exception. Exposed speed and actual movement must agree.",
                "Recheck getSpeed and getDroneSpeed before editing: the audited M4 seed already includes "
                "level, frightened, returning and tunnel speed tables. Preserve those working branches. "
                "Overdrive was absent from both speed selection and computeDroneTargets; changing only "
                "computeChaseTarget cannot change the scatter branch. Keep the exception limited to an "
                "active hunter and preserve the tunnel override and non-active state speeds.",
                "For a continued M5 candidate, distinguish the Spark speed helper from the drone speed helper "
                "before editing. An audited continuation incorrectly added collectible-based overdrive to "
                "getSpeed, which moves Spark; section 8.6 applies only to the active hunter. Its drone helper "
                "also multiplied the already selected tunnel speed. Recheck both actual paths: Spark keeps "
                "its own table speed at low collectible counts, and the tunnel speed overrides hunter overdrive. "
                "Use the drone's actual state rather than a guessed global active flag. Preserve the accepted "
                "hunter scatter-target exception and normal outside-tunnel multipliers. Repair this bounded "
                "speed policy and stop for verification before working on schedule or release rules.",
            ]),
            ("schedule-release", "Level schedules and release rules", [8, 9, 11], [
                "Focus on existing mode and dock-release counters in js/engine.js and js/state.js. "
                "Reuse the accepted life-loss/ready transitions and movement; do not rewrite bonus or input code.",
                "Read SPEC.md lines 192-199, 227-231, 279-285 and 293-299 once. "
                "Apply the level's schedule and release thresholds, including final indefinite chase and "
                "post-life-loss playing-tick releases. Preserve overload suspension, debug mode behavior "
                "and independent phase clocks.",
                "Recheck SCATTER_SCHEDULE, resetModeSchedule, advanceModeSchedule and RELEASE_THRESHOLDS: "
                "the audited seed contains only level-1 entries, and a missing release table defaults thresholds "
                "to zero. respawnEntities writes releaseLives and releaseTimes, but releaseIdleDrones did not "
                "read them; comments and initialized fields alone do not implement post-death timing. Connect "
                "that policy to playing ticks after ready, retaining the specified idle-release rule.",
                "For a continued M5 candidate, trace every branch that can release a docked drone on the "
                "same tick. An audited continuation correctly reset phaseEntered on ready-to-playing, but "
                "an unmet post-life deadline fell through to the ordinary collectible threshold, releasing "
                "the scout immediately. Its successful timed release also left the idle timer running, so "
                "the idle rule released a later drone early. Recheck these branches against current evidence: "
                "post-life timing must replace that level's initial collectible-threshold policy, and every "
                "actual release must perform the specified idle-clock reset. Preserve correct playing-tick "
                "clock origin and the legitimate idle-release rule; do not compensate with arbitrary offsets.",
            ]),
            ("next-level", "Preserved score and next-level initialization", [12], [
                "Focus on levelComplete/ready transitions and canonical maze/state initialization in js/engine.js "
                "and js/state.js. Inspect js/dom.js or js/render.js only when the new level's state requires it. "
                "Reuse existing helpers; do not invent an uninitialized saved maze or reset the whole game.",
                "Read SPEC.md lines 164-181 and hook line 119 once; consult only the relevant level-table "
                "rows in 269-299 if their initialization is missing. Preserve earned score/lives and the monotonic "
                "global tick while restoring the maze, entity state, separate phase durations and current-level tables.",
                "Recheck the current source against the failed phase observation. In the audited continuation, "
                "checkCollection performs phase entry: bitsRemaining becomes 0 and phase becomes levelComplete. "
                "The first levelComplete observation has zero completion-delay ticks elapsed; the bonus must "
                "already be absent then. The latest retained release-policy attempt 03 already clears st.bonus "
                "at that entry. If the first snapshot still shows a new Battery with ticksLeft 539 instead of "
                "the earlier surviving bonus at 527, inspect checkBonusSpawn later in the same tick: its audited "
                "guard checks only an existing bonus, without checking phase eligibility. Trace the second "
                "threshold and call order to prevent immediate bonus respawn. Preserve the existing entry "
                "cleanup and normal spawning during playing; a later timer-exit edit cannot fix this observation.",
                "processLevelComplete handles timer exit 120 ticks after phase entry: the level increments and "
                "the next level enters ready for its separate 120 ticks. Recheck step's call order; this timer-exit "
                "path runs before the duplicate levelComplete branch in handlePhaseTransitions. The earlier "
                "partial-exit audit is historical: retained attempt 03 now calls respawnEntities and resetIdleTimer "
                "and resets the bonus flags. Preserve those repairs and verify current behavior before editing. "
                "Check the new level's canonical maze, mode schedule, drone positions and states, initial release "
                "policy, overload state and per-level bonus flags. A new level uses its initial release "
                "thresholds, not the previous level's post-death delays. Reuse existing state helpers without "
                "resetting the whole game: preserve score, lives, extraLifeAwarded and the monotonic global tick, "
                "and preserve both specified phase durations.",
            ]),
        ],
        "M6": [
            ("shell-persistence", "Phase shell, announcements and high score", [1, 7, 8, 9], [
                "Focus on real overlays, phase announcements, high-score storage and new-game controls in "
                "index.html, js/dom.js and the relevant js/engine.js/js/state.js sections. Inspect js/main.js "
                "only for initialization/event wiring; preserve the accepted simulation.",
                "Read SPEC.md lines 184-196, 283-286 and 339-358 once. "
                "The actual DOM, stored high score and state must agree through title, ready, playing and game over. "
                "Use the specified accessible announcements and restart semantics; do not replace the real shell with hook-only behavior.",
                "If game-over continuation remains deferred in the seed, connect it to the existing title/start "
                "flow. Check whether startNewGame restores the complete game or only scalar counters. Preserve "
                "loaded high score and mute preferences through gameplay resets, and update high score from "
                "real scoring paths rather than only debugSetScore. Reuse the existing phase announcements.",
            ]),
            ("pause", "Pause without stopping the global clock", [3], [
                "Focus on pause input/state, the real-time accumulator and pause DOM in js/engine.js, "
                "js/main.js and js/dom.js. Inspect index.html only for the existing pause control. "
                "Preserve accepted title/ready/level clocks and all gameplay behavior when running.",
                "Read SPEC.md lines 31-38, state rows 156-159, lines 184-196 and 350-354 once. "
                "While paused, global tick continues at 60 ticks per second but positions, score and gameplay "
                "timers remain frozen. Resuming must not replay paused wall time or shorten a later phase; "
                "keyboard and on-screen pause state must agree.",
                "If js/main.js still returns while paused, keep its frame timestamp current and continue "
                "global ticks while gameplay stays frozen. Inspect release delays measured from global tick "
                "differences: paused ticks must not count as playing time. Preserve deterministic test-mode "
                "stepping and avoid replaying paused wall time on resume.",
            ]),
            ("input-touch", "Keyboard, touch and visible controls", [2, 11, 15, 16], [
                "Focus on real input handlers and controls in js/dom.js, js/main.js, index.html and css/style.css. "
                "Use the existing js/engine.js input/key interfaces; inspect their bounded definitions only "
                "when the wiring requires it. Do not rewrite movement or simulate successful input in getState.",
                "Read SPEC.md hook lines 141-142 and lines 339-369 once, with each Read limit<=40. "
                "Keyboard, d-pad, swipe, start/continue and pause taps must reach the same real game behavior. "
                "Preserve accessible names, minimum touch sizes, pointer behavior and viewport visibility.",
                "Recheck the seed's missing direction-key cases, its blanket rejection of key events from "
                "focused buttons, and the specified scrolling defaults. Connect keys to existing input "
                "behavior. Check whether the d-pad's hidden attribute overrides its coarse-pointer CSS rule. "
                "Existing click handlers alone do not provide pointerdown direction input or canvas swipes.",
            ]),
            ("audio", "Gesture-safe audio, mute and fallback", [4, 5, 6], [
                "Focus on the existing audio owner, event dispatch and mute control. Start with js/dom.js, "
                "js/main.js and the relevant js/engine.js/js/state.js event/state sections; inspect an existing "
                "audio module only if these reference it. Preserve gameplay without audio support.",
                "Read SPEC.md audio state row 170 and lines 371-376 once. Real effects must update lastSfx "
                "even when muted or unavailable, use user-gesture audio initialization, and preserve the specified "
                "mute storage/control state. No external sound assets or network resources.",
                "If audio remains placeholder state, share mute persistence between keyboard and button "
                "paths and initialize audible output only through a real gesture. Do not turn every recorded "
                "event into sound: debugEatBits records bit/core events but must remain silent. Map bonus "
                "collection to the specified sound name and retain lastSfx updates when muted or unavailable.",
            ]),
            ("presentation", "Responsive canvas, motion and real pixels", [10, 12, 17, 18], [
                "Focus on js/render.js, css/style.css and canvas markup/resize wiring in index.html/js/main.js. "
                "Consult js/state.js only for actual reduced-motion state. Preserve the simulation and render "
                "its real moving entities and consumed collectibles; never draw a special verification scene.",
                "Read SPEC.md lines 41-49, 360-363 and 378-381 once. Preserve canonical colors, real-state "
                "pixel changes, device-pixel-ratio sizing, viewport fit and accessible controls. Reduced motion "
                "suppresses decorative motion without removing informative overload flashing. External verification "
                "captures screenshots; do not fabricate image evidence or claim human visual review.",
                "If initialization still exits before scheduling rendering in test mode, preserve disabled "
                "automatic simulation while ensuring hook-updated state reaches the real canvas. SPEC A7 "
                "allows rendering to continue; only SparkRun.step advances simulation in test mode. Painting "
                "must never advance ticks or gameplay. Do not remove the test-mode clock guard. If resizing "
                "changes only CSS dimensions, update the backing store and drawing scale together for devicePixelRatio.",
            ]),
            ("live-play", "Real desktop and phone play paths", [19, 20], [
                "Use the independent verifier's real keyboard/tap failure evidence to find the specific wiring "
                "issue in js/main.js, js/dom.js or bounded js/engine.js sections. Inspect index.html/css/style.css "
                "only if an actual control cannot be reached. Do not rescan or rewrite the whole game.",
                "Read SPEC.md lines 184-196 and 365-369 once. These playtests drive normal UI and real time, "
                "not state-changing test hooks. Preserve actual start, movement/collection and pause/resume paths, "
                "including the continuously advancing global tick during pause. Machine screenshots and review "
                "remain external evidence; human visual/playability review is not claimed.",
            ]),
            ("quality", "Bounded execution and state invariants", [13, 14], [
                "Use the supplied performance/invariant failure to inspect only the relevant simulation path "
                "in js/engine.js and js/state.js. Inspect js/render.js or js/dom.js only if repeated work there "
                "is implicated. Preserve the complete accepted rules; do not skip simulation ticks or verification paths.",
                "Read SPEC.md lines 91-111 and 383-389 once. Keep deterministic fixed ticks, real walkable "
                "entity positions, consistent collectible counts and tunnel bounds across levels. Repair the "
                "reported defect without removing events, gameplay, state checks or observable rendering to force a pass.",
            ]),
        ],
    }
    return [{"id": f"{stage}-{name}", "title": title, "milestone": stage,
             "criteria": [f"AC-{stage[1:]}.{number}" for number in numbers],
             "instructions": common + instructions}
            for name, title, numbers, instructions in groups[stage]]


def _work_items(stage, guidance_profile="legacy"):
    """Bound the coding assignment, never the independent cumulative verifier."""
    if guidance_profile == "independent-spec-v1":
        return _independent_work_items(stage)
    if stage in ("M4", "M5", "M6"):
        return _later_work_items(stage)
    if stage != "M3":
        return []
    common = [
        "Preserve all earlier passing behavior. Implement real gameplay; never detect tests or fabricate state. "
        "Do not edit SPEC.md, its companion data, or implement later milestones.",
        "The existing js/engine.js owns simulation and debug hooks. Work in that file for this item. "
        "Do not scan HTML, CSS, rendering, DOM, or the real-time main loop; those are outside this item's scope. "
        "No new module or script-loader change is needed. Read js/state.js only if a missing state definition is essential.",
        "If Grep is advertised, locate named functions in js/engine.js with output_mode=content, "
        "-n=true, head_limit=20; otherwise use the known file path and bounded Read calls. "
        "Read only the needed function bodies, with explicit offset and limit <=40. Never read an entire source file. "
        "Once the relevant definitions are known, edit them immediately; do not inventory the rest of the project.",
        "Keep Edit replacement text <=80 lines and about 5000 characters per call. "
        "Finish this one item with a short summary, then stop for independent verification. "
        "You cannot run commands or claim to have executed tests.",
    ]
    groups = [
        ("M3-targets", "Drone target calculations and debug placement", [1, 2, 3, 4, 5], [
            "Only repair target calculations and their connection to the real step function. "
            "Existing symbols are computeDroneTargets, computeChaseTarget, step, updateTiles, debugSetDrone, "
            "debugSetPlayer, debugSetMode and debugSetFlags. The target helpers already exist: inspect and wire them, "
            "rather than replacing the engine. Defer movement, releases, schedule advancement and collisions.",
            "Read SPEC.md (offset=124, limit=7), (offset=156, limit=4), and (offset=201, limit=12) once. "
            "freezeDrones prevents motion and state changes but still computes targets. setDrone tileX/tileY "
            "must update actual centered x/y; setMode changes the mode without reversing. "
            "Targets are real simulation state computed on playing ticks, not invented by getState.",
        ]),
        ("M3-movement", "Drone movement and junction decisions", [6, 7, 10, 11, 17], [
            "Implement active-drone movement and junction decisions using the existing real simulation. "
            "Locate step, computeDroneTargets, movePlayer, isWalkable, tileChar, DIRS, OPP and isInTunnelZone. "
            "Preserve player movement. Do not spend this item implementing dock release or life-loss behavior.",
            "Read SPEC.md lines 71-104 (coordinates/walkability/movement), 214-225 (decisions), "
            "and 245-253 (speeds), each with limit<=40. Decide at tile centers, integrate speed/60 "
            "without overshooting centers, exclude reverse except the defined fallback, use up/left/down/right "
            "tie order and tunnel wrap. freezeDrones still updates targets while preventing movement.",
            "Inspect how moveDrone crosses tile centers before changing direction fallback rules. "
            "Adding speed/60 directly while testing for a center only at the beginning of each tick can "
            "skip centers: increments of 7/60 do not land within a 0.01 center tolerance at every tile. "
            "Changing the dead-end fallback alone cannot fix that wall entry. Consume movement distance "
            "up to the next center, land exactly on it, choose a legal onward direction, then consume the "
            "remaining distance during the SAME tick. Preserve total travel distance; merely clamping at "
            "a center or undoing an entire tick when a wall is reached loses speed. Preserve the accepted "
            "tie order, no-reverse rule and tunnel behavior. Repair active movement; defer frightened "
            "and returning behavior. Keep surrounding function braces intact when replacing a range.",
            "If moveDrone currently sets distToNext = 1.0 on every iteration, that is the concrete "
            "remaining bug: the drone usually starts a tick BETWEEN centers. Calculate distance from "
            "the current fractional coordinate to the next integer coordinate in its direction, "
            "not a constant one tile. For example, from x=13.933333 moving right the next center "
            "is x=14 and the distance is 0.066667; with 7/60 remaining, land at 14 and spend the "
            "remaining 0.05 after choosing a legal direction there. At an exact center the next "
            "center is one tile away. Apply the corresponding directional calculation for left, "
            "up and down. This should be a small repair of the distance calculation, not another "
            "whole-function rewrite that retains the constant-distance error.",
            "Check exact-integer positions in all FOUR directions before returning the patch. "
            "For left/up, coordinate minus floor(coordinate) is WRONG at an integer: it is zero "
            "and the remaining-distance while loop never terminates. The next integer strictly "
            "behind coordinate c is ceil(c)-1, so distance is c-(ceil(c)-1); for right/down use "
            "floor(c)+1-c. At c=10 both directions must give 1; at c=9.066667 moving up the "
            "distance is 0.066667. Each movement iteration must consume positive remaining "
            "distance or exit. A loop with zero moveDist freezes the real browser and fails "
            "earlier accepted checks. Use the actual JavaScript APIs Math.floor and Math.ceil; "
            "bare floor/ceil functions do not exist. Keep this repair narrow and verify these arithmetic cases.",
        ]),
        ("M3-schedule", "Scatter and chase timing", [8, 9], [
            "Implement mode scheduling and active-drone reversal on a mode switch. Locate step, reset, "
            "resetModeSchedule, advanceModeSchedule, SCATTER_SCHEDULE, debugSetMode and phase transitions. "
            "Preserve the accepted global and ready/level-complete clocks.",
            "Read SPEC.md lines 124-129, 227-231 and 255-261. Schedule counts only playing ticks without "
            "overload, restarts on a new level/life, and freezes after debug.setMode until reset. "
            "A forced debug mode does not reverse drones. A scheduled switch emits modeChange and reverses "
            "every active drone exactly once; movement must preserve that reversal during that tick.",
            "Check the complete call chain: having resetModeSchedule and advanceModeSchedule helpers is "
            "insufficient if reset/new-life/new-level and step never call them. Check each table entry "
            "against the supplied specification, including the third scatter interval. Keep the explicit "
            "debug.setMode schedule freeze separate from freezeDrones and from the global tick. "
            "Do not implement a forced debug mode as a newly running countdown or a scheduled reversal.",
            "The observed first four level-one switches already occur at ticks 360, 1680, 2040 and 3360. "
            "SCATTER_SCHEDULE still contains 360 for its third scatter entry, but specification table 8.2 requires "
            "4 seconds, which is 240 ticks. That incorrect table value makes the fifth switch occur at 3720 "
            "instead of 3600. Inspect and correct the actual array data; another rewrite of working schedule "
            "helpers will not repair an unchanged duration. Preserve the already correct first four switches.",
        ]),
        ("M3-release-timing", "First-life release thresholds and idle timing", [12, 13], [
            "Repair only first-life release thresholds and idle counters. Locate RELEASE_THRESHOLDS, step, "
            "reset, checkCollection, debugEatBits and the ready-to-playing transition. Use targeted Grep if "
            "advertised, then bounded Read and small Edit calls. Do not copy or replace the entire engine.",
            "Read SPEC.md lines 192-197, 263-269 and hook line 127 once. Release in scout/pincer/drifter order "
            "using the actual level's thresholds. Real collection and debug.eatBits must feed the same "
            "release/idle counters. Count idle only during playing and restart it on collection, release "
            "and entry into playing after ready. Initialize the corresponding state on reset; freezeDrones "
            "prevents release/state changes. Preserve accepted clocks and active-drone behavior.",
            "Recheck the current call paths: the audited seed had RELEASE_THRESHOLDS but did not consult it, "
            "and updated bits without connecting collection to release/idle timing. Wire the actual paths "
            "rather than adding an unused helper. Stop after these counters and state changes; do not implement "
            "leaving movement or post-life-loss 60/180/300 policy in this item. Those belong to later groups.",
            "If the current engine already has releaseIdleDrones, resetIdleTimer and st.idleTimer, reuse them. "
            "Preserve the repaired collection guard: reset idle only when a bit or core was actually collected, "
            "including debug.eatBits, and on ready-to-playing. The latest 37/41 checkpoint releases pincer and "
            "drifter on the SAME tick. In releaseIdleDrones, the idle-expiry branch resets st.idleTimer but "
            "leaves its local idleTimer at 240, then continues the for-loop. Drifter reads that stale local "
            "value immediately and is released too. Inspect BOTH release branches, not just the threshold "
            "branch. Count idle once per playing tick; an idle-triggered release must end that tick's release "
            "processing, with the shared stored counter reset, so the next docked drone waits another 240 "
            "playing ticks. Preserve threshold release and freezeDrones behavior. This is a small control-flow "
            "repair; do not scan the whole engine again, add per-drone timers, or rewrite working collection.",
            "Use concise executable edits, without planning prose, repetitive comments or placeholder pseudocode. "
            "Finish with a short chat summary for independent verification.",
        ]),
        ("M3-gate-path", "Leaving-drone gate traversal", [14], [
            "Repair only movement of a drone already in the leaving state. Locate step, moveDrone, "
            "getDroneSpeed and the existing position/tile update helpers with a targeted search, then Read "
            "only their relevant ranges and make small Edit calls. Preserve release counters and accepted active movement.",
            "Read SPEC.md lines 71-104 and 183-190 once, each Read limit<=40. A leaving drone moves at "
            "4 tiles/s horizontally to column 13, then up through the gate to (13,10), where it becomes "
            "active heading left. Use actual positions and tile updates; freezeDrones still prevents movement "
            "and state changes. Do not implement release thresholds, idle timing, collisions or post-life-loss policy.",
            "Recheck both call sites: the audited seed's step excluded leaving drones, and moveDrone also "
            "returned immediately for them. A route helper cannot run until those guards admit leaving state. "
            "Reuse the existing speed and movement conventions without rewriting active-drone decisions. "
            "Do not implement the returning/entering lifecycle here; that belongs to M4. Stop after the leaving path.",
            "The last rejected gate candidate used Math.round(x)===13 and Math.round(y)===10 as arrival "
            "tests. That activated the scout at actual y about 10.47; it then moved left between row centres "
            "and entered a wall at tile (8,10). Rounded tile membership is NOT arrival at a coordinate. "
            "Complete each leaving segment using actual positions and bounded 4/60-tile travel per tick: "
            "reach exactly x=13 before turning up, then exactly y=10 before activating left. Clamp only "
            "when that tick's movement reaches the segment endpoint. Update tile coordinates and preserve "
            "the normal centre-to-centre active movement afterwards. Keep leaving direction decisions "
            "separate from normal junction decisions; do not activate at y=10.4 or turn up at x=12.6.",
        ]),
        ("M3-collisions", "Life loss and return to play", [15], [
            "Implement lethal collisions and the shared dying transition used by debug.kill. Locate step, "
            "checkCollisions, killPlayer, debugKill, handlePhaseTransitions, reset and the state constructor. "
            "Do not call the full new-game reset when respawning after life loss.",
            "Read SPEC.md lines 164-175, 233-241 and 192-199. Collision is same tile OR distance<0.6. "
            "An active drone kills only when Spark is not invulnerable; other drone states are not lethal. "
            "Lose one life, emit death, end overload/bonus and enter dying for 90 ticks. Then ready or gameOver. "
            "Preserve score, collected maze and monotonic tick, restore entities and mode/release clocks. "
            "After life loss use 60/180/300 playing-tick releases for the rest of the level.",
            "In the current engine, checkCollisions is not called from step, tests only centre distance, "
            "and killPlayer lacks a guard against repeated deaths in one collision pass. debugKill follows a separate "
            "immediate game-over/full-reset path, while handlePhaseTransitions has no dying branch. "
            "Check this entire chain. Overlapping active drones must cost one life and emit one death event, "
            "and both same-tile contact and near contact across a tile boundary must use the shared transition.",
            "Run contact checks after movement using the updated positions and tile coordinates, even when "
            "freezeDrones prevented drone movement. freezeDrones does not make an overlapping active drone "
            "harmless. Call resetModeSchedule when respawning because it also resets private schedule state. "
            "There is no exported S.START_ENTITIES: canonical spawn values are local to state.js. Restore "
            "entities without replacing the existing maze, score or global tick. The post-life-loss release "
            "clock is elapsed playing time since resumption, separate from the idle counter that collection "
            "and release reset. Keep these changes bounded to collision, dying, respawn and their release state.",
        ]),
        ("M3-last-life", "Dying before last-life game over", [16], [
            "Repair only last-life timing. The latest 40/41 checkpoint already passes real collisions, "
            "respawn, gate movement and every earlier criterion. Preserve that implementation.",
            "Locate killPlayer, debugKill and handlePhaseTransitions with one targeted Grep, then read "
            "only those small functions. Read SPEC.md lines 164-175 and 233-241 once if needed. Both "
            "killPlayer and debugKill currently assign dying but immediately override it with gameOver "
            "inside an if (st.lives <= 0) block. The existing dying branch in handlePhaseTransitions "
            "already handles the delayed game-over decision. Remove the premature transition from death "
            "entry; every life loss, including the last, spends 90 ticks in dying first. Route debugKill "
            "through the shared death entry while preserving its HUD update and returned state. Avoid "
            "double life loss or duplicate death events. Do not rewrite respawn, movement, release, state "
            "construction or the working delayed-transition handler. Make the small edit and stop for verification.",
        ]),
    ]
    return [{"id": name, "title": title, "milestone": stage,
             "criteria": [f"AC-3.{number}" for number in numbers],
             "instructions": common + instructions}
            for name, title, numbers, instructions in groups]


def _independent_work_items(stage):
    """Retain the task partition without importing another implementation's findings."""
    common = [
        "Preserve all earlier passing behavior and work only on the selected criteria. Implement the real game; "
        "never detect tests, fabricate state or change SPEC.md and its companion data.",
        "Locate this behavior in the current implementation using index.html script references and targeted searches "
        "under js/. Inspect only the relevant definitions and state dependencies with bounded Read calls "
        "(explicit offset and limit <=40). Do not assume internal filenames, helper names or an existing bug.",
        "Use the selected criteria to find relevant SPEC.md sections with targeted file tools. Read only missing "
        "ranges, once. Public hooks, state and behavior must follow that contract; preserve the implementation's "
        "working architecture rather than importing another project's helper layout.",
        "Use actual current-run verifier diagnostics to compare expected and observed behavior. Trace the relevant "
        "state changes before choosing a focused edit; a diagnostic describes an observation, not an instruction "
        "to rearrange calls. Recheck any proposed cause against the current source.",
        "Keep each Write or Edit payload <=80 lines and about 5000 characters. Finish this item with a short "
        "summary, then stop for independent verification. You cannot run commands or claim test execution. "
        "Every cumulative criterion, learning and image gate remains required.",
    ]
    items = []
    for item in _work_items(stage):
        instructions = common + [f"Focus on {item['title']}. Defer other work items and later milestones."]
        if item["id"] in ("M3-movement", "M4-frightened-movement", "M5-bonus"):
            instructions.append(
                "For observed movement or collection failures, compare consecutive ticks, actual displacement, "
                "chosen direction and the row/column indices used by maze lookups. Distinguish continuous positions "
                "from integer maze cells on both axes. Preserve valid travel distance and require progress in any "
                "movement loop; do not substitute counter changes for real movement or collection.")
        if stage == "M5":
            instructions.append(
                "For table-driven behavior, check every specified interval and its boundary values. Compare actual "
                "movement, clocks and state with the reported values; preserve behavior already passing verification.")
        items.append({**item, "instructions": instructions})
    return items


def prepare_stage(stage, out, previous_run=None, *, fixture_root=FIXTURE_ROOT, guidance_profile="legacy", prompt_aids=False,
                  previous_debt=None):
    _require(stage in STAGES, "Stage must be M1 through M6")
    _require(guidance_profile in ("legacy", "independent-spec-v1"), "Unsupported guidance profile")
    fixture_root, out = Path(fixture_root).resolve(), Path(out).absolute()
    _require(not out.exists() and not out.is_symlink(), "Output must be a new directory")
    out = out.resolve()
    _require(not out.is_relative_to(fixture_root), "Output must be outside the source fixture")
    _require((stage == "M1") == (previous_run is None),
             "M1 takes no previous run; later stages require --previous-run")
    source, metadata = validate_stage(fixture_root, stage)
    _plain_tree(fixture_root / "acceptance")
    config = _json(fixture_root / "threeloop.json")
    product, previous = None, None
    if previous_run is not None:
        prior = Path(previous_run).resolve()
        _require(not out.is_relative_to(prior), "Output must be outside the previous run")
        product, previous = verify_previous(prior, STAGES[STAGES.index(stage) - 1], previous_debt)
    prefix = list(STAGES[:STAGES.index(stage) + 1])
    config.update(project=f"spark-run-2d-{stage}", spec="spec/SPEC.md", spec_extra=["spec/maze.txt"], seed="seed")
    config["_note"] = f"Independent cumulative stage {stage}; next-stage preparation requires explicit selection and prior acceptance."
    config["verify"].update(tests="acceptance", command=["node", "{tests}/run.mjs", "--game", "{workspace}",
        "--out", "{report}", "--evidence", "{artifacts}/browser", "--milestones", ",".join(prefix)])
    # Optional prompt aids (off by default, so 2.12 configurations and digests are unchanged). Each stage's cumulative
    # specification is at most about 38 KB, so it can be supplied in the prompt together with a generated workspace map;
    # otherwise fresh conversations spend most turns and context reading them.
    embedded = prompt_aids and (source / "spec" / "SPEC.md").stat().st_size <= 40_000
    if prompt_aids:
        config["agent"]["embed_spec"] = embedded
        config["agent"]["workspace_map"] = True
    config["agent"]["rules"] = (_rules(stage, guidance_profile, embedded, prompt_aids) if prompt_aids
                                else _rules(stage, guidance_profile))
    config["agent"]["work_items"] = _work_items(stage, guidance_profile)
    config["memory"]["instructions"] = (
        f"Keep concise troubleshooting lessons from repairs actually observed in the current {stage} attempt. "
        "Describe the state or code to inspect and the follow-up check that exposed or confirmed the repair. "
        "Do not repeat unchanged gameplay rules or turn one implementation choice into a new requirement. "
        "The focused specification is authoritative. Do not invent later-stage features or evidence of visual approval."
    )
    out.parent.mkdir(parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{out.name}-", dir=out.parent))
    try:
        shutil.copytree(source / "spec", staging / "spec")
        shutil.copytree(fixture_root / "acceptance", staging / "acceptance")
        if product is None:
            (staging / "seed").mkdir()
            (staging / "seed" / "README.md").write_text(
                "# Spark Run M1\n\nDocumentation-only seed. Implement the focused foundation contract in SPEC.md.\n",
                encoding="utf-8")
        else:
            shutil.copytree(product, staging / "seed")
            actual = (browser_tree_hash(staging / "seed") if previous["integrity_source"].startswith("browser/")
                      else engine_tree_hash(staging / "seed"))
            _require(actual == previous["product_sha256"], "Product changed while preparing the seed")
        _write_json(staging / "threeloop.json", config)
        manifest = {"schema_version": 1, "stage": stage, "milestones": prefix,
                    "expected_tests": len(expected_criteria(stage)), "source_stage": metadata,
                    "previous_product": previous, "prior_memory_imported": False,
                    "spec_sha256": _sha(staging / "spec" / "SPEC.md"),
                    "maze_sha256": _sha(staging / "spec" / "maze.txt"),
                    "acceptance_sha256": engine_tree_hash(staging / "acceptance"),
                    "seed_sha256": engine_tree_hash(staging / "seed"),
                    "config_sha256": _sha(staging / "threeloop.json")}
        if guidance_profile != "legacy":
            manifest["guidance_profile"] = guidance_profile
        _require(manifest["spec_sha256"] == metadata["spec_sha256"]
                 and manifest["maze_sha256"] == metadata["maze_sha256"], "Stage source changed during preparation")
        _write_json(staging / "preparation.json", manifest)
        _require(not out.exists(), "Output appeared during preparation")
        staging.rename(out)
    finally:
        if staging.exists():
            shutil.rmtree(staging)
    return {"project": str(out), "config": str(out / "threeloop.json"), **manifest}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage", required=True, choices=STAGES)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--previous-run", type=Path)
    args = parser.parse_args(argv)
    try:
        result = prepare_stage(args.stage, args.out, args.previous_run)
    except (PreparationError, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps({key: result[key] for key in ("project", "config", "stage", "expected_tests")},
                     ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
