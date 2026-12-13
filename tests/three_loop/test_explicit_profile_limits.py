"""Explicit progressive limits; no native, HTTP, CLI or game execution."""
import copy

import pytest

from llmstack.context_budget import PROFILES, claude_context_policy
from llmstack.managed_config import default_config, normalize
from llmstack.m4.common import LocalError
from llmstack.three_loop.ledger import DEFAULT_LIMITS, Ledger, validate_limits
from llmstack.workflows.resources import policy16


def explicit_profile(tmp_path):
    raw = default_config(tmp_path / "lab")
    raw["resources"] = dict(policy16(), target_ram_gib=64, os_reserve_gib=8,
                            native_limit_gib=50, mlx_memory_gib=46, mlx_cache_mib=512,
                            native_limit_tolerance_percent=10)
    raw["session"].update(context_profile="local-64g", context_tokens=32768,
                          output_tokens=4096, token_margin=128)
    raw["claude"].update(max_turns=48, timeout_seconds=3600, compaction="disabled",
                         read_max_tokens=1500, tools=["Read", "Edit", "Write", "Glob", "Grep"])
    raw["workflow"] = {
        "startup": "serve", "engine": "three_loop", "workspace_approved": True,
        "allow_verification_code": True, "allow_agent_edits": True,
        "three_loop": {"project_config": "fixture/threeloop.json", "run_dir": "run",
                       "max_run_seconds": 3600, "max_native_calls": 120,
                       "max_total_tokens": 2000000, "max_attempts": 2}}
    return raw


def test_explicit_48_turns_and_trial_budgets_normalize_without_changing_defaults(tmp_path):
    raw = explicit_profile(tmp_path)
    before = copy.deepcopy(raw)
    cfg = normalize(raw, tmp_path / "llmstack_config.json")
    assert cfg["claude_max_turns"] == 48
    assert {key: cfg["workflow"]["three_loop"][key] for key in DEFAULT_LIMITS} == {
        "max_run_seconds": 3600, "max_native_calls": 120,
        "max_total_tokens": 2000000, "max_attempts": 2}
    assert cfg["resources"] == before["resources"]
    assert cfg["context_tokens"] == 32768 and cfg["output_tokens"] == 4096
    assert raw == before
    assert default_config()["claude"]["max_turns"] == 12
    assert DEFAULT_LIMITS["max_attempts"] == 4
    assert PROFILES["local-64g"]["context"] == 32768
    assert not (tmp_path / "run").exists()


@pytest.mark.parametrize("value", [61, 0, True, False, 60.0, "60", None])
def test_cli_turn_bound_rejects_larger_or_noninteger_values(tmp_path, value):
    raw = explicit_profile(tmp_path)
    raw["claude"]["max_turns"] = value
    with pytest.raises(LocalError, match=r"claude.max_turns.*1\.\.60"):
        normalize(raw, tmp_path / "llmstack_config.json")


@pytest.mark.parametrize("compaction,client,reserve", [
    ("disabled", 49152, 0), ("auto", 40832, 4096)])
def test_49k_is_explicit_with_exact_output_and_summary_headroom(tmp_path, compaction, client, reserve):
    raw = explicit_profile(tmp_path)
    raw["session"]["context_tokens"] = 49152
    raw["claude"]["compaction"] = compaction
    before = copy.deepcopy(raw)
    cfg = normalize(raw, tmp_path / "llmstack_config.json")
    policy = claude_context_policy(cfg, "neutral-local-model")
    assert policy["backend_context_tokens"] == 49152
    assert policy["max_rendered_input_tokens"] == 44928
    assert policy["output_tokens"] == 4096
    assert policy["token_margin"] == 128
    assert policy["client_context_tokens"] == client
    assert policy["compaction_reserve_tokens"] == reserve
    assert cfg["resources"] == before["resources"] and raw == before


@pytest.mark.parametrize("profile", ["legacy", "local-16g"])
def test_49k_does_not_expand_other_profiles(tmp_path, profile):
    raw = explicit_profile(tmp_path)
    raw["session"].update(context_profile=profile, context_tokens=49152, output_tokens=2048)
    with pytest.raises(LocalError, match="Context size is not allowed"):
        normalize(raw, tmp_path / "llmstack_config.json")


@pytest.mark.parametrize("context", [32769, 49151, 49153, 65535, 65537, 81920, 49152.0, True])
def test_unlisted_contexts_remain_rejected(tmp_path, context):
    raw = explicit_profile(tmp_path)
    raw["session"]["context_tokens"] = context
    with pytest.raises(LocalError, match="Context size is not allowed"):
        normalize(raw, tmp_path / "llmstack_config.json")


@pytest.mark.parametrize("enabled,target", [(False, 64), (True, 16)])
def test_49k_keeps_explicit_resource_guard(tmp_path, enabled, target):
    raw = explicit_profile(tmp_path)
    raw["session"]["context_tokens"] = 49152
    raw["resources"] = dict(policy16(), enabled=enabled, target_ram_gib=target)
    with pytest.raises(LocalError, match="resource policy|local-64g requires"):
        normalize(raw, tmp_path / "llmstack_config.json")


@pytest.mark.parametrize("attempts", [2, 4, 6, 8])
def test_normalized_and_persistent_attempt_caps_agree(tmp_path, attempts):
    raw = explicit_profile(tmp_path)
    raw["workflow"]["three_loop"]["max_attempts"] = attempts
    cfg = normalize(raw, tmp_path / "llmstack_config.json")
    limits = {key: cfg["workflow"]["three_loop"][key] for key in DEFAULT_LIMITS}
    path = tmp_path / "ledger.json"
    ledger = Ledger(path, limits)
    before = path.read_bytes()
    assert ledger.limits["max_attempts"] == attempts
    assert Ledger(path, limits).limits == limits
    assert path.read_bytes() == before
    with pytest.raises(LocalError, match="Run budget changed"):
        Ledger(path, dict(limits, max_attempts=1))
    assert path.read_bytes() == before


@pytest.mark.parametrize("attempts", [9, 0, True, False, 8.0, "8", None])
def test_role_ledger_rejects_larger_or_noninteger_attempt_caps(attempts):
    with pytest.raises(LocalError):
        validate_limits({"max_attempts": attempts})
