from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
import stat

import pytest

from llmstack.three_loop import patches


@pytest.fixture
def workspace(tmp_path):
    root = tmp_path / "workspace"
    (root / "js").mkdir(parents=True)
    (root / "js/engine.js").write_bytes(b"first\r\nsecond\r\nthird")
    (root / "js/state.js").write_bytes(b"state\n")
    (root / "SPEC.md").write_text("immutable specification", encoding="utf-8")
    (root / "maze.txt").write_text("immutable map", encoding="utf-8")
    return root


def bundle(root, files=None):
    return patches.bundle_sources(root, files or ["js/engine.js"], [root / "SPEC.md", "maze.txt"])


def edit(snapshot, *, path="js/engine.js", start=2, end=2, text="changed\r\n", **overrides):
    return {"path": path, "start_line": start, "end_line": end, "text": text, **overrides}


def response(*edits, **extra):
    return json.dumps({"edits": list(edits), "summary": "Changed the requested behavior.", **extra})


def tree(root):
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in root.rglob("*") if p.is_file()}


def test_bundle_has_exact_bytes_hash_and_numbered_original_line_endings(workspace):
    snapshot = bundle(workspace)
    source = snapshot.prompt_sources[0]
    assert source == {"path": "js/engine.js", "sha256": hashlib.sha256(b"first\r\nsecond\r\nthird").hexdigest(),
                      "numbered_lines": [[1, "first\r\n"], [2, "second\r\n"], [3, "third"]]}
    assert snapshot.source_chars == len("first\r\nsecond\r\nthird")
    source["numbered_lines"][0][1] = "mutated public copy"
    assert snapshot.prompt_sources[0]["numbered_lines"][0][1] == "first\r\n"


def test_multiple_original_line_edits_apply_without_line_shift_or_newline_normalization(workspace):
    (workspace / "js/engine.js").chmod(0o751)
    snapshot = bundle(workspace)
    result = patches.apply_response(snapshot, response(
        edit(snapshot, start=3, end=3, text="tail"),
        edit(snapshot, start=1, end=1, text="new\nmore\n"),
    ))
    assert result["changed_paths"] == ["js/engine.js"]
    assert result["summary"] == "Changed the requested behavior."
    assert (workspace / "js/engine.js").read_bytes() == b"new\nmore\nsecond\r\ntail"
    assert stat.S_IMODE((workspace / "js/engine.js").stat().st_mode) == 0o751
    assert (workspace / "SPEC.md").read_text() == "immutable specification"
    assert not list(workspace.rglob(".kowalski-patch-*"))


def test_hashless_response_is_bound_to_trusted_original_snapshot_and_cannot_replay(workspace):
    snapshot = bundle(workspace)
    original_hash = hashlib.sha256((workspace / "js/engine.js").read_bytes()).hexdigest()
    content = response(edit(snapshot))
    assert set(json.loads(content)["edits"][0]) == {"path", "start_line", "end_line", "text"}
    result = patches.apply_response(snapshot, content)
    assert result["changed_paths"] == ["js/engine.js"]
    assert (workspace / "js/engine.js").read_bytes() == b"first\r\nchanged\r\nthird"
    assert snapshot.files[0].sha256 == original_hash
    assert snapshot.prompt_sources[0]["sha256"] == original_hash
    before_replay = tree(workspace)
    with pytest.raises(patches.PatchError, match="changed"):
        patches.apply_response(snapshot, content)
    assert tree(workspace) == before_replay


def test_even_correct_echoed_sha_is_an_unknown_field_in_the_new_response_schema(workspace):
    snapshot, before = bundle(workspace), tree(workspace)
    content = response(edit(snapshot, sha256=snapshot.files[0].sha256))
    with pytest.raises(patches.PatchError, match="requires exactly"):
        patches.apply_response(snapshot, content)
    assert tree(workspace) == before


def test_insertions_before_first_and_at_eof_are_literal_and_keep_unterminated_last_line(workspace):
    snapshot = bundle(workspace)
    patches.apply_response(snapshot, response(
        edit(snapshot, start=1, end=0, text="head\n"),
        edit(snapshot, start=4, end=3, text="\nlast\n"),
    ))
    assert (workspace / "js/engine.js").read_bytes() == b"head\nfirst\r\nsecond\r\nthird\nlast\n"


def test_empty_existing_file_accepts_insertion_without_creating_a_new_file(workspace):
    (workspace / "js/engine.js").write_bytes(b"")
    snapshot = bundle(workspace)
    assert snapshot.prompt_sources[0]["numbered_lines"] == []
    patches.apply_response(snapshot, response(edit(snapshot, start=1, end=0, text="hello\n")))
    assert (workspace / "js/engine.js").read_bytes() == b"hello\n"


def test_adjacent_edits_and_insertion_at_boundary_have_defined_order(workspace):
    snapshot = bundle(workspace)
    patches.apply_response(snapshot, response(
        edit(snapshot, start=2, end=2, text="replacement\n"),
        edit(snapshot, start=2, end=1, text="insert\n"),
        edit(snapshot, start=3, end=3, text=""),
    ))
    assert (workspace / "js/engine.js").read_bytes() == b"first\r\ninsert\nreplacement\n"


@pytest.mark.parametrize("files", [[], "js/engine.js", ["../outside.js"], ["/tmp/outside.js"],
                                   [".env"], ["js/.hidden.js"], ["js/../engine.js"], ["js//engine.js"],
                                   ["./js/engine.js"], ["js\\engine.js"], [True],
                                   ["js/engine.js", "js/engine.js"], ["js/missing.js"],
                                   ["SPEC.md"], ["maze.txt"]])
def test_bundle_rejects_noncanonical_unlisted_missing_or_protected_sources(workspace, files):
    before = tree(workspace)
    with pytest.raises(patches.PatchError):
        patches.bundle_sources(workspace, files, ["SPEC.md", "maze.txt"])
    assert tree(workspace) == before


def test_spec_is_protected_even_if_caller_omits_it(workspace):
    with pytest.raises(patches.PatchError, match="Protected"):
        patches.bundle_sources(workspace, ["SPEC.md"], [])


def test_protected_paths_must_be_workspace_paths(workspace):
    with pytest.raises(patches.PatchError, match="source workspace"):
        patches.bundle_sources(workspace, ["js/engine.js"], [workspace.parent / "outside.md"])


@pytest.mark.parametrize("kind", ["file", "directory", "workspace"])
def test_symlinks_refused_at_every_scope_boundary(workspace, kind):
    external = workspace.parent / "external"
    external.mkdir()
    (external / "engine.js").write_text("outside", encoding="utf-8")
    if kind == "file":
        (workspace / "js/engine.js").unlink()
        (workspace / "js/engine.js").symlink_to(external / "engine.js")
    elif kind == "directory":
        (workspace / "js").rename(workspace / "old-js")
        (workspace / "js").symlink_to(external, target_is_directory=True)
    else:
        link = workspace.parent / "workspace-link"
        link.symlink_to(workspace, target_is_directory=True)
        workspace = link
    with pytest.raises(patches.PatchError):
        bundle(workspace)
    assert (external / "engine.js").read_text() == "outside"


@pytest.mark.parametrize("kind", ["directory", "fifo", "invalid_utf8"])
def test_only_regular_utf8_files_are_read_without_blocking(workspace, kind):
    path = workspace / "js/engine.js"
    path.unlink()
    if kind == "directory":
        path.mkdir()
    elif kind == "fifo":
        os.mkfifo(path)
    else:
        path.write_bytes(b"\xff")
    with pytest.raises(patches.PatchError):
        bundle(workspace)


def test_source_count_and_total_character_caps_include_all_files(workspace):
    for index in range(13):
        (workspace / f"file{index}.txt").write_text("x", encoding="utf-8")
    with pytest.raises(patches.PatchError, match="12 files"):
        bundle(workspace, [f"file{index}.txt" for index in range(13)])
    (workspace / "js/engine.js").write_text("é" * 30_000, encoding="utf-8")
    (workspace / "js/state.js").write_text("x" * 30_000, encoding="utf-8")
    assert bundle(workspace, ["js/engine.js", "js/state.js"]).source_chars == 60_000
    (workspace / "js/state.js").write_text("x" * 30_001, encoding="utf-8")
    with pytest.raises(patches.PatchError, match="60000"):
        bundle(workspace, ["js/engine.js", "js/state.js"])


@pytest.mark.parametrize("content", ["not JSON", "```json\n{}\n```", "{}", "[]", "null",
                                     '{"edits":[],"edits":[],"summary":"x"}',
                                     '{"edits":[],"summary":NaN}',
                                     '{"edits":[],"summary":Infinity}',
                                     '{"edits":[],"summary":"x"} trailing'])
def test_strict_json_rejection_never_writes(workspace, content):
    snapshot, before = bundle(workspace), tree(workspace)
    with pytest.raises(patches.PatchError):
        patches.apply_response(snapshot, content)
    assert tree(workspace) == before


@pytest.mark.parametrize("change", [
    {"path": "../outside.js"}, {"path": "SPEC.md"}, {"path": "maze.txt"}, {"path": "js/new.js"},
    {"path": "js/state.js"}, {"sha256": "0" * 64}, {"sha256": True}, {"start_line": True},
    {"end_line": False}, {"start_line": 1.0}, {"start_line": 0}, {"start_line": 5, "end_line": 4},
    {"start_line": 3, "end_line": 1}, {"end_line": 4}, {"text": None}, {"unexpected": 1},
    {"text": "\ud800"},
])
def test_invalid_edit_is_rejected_before_any_valid_edit_is_written(workspace, change):
    snapshot, before = bundle(workspace), tree(workspace)
    invalid = edit(snapshot, **change)
    with pytest.raises(patches.PatchError):
        patches.apply_response(snapshot, response(edit(snapshot, start=1, end=1), invalid))
    assert tree(workspace) == before
    assert not list(workspace.rglob(".kowalski-patch-*"))


def test_duplicate_nested_json_key_is_rejected(workspace):
    snapshot = bundle(workspace)
    content = response(edit(snapshot)).replace('"start_line": 2', '"start_line": 2, "start_line": 1')
    with pytest.raises(patches.PatchError, match="Duplicate"):
        patches.apply_response(snapshot, content)


@pytest.mark.parametrize("operations", [[(1, 2), (2, 3)], [(1, 3), (2, 1)], [(2, 1), (2, 1)]])
def test_overlaps_and_ambiguous_insertions_are_rejected(workspace, operations):
    snapshot, before = bundle(workspace), tree(workspace)
    with pytest.raises(patches.PatchError, match="Overlapping"):
        patches.apply_response(snapshot, response(*(edit(snapshot, start=s, end=e) for s, e in operations)))
    assert tree(workspace) == before


@pytest.mark.parametrize("kind", ["empty", "unchanged", "too_many", "too_much_text", "extra_field", "bad_summary"])
def test_empty_noop_and_oversized_responses_are_not_completion(workspace, kind):
    snapshot, before = bundle(workspace), tree(workspace)
    contents = {
        "empty": response(),
        "unchanged": response(edit(snapshot, text="second\r\n")),
        "too_many": response(*[edit(snapshot) for _ in range(17)]),
        "too_much_text": response(edit(snapshot, text="x" * 15_001), edit(snapshot, start=3, end=3, text="y" * 15_000)),
        "extra_field": response(edit(snapshot), ignored=True),
        "bad_summary": response(edit(snapshot), summary=False),
    }
    with pytest.raises(patches.PatchError):
        patches.apply_response(snapshot, contents[kind])
    assert tree(workspace) == before


def test_exact_replacement_character_cap_is_accepted(workspace):
    snapshot = bundle(workspace)
    patches.apply_response(snapshot, response(edit(snapshot, text="é" * 30_000)))
    assert "é" * 30_000 in (workspace / "js/engine.js").read_text(encoding="utf-8")


@pytest.mark.parametrize("changed", ["js/engine.js", "js/state.js"])
def test_all_bundled_hashes_are_rechecked_even_for_unedited_context_file(workspace, changed):
    snapshot = bundle(workspace, ["js/engine.js", "js/state.js"])
    (workspace / changed).write_bytes(b"concurrent update")
    before = tree(workspace)
    with pytest.raises(patches.PatchError, match="changed"):
        patches.apply_response(snapshot, response(edit(snapshot)))
    assert tree(workspace) == before


def test_replacing_target_with_symlink_after_bundle_does_not_modify_external_file(workspace):
    snapshot = bundle(workspace)
    external = workspace.parent / "outside.js"
    external.write_bytes(b"external")
    (workspace / "js/engine.js").unlink()
    (workspace / "js/engine.js").symlink_to(external)
    with pytest.raises(patches.PatchError):
        patches.apply_response(snapshot, response(edit(snapshot)))
    assert external.read_bytes() == b"external"


def test_replacing_workspace_after_bundle_is_refused(workspace):
    snapshot = bundle(workspace)
    moved = workspace.with_name("old-workspace")
    workspace.rename(moved)
    workspace.mkdir()
    (workspace / "js").mkdir()
    (workspace / "js/engine.js").write_bytes(snapshot.files[0].data)
    with pytest.raises(patches.PatchError, match="workspace changed"):
        patches.apply_response(snapshot, response(edit(snapshot)))


def test_changes_during_staging_are_checked_before_first_target_write(workspace, monkeypatch):
    snapshot = bundle(workspace)
    original_stage = patches._stage
    calls = 0

    def stage(*args):
        nonlocal calls
        result = original_stage(*args)
        calls += 1
        if calls == 2:
            (workspace / "js/engine.js").write_bytes(b"concurrent edit")
        return result

    monkeypatch.setattr(patches, "_stage", stage)
    with pytest.raises(patches.PatchError, match="changed"):
        patches.apply_response(snapshot, response(edit(snapshot)))
    assert (workspace / "js/engine.js").read_bytes() == b"concurrent edit"
    assert not list(workspace.rglob(".kowalski-patch-*"))


def test_directory_replacement_cannot_redirect_commit_to_an_orphaned_parent(workspace, monkeypatch):
    snapshot = bundle(workspace)
    original_stage = patches._stage
    calls = 0

    def stage(*args):
        nonlocal calls
        result = original_stage(*args)
        calls += 1
        if calls == 2:
            (workspace / "js").rename(workspace / "old-js")
            (workspace / "js").mkdir()
            (workspace / "js/engine.js").write_bytes(snapshot.files[0].data)
        return result

    monkeypatch.setattr(patches, "_stage", stage)
    with pytest.raises(patches.PatchError, match="directory changed"):
        patches.apply_response(snapshot, response(edit(snapshot)))
    assert (workspace / "js/engine.js").read_bytes() == snapshot.files[0].data
    assert (workspace / "old-js/engine.js").read_bytes() == snapshot.files[0].data
    assert not list(workspace.rglob(".kowalski-patch-*"))


def test_backup_staging_failure_never_commits_a_target(workspace, monkeypatch):
    snapshot, before = bundle(workspace), tree(workspace)
    original_stage = patches._stage
    calls = 0

    def stage(*args):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError(28, "simulated full disk")
        return original_stage(*args)

    monkeypatch.setattr(patches, "_stage", stage)
    with pytest.raises(patches.PatchError, match="original files restored"):
        patches.apply_response(snapshot, response(edit(snapshot)))
    assert tree(workspace) == before


def test_multi_file_commit_failure_restores_every_committed_original(workspace, monkeypatch):
    snapshot, before = bundle(workspace, ["js/engine.js", "js/state.js"]), tree(workspace)
    replace = patches.os.replace
    calls = 0

    def fail_second(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls == 2:
            raise OSError(5, "simulated commit failure")
        return replace(*args, **kwargs)

    monkeypatch.setattr(patches.os, "replace", fail_second)
    with pytest.raises(patches.PatchError, match="original files restored") as caught:
        patches.apply_response(snapshot, response(edit(snapshot), edit(snapshot, path="js/state.js", start=1, end=1)))
    assert caught.value.rollback_failed is False
    assert calls == 3
    assert tree(workspace) == before


def test_rollback_failure_is_distinct_and_keeps_recovery_backup(workspace, monkeypatch):
    snapshot = bundle(workspace, ["js/engine.js", "js/state.js"])
    replace = patches.os.replace
    calls = 0

    def fail_after_first(*args, **kwargs):
        nonlocal calls
        calls += 1
        if calls >= 2:
            raise OSError(5, "simulated persistent storage failure")
        return replace(*args, **kwargs)

    monkeypatch.setattr(patches.os, "replace", fail_after_first)
    with pytest.raises(patches.PatchError, match="rollback is incomplete") as caught:
        patches.apply_response(snapshot, response(edit(snapshot), edit(snapshot, path="js/state.js", start=1, end=1)))
    assert caught.value.rollback_failed is True
    assert snapshot.files[0].data in [path.read_bytes() for path in workspace.rglob(".kowalski-patch-*")]


def test_success_changes_multiple_allowed_files_and_nothing_else(workspace):
    snapshot = bundle(workspace, ["js/engine.js", "js/state.js"])
    before = tree(workspace)
    result = patches.apply_response(snapshot, response(edit(snapshot), edit(snapshot, path="js/state.js", start=1, end=1)))
    assert set(result["changed_paths"]) == {"js/engine.js", "js/state.js"}
    after = tree(workspace)
    assert set(after) == set(before)
    assert after["SPEC.md"] == before["SPEC.md"] and after["maze.txt"] == before["maze.txt"]
