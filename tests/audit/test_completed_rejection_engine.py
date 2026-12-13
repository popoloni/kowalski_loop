"""Engine-level behaviour of a completed rejection: native budget settlement and session state."""
import pytest

from llmstack.m4.common import CompletedRejection, LocalError


def rejection(code="invalid_tool_call"):
    return CompletedRejection(f"oMLX completed the generation but rejected its own output ({code}).", 502)


# ---- through the real engine: budget settlement and session state ------------------------------------------------------

from test_backend_dashboard import generate, wired
from test_unified import configured  # noqa: F401  (fixture)


def test_a_completed_rejection_settles_the_native_budget_as_known_and_leaves_the_session_usable(configured, monkeypatch):
    from llmstack.three_loop import native_budget
    cfg, state, engine, response = wired(configured)
    settled, calls = [], []
    monkeypatch.setattr(native_budget, "reserve", lambda cfg_, count, maximum: {"id": "r", "input_tokens": count, "output_reserve": maximum})
    monkeypatch.setattr(native_budget, "settle", lambda cfg_, reservation, response=None, *, uncertain=False: settled.append((response, uncertain)))

    def requester(*args, **kwargs):
        calls.append(1)
        if len(calls) == 1:
            raise rejection()
        return response

    engine.requester = requester
    assert generate(engine) == response
    assert len(calls) == 2 and not engine.poisoned
    assert settled[0] == (None, False) and settled[1][1] is False


def test_any_other_server_error_still_leaves_the_reservation_uncertain_and_poisons(configured, monkeypatch):
    from llmstack.three_loop import native_budget
    cfg, state, engine, response = wired(configured)
    settled = []
    monkeypatch.setattr(native_budget, "reserve", lambda cfg_, count, maximum: {"id": "r", "input_tokens": count, "output_reserve": maximum})
    monkeypatch.setattr(native_budget, "settle", lambda cfg_, reservation, response=None, *, uncertain=False: settled.append((response, uncertain)))

    def requester(*args, **kwargs):
        raise LocalError("oMLX returned an error object (x): boom", 502)

    engine.requester = requester
    with pytest.raises(LocalError):
        generate(engine)
    assert engine.poisoned and settled == [(None, True)]
