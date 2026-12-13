"""Earlier Qwen4 changes now in the tree: only the latest turn's reasoning is resent, and one empty reply is retried."""
import json

import pytest

from llmstack.m4 import gateway, protocol
from llmstack.m4.common import LocalError


def turn(i, thought):
    signature = protocol._thinking_signature(thought)
    return [{"role": "assistant", "content": [{"type": "thinking", "thinking": thought, "signature": signature},
                                               {"type": "tool_use", "id": f"t{i}", "name": "Read", "input": {"file_path": f"/w/{i}"}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": f"t{i}", "content": f"result {i}"}]}]


def request():
    messages = [{"role": "user", "content": "task"}]
    for i, thought in enumerate(("think A", "think B", "think C")):
        messages += turn(i, thought)
    return {"model": "m", "max_tokens": 100, "messages": messages, "tools": []}


def reasoning(mode=None):
    kwargs = {} if mode is None else {"reasoning_history": mode}
    out = protocol.anthropic_to_openai(request(), alias="m", api_model="m", reasoning_enabled=True,
                                       thinking_budget_tokens=4096, **kwargs)
    return [m.get("reasoning_content") for m in out["messages"] if m["role"] == "assistant"]


def test_only_the_latest_turns_reasoning_is_forwarded_by_default():
    assert reasoning() == [None, None, "think C"] == reasoning("latest")


def test_all_mode_restores_the_previous_behaviour():
    assert reasoning("all") == ["think A", "think B", "think C"]


def test_an_older_tampered_signature_is_still_refused_even_though_it_is_not_forwarded():
    bad = request()
    bad["messages"][1]["content"][0]["thinking"] = "tampered"
    with pytest.raises(LocalError):
        protocol.anthropic_to_openai(bad, alias="m", api_model="m", reasoning_enabled=True, thinking_budget_tokens=4096)


def test_unknown_history_mode_is_refused():
    with pytest.raises(LocalError):
        reasoning("some")


def empty_choice():
    return {"choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "", "reasoning_content": "t"}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 2048}, "model": "m"}


def test_a_reasoning_only_reply_is_a_distinct_completed_error():
    with pytest.raises(protocol.EmptyCompletionError) as info:
        protocol.openai_to_anthropic(empty_choice(), alias="a", allowed_tools={"Read"}, reasoning_enabled=True)
    assert info.value.status == 502 and isinstance(info.value, LocalError)


class StubEngine(gateway.Engine):
    def __init__(self, outcomes):
        self.outcomes, self.calls, self.poisoned, self.events, self.state = list(outcomes), 0, False, [], {}

    def emit(self, name, **values):
        self.events.append(name)

    def update(self, **values):
        self.state.update(values)

    def _generate_once(self, payload, *, internal_headroom=False):
        self.calls += 1
        outcome = self.outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome


def empty():
    return protocol.EmptyCompletionError("Completed reasoning without a final answer or tool call.", 502)


def test_one_empty_reply_is_retried_once_without_poisoning_the_session():
    engine = StubEngine([empty(), {"ok": 1}])
    assert engine.generate({}) == {"ok": 1}
    assert engine.calls == 2 and not engine.poisoned and engine.events == ["empty_completion_retry"]


def test_two_empty_replies_in_a_row_are_fatal_as_before():
    engine = StubEngine([empty(), empty()])
    with pytest.raises(protocol.EmptyCompletionError):
        engine.generate({})
    assert engine.calls == 2 and engine.poisoned and engine.state["generation_state_uncertain"] is True


def test_other_errors_are_never_retried():
    engine = StubEngine([LocalError("boom", 502)])
    with pytest.raises(LocalError):
        engine.generate({})
    assert engine.calls == 1


# ---- reasoning fields by mode ------------------------------------------------------------------------------------------

def reasoning_response(field, text="internal thoughts"):
    return {"choices": [{"index": 0, "finish_reason": "stop", "message": {"role": "assistant", "content": "ok", field: text}}],
            "usage": {"prompt_tokens": 5, "completion_tokens": 2}, "model": "m"}


@pytest.mark.parametrize("field", ["reasoning", "reasoning_content", "thinking"])
def test_any_reasoning_field_is_unexpected_reasoning_without_thinking(field):
    with pytest.raises(LocalError, match="Unexpected reasoning") as info:
        protocol.openai_to_anthropic(reasoning_response(field), alias="a", allowed_tools=set(), reasoning_enabled=False)
    assert info.value.status == 502 and "internal thoughts" not in str(info.value)


@pytest.mark.parametrize("field", ["reasoning", "thinking"])
def test_with_thinking_only_reasoning_content_is_a_supported_representation(field):
    with pytest.raises(LocalError, match="Unsupported native reasoning representation"):
        protocol.openai_to_anthropic(reasoning_response(field), alias="a", allowed_tools=set(), reasoning_enabled=True)
    out = protocol.openai_to_anthropic(reasoning_response("reasoning_content"), alias="a", allowed_tools=set(), reasoning_enabled=True)
    assert out["content"][0]["type"] == "thinking"


@pytest.mark.parametrize("field", ["reasoning", "reasoning_content", "thinking"])
def test_empty_reasoning_fields_are_ignored_without_thinking(field):
    out = protocol.openai_to_anthropic(reasoning_response(field, ""), alias="a", allowed_tools=set(), reasoning_enabled=False)
    assert [block["type"] for block in out["content"]] == ["text"]
