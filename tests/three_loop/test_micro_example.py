"""The micro-textkit example: its specification parses, its baseline fails everywhere and a reference solution passes everything."""
import shutil
from pathlib import Path

import pytest

from llmstack.three_loop.reference import config, spec, verify

EXAMPLE = Path(__file__).resolve().parents[2] / "examples/three-loop/micro-textkit"
REFERENCE = Path(__file__).with_name("micro_reference")


@pytest.fixture
def project():
    return config.load(EXAMPLE / "threeloop.json")


def run_verifier(project, workspace, tmp_path):
    return verify.run(project, workspace, None, tmp_path / "report.json")


def test_the_specification_has_three_milestones_with_ten_unique_criteria(project):
    milestones = spec.load(project)
    assert [(m.id, len(m.criteria)) for m in milestones] == [("M1", 4), ("M2", 4), ("M3", 3)]
    ids = [c for m in milestones for c in re_ids(m)]
    assert len(ids) == len(set(ids)) == 11


def re_ids(milestone):
    import re
    return [re.search(r"\*\*(AC-[\d.]+)\*\*", line).group(1) for line in milestone.criteria]


def test_every_work_item_names_existing_criteria_of_its_milestone(project):
    from llmstack.three_loop.reference.config import validate_work_item_criteria
    validate_work_item_criteria(project, project["agent"]["work_items"], spec.load(project))
    covered = {c for item in project["agent"]["work_items"] for c in item["criteria"]}
    assert covered == {c for m in spec.load(project) for c in re_ids(m)}


def test_the_seed_fails_every_hidden_test(project, tmp_path):
    workspace = tmp_path / "ws"
    shutil.copytree(EXAMPLE / "seed", workspace)
    result = run_verifier(project, workspace, tmp_path)
    assert result["summary"]["total"] == 12 and result["summary"]["passed"] == 0 and result["summary"]["unmapped"] == 0
    assert {k: v["total"] for k, v in result["summary"]["by_milestone"].items()} == {"M1": 4, "M2": 4, "M3": 4}


def test_a_reference_solution_passes_every_hidden_test_and_the_messages_name_the_criterion(project, tmp_path):
    workspace = tmp_path / "ws"
    shutil.copytree(EXAMPLE / "seed", workspace)
    shutil.copytree(REFERENCE / "textkit", workspace / "textkit", ignore=shutil.ignore_patterns("__pycache__"))
    result = run_verifier(project, workspace, tmp_path)
    failing = [(r["id"], r["message"]) for r in result["results"] if not r["pass"]]
    assert result["summary"]["passed"] == result["summary"]["total"] == 12, failing


def test_a_wrong_implementation_gets_an_expected_and_found_message(project, tmp_path):
    workspace = tmp_path / "ws"
    shutil.copytree(EXAMPLE / "seed", workspace)
    (workspace / "textkit").mkdir()
    (workspace / "textkit/__init__.py").write_text("def slugify(text):\n    return text.lower()\n")
    result = run_verifier(project, workspace, tmp_path)
    message = next(r["message"] for r in result["results"] if r["id"].endswith("test_ac_1_1_lowercase"))
    assert "slugify('Hello World') returned 'hello world', expected 'hello-world' (AC-1.1" in message
