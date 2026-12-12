"""Explicit local context profiles; no transcript edits or memory-limit changes.

The client window is a compaction hint, never an admission decision. The gateway
must still count the complete rendered prompt with the backend's tokenizer.
Claude's documented auto-compact-window override applies a 100k minimum, then
caps that value at the model's context window. Its interaction with a local model
alias must be checked on the installed CLI. The conservative local client-window
hint leaves room for a summary request; it does not guarantee an exact compaction
threshold. Disabled compaction remains supported for short task milestones.

References: https://code.claude.com/docs/en/model-config#values-and-warnings-for-claude-code-auto-compact-window
            https://code.claude.com/docs/en/env-vars
"""
from __future__ import annotations

from llmstack.m4.common import LocalError


PROFILES = {
    "legacy": {"contexts": (4096, 8192), "max_output": 2048,
               "context": 8192, "output": 2048, "compaction": "disabled"},
    "local-16g": {"contexts": (4096, 8192), "max_output": 2048,
                  "context": 8192, "output": 2048, "compaction": "auto"},
    "local-64g": {"contexts": (4096, 8192, 16384, 32768, 49152, 65536), "max_output": 16384,
                  "context": 32768, "output": 4096, "compaction": "auto"},
}


def validate_context_policy(cfg):
    """Validate a normalized config after resources/workflow normalization.

    Missing context_profile means legacy. This function never mutates cfg,
    raises capacity limits, or selects a larger profile from detected hardware.
    """
    profile = cfg.get("context_profile", "legacy")
    if not isinstance(profile, str) or profile not in PROFILES:
        raise LocalError("session.context_profile must be legacy, local-16g or local-64g.")
    limits = PROFILES[profile]
    context, output = cfg.get("context_tokens"), cfg.get("output_tokens")
    if type(context) is not int or context not in limits["contexts"]:
        raise LocalError(f"session.context_tokens is outside the {profile} profile: {limits['contexts']}.")
    if type(output) is not int or not 64 <= output <= limits["max_output"]:
        raise LocalError(f"session.output_tokens must be 64..{limits['max_output']} for {profile}.")
    margin = cfg.get("token_margin")
    if type(margin) is not int or not 64 <= margin <= 512:
        raise LocalError("session.token_margin must be an integer in 64..512.")
    if context - output - margin <= 0:
        raise LocalError("Output plus token margin leaves no room for a rendered input prompt.")
    if profile != "legacy":
        resources = cfg.get("resources", {})
        target = resources.get("target_ram_gib")
        target_matches = (type(target) in (int, float) and
                          (target == 16 if profile == "local-16g" else 64 <= target <= 1024))
        if resources.get("enabled") is not True or not target_matches:
            requirement = "== 16" if profile == "local-16g" else ">= 64"
            raise LocalError(f"{profile} requires an explicit enabled resource policy with target_ram_gib {requirement}; memory limits are never changed automatically.")
    compaction = cfg.get("claude_compaction", "auto")
    if compaction not in ("auto", "disabled"):
        raise LocalError("claude.compaction must be auto or disabled.")
    if profile != "legacy" and compaction == "auto":
        if context - output - margin - max(1024, output) < 2048:
            raise LocalError("Context is too small for the selected output and compaction reserve. Choose a smaller output budget, an allowed larger context, or disabled compaction with short milestones.")


def claude_context_policy(cfg, name=None):
    """Return auditable client hints without transforming conversation history."""
    validate_context_policy(cfg)
    profile = cfg.get("context_profile", "legacy")
    context, output, margin = (cfg[k] for k in ("context_tokens", "output_tokens", "token_margin"))
    compaction = cfg.get("claude_compaction", "auto")
    early = profile != "legacy" and compaction == "auto"
    # A recognized Claude ID can ignore MAX_CONTEXT_TOKENS when compaction is
    # enabled. Refuse that ambiguous launch for new profiles instead of making
    # an unsupported promise about its actual window.
    if early and name and ("claude-" in name.lower() or "[1m]" in name.lower()
                           or name.lower() in {"default", "best", "sonnet", "opus", "haiku", "fable", "opusplan"}):
        raise LocalError("Automatic local context policy requires a neutral local model alias, without a Claude model name or [1m] suffix.")
    reserve = max(1024, output) if early else 0
    input_budget = context - output - margin
    return {
        "profile": profile,
        "backend_context_tokens": context,
        "output_tokens": output,
        "token_margin": margin,
        "max_rendered_input_tokens": input_budget,
        "compaction": compaction,
        "compaction_reserve_tokens": reserve,
        "client_context_tokens": input_budget - reserve if early else context,
        "compaction_owner": "Claude client" if compaction == "auto" else "disabled",
        "transcript_policy": "No gateway truncation of messages or tool results",
        "admission": "Full rendered-prompt tokenizer count at the gateway remains authoritative",
        "client_support": "Documented environment contract; installed-client compaction not integration-verified",
    }
