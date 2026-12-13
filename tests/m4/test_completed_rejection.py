"""A native response the server itself declared unusable (completed, nothing executed) is not an uncertain inference."""
import pytest

from llmstack.m4 import gateway, protocol
from llmstack.m4.common import LocalError


def rejection(code="invalid_tool_call"):
    from llmstack.m4.common import CompletedRejection
    return CompletedRejection(f"oMLX completed the generation but rejected its own output ({code}).", 502)


def test_the_empty_completion_error_is_one_kind_of_completed_rejection():
    from llmstack.m4.common import CompletedRejection
    assert issubclass(protocol.EmptyCompletionError, CompletedRejection) and issubclass(CompletedRejection, LocalError)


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


def test_one_rejected_tool_call_is_retried_once_without_poisoning_the_session():
    engine = StubEngine([rejection(), {"ok": 1}])
    assert engine.generate({}) == {"ok": 1}
    assert engine.calls == 2 and not engine.poisoned and engine.events == ["completed_rejection_retry"]


def test_two_rejections_in_a_row_are_fatal_and_poison_the_session():
    engine = StubEngine([rejection(), rejection("incomplete_tool_call")])
    with pytest.raises(LocalError):
        engine.generate({})
    assert engine.calls == 2 and engine.poisoned and engine.state["generation_state_uncertain"] is True


def test_a_rejection_followed_by_a_different_error_is_not_retried_again():
    engine = StubEngine([rejection(), LocalError("boom", 502)])
    with pytest.raises(LocalError, match="boom"):
        engine.generate({})
    assert engine.calls == 2


def test_the_empty_completion_retry_keeps_its_own_event_name():
    engine = StubEngine([protocol.EmptyCompletionError("empty", 502), {"ok": 1}])
    engine.generate({})
    assert engine.events == ["empty_completion_retry"]
