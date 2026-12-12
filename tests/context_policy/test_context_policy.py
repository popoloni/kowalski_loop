"""Synthetic context-policy regressions; no installed client or model is run."""
from copy import deepcopy
import json

import pytest

from llmstack.context_budget import claude_context_policy, validate_context_policy
from llmstack.managed_config import default_config, load_config, write_config
from llmstack.m4.claude import claude_env
from llmstack.m4.common import LocalError
from llmstack.m4.gateway import Engine
from llmstack.m4.settings import get_key
from llmstack.tools.set_context_budget import update


@pytest.fixture
def config_file(tmp_path):
    path = tmp_path / "llmstack_config.json"
    raw = default_config(lab=tmp_path / "lab")
    raw["session"]["state_dir"] = str(tmp_path / "state")
    raw["resources"] = {
        "enabled": True, "target_ram_gib": 16, "os_reserve_gib": 4,
        "native_limit_gib": 10, "mlx_memory_gib": 8, "mlx_cache_mib": 512,
        "poll_seconds": .25, "max_swap_growth_gib": 1, "min_host_available_gib": 4,
    }
    write_config(path, raw)
    return path


def enable_64g(path):
    raw = json.loads(path.read_text())
    raw["resources"] = {
        "enabled": True, "target_ram_gib": 64, "os_reserve_gib": 8,
        "native_limit_gib": 50, "mlx_memory_gib": 46, "mlx_cache_mib": 512,
        "poll_seconds": .25, "max_swap_growth_gib": 1, "min_host_available_gib": 4,
    }
    write_config(path, raw)


def test_legacy_defaults_are_unchanged_on_large_target(config_file):
    enable_64g(config_file)
    before = config_file.read_bytes()
    report = update(config_file)
    assert report["after"] == {"context_tokens": 8192, "output_tokens": 2048,
                               "compaction": "disabled"}
    assert report["context_policy"]["profile"] == "legacy"
    assert config_file.read_bytes() == before
    cfg = load_config(config_file)
    assert cfg["context_tokens"] == 4096
    assert claude_context_policy(cfg)["client_context_tokens"] == 4096


def test_64g_requires_explicit_resource_policy(config_file):
    before = config_file.read_bytes()
    with pytest.raises(LocalError, match="explicit enabled resource policy"):
        update(config_file, profile="local-64g", apply=True)
    assert config_file.read_bytes() == before
    assert not list(config_file.parent.glob("*.bak"))


def test_profile_plan_and_apply_preserve_resources_and_models(config_file):
    enable_64g(config_file)
    before = config_file.read_bytes()
    raw = json.loads(before)
    plan = update(config_file, profile="local-64g")
    assert config_file.read_bytes() == before
    assert not list(config_file.parent.glob("*.bak"))
    assert plan["after"] == {"context_tokens": 32768, "output_tokens": 4096,
                             "compaction": "auto", "context_profile": "local-64g"}
    report = update(config_file, profile="local-64g", apply=True)
    after = json.loads(config_file.read_text())
    assert after["resources"] == raw["resources"]
    assert after["models"] == raw["models"]
    assert after["hardware"] == raw["hardware"]
    assert report["max_rendered_input_at_full_output_budget"] == 28544
    assert report["context_policy"]["client_context_tokens"] == 24448
    assert report["context_policy"]["compaction_reserve_tokens"] == 4096


def test_16g_profile_cannot_silently_use_64g_window(config_file):
    update(config_file, profile="local-16g", apply=True)
    cfg = load_config(config_file)
    assert cfg["context_tokens"] == 8192 and cfg["output_tokens"] == 2048
    assert claude_context_policy(cfg)["client_context_tokens"] == 3968
    before = config_file.read_bytes()
    with pytest.raises(LocalError):
        update(config_file, profile="local-16g", context=32768, apply=True)
    assert config_file.read_bytes() == before


def test_16g_label_requires_actual_16g_capacity_policy(config_file):
    enable_64g(config_file)
    before = config_file.read_bytes()
    with pytest.raises(LocalError, match="target_ram_gib == 16"):
        update(config_file, profile="local-16g", apply=True)
    assert config_file.read_bytes() == before


def test_auto_compaction_refuses_impossible_reserve(config_file):
    with pytest.raises(LocalError, match="too small"):
        update(config_file, profile="local-16g", context=4096, output=2048)
    report = update(config_file, profile="local-16g", context=4096,
                    output=2048, compaction="disabled")
    assert report["context_policy"]["client_context_tokens"] == 4096


def test_disabled_compaction_still_requires_input_budget(config_file):
    enable_64g(config_file)
    with pytest.raises(LocalError, match="no room"):
        update(config_file, profile="local-64g", context=4096,
               output=4096, compaction="disabled")


@pytest.mark.parametrize("override", [True, 16384, 32768])
def test_legacy_rejects_unrequested_large_context(config_file, override):
    with pytest.raises(LocalError):
        update(config_file, context=override)


def test_client_uses_reserved_window_without_changing_config(config_file, monkeypatch):
    enable_64g(config_file)
    update(config_file, profile="local-64g", apply=True)
    cfg = load_config(config_file)
    get_key(cfg, create=True)
    before = deepcopy(cfg)
    for key in ("DISABLE_COMPACT", "DISABLE_AUTO_COMPACT", "CLAUDE_CODE_AUTO_COMPACT_WINDOW",
                "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE", "CLAUDE_CODE_DISABLE_UNKNOWN_MODEL_WINDOW_ENFORCEMENT"):
        monkeypatch.setenv(key, "1000000")
    env = claude_env(cfg, cfg["active_model"])
    assert env["CLAUDE_CODE_MAX_CONTEXT_TOKENS"] == "24448"
    assert env["CLAUDE_CODE_MAX_OUTPUT_TOKENS"] == "4096"
    assert "DISABLE_COMPACT" not in env
    assert "CLAUDE_CODE_AUTO_COMPACT_WINDOW" not in env  # documented minimum is 100k
    assert "CLAUDE_AUTOCOMPACT_PCT_OVERRIDE" not in env
    assert "CLAUDE_CODE_DISABLE_UNKNOWN_MODEL_WINDOW_ENFORCEMENT" not in env
    assert cfg == before


@pytest.mark.parametrize("name", ["claude-opus-4-8", "my-claude-sonnet", "local[1m]", "opus"])
def test_early_compaction_rejects_ambiguous_model_alias(config_file, name):
    update(config_file, profile="local-16g", apply=True)
    with pytest.raises(LocalError, match="neutral local model alias"):
        claude_context_policy(load_config(config_file), name)


@pytest.mark.parametrize("extra, admitted", [(0, True), (1, False)])
def test_exact_native_token_count_remains_final_and_preserves_tools(config_file, extra, admitted):
    enable_64g(config_file)
    update(config_file, profile="local-64g", apply=True)
    cfg = load_config(config_file)
    policy = claude_context_policy(cfg)
    count = policy["max_rendered_input_tokens"] + extra
    counted, submitted = [], []
    messages = [
        {"role": "user", "content": "Inspect the requested file"},
        {"role": "assistant", "content": None, "tool_calls": [
            {"id": "call_1", "type": "function", "function": {"name": "Read", "arguments": '{"path":"a.py"}'}}]},
        {"role": "tool", "tool_call_id": "call_1", "content": "FULL_TOOL_RESULT:" + "x" * 10000},
    ]
    original = deepcopy(messages)
    def counter(payload):
        counted.append(deepcopy(payload))
        return count
    def requester(url, payload, **kwargs):
        submitted.append(deepcopy(payload))
        return {"model": cfg["models"][cfg["active_model"]]["api_model"],
                "choices": [{"message": {"role": "assistant", "content": "Done"}, "finish_reason": "stop"}],
                "usage": {"prompt_tokens": count, "completion_tokens": 1}}
    engine = Engine(cfg, cfg["active_model"], "synthetic-key", counter=counter, requester=requester)
    request = {"model": cfg["active_model"], "messages": messages, "max_tokens": 4096}
    if admitted:
        engine.generate(request)
        assert submitted[0]["messages"] == original
    else:
        with pytest.raises(LocalError, match="prompt is too long"):
            engine.generate(request)
    assert counted[0]["messages"] == original and messages == original
    assert bool(submitted) is admitted
    assert not engine.poisoned


def test_validation_rejects_bool_capacity_and_preserves_input():
    cfg = {"context_profile": "local-64g", "context_tokens": 32768, "output_tokens": 4096,
           "token_margin": 128, "claude_compaction": "auto",
           "resources": {"enabled": True, "target_ram_gib": True}}
    before = deepcopy(cfg)
    with pytest.raises(LocalError):
        validate_context_policy(cfg)
    assert cfg == before
