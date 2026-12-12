import hashlib
import importlib.util
import json
import re
from pathlib import Path

import pytest

from llmstack.three_loop.reference import prompts, spec
from llmstack.three_loop.reference.config import load
from llmstack.three_loop.reference.util import tree_hash


FIXTURE = Path(__file__).resolve().parents[2] / "examples/three-loop/spark-run-2d"
loader = importlib.util.spec_from_file_location("spark_prepare_stage", FIXTURE / "prepare_stage.py")
prepare = importlib.util.module_from_spec(loader)
loader.loader.exec_module(prepare)


def write_json(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value), encoding="utf-8")


def passing_report(stage):
    criteria = prepare.expected_criteria(stage)
    return {
        "results": [{"id": name, "milestone": milestone, "pass": True, "status": "pass"}
                    for name, milestone in criteria.items()],
        "scope": list(prepare.STAGES[:prepare.STAGES.index(stage) + 1]),
        "summary": {"passed": len(criteria), "total": len(criteria), "unmapped": 0},
    }


def prior_run(tmp_path, stage="M1", browser=True):
    root = tmp_path / "prior"
    product = root / "product"
    product.mkdir(parents=True)
    (product / "index.html").write_text('<script src="js/main.js" defer></script>', encoding="utf-8")
    (product / "js").mkdir()
    (product / "js/main.js").write_text("window.SparkRun = {};", encoding="utf-8")
    (product / "SPEC.md").write_text("Previous immutable contract", encoding="utf-8")
    steps = {m: {"status": "accepted", "active_attempt": None}
             for m in prepare.STAGES[:prepare.STAGES.index(stage) + 1]}
    report = passing_report(stage)
    summary = {"status": "completed", "milestones": steps,
               "frozen": {"spec": "spec-hash", "tests": "tests-hash", "config": "config-hash"},
               "final_verification": report}
    write_json(root / "summary.json", summary)
    if browser:
        write_json(root / "browser/report.json", {
            **report, "workspace_sha256": prepare.browser_tree_hash(product), "automatic_acceptance": True,
        })
    else:
        write_json(root / "state.json", {
            "status": "completed", "steps": steps, "frozen": summary["frozen"],
            "workspace_sha": tree_hash(product),
        })
    (root / "workspace").mkdir()
    (root / "workspace/UNACCEPTED.txt").write_text("Must never be used", encoding="utf-8")
    return root


@pytest.mark.parametrize("stage,total", list(zip(prepare.STAGES, [12, 24, 41, 52, 64, 84])))
def test_real_stage_spec_parses_exact_cumulative_matrix(stage, total):
    source, metadata = prepare.validate_stage(FIXTURE, stage)
    cfg = load(FIXTURE / "threeloop.json")
    milestones = spec.parse((source / "spec/SPEC.md").read_text(encoding="utf-8"),
                            cfg["milestones"]["heading"], cfg["milestones"]["criterion"])
    assert [m.id for m in milestones] == metadata["milestones"]
    assert sum(len(m.criteria) for m in milestones) == total


def test_m1_is_documentation_only_independent_project_with_fixed_verifier_scope(tmp_path):
    out = tmp_path / "m1"
    before = tree_hash(FIXTURE)
    result = prepare.prepare_stage("M1", out)
    cfg = load(out / "threeloop.json")

    assert [p.name for p in cfg.seed.iterdir()] == ["README.md"]
    assert not (cfg.seed / "index.html").exists()
    assert cfg["verify"]["command"][-2:] == ["--milestones", "M1"]
    assert "{milestones}" not in " ".join(cfg["verify"]["command"])
    assert [m.id for m in spec.load(cfg)] == ["M1"]
    rules = "\n".join(cfg["agent"]["rules"])
    assert "80 lines" in rules and "5000 characters" in rules
    assert "Read the focused SPEC.md once" in rules and "Do not implement or lay groundwork" in rules
    assert "M2:" not in rules and "200 lines" not in rules
    assert cfg["agent"]["model"] == "managed-local"
    assert cfg["agent"]["tools"] == "Read,Write,Edit,Glob"
    assert cfg["agent"]["allowed_bash"] == []
    assert tree_hash(out / "acceptance") == tree_hash(FIXTURE / "acceptance")
    assert result["previous_product"] is None and result["prior_memory_imported"] is False
    assert result["seed_sha256"] == tree_hash(cfg.seed)
    assert tree_hash(FIXTURE) == before


@pytest.mark.parametrize("stage", prepare.STAGES[1:])
def test_later_stage_uses_only_verified_product_and_exact_cumulative_scope(tmp_path, stage):
    previous = prepare.STAGES[prepare.STAGES.index(stage) - 1]
    prior = prior_run(tmp_path, previous)
    product_hash = tree_hash(prior / "product")
    out = tmp_path / stage

    result = prepare.prepare_stage(stage, out, prior)
    cfg = load(out / "threeloop.json")

    assert tree_hash(cfg.seed) == product_hash
    assert not (cfg.seed / "UNACCEPTED.txt").exists()
    assert (cfg.seed / "SPEC.md").read_text() == "Previous immutable contract"
    assert (out / "spec/SPEC.md").read_text() != "Previous immutable contract"
    assert cfg["verify"]["command"][-1] == ",".join(result["milestones"])
    assert result["previous_product"]["integrity_source"] == "browser/report.json:workspace_sha256"
    assert result["prior_memory_imported"] is False


def test_m3_work_items_cover_current_criteria_without_splitting_acceptance(tmp_path):
    prior = prior_run(tmp_path, "M2")
    out = tmp_path / "M3"
    prepare.prepare_stage("M3", out, prior)
    cfg = load(out / "threeloop.json")
    items = cfg["agent"]["work_items"]
    assert [item["id"] for item in items] == [
        "M3-targets", "M3-movement", "M3-schedule", "M3-release-timing", "M3-gate-path", "M3-collisions", "M3-last-life"]
    assert len({item["id"] for item in items}) == len(items)
    criteria = [criterion for item in items for criterion in item["criteria"]]
    assert len(criteria) == len(set(criteria)) == 17
    assert set(criteria) == {f"AC-3.{i}" for i in range(1, 18)}
    assert {item["milestone"] for item in items} == {"M3"}
    assert cfg["verify"]["command"][-2:] == ["--milestones", "M1,M2,M3"]
    assert sum(len(m.criteria) for m in spec.load(cfg)) == 41
    assert cfg["memory"]["enabled"] is True
    assert tree_hash(out / "acceptance") == tree_hash(FIXTURE / "acceptance")


@pytest.mark.parametrize("failed,selected,visible", [
    ([14, 15, 13, 12], "M3-release-timing", [12, 13]),
    ([16, 14, 15], "M3-gate-path", [14]),
    ([16, 15], "M3-collisions", [15]),
    ([16], "M3-last-life", [16]),
])
def test_m3_repairs_advance_from_release_timing_to_gate_then_collisions_without_changing_acceptance(
        tmp_path, failed, selected, visible):
    prior = prior_run(tmp_path, "M2")
    out = tmp_path / "M3"
    prepared = prepare.prepare_stage("M3", out, prior)
    cfg = load(out / "threeloop.json")
    feedback = [{"id": f"AC-3.{number}", "milestone": "M3", "message": f"failure for {number}"}
                for number in failed]
    prompt = prompts.build(cfg, spec.load(cfg)[-1], prepared["milestones"], "repair", feedback,
                           prepared["expected_tests"], [], None)

    assert f"Bounded work item: {selected}" in prompt
    assert "all 41 cumulative checks" in prompt and "not an accepted milestone" in prompt
    for number in range(1, 18):
        assert (f"**AC-3.{number}**" in prompt) == (number in visible)
    for number in failed:
        assert (f"failure for {number}" in prompt) == (number in visible)
    assert cfg["verify"]["command"][-2:] == ["--milestones", "M1,M2,M3"]
    assert cfg["budget"] == load(FIXTURE / "threeloop.json")["budget"]
    assert cfg["memory"]["enabled"] is True and cfg["memory"]["spec_check"] is True


@pytest.mark.parametrize("stage,current,total", [("M4", 11, 52), ("M5", 12, 64), ("M6", 20, 84)])
def test_later_work_items_partition_only_current_criteria_keep_full_gate_and_budgets(tmp_path, stage, current, total):
    prior = prior_run(tmp_path, prepare.STAGES[prepare.STAGES.index(stage) - 1])
    out = tmp_path / stage
    prepared = prepare.prepare_stage(stage, out, prior)
    cfg = load(out / "threeloop.json")
    original = load(FIXTURE / "threeloop.json")
    items = cfg["agent"]["work_items"]
    criteria = [criterion for item in items for criterion in item["criteria"]]
    expected = {key for key, value in prepare.expected_criteria(stage).items() if value == stage}

    assert len(criteria) == len(set(criteria)) == current
    assert set(criteria) == expected
    assert len({item["id"] for item in items}) == len(items)
    assert {item["milestone"] for item in items} == {stage}
    assert cfg["verify"]["command"][-2:] == ["--milestones", ",".join(prepared["milestones"])]
    assert prepared["expected_tests"] == total == sum(len(m.criteria) for m in spec.load(cfg))
    assert tree_hash(out / "acceptance") == tree_hash(FIXTURE / "acceptance")
    assert cfg["budget"] == original["budget"] and cfg["progress"] == original["progress"]
    assert cfg["memory"]["enabled"] is True and cfg["memory"]["spec_check"] is True
    assert cfg["agent"]["model"] == original["agent"]["model"]
    assert cfg["agent"]["tools"] == original["agent"]["tools"]
    assert cfg["agent"]["per_call_timeout_s"] == original["agent"]["per_call_timeout_s"]

    milestone = spec.load(cfg)[-1]
    for item in items:
        feedback = [{"id": item["criteria"][0], "milestone": stage, "message": "actual failure"}]
        prompt = prompts.build(cfg, milestone, prepared["milestones"], "repair", feedback, total, [], None)
        assert f"Bounded work item: {item['id']}" in prompt
        assert f"all {total} cumulative checks" in prompt
        assert "not an accepted milestone" in prompt
        for criterion in expected:
            assert (f"**{criterion}**" in prompt) == (criterion in item["criteria"])


def test_m5_bonus_repair_prompt_inspects_consecutive_tick_indices_and_table_boundaries(tmp_path):
    prior = prior_run(tmp_path, "M4")
    out = tmp_path / "M5"
    prepared = prepare.prepare_stage("M5", out, prior)
    cfg = load(out / "threeloop.json")
    feedback = [
        {"id": "AC-5.2", "milestone": "M5", "message": "real collection count did not advance"},
        {"id": "AC-5.5", "milestone": "M5", "message": "bonus table mismatch"},
    ]
    prompt = prompts.build(cfg, spec.load(cfg)[-1], prepared["milestones"], "repair", feedback, 64, [], None)
    assert "Bounded work item: M5-bonus" in prompt
    assert "observed consecutive ticks" in prompt
    assert "actual row and column indices used in maze lookups on each tick" in prompt
    assert "continuous positions from integer maze cells on both axes" in prompt
    assert "tileChar directly indexes maze rows" in prompt
    assert "repair movement without manipulating collectible counters" in prompt
    assert "in that order" not in prompt
    assert "every interval in the specification, including values on each boundary" in prompt
    assert "all 64 cumulative checks" in prompt
    assert cfg["verify"]["command"][-2:] == ["--milestones", "M1,M2,M3,M4,M5"]
    assert prepared["expected_tests"] == 64
    assert tree_hash(out / "acceptance") == tree_hash(FIXTURE / "acceptance")



@pytest.mark.parametrize("guidance_profile", ["legacy", "independent-spec-v1"])
def test_m5_next_level_prompt_distinguishes_entry_from_exit_without_leaking_seed_guidance(tmp_path, guidance_profile):
    prior = prior_run(tmp_path, "M4")
    out = tmp_path / "M5"
    prepared = prepare.prepare_stage("M5", out, prior, guidance_profile=guidance_profile)
    cfg = load(out / "threeloop.json")
    message = "first levelComplete observation: tick=14, phaseAge=0, bitsRemaining=0, bonus=Battery, bonus.ticksLeft=539"
    feedback = [{"id": "AC-5.12", "milestone": "M5", "message": message}]
    prompt = prompts.build(cfg, spec.load(cfg)[-1], prepared["milestones"], "repair", feedback, 64, [], None)
    assert "Bounded work item: M5-next-level" in prompt
    assert message in prompt
    assert "all 64 cumulative checks" in prompt
    assert prepared["expected_tests"] == 64
    assert cfg["verify"]["command"][-2:] == ["--milestones", "M1,M2,M3,M4,M5"]
    assert tree_hash(out / "acceptance") == tree_hash(FIXTURE / "acceptance")
    assert "processLevelComplete is the active transition" not in prompt
    if guidance_profile == "legacy":
        entry = "checkCollection performs phase entry: bitsRemaining becomes 0"
        exit_ = "processLevelComplete handles timer exit 120 ticks after phase entry"
        assert prompt.index(entry) < prompt.index(exit_)
        assert "zero completion-delay ticks elapsed" in prompt
        assert "bonus must already be absent then" in prompt
        assert "prevent immediate bonus respawn" in prompt
        assert "attempt 03 already clears st.bonus at that entry" in prompt
        assert "ticksLeft 539 instead of the earlier surviving bonus at 527" in prompt
        assert "guard checks only an existing bonus, without checking phase eligibility" in prompt
        assert "partial-exit audit is historical" in prompt
        assert "attempt 03 now calls respawnEntities and resetIdleTimer" in prompt
        assert "Preserve those repairs and verify current behavior before editing" in prompt
        assert "The audited exit restored only maze/player" not in prompt
        for requirement in ("mode schedule", "drone positions and states", "initial release policy",
                            "overload state", "per-level bonus flags",
                            "preserve score, lives, extraLifeAwarded and the monotonic global tick"):
            assert requirement in prompt
    else:
        assert "actual current-run verifier diagnostics" in prompt
        for seed_detail in ("checkCollection", "checkBonusSpawn", "processLevelComplete",
                            "handlePhaseTransitions", "audited continuation"):
            assert seed_detail not in prompt

@pytest.mark.parametrize("stage", ["M3", "M4", "M5", "M6"])
def test_later_work_items_preserve_earlier_regression_priority(tmp_path, stage):
    prior = prior_run(tmp_path, prepare.STAGES[prepare.STAGES.index(stage) - 1])
    out = tmp_path / stage
    prepared = prepare.prepare_stage(stage, out, prior)
    cfg = load(out / "threeloop.json")
    feedback = [{"id": f"AC-{stage[1:]}.1", "milestone": stage, "message": "current failure"},
                {"id": "AC-1.7", "milestone": "M1", "message": "earlier clock regressed"}]
    prompt = prompts.build(cfg, spec.load(cfg)[-1], prepared["milestones"], "repair", feedback,
                           prepared["expected_tests"], [], None)
    assert "Bounded work item:" not in prompt
    assert "Bounded regression repair: AC-1.7 (M1)" in prompt
    assert "earlier clock regressed" in prompt and "current failure" not in prompt
    assert f"all {prepared['expected_tests']} cumulative checks" in prompt


@pytest.mark.parametrize("stage", ["M4", "M5", "M6"])
def test_later_reading_ranges_are_small_and_within_their_physical_spec(stage):
    lines = (FIXTURE / "stages" / stage / "spec/SPEC.md").read_text(encoding="utf-8").splitlines()
    for item in prepare._work_items(stage):
        instructions = "\n".join(item["instructions"])
        ranges = re.findall(r"(?<!\w)(\d+)-(\d+)(?!\w)", instructions)
        assert ranges, item["id"]
        for start, end in ranges:
            assert 1 <= int(start) <= int(end) <= len(lines)
            assert int(end) - int(start) + 1 <= 40
        assert "If Grep is advertised" in instructions
        assert "head_limit=20" in instructions and "limit<=40" in instructions
        assert "<=80 lines" in instructions and "5000 characters" in instructions
        assert "Work in that file for this item" not in instructions
        assert "Do not scan HTML, CSS" not in instructions


@pytest.mark.parametrize("stage,start,end,required", [
    ("M4", 243, 248, "Eating a core"),
    ("M4", 214, 225, "seeded generator"),
    ("M4", 183, 190, "entering"),
    ("M5", 250, 255, "540 ticks"),
    ("M5", 257, 265, "10,000"),
    ("M5", 308, 310, "Overdrive"),
    ("M6", 184, 196, "Nothing changes except `tick`"),
    ("M6", 339, 369, "#start-classic"),
    ("M6", 371, 376, "audio.lastSfx"),
    ("M6", 378, 381, "Overload flashing remains"),
])
def test_reading_guidance_points_to_authoritative_rules(stage, start, end, required):
    lines = (FIXTURE / "stages" / stage / "spec/SPEC.md").read_text(encoding="utf-8").splitlines()
    assert required in "\n".join(lines[start - 1:end])


def test_m6_groups_include_real_ui_audio_rendering_and_clock_dependencies():
    items = {item["id"]: item for item in prepare._work_items("M6")}
    instructions = {name: "\n".join(item["instructions"]) for name, item in items.items()}
    assert "js/main.js" in instructions["M6-pause"] and "js/dom.js" in instructions["M6-pause"]
    assert "global tick continues at 60 ticks per second" in instructions["M6-pause"]
    assert "timers remain frozen" in instructions["M6-pause"]
    assert "index.html" in instructions["M6-input-touch"] and "css/style.css" in instructions["M6-input-touch"]
    assert "js/render.js" in instructions["M6-presentation"]
    assert "without removing informative overload flashing" in instructions["M6-presentation"]
    assert "even when muted or unavailable" in instructions["M6-audio"]
    assert "not state-changing test hooks" in instructions["M6-live-play"]
    assert "human visual/playability review is not claimed" in instructions["M6-live-play"]


@pytest.mark.parametrize("stage", ["M1", "M2"])
def test_earlier_stage_prompt_defaults_stay_without_work_items(stage):
    assert prepare._work_items(stage) == []


@pytest.mark.parametrize("mutation", ["incomplete", "unaccepted", "extra_milestone", "missing_row",
                                    "duplicate_row", "failed_row", "wrong_milestone", "missing_product",
                                    "modified_product", "missing_hash", "invalid_browser_json", "symlink"])
def test_previous_run_must_prove_acceptance_and_exact_product_integrity(tmp_path, mutation):
    prior = prior_run(tmp_path)
    summary_path = prior / "summary.json"
    summary = json.loads(summary_path.read_text())
    if mutation == "incomplete":
        summary["status"] = "escalated"
    elif mutation == "unaccepted":
        summary["milestones"]["M1"]["status"] = "running"
    elif mutation == "extra_milestone":
        summary["milestones"]["M2"] = {"status": "accepted"}
    elif mutation == "missing_row":
        summary["final_verification"]["results"].pop()
    elif mutation == "duplicate_row":
        summary["final_verification"]["results"][-1] = summary["final_verification"]["results"][0]
    elif mutation == "failed_row":
        summary["final_verification"]["results"][0]["pass"] = False
    elif mutation == "wrong_milestone":
        summary["final_verification"]["results"][0]["milestone"] = "M2"
    elif mutation == "missing_product":
        (prior / "product").rename(prior / "failed_snapshot")
    elif mutation == "modified_product":
        (prior / "product/js/main.js").write_text("changed")
    elif mutation == "missing_hash":
        evidence = json.loads((prior / "browser/report.json").read_text())
        evidence.pop("workspace_sha256")
        write_json(prior / "browser/report.json", evidence)
    elif mutation == "invalid_browser_json":
        (prior / "browser/report.json").write_text("{invalid")
    elif mutation == "symlink":
        (prior / "product/linked.js").symlink_to(prior / "workspace/UNACCEPTED.txt")
    write_json(summary_path, summary)

    out = tmp_path / "new-project"
    with pytest.raises(prepare.PreparationError):
        prepare.prepare_stage("M2", out, prior)
    assert not out.exists()


def test_engine_hash_fallback_requires_completed_matching_state(tmp_path):
    prior = prior_run(tmp_path, browser=False)
    product, evidence = prepare.verify_previous(prior, "M1")
    assert evidence["integrity_source"] == "state.json:workspace_sha"
    assert evidence["product_sha256"] == tree_hash(product) == prepare.engine_tree_hash(product)
    state = json.loads((prior / "state.json").read_text())
    state["frozen"]["spec"] = "different-spec"
    write_json(prior / "state.json", state)
    with pytest.raises(prepare.PreparationError, match="does not match"):
        prepare.verify_previous(prior, "M1")


@pytest.mark.parametrize("flag", ["workspace_changed", "workspace_changed_during_verification"])
def test_browser_mutation_flag_rejects_even_contradictory_all_pass_rows(tmp_path, flag):
    prior = prior_run(tmp_path)
    evidence_path = prior / "browser/report.json"
    evidence = json.loads(evidence_path.read_text())
    evidence[flag] = True
    write_json(evidence_path, evidence)
    with pytest.raises(prepare.PreparationError, match="does not establish acceptance"):
        prepare.prepare_stage("M2", tmp_path / "m2", prior)


def test_browser_digest_matches_explicit_dfs_order_and_bytes(tmp_path):
    (tmp_path / "a").mkdir()
    (tmp_path / "a/z.js").write_bytes(b"z")
    (tmp_path / "a.js").write_bytes(b"a")
    (tmp_path / "node_modules").mkdir()
    (tmp_path / "node_modules/ignore.js").write_bytes(b"ignored")
    assert prepare.browser_tree_hash(tmp_path) == hashlib.sha256(b"a/z.jsza.jsa").hexdigest()


def test_output_and_previous_stage_rules_prevent_reuse_or_accidental_advance(tmp_path):
    existing = tmp_path / "existing"
    existing.mkdir()
    with pytest.raises(prepare.PreparationError, match="new directory"):
        prepare.prepare_stage("M1", existing)
    with pytest.raises(prepare.PreparationError, match="require --previous-run"):
        prepare.prepare_stage("M2", tmp_path / "missing")
    prior = prior_run(tmp_path)
    with pytest.raises(prepare.PreparationError, match="M1 takes no previous run"):
        prepare.prepare_stage("M1", tmp_path / "m1", prior)
    with pytest.raises(prepare.PreparationError, match="outside the previous run"):
        prepare.prepare_stage("M2", prior / "new", prior)


def test_stage_manifest_hash_mismatch_is_rejected_before_output(tmp_path):
    fixture = tmp_path / "fixture"
    source = fixture / "stages/M1/spec"
    source.mkdir(parents=True)
    (source / "SPEC.md").write_text("modified")
    (source / "maze.txt").write_text("maze")
    metadata = json.loads((FIXTURE / "stages/M1/stage.json").read_text())
    write_json(source.parent / "stage.json", metadata)
    with pytest.raises(prepare.PreparationError, match="differs from its manifest"):
        prepare.prepare_stage("M1", tmp_path / "out", fixture_root=fixture)
    assert not (tmp_path / "out").exists()


# Captured before adding the independent profile. Default/Qwen3 guidance must
# remain byte-equivalent, including the latest source-grounded M5 diagnostics.
LEGACY_GUIDANCE_SHA256 = {
    "M1": "2634a26fc379e05b6a19e7b63065be849852ec79ca4b111d462bcc06182ce651",
    "M2": "7b42c687c128893362a94caa08b0fd199fdfeeea84fdcca5689abd4b1345f3d1",
    "M3": "1c5741065280c867c5f5603f50d7780eeff580c06cb139de5086e10e2494eb6f",
    "M4": "d557eddac7a2ee7d87ba477e5cb99b7a0a805edf6153a2125469e129c79a2614",
    # Intentional M5 refresh: preserve attempt-03 entry/exit repairs and diagnose same-tick bonus respawn.
    "M5": "44641bdf48e3840e0fd4b3a4c24de3d33be5eda23e11781f76202ed4641cea2e",
    # Intentional M6 refresh: prioritize the audited clock regression before unrelated fallback work.
    "M6": "a4b6c1ef87da51f85f2bbf8037be9662a2d9365c2131bcb9cbc87b9bce3ee631",
}


@pytest.mark.parametrize("stage", prepare.STAGES)
def test_independent_profile_preserves_partition_contract_and_default_guidance(tmp_path, stage):
    prior = None if stage == "M1" else prior_run(tmp_path, prepare.STAGES[prepare.STAGES.index(stage) - 1])
    legacy_dir, independent_dir = tmp_path / "legacy", tmp_path / "independent"
    legacy = prepare.prepare_stage(stage, legacy_dir, prior)
    independent = prepare.prepare_stage(stage, independent_dir, prior, guidance_profile="independent-spec-v1")
    legacy_cfg = json.loads((legacy_dir / "threeloop.json").read_text())
    independent_cfg = json.loads((independent_dir / "threeloop.json").read_text())
    legacy_guidance = {key: legacy_cfg["agent"][key] for key in ("rules", "work_items")}
    assert hashlib.sha256(json.dumps(legacy_guidance, sort_keys=True, ensure_ascii=False).encode()).hexdigest() == LEGACY_GUIDANCE_SHA256[stage]
    assert prepare._rules(stage, "legacy") == legacy_cfg["agent"]["rules"]
    assert prepare._work_items(stage, "legacy") == legacy_cfg["agent"]["work_items"]
    assert "guidance_profile" not in legacy
    assert independent["guidance_profile"] == "independent-spec-v1"
    assert json.loads((independent_dir / "preparation.json").read_text())["guidance_profile"] == "independent-spec-v1"

    metadata = lambda items: [{key: value for key, value in item.items() if key != "instructions"} for item in items]
    assert metadata(independent_cfg["agent"]["work_items"]) == metadata(legacy_cfg["agent"]["work_items"])
    for key in ("rules", "work_items"):
        independent_cfg["agent"][key] = legacy_cfg["agent"][key]
    assert independent_cfg == legacy_cfg, "only executor guidance may differ"
    for key in ("spec_sha256", "maze_sha256", "acceptance_sha256", "seed_sha256",
                "expected_tests", "milestones", "previous_product", "prior_memory_imported"):
        assert independent[key] == legacy[key], key
    assert tree_hash(independent_dir / "acceptance") == tree_hash(legacy_dir / "acceptance")

    cfg = load(independent_dir / "threeloop.json")
    text = "\n".join(cfg["agent"]["rules"] + [
        instruction for item in cfg["agent"]["work_items"] for instruction in item["instructions"]
    ])
    for foreign_claim in ("audited", "old step", "tileChar", "computeDroneTargets", "moveDrone",
                          "processLevelComplete", "handlePhaseTransitions", "checkCollection", "checkBonusSpawn",
                          "S.MAZE", "countCollectibles",
                          "js/engine.js", "js/state.js", "js/render.js", "js/dom.js", "js/main.js"):
        assert foreign_claim not in text
    assert "index.html script references" in text
    assert "internal filenames, helper names" in text
    assert "current-run" in text
    assert "4096 tokens" in text


@pytest.mark.parametrize("stage", prepare.STAGES)
def test_independent_profile_delivers_actual_feedback_without_imported_diagnosis(tmp_path, stage):
    prior = None if stage == "M1" else prior_run(tmp_path, prepare.STAGES[prepare.STAGES.index(stage) - 1])
    out = tmp_path / "independent"
    prepared = prepare.prepare_stage(stage, out, prior, guidance_profile="independent-spec-v1")
    cfg = load(out / "threeloop.json")
    milestone = spec.load(cfg)[-1]
    items = cfg["agent"]["work_items"]
    current = [key for key, value in prepare.expected_criteria(stage).items() if value == stage]
    selections = [(item["criteria"][0], item) for item in items] or [(current[0], None)]
    message = ("Current-run observation: js/custom-simulation.js tickMotion changed the state unexpectedly; "
               "before=(9,20), after=(9,20.125), bitsEaten=149. " + "Observed detail. " * 24)
    details = "Actual verifier detail: preserve this exact independent implementation evidence."
    for criterion, item in selections:
        feedback = [{"id": criterion, "milestone": stage, "message": message, "details": details}]
        prompt = prompts.build(cfg, milestone, prepared["milestones"], "repair", feedback,
                               prepared["expected_tests"], [], None)
        assert message in prompt and details in prompt
        assert "tileChar" not in prompt and "audited seed" not in prompt
        if item:
            assert f"Bounded work item: {item['id']}" in prompt
            assert f"all {prepared['expected_tests']} cumulative checks" in prompt
            for other in current:
                assert (f"**{other}**" in prompt) == (other in item["criteria"])
        assert cfg["verify"]["command"][-2:] == ["--milestones", ",".join(prepared["milestones"])]


@pytest.mark.parametrize("profile", ["independent", "qwen4", "", None])
def test_unknown_guidance_profile_is_rejected_before_preparation(tmp_path, profile):
    out = tmp_path / "must-not-exist"
    with pytest.raises(prepare.PreparationError, match="Unsupported guidance profile"):
        prepare.prepare_stage("M1", out, guidance_profile=profile)
    assert not out.exists()


@pytest.mark.parametrize("guidance_profile", ["legacy", "independent-spec-v1"])
@pytest.mark.parametrize("strategy", ["build", "repair"])
def test_m6_clock_regression_guidance_bounds_fallback_without_losing_evidence(tmp_path, guidance_profile, strategy):
    prior = prior_run(tmp_path, "M5")
    out = tmp_path / "M6"
    prepared = prepare.prepare_stage("M6", out, prior, guidance_profile=guidance_profile)
    cfg = load(out / "threeloop.json")
    clock = "title tick rate 575.1/s, expected 60 ±25% in every phase"
    ready = "ready overlay should show READY; visible=false"
    audio = "localStorage['sparkrun.muted']: expected 1, got null"
    feedback = [
        {"id": "AC-1.10", "milestone": "M1", "regression": True, "message": clock},
        {"id": "AC-6.1", "milestone": "M6", "message": ready},
        {"id": "AC-6.4", "milestone": "M6", "message": audio},
    ]
    prompt = prompts.build(cfg, spec.load(cfg)[-1], prepared["milestones"], strategy, feedback, 84, [], None)
    assert "Bounded work item:" not in prompt
    assert "Bounded regression repair: AC-1.10 (M1)" in prompt
    assert clock in prompt and ready not in prompt and audio not in prompt
    assert "all 84 cumulative checks" in prompt
    assert "Make every acceptance criterion of M6 pass" not in prompt
    assert "REGRESSION: passed before" in prompt
    assert prepared["expected_tests"] == 84
    assert cfg["verify"]["command"][-2:] == ["--milestones", "M1,M2,M3,M4,M5,M6"]
    assert tree_hash(out / "acceptance") == tree_hash(FIXTURE / "acceptance")
    if guidance_profile == "legacy":
        assert "repair that regression first" in prompt
        assert "one short bounded edit, then stop for independent verification" in prompt
        assert "excessive simulation, not a stopped clock" in prompt
        assert "READY visible=false is the observed failure, not the desired state" in prompt
        assert "accumulator addition and consumed-time subtraction across every phase" in prompt
        assert "Do not broadly rewrite audio, rendering or input during this clock repair" in prompt
        assert "no other failure is waived" in prompt
    else:
        assert "audited M6 title rate" not in prompt
        assert "consumed-time subtraction" not in prompt
        guidance = {key: cfg["agent"][key] for key in ("rules", "work_items")}
        assert hashlib.sha256(json.dumps(guidance, sort_keys=True, ensure_ascii=False).encode()).hexdigest() == (
            "cc26328184a3296504f72014aa8129db6b8a8f1a70346ad02f58cad3c1a2e792"
        )
