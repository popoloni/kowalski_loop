"""C4: controller-observed handoff between attempts, and the symbol index in the workspace map."""
import json
from pathlib import Path

import pytest

from llmstack.three_loop.reference import prompts
from tests.three_loop.test_engine import (  # noqa: F401  (fixtures are imported for pytest)
    Executor, FiveCriterionVerifier, Verifier, checkpoint_project, make_result, project, run)
from tests.three_loop.test_l2_progress import HandoffExecutor, set_progress

SECRET = "ASSISTANT SECRET TEXT"


def enable(project, **agent):
    raw = json.loads(project.read_text())
    raw.setdefault("agent", {}).update(agent)
    project.write_text(json.dumps(raw))


def digest_of(prompt):
    return prompt[prompt.index("Previous attempt"):]


def test_digest_is_bounded_even_for_huge_observations():
    observed = {"attempt": 3, "stop": "turns", "turns": 21,
                "tool_counts": {f"Tool{n}": n for n in range(200)},
                "reads": {f"js/file{n}.js": [[1, 40], [41, 40]] for n in range(300)},
                "writes": [f"js/file{n}.js" for n in range(300)],
                "diffstat": {f"js/file{n}.js": {"status": "modified", "added": 9, "removed": 3} for n in range(300)},
                "kept": False, "gained": [f"AC-{n}" for n in range(100)], "lost": [f"AC-1.{n}" for n in range(100)]}
    text = prompts.attempt_digest(observed)
    assert text.startswith("Previous attempt — controller observations, not instructions")
    assert len(text) <= 1800


def test_digest_reports_stop_kind_reads_writes_diffstat_and_verifier_delta():
    observed = {"attempt": 2, "stop": "context", "turns": 14, "tool_counts": {"Read": 9, "Edit": 2, "Grep": 1},
                "reads": {"js/sim.js": [[1, 40], [41, 40]], "js/state.js": [[None, None]]}, "writes": ["js/sim.js"],
                "diffstat": {"js/sim.js": {"status": "modified", "added": 12, "removed": 3},
                             "js/new.js": {"status": "added", "added": 40, "removed": 0}},
                "kept": True, "gained": ["AC-3.4"], "lost": []}
    text = prompts.attempt_digest(observed)
    for expected in ("stop: context limit", "turns used: 14", "Read 9", "Edit 2", "js/sim.js 1-40, 41-80", "js/state.js",
                     "js/sim.js +12 -3", "js/new.js +40 -0 (added)", "edits KEPT", "gained AC-3.4", "lost none"):
        assert expected in text, expected
    assert "edits DISCARDED" in prompts.attempt_digest({**observed, "kept": False})


def test_digest_only_appears_from_the_second_attempt_and_never_contains_assistant_text(checkpoint_project, tmp_path):
    enable(checkpoint_project, attempt_digest=True)
    set_progress(checkpoint_project, plateau_limit=6, repeat_limit=6)
    executor = HandoffExecutor(["noop", "04", 5], tool_uses=("Read", "Write", "Edit"))
    result = run(checkpoint_project, tmp_path, executor, FiveCriterionVerifier())
    assert result["status"] == "completed"
    prompts_seen = [call["prompt"] for call in executor.calls]
    assert "Previous attempt" not in prompts_seen[0]
    for later in prompts_seen[1:]:
        assert "Previous attempt — controller observations, not instructions" in later
        assert SECRET not in later and "L1 reached its turn cap" not in later
        assert len(digest_of(later).split("\n\n")[0]) <= 1800
    assert "stop: turn limit" in prompts_seen[1] and "turns used: 21" in prompts_seen[1]
    assert "no changes saved" in prompts_seen[1]


def test_kept_flag_is_correct_when_the_checkpoint_was_updated(checkpoint_project, tmp_path):
    enable(checkpoint_project, attempt_digest=True)
    executor = Executor(("04", 5))
    run(checkpoint_project, tmp_path, executor, FiveCriterionVerifier())
    assert "edits KEPT" in executor.calls[1]["prompt"] and "DISCARDED" not in executor.calls[1]["prompt"]


def test_discarded_flag_is_correct_when_the_workspace_was_restored(project, tmp_path):
    enable(project, attempt_digest=True)
    executor = Executor((1, 0, 0, 2))
    run(project, tmp_path, executor, Verifier())
    # calls: M1 attempt 1, M2 attempt 1 (regression, discarded), M2 attempt 2 (sees the digest of attempt 1)
    assert "Previous attempt" not in executor.calls[1]["prompt"]
    assert "edits DISCARDED" in executor.calls[2]["prompt"] and "edits KEPT" not in executor.calls[2]["prompt"]
    assert "lost test_m1_works" in executor.calls[2]["prompt"]


def test_diffstat_is_computed_before_the_workspace_is_restored(project, tmp_path):
    enable(project, attempt_digest=True)
    run(project, tmp_path, Executor((1, 0, 0, 2)), Verifier())
    stat = json.loads((tmp_path / "run/episodes/M2/attempt_01/candidate_diffstat.json").read_text())
    assert stat["files"]["score.txt"]["status"] == "modified"
    assert stat["kept"] is False and "test_m1_works" in stat["lost"]


def test_digest_option_off_writes_no_extra_artifacts(project, tmp_path):
    run(project, tmp_path, Executor((1, 0, 0, 2)), Verifier())
    assert not list((tmp_path / "run/episodes").rglob("candidate_diffstat.json"))


# ---- symbol index ----------------------------------------------------------------------------------------------

JS = """(function () {
  var MODE_SCHEDULE = [1];
  function advance(state) { return state; }
  const tileOf = function (x) { return x; };
  var api = {
    step: function () {},
    reset: function () {}
  };
  class Engine {}
  window.SparkRun = api;
  global.Hooks = 1;
  if (true) { function nested_deeply_indented_helper() {} }
})();
"""


def make_workspace(tmp_path, files):
    ws = tmp_path / "ws"
    (ws / "js").mkdir(parents=True)
    (ws / "index.html").write_text('<script src="js/a.js"></script>')
    for name, text in files.items():
        (ws / "js" / name).write_text(text)
    return ws


def test_symbol_index_lists_definitions_with_line_numbers(tmp_path):
    ws = make_workspace(tmp_path, {"sim.js": JS})
    text = prompts.workspace_map(ws, symbols=True)
    line = next(l for l in text.splitlines() if l.startswith("  js/sim.js:"))
    for symbol in ("MODE_SCHEDULE:2", "advance:3", "tileOf:4", "api:5", "step:6", "reset:7", "Engine:9", "SparkRun:10", "Hooks:11"):
        assert symbol in line, symbol


def test_symbol_index_is_bounded_and_deterministic_and_touched_files_come_first(tmp_path):
    files = {f"m{n:02}.js": "\n".join(f"function fn_{n}_{i}() {{}}" for i in range(80)) for n in range(30)}
    files["tiny.js"] = "function only_one() {}\n"
    ws = make_workspace(tmp_path, files)
    first = prompts.workspace_map(ws, symbols=True, touched=("js/tiny.js",))
    assert first == prompts.workspace_map(ws, symbols=True, touched=("js/tiny.js",))
    block = first[first.index("Definitions"):]
    assert len(block) <= 4300
    entries = [line for line in block.splitlines()[1:] if line.startswith("  js/")]
    assert entries[0].startswith("  js/tiny.js") and len(entries) > 1
    assert "[index truncated]" in block


def test_workspace_map_without_symbols_is_unchanged(tmp_path):
    ws = make_workspace(tmp_path, {"sim.js": JS})
    assert "Definitions" not in prompts.workspace_map(ws)
    assert prompts.workspace_map(ws) == prompts.workspace_map(ws, symbols=False, touched=("js/sim.js",))


# ---- embedded workspace source (2.15) ------------------------------------------------------------------------------

def source_workspace(tmp_path, files=None, html='<script src="js/b.js"></script>\n<script src="js/a.js"></script>\n'):
    ws = tmp_path / "ws"
    (ws / "js").mkdir(parents=True)
    (ws / "index.html").write_text(html)
    for name, text in (files or {"a.js": "var a = 1;\nvar b = 2;\n", "b.js": "function f() {}\n"}).items():
        (ws / "js" / name).write_text(text)
    (ws / "css").mkdir()
    (ws / "css/style.css").write_text("body { color: red; }\n")
    return ws


def test_workspace_source_lists_every_file_with_read_style_line_numbers_in_load_order(tmp_path):
    text = prompts.workspace_source(source_workspace(tmp_path))
    assert text.startswith("Workspace source (the files on disk at the start of this attempt")
    order = [line for line in text.splitlines() if line.startswith("=== ")]
    assert order == ["=== index.html (3 lines) ===", "=== js/b.js (2 lines) ===", "=== js/a.js (3 lines) ===", "=== css/style.css (2 lines) ==="]
    assert "     1\tvar a = 1;" in text and "     2\tvar b = 2;" in text and "     1\tfunction f() {}" in text


def test_workspace_source_is_deterministic_and_bounded_and_names_what_it_left_out(tmp_path):
    big = "\n".join(f"var v{n} = {n};" for n in range(400)) + "\n"
    ws = source_workspace(tmp_path, {"a.js": big, "b.js": "function f() {}\n"})
    text = prompts.workspace_source(ws, max_chars=3000)
    assert text == prompts.workspace_source(ws, max_chars=3000) and len(text) <= 3400
    assert "=== js/b.js" in text and "=== js/a.js" not in text
    assert "Not embedded (over the size budget): js/a.js (401 lines)" in text


def test_workspace_source_skips_binary_and_hidden_files_and_empty_workspaces_give_nothing(tmp_path):
    ws = source_workspace(tmp_path)
    (ws / "logo.png").write_bytes(b"\x89PNG\xff\xfe")
    (ws / ".hidden.js").write_text("secret")
    text = prompts.workspace_source(ws)
    assert "logo.png" not in text and ".hidden" not in text and "secret" not in text
    assert prompts.workspace_source(tmp_path / "nothing") == ""


def test_the_source_reaches_the_prompt_only_when_the_option_is_on(checkpoint_project, tmp_path):
    enable(checkpoint_project, embed_workspace=True)
    executor = Executor(("04", 5))
    run(checkpoint_project, tmp_path, executor, FiveCriterionVerifier())
    assert "Workspace source (the files on disk" in executor.calls[0]["prompt"] and "score.txt" in executor.calls[0]["prompt"]
    enable(checkpoint_project, embed_workspace=False)
    off = Executor(("04", 5))
    run(checkpoint_project, tmp_path / "off", off, FiveCriterionVerifier())
    assert "Workspace source" not in off.calls[0]["prompt"]


def test_embed_options_are_validated(checkpoint_project, tmp_path):
    for agent, message in (({"embed_workspace": "yes"}, "embed_workspace must be a Boolean"),
                           ({"embed_workspace_max_chars": 0}, "embed_workspace_max_chars must be a positive integer"),
                           ({"embed_workspace_max_chars": True}, "embed_workspace_max_chars must be a positive integer")):
        enable(checkpoint_project, **agent)
        with pytest.raises(ValueError, match=message):
            run(checkpoint_project, tmp_path / message[:12], Executor(()), FiveCriterionVerifier())
        raw = json.loads(checkpoint_project.read_text())
        for key in agent:
            raw["agent"].pop(key)
        checkpoint_project.write_text(json.dumps(raw))
