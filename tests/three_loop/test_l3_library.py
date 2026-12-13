"""C1: the append-only cross-run L3 library."""
import json
from pathlib import Path

import pytest

from llmstack.m4.common import LocalError
from llmstack.three_loop.l3_library import L3Library, family
from llmstack.three_loop.reference.util import tree_hash

REV = "2.13-l3-carry"


def store(tmp_path, name="s", text="Check the script load order first.\n"):
    folder = tmp_path / name
    folder.mkdir(exist_ok=True)
    (folder / "lessons.md").write_text(text)
    return folder


def promote(library, tmp_path, *, project="spark-run-2d-M1", model="qwen4", gate="accepted", stage="M1", round=1,
            batch="b1", text="Check the script load order first.\n", name=None):
    return library.promote(project, model, store(tmp_path, name or f"s{len(list(tmp_path.iterdir()))}", text), batch=batch,
                           job=f"{batch}-{model}-{stage.lower()}", stage=stage, round=round, gate=gate,
                           controller_revision=REV)


def test_family_strips_only_the_trailing_stage_suffix():
    assert family("spark-run-2d-M3") == "spark-run-2d" and family("wordfreq") == "wordfreq"
    assert family("fixture-M10") == "fixture" and family("M3-thing") == "M3-thing"


def test_promotion_writes_a_versioned_folder_with_provenance_and_a_hash_chained_index(tmp_path):
    library = L3Library(tmp_path / "lib")
    first = promote(library, tmp_path, text="lesson one\n")
    second = promote(library, tmp_path, stage="M2", text="lesson two\n")
    assert first["version"].startswith("v0001-") and second["version"].startswith("v0002-")
    folder = tmp_path / "lib/spark-run-2d/qwen4"
    provenance = json.loads((folder / first["version"] / "provenance.json").read_text())
    assert {"version", "batch", "job", "stage", "round", "store_sha", "gate", "parent_version",
            "controller_revision", "created_at"} <= set(provenance)
    assert provenance["store_sha"][:12] == first["version"][-12:] and provenance["controller_revision"] == REV
    assert len((folder / "index.jsonl").read_text().splitlines()) == 2
    assert (folder / first["version"] / "lessons.md").read_text() == "lesson one\n"


def test_versions_are_never_replaced_and_a_broken_chain_fails_closed(tmp_path):
    library = L3Library(tmp_path / "lib")
    promote(library, tmp_path, text="one\n")
    index = tmp_path / "lib/spark-run-2d/qwen4/index.jsonl"
    index.write_text(index.read_text().replace('"stage": "M1"', '"stage": "M9"'))
    with pytest.raises(LocalError, match="chain is broken"):
        library.versions("spark-run-2d-M1", "qwen4")
    with pytest.raises(LocalError, match="chain is broken"):
        promote(library, tmp_path, text="two\n")


def test_a_modified_version_is_refused_at_selection(tmp_path):
    library = L3Library(tmp_path / "lib")
    entry = promote(library, tmp_path)
    (Path(entry["path"]) / "lessons.md").write_text("tampered\n")
    with pytest.raises(LocalError, match="missing or was modified"):
        library.select("spark-run-2d-M2", "qwen4")


def test_unsafe_stores_are_refused(tmp_path):
    library = L3Library(tmp_path / "lib")
    bad = tmp_path / "bad"
    bad.mkdir()
    (bad / "notes.txt").write_text("x")
    with pytest.raises(LocalError):
        library.promote("p-M1", "qwen4", bad, batch="b", job="j", stage="M1", round=1, gate="accepted", controller_revision=REV)
    with pytest.raises(LocalError, match="gate"):
        library.promote("p-M1", "qwen4", store(tmp_path), batch="b", job="j", stage="M1", round=1, gate="maybe",
                        controller_revision=REV)


def test_selection_takes_the_newest_accepted_version_of_the_same_family_and_model(tmp_path):
    library = L3Library(tmp_path / "lib")
    promote(library, tmp_path, text="old\n")
    newest = promote(library, tmp_path, stage="M2", project="spark-run-2d-M2", text="new\n")
    assert library.select("spark-run-2d-M3", "qwen4")["version"] == newest["version"]


def test_selection_never_crosses_model_project_or_the_gate_rules(tmp_path):
    library = L3Library(tmp_path / "lib")
    promote(library, tmp_path, model="qwen36", text="other model\n")
    promote(library, tmp_path, project="wordfreq", stage="Wordfreq", text="other project\n")
    promote(library, tmp_path, gate="failed_round", stage="M3", project="spark-run-2d-M3", text="failed lessons\n")
    assert library.select("spark-run-2d-M1", "qwen4") is None
    assert library.select("spark-run-2d-M3", "qwen4", stage="M3", batch="b1", round_=1) is None
    assert library.select("spark-run-2d-M3", "qwen4", stage="M3", batch="other-batch", round_=2) is None
    assert library.select("spark-run-2d-M4", "qwen4", stage="M4", batch="b1", round_=2) is None


def test_a_retry_prefers_a_newer_failed_round_version_of_the_same_stage_and_batch(tmp_path):
    library = L3Library(tmp_path / "lib")
    accepted = promote(library, tmp_path, text="accepted\n")
    failed = promote(library, tmp_path, gate="failed_round", stage="M3", project="spark-run-2d-M3", round=1, text="failed\n")
    assert library.select("spark-run-2d-M3", "qwen4", stage="M3", batch="b1", round_=1)["version"] == accepted["version"]
    assert library.select("spark-run-2d-M3", "qwen4", stage="M3", batch="b1", round_=2)["version"] == failed["version"]
    newer_accepted = promote(library, tmp_path, stage="M2", project="spark-run-2d-M2", text="newer accepted\n")
    assert library.select("spark-run-2d-M3", "qwen4", stage="M3", batch="b1", round_=2)["version"] == newer_accepted["version"]


def test_copy_into_copies_markdown_only(tmp_path):
    library = L3Library(tmp_path / "lib")
    entry = promote(library, tmp_path)
    destination = tmp_path / "seed"
    library.copy_into(entry, destination)
    assert sorted(p.name for p in destination.iterdir()) == ["lessons.md"]
    assert tree_hash(destination) == entry["store_sha"]
