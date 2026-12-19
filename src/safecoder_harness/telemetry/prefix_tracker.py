"""Exact local prefix-reuse tracker & condenser tracing wrapper."""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass
from typing import Any

from pydantic import PrivateAttr

from openhands.sdk.context.condenser.base import CondenserBase
from openhands.sdk.context.view import View
from openhands.sdk.event.base import LLMConvertibleEvent
from openhands.sdk.event.condenser import Condensation
from openhands.sdk.llm import LLM, Message


def serialize_messages_for_prefix(messages: list[Message]) -> tuple[list[str], str]:
    """Deterministically serialize OpenAI-style messages for LCP comparison."""
    serialized_parts: list[str] = []
    for msg in messages:
        payload = msg.model_dump(mode="json", exclude_none=True)
        serialized_parts.append(
            json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        )
    return serialized_parts, "\n".join(serialized_parts)


def _longest_common_prefix_len(a: str, b: str) -> int:
    limit = min(len(a), len(b))
    return min(len(os.path.commonprefix([a, b])), limit)


@dataclass
class PrefixTurnMetrics:
    turn: int
    prompt_chars: int
    prev_prompt_chars: int
    lcp_chars: int
    lcp_ratio: float
    shared_prefix_messages: int
    prev_message_count: int
    message_count: int
    prefix_broken: bool


class PrefixTracker:
    """Tracks per-turn prompt prefix stability across a conversation."""

    def __init__(self) -> None:
        self._prev_parts: list[str] | None = None
        self._prev_text: str | None = None
        self.turns: list[PrefixTurnMetrics] = []
        self.condensation_events: int = 0

    def record_view(self, view: View) -> PrefixTurnMetrics:
        messages = LLMConvertibleEvent.events_to_messages(list(view.events))
        parts, full_text = serialize_messages_for_prefix(messages)
        turn_idx = len(self.turns) + 1

        if self._prev_text is None or self._prev_parts is None:
            metrics = PrefixTurnMetrics(
                turn=turn_idx,
                prompt_chars=len(full_text),
                prev_prompt_chars=0,
                lcp_chars=0,
                lcp_ratio=1.0,
                shared_prefix_messages=0,
                prev_message_count=0,
                message_count=len(parts),
                prefix_broken=False,
            )
        else:
            lcp = _longest_common_prefix_len(self._prev_text, full_text)
            prev_len = len(self._prev_text)
            lcp_ratio = (lcp / prev_len) if prev_len > 0 else 1.0
            shared_msgs = 0
            for prev_m, cur_m in zip(self._prev_parts, parts):
                if prev_m == cur_m:
                    shared_msgs += 1
                else:
                    break
            metrics = PrefixTurnMetrics(
                turn=turn_idx,
                prompt_chars=len(full_text),
                prev_prompt_chars=prev_len,
                lcp_chars=lcp,
                lcp_ratio=round(lcp_ratio, 6),
                shared_prefix_messages=shared_msgs,
                prev_message_count=len(self._prev_parts),
                message_count=len(parts),
                prefix_broken=(lcp < prev_len),
            )

        self._prev_parts = parts
        self._prev_text = full_text
        self.turns.append(metrics)
        return metrics

    def record_condensation(self) -> None:
        self.condensation_events += 1

    def summary(self) -> dict[str, Any]:
        subsequent = [t for t in self.turns if t.turn > 1]
        if subsequent:
            mean_lcp_ratio = sum(t.lcp_ratio for t in subsequent) / len(subsequent)
            min_lcp_ratio = min(t.lcp_ratio for t in subsequent)
            prefix_breaks = sum(1 for t in subsequent if t.prefix_broken)
            total_prev = sum(t.prev_prompt_chars for t in subsequent)
            total_lcp = sum(t.lcp_chars for t in subsequent)
            weighted_lcp_ratio = (total_lcp / total_prev) if total_prev > 0 else 1.0
        else:
            mean_lcp_ratio = 1.0
            min_lcp_ratio = 1.0
            prefix_breaks = 0
            weighted_lcp_ratio = 1.0
        return {
            "llm_view_turns": len(self.turns),
            "subsequent_turns": len(subsequent),
            "mean_lcp_ratio": round(mean_lcp_ratio, 4),
            "weighted_lcp_ratio": round(weighted_lcp_ratio, 4),
            "min_lcp_ratio": round(min_lcp_ratio, 4),
            "prefix_break_count": prefix_breaks,
            "condensation_events": self.condensation_events,
            "peak_prompt_chars": max((t.prompt_chars for t in self.turns), default=0),
            "total_prompt_chars": sum(t.prompt_chars for t in self.turns),
            "turns": [asdict(t) for t in self.turns],
        }


class TracingCondenser(CondenserBase):
    """Wraps any CondenserBase to measure exact prompt prefix stability per turn."""

    inner: CondenserBase
    _tracker: PrefixTracker = PrivateAttr(default_factory=PrefixTracker)

    def attach_tracker(self, tracker: PrefixTracker) -> None:
        self._tracker = tracker

    @property
    def tracker(self) -> PrefixTracker:
        return self._tracker

    def handles_condensation_requests(self) -> bool:
        return self.inner.handles_condensation_requests()

    def get_llm(self) -> LLM | None:
        return self.inner.get_llm()

    def condense(self, view: View, agent_llm: LLM | None = None) -> View | Condensation:
        result = self.inner.condense(view, agent_llm=agent_llm)
        if isinstance(result, Condensation):
            self._tracker.record_condensation()
        else:
            self._tracker.record_view(result)
        return result
