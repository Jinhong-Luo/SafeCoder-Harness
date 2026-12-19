"""Unit tests for Paper 2: Batched Prefix-Cache-Preserving Masking (arXiv:2612.11419)."""

from openhands.sdk.context.view import View
from openhands.sdk.event.llm_convertible import (
    ActionEvent,
    MessageEvent,
    ObservationEvent,
    SystemPromptEvent,
)
from openhands.sdk.llm import Message, MessageToolCall, TextContent

from safecoder_harness.condensers import MaskedObservation, ObservationMaskingCondenser
from safecoder_harness.telemetry import PrefixTracker, TracingCondenser
from openhands.sdk.tool import Observation


class _DummyObs(Observation):
    pass


def _append_turn(events: list, i: int, body_len: int = 800) -> None:
    call_id = f"c_{i}"
    act = ActionEvent(
        thought=[TextContent(text=f"inspect {i}")],
        action=None,
        tool_name="terminal",
        tool_call_id=call_id,
        tool_call=MessageToolCall(id=call_id, name="terminal", arguments="{}", origin="completion"),
        llm_response_id=f"r_{i}",
        source="agent",
    )
    obs = ObservationEvent(
        observation=_DummyObs.from_text(text=f"LINE_{i} " + ("payload " * (body_len // 8))),
        action_id=act.id,
        tool_name="terminal",
        tool_call_id=call_id,
    )
    events.extend([act, obs])


def _run_trace(mode: str, batch_k: int = 4, char_threshold: int = 100000) -> tuple[dict, int]:
    events = [
        SystemPromptEvent(system_prompt=TextContent(text="system prompt"), tools=[]),
        MessageEvent(source="user", llm_message=Message(role="user", content=[TextContent(text="task")])),
    ]
    inner = ObservationMaskingCondenser(
        mode=mode,  # type: ignore[arg-type]
        recent_window=2,
        keep_first=2,
        min_mask_chars=200,
        batch_k=batch_k,
        char_threshold=char_threshold,
    )
    tracker = PrefixTracker()
    wrapped = TracingCondenser(inner=inner)
    wrapped.attach_tracker(tracker)

    for step in range(10):
        _append_turn(events, step)
        wrapped.condense(View(events=list(events)))

    return tracker.summary(), inner.batch_commit_count


def test_batched_has_fewer_prefix_breaks_and_higher_lcp_than_sliding():
    sliding_sum, sliding_commits = _run_trace("sliding")
    batched_sum, batched_commits = _run_trace("batched", batch_k=4)

    assert sliding_commits > batched_commits
    assert batched_sum["prefix_break_count"] < sliding_sum["prefix_break_count"]
    assert batched_sum["weighted_lcp_ratio"] > sliding_sum["weighted_lcp_ratio"]


def test_batched_triggers_on_char_threshold():
    events = [
        SystemPromptEvent(system_prompt=TextContent(text="sys"), tools=[]),
        MessageEvent(source="user", llm_message=Message(role="user", content=[TextContent(text="go")])),
    ]
    cond = ObservationMaskingCondenser(
        mode="batched",
        recent_window=1,
        keep_first=2,
        min_mask_chars=100,
        batch_k=100,
        char_threshold=1500,
    )
    for i in range(4):
        _append_turn(events, i, body_len=1000)
    out = cond.condense(View(events=events))
    assert isinstance(out, View)
    assert cond.batch_commit_count == 1
    masked = [e for e in out.events if isinstance(e, ObservationEvent) and isinstance(e.observation, MaskedObservation)]
    assert len(masked) == 3
