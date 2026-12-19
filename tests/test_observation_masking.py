"""Unit tests for Paper 1: Observation Masking (arXiv:2508.21433)."""

from openhands.sdk.context.view import View
from openhands.sdk.event.llm_convertible import (
    ActionEvent,
    MessageEvent,
    ObservationEvent,
    SystemPromptEvent,
)
from openhands.sdk.llm import Message, MessageToolCall, TextContent, content_to_str
from openhands.sdk.tool import Observation

from safecoder_harness.condensers import (
    MaskedObservation,
    ObservationMaskingCondenser,
    ObservationOffloadStore,
    RetrieveObservationAction,
    RetrieveObservationExecutor,
    register_offload_store,
    verify_tool_call_pairing,
)


class _DummyObs(Observation):
    pass


def _make_turn(i: int, body_len: int = 600) -> tuple[ActionEvent, ObservationEvent]:
    call_id = f"call_{i}"
    act = ActionEvent(
        thought=[TextContent(text=f"step {i}")],
        action=None,
        tool_name="terminal",
        tool_call_id=call_id,
        tool_call=MessageToolCall(id=call_id, name="terminal", arguments="{}", origin="completion"),
        llm_response_id=f"resp_{i}",
        source="agent",
    )
    obs = ObservationEvent(
        observation=_DummyObs.from_text(text=f"OBS_{i}:" + ("x" * body_len)),
        action_id=act.id,
        tool_name="terminal",
        tool_call_id=call_id,
    )
    return act, obs


def _base_events():
    return [
        SystemPromptEvent(system_prompt=TextContent(text="system"), tools=[]),
        MessageEvent(source="user", llm_message=Message(role="user", content=[TextContent(text="fix bug")])),
    ]


def test_sliding_mask_preserves_window_pairing_and_offload_retrieval():
    events = _base_events()
    obs_events = []
    for i in range(6):
        act, obs = _make_turn(i, body_len=500)
        events.extend([act, obs])
        obs_events.append(obs)

    store = ObservationOffloadStore()
    register_offload_store("test_store_1", store)
    cond = ObservationMaskingCondenser(
        mode="sliding",
        recent_window=2,
        keep_first=2,
        min_mask_chars=200,
    )
    cond.attach_store(store)

    view = View(events=events)
    masked_view = cond.condense(view)
    assert isinstance(masked_view, View)

    # First 2 events preserved verbatim
    assert isinstance(masked_view.events[0], SystemPromptEvent)
    assert isinstance(masked_view.events[1], MessageEvent)

    # Strict tool_call_id pairing preserved
    counts = verify_tool_call_pairing(masked_view.events)
    assert counts == {"action_count": 6, "observation_count": 6}

    # First 4 observations masked; last 2 kept verbatim
    out_obs = [e for e in masked_view.events if isinstance(e, ObservationEvent)]
    assert all(isinstance(e.observation, MaskedObservation) for e in out_obs[:4])
    assert all(not isinstance(e.observation, MaskedObservation) for e in out_obs[4:])

    # Retrieve exact full text using event_id
    target_id = obs_events[0].id
    executor = RetrieveObservationExecutor("test_store_1")
    retrieved = executor(RetrieveObservationAction(event_id=target_id, offset=0, max_chars=2000))
    assert not retrieved.is_error
    assert "OBS_0:" in "".join(content_to_str(retrieved.to_llm_content))

    # Original EventLog / View events untouched (non-destructive)
    assert not isinstance(obs_events[0].observation, MaskedObservation)
