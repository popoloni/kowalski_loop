"""With every 2.13 option off, prompts and frozen digests are identical to 2.12 (golden file generated from the 2.12 tree)."""
import json
from pathlib import Path

import pytest

from tests.three_loop import golden_2_12

GOLDEN = json.loads((Path(__file__).parent / "golden_2_12.json").read_text())


@pytest.mark.parametrize("name", sorted(GOLDEN["prompts"]))
def test_prompt_is_identical_to_2_12(name):
    assert golden_2_12.prompt_cases()[name] == GOLDEN["prompts"][name]


def test_frozen_digests_and_executor_prompts_are_identical_to_2_12():
    current = golden_2_12.digest_cases()
    assert current["config_frozen"] == GOLDEN["digests"]["config_frozen"]
    assert current["run_frozen"] == GOLDEN["digests"]["run_frozen"]
    assert current["status"] == GOLDEN["digests"]["status"]
    assert current["executor_prompts"] == GOLDEN["digests"]["executor_prompts"]
