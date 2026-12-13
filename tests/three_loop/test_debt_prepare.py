"""2.14 technical debt: a stage may be seeded from a product that still fails its declared debt, and from nothing else."""
import importlib.util
import json
from pathlib import Path

import pytest

FIXTURE = Path(__file__).resolve().parents[2] / "examples/three-loop/spark-run-2d"
loader = importlib.util.spec_from_file_location("spark_prepare_stage_debt", FIXTURE / "prepare_stage.py")
prepare = importlib.util.module_from_spec(loader)
loader.loader.exec_module(prepare)

IDS = [f"AC-1.{n}" for n in range(1, 13)]


def make_previous(tmp_path, *, status="escalated", failing=("AC-1.3",), step_status=None, browser=False, passed=None):
    run = tmp_path / "previous"
    (run / "product").mkdir(parents=True)
    (run / "product/index.html").write_text("<html></html>")
    rows = [{"id": i, "milestone": "M1", "pass": i not in failing, "status": "failure" if i in failing else "pass"} for i in IDS]
    final = {"results": rows, "summary": {"passed": 12 - len(failing) if passed is None else passed, "total": 12, "unmapped": 0}}
    steps = {"M1": {"status": step_status or ("escalated" if status == "escalated" else "accepted"), "active_attempt": None}}
    frozen = {"spec": "s"}
    summary = {"status": status, "milestones": steps, "final_verification": final, "frozen": frozen}
    state = {"status": status, "steps": steps, "frozen": frozen, "workspace_sha": prepare.engine_tree_hash(run / "product")}
    (run / "summary.json").write_text(json.dumps(summary))
    (run / "state.json").write_text(json.dumps(state))
    if browser:
        (run / "browser").mkdir()
        report = {**final, "automatic_acceptance": not failing, "automatic_acceptance_scope": ["M1"],
                  "workspace_sha256": prepare.browser_tree_hash(run / "product")}
        (run / "browser/report.json").write_text(json.dumps(report))
    return run


def test_an_escalated_product_may_seed_the_next_stage_only_with_its_declared_debt(tmp_path):
    run = make_previous(tmp_path)
    product, info = prepare.verify_previous(run, "M1", {"ids": ["AC-1.3"], "job_status": "escalated"})
    assert product == run / "product" and info["product_sha256"] == prepare.engine_tree_hash(product)
    with pytest.raises(prepare.PreparationError, match="not completed"):
        prepare.verify_previous(run, "M1")


@pytest.mark.parametrize("debt,message", [
    ({"ids": ["AC-1.9"], "job_status": "escalated"}, "Prior criterion is not accepted"),
    ({"ids": ["AC-1.3"], "job_status": "completed"}, "not completed"),
    ({"ids": [], "job_status": "escalated"}, "Prior criterion is not accepted"),
    ({"ids": ["AC-1.3"], "job_status": "paused"}, "Unsupported previous job status"),
])
def test_debt_that_does_not_match_the_evidence_is_refused(tmp_path, debt, message):
    with pytest.raises(prepare.PreparationError, match=message):
        prepare.verify_previous(make_previous(tmp_path), "M1", debt)


def test_a_completed_run_may_still_fail_its_inherited_debt_and_totals_must_agree(tmp_path):
    run = make_previous(tmp_path, status="completed", failing=("AC-1.3",))
    prepare.verify_previous(run, "M1", {"ids": ["AC-1.3"], "job_status": "completed"})
    with pytest.raises(prepare.PreparationError, match="Verification totals"):
        prepare.verify_previous(make_previous(tmp_path / "x", status="completed", failing=("AC-1.3",), passed=12),
                                "M1", {"ids": ["AC-1.3"], "job_status": "completed"})


def test_debt_that_was_repaired_is_simply_accepted(tmp_path):
    run = make_previous(tmp_path, status="completed", failing=())
    prepare.verify_previous(run, "M1", {"ids": ["AC-1.3"], "job_status": "completed"})
    prepare.verify_previous(run, "M1")


def test_a_still_running_stage_step_is_never_a_debt_product(tmp_path):
    run = make_previous(tmp_path, step_status="accepted")
    prepare.verify_previous(run, "M1", {"ids": ["AC-1.3"], "job_status": "escalated"})
    run = make_previous(tmp_path / "y", step_status="running")
    with pytest.raises(prepare.PreparationError, match="unaccepted or active"):
        prepare.verify_previous(run, "M1", {"ids": ["AC-1.3"], "job_status": "escalated"})


def test_browser_evidence_may_report_no_automatic_acceptance_only_for_declared_debt(tmp_path):
    run = make_previous(tmp_path, browser=True)
    prepare.verify_previous(run, "M1", {"ids": ["AC-1.3"], "job_status": "escalated"})
    report = json.loads((run / "browser/report.json").read_text())
    report["automatic_acceptance"] = True
    (run / "browser/report.json").write_text(json.dumps(report))
    with pytest.raises(prepare.PreparationError, match="Browser evidence"):
        prepare.verify_previous(run, "M1", {"ids": ["AC-1.3"], "job_status": "escalated"})


def test_without_debt_nothing_changes_for_a_clean_completed_run(tmp_path):
    run = make_previous(tmp_path, status="completed", failing=(), browser=True)
    prepare.verify_previous(run, "M1")
