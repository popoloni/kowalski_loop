import json
from pathlib import Path

from llmstack.three_loop.reference import config, verify


def test_artifacts_expand_before_real_verifier_and_survive_disposable_workspace(tmp_path):
    project = tmp_path / "project"
    tests = project / "hidden_tests"
    tests.mkdir(parents=True)
    (project / "SPEC.md").write_text("## M1 — Fixture\n- **AC-1.1** Works.\n")
    script = tests / "runner.py"
    script.write_text('''import json
import os
from pathlib import Path
import sys

artifacts, workspace, report = map(Path, sys.argv[1:])
assert artifacts.is_absolute() and artifacts.is_dir()
assert os.environ["FIXTURE_ARTIFACTS"] == str(artifacts)
evidence = artifacts / "browser"
evidence.mkdir()
(evidence / "capture.txt").write_text("fixture captured evidence")
(evidence / "metadata.json").write_text(json.dumps({"workspace": str(workspace)}))
(workspace / "source.txt").write_text("verifier mutation in disposable copy")
report.write_text(json.dumps({"results": [{"id": "AC-1.1", "milestone": "M1", "pass": True}]}))
''')
    project_config = project / "threeloop.json"
    project_config.write_text(json.dumps({
        "verify": {
            "tests": "hidden_tests", "report": "json", "timeout_s": 10,
            "command": ["{python}", "{tests}/runner.py", "{artifacts}", "{workspace}", "{report}"],
        }
    }))
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    (workspace / "source.txt").write_text("original source")
    output = tmp_path / "run" / "attempt_01" / "verify.json"
    assert not output.parent.exists()

    cfg = config.load(project_config)
    cfg.raw["verify"]["env"] = {"FIXTURE_ARTIFACTS": "{artifacts}"}
    result = verify.run(cfg, workspace, ["M1"], output)

    assert result["summary"]["passed"] == result["summary"]["total"] == 1
    assert (output.parent / "browser" / "capture.txt").read_text() == "fixture captured evidence"
    temporary_workspace = Path(json.loads((output.parent / "browser" / "metadata.json").read_text())["workspace"])
    assert temporary_workspace != workspace and not temporary_workspace.exists()
    assert (workspace / "source.txt").read_text() == "original source"
    assert output.is_file() and (output.parent / "verify_log.txt").is_file()
