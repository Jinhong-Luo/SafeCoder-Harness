"""Observation masking condensers implementing:

1. Paper 1 — "The Complexity Trap" (arXiv:2508.21433): mode="sliding"
2. Paper 2 — "Residency Is Not Enough" (arXiv:2612.11419): mode="batched"
"""

from __future__ import annotations

import json
import threading
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, ClassVar, Literal

from pydantic import Field, PrivateAttr

from openhands.sdk.context.condenser.base import CondenserBase
from openhands.sdk.context.view import View
from openhands.sdk.event.base import LLMConvertibleEvent
from openhands.sdk.event.condenser import Condensation
from openhands.sdk.event.llm_convertible import ActionEvent, ObservationEvent
from openhands.sdk.llm import LLM, TextContent, content_to_str
from openhands.sdk.tool import (
    Action,
    Observation,
    ToolDefinition,
    ToolExecutor,
    register_tool,
)
from openhands.sdk.tool import ToolAnnotations

if TYPE_CHECKING:
    from openhands.sdk.conversation import LocalConversation
    from openhands.sdk.conversation.state import ConversationState

RETRIEVE_TOOL_NAME = "retrieve_observation"


@dataclass(frozen=True)
class OffloadedObservation:
    event_id: str
    tool_name: str
    tool_call_id: str
    full_text: str
    char_count: int


class ObservationOffloadStore:
    """Thread-safe store holding full text of masked observations keyed by event_id."""

    def __init__(self, persist_path: str | Path | None = None) -> None:
        self._lock = threading.Lock()
        self._items: dict[str, OffloadedObservation] = {}
        self._persist_path = Path(persist_path) if persist_path else None
        self.retrieve_calls: int = 0

    def put(self, *, event_id: str, tool_name: str, tool_call_id: str, full_text: str) -> OffloadedObservation:
        with self._lock:
            existing = self._items.get(event_id)
            if existing is not None:
                return existing
            record = OffloadedObservation(
                event_id=event_id,
                tool_name=tool_name,
                tool_call_id=tool_call_id,
                full_text=full_text,
                char_count=len(full_text),
            )
            self._items[event_id] = record
            if self._persist_path is not None:
                self._persist_path.parent.mkdir(parents=True, exist_ok=True)
                data = {k: asdict(v) for k, v in self._items.items()}
                self._persist_path.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
            return record

    def get(self, event_id: str, *, count_metric: bool = True) -> OffloadedObservation | None:
        with self._lock:
            if count_metric:
                self.retrieve_calls += 1
            return self._items.get(event_id)

    def __len__(self) -> int:
        with self._lock:
            return len(self._items)


_STORE_LOCK = threading.Lock()
_STORE_REGISTRY: dict[str, ObservationOffloadStore] = {}


def register_offload_store(store_id: str, store: ObservationOffloadStore) -> None:
    with _STORE_LOCK:
        _STORE_REGISTRY[store_id] = store


def get_offload_store(store_id: str) -> ObservationOffloadStore | None:
    with _STORE_LOCK:
        return _STORE_REGISTRY.get(store_id)


class MaskedObservation(Observation):
    """Compact placeholder replacing an offloaded ObservationEvent payload."""

    event_id: str
    original_tool_name: str
    original_char_count: int
    retrieve_enabled: bool = True

    @property
    def to_llm_content(self) -> Sequence[TextContent]:
        hint = (
            f"Use {RETRIEVE_TOOL_NAME}(event_id='{self.event_id}') to inspect the full output."
            if self.retrieve_enabled
            else "Full output archived in offload store."
        )
        return [
            TextContent(
                text=(
                    f"[Masked observation | event_id={self.event_id} | "
                    f"tool={self.original_tool_name} | "
                    f"orig_chars={self.original_char_count} | {hint}]"
                )
            )
        ]


class RetrieveObservationAction(Action):
    event_id: str = Field(description="Exact event_id from a [Masked observation ...] placeholder.")
    offset: int = Field(default=0, ge=0, description="Character offset to start reading from.")
    max_chars: int = Field(default=4000, ge=1, le=20000, description="Maximum characters to return.")


class RetrieveObservationObservation(Observation):
    event_id: str
    offset: int = 0
    total_chars: int = 0


class RetrieveObservationExecutor(ToolExecutor):
    def __init__(self, store_id: str) -> None:
        self.store_id = store_id

    def __call__(
        self,
        action: RetrieveObservationAction,
        conversation: "LocalConversation | None" = None,  # noqa: ARG002
    ) -> RetrieveObservationObservation:
        store = get_offload_store(self.store_id)
        if store is None:
            return RetrieveObservationObservation.from_text(
                text=f"Offload store '{self.store_id}' not found.", event_id=action.event_id, is_error=True
            )
        record = store.get(action.event_id, count_metric=True)
        if record is None:
            return RetrieveObservationObservation.from_text(
                text=f"No offloaded observation found for event_id='{action.event_id}'.",
                event_id=action.event_id,
                is_error=True,
            )
        slice_text = record.full_text[action.offset : action.offset + action.max_chars]
        end = action.offset + len(slice_text)
        header = (
            f"[Retrieved observation event_id={record.event_id} "
            f"tool={record.tool_name} chars={action.offset}:{end}/{record.char_count}]\n"
        )
        return RetrieveObservationObservation.from_text(
            text=header + slice_text, event_id=record.event_id, offset=action.offset, total_chars=record.char_count
        )


class RetrieveObservationTool(ToolDefinition[RetrieveObservationAction, RetrieveObservationObservation]):
    name: ClassVar[str] = RETRIEVE_TOOL_NAME
    catalog_description: ClassVar[str] = "Retrieve full text of an earlier masked observation by event_id."

    @classmethod
    def create(cls, conv_state: "ConversationState", store_id: str = "default") -> Sequence["RetrieveObservationTool"]:  # noqa: ARG003
        return [
            cls(
                description=(
                    "Retrieve the full original output of a previously masked tool observation. "
                    "Pass the exact `event_id` printed in `[Masked observation | event_id=...]`."
                ),
                action_type=RetrieveObservationAction,
                observation_type=RetrieveObservationObservation,
                annotations=ToolAnnotations(
                    title=RETRIEVE_TOOL_NAME,
                    readOnlyHint=True,
                    destructiveHint=False,
                    idempotentHint=True,
                    openWorldHint=False,
                ),
                executor=RetrieveObservationExecutor(store_id=store_id),
            )
        ]


register_tool(RetrieveObservationTool.name, RetrieveObservationTool)


def _observation_text(event: ObservationEvent) -> str:
    return "".join(content_to_str(event.observation.to_llm_content))


def verify_tool_call_pairing(events: Sequence[LLMConvertibleEvent]) -> dict[str, int]:
    """Verify strict tool_call_id pairing across ActionEvent and ObservationEvent."""
    action_ids = [ev.tool_call_id for ev in events if isinstance(ev, ActionEvent) and ev.tool_call_id]
    obs_ids = [ev.tool_call_id for ev in events if isinstance(ev, ObservationEvent) and ev.tool_call_id]
    action_set, obs_set = set(action_ids), set(obs_ids)
    if orphans := obs_set - action_set:
        raise ValueError(f"Orphan ObservationEvent tool_call_id(s): {sorted(orphans)}")
    if unanswered := action_set - obs_set:
        raise ValueError(f"Unanswered ActionEvent tool_call_id(s): {sorted(unanswered)}")
    if len(action_ids) != len(obs_ids):
        raise ValueError(f"Mismatched tool_call_id counts: actions={len(action_ids)}, obs={len(obs_ids)}")
    return {"action_count": len(action_ids), "observation_count": len(obs_ids)}


class ObservationMaskingCondenser(CondenserBase):
    """Non-destructive observation masking condenser (sliding or batched)."""

    mode: Literal["sliding", "batched"] = "batched"
    recent_window: int = Field(default=3, ge=0)
    keep_first: int = Field(default=2, ge=0)
    min_mask_chars: int = Field(default=300, ge=0)
    batch_k: int = Field(default=4, ge=1)
    char_threshold: int = Field(default=12000, ge=1)
    enable_retrieve_tool: bool = True

    _store: ObservationOffloadStore = PrivateAttr(default_factory=ObservationOffloadStore)
    _committed_masked_ids: set[str] = PrivateAttr(default_factory=set)
    _batch_commit_count: int = PrivateAttr(default=0)
    _total_chars_saved: int = PrivateAttr(default=0)
    _last_masked_count: int = PrivateAttr(default=0)

    def attach_store(self, store: ObservationOffloadStore) -> None:
        self._store = store

    @property
    def store(self) -> ObservationOffloadStore:
        return self._store

    @property
    def batch_commit_count(self) -> int:
        return self._batch_commit_count

    @property
    def committed_masked_ids(self) -> frozenset[str]:
        return frozenset(self._committed_masked_ids)

    def stats(self) -> dict[str, int | str]:
        return {
            "mode": self.mode,
            "committed_masked_events": len(self._committed_masked_ids),
            "batch_commit_count": self._batch_commit_count,
            "offloaded_store_size": len(self._store),
            "retrieve_calls": self._store.retrieve_calls,
            "last_masked_count": self._last_masked_count,
            "last_chars_saved": self._total_chars_saved,
        }

    def handles_condensation_requests(self) -> bool:
        return True

    def _eligible_older_observations(
        self, events: Sequence[LLMConvertibleEvent]
    ) -> list[tuple[ObservationEvent, str]]:
        obs_indices = [
            idx for idx, ev in enumerate(events) if idx >= self.keep_first and isinstance(ev, ObservationEvent)
        ]
        protected = set(obs_indices[-self.recent_window :]) if self.recent_window > 0 else set()
        eligible: list[tuple[ObservationEvent, str]] = []
        for idx in obs_indices:
            if idx in protected:
                continue
            ev = events[idx]
            assert isinstance(ev, ObservationEvent)
            if isinstance(ev.observation, MaskedObservation) or ev.tool_name == RETRIEVE_TOOL_NAME:
                continue
            text = _observation_text(ev)
            if len(text) >= self.min_mask_chars:
                eligible.append((ev, text))
        return eligible

    def _decide_mask_ids(self, eligible: list[tuple[ObservationEvent, str]], force_commit: bool) -> set[str]:
        if self.mode == "sliding":
            newly = [ev for ev, _ in eligible if ev.id not in self._committed_masked_ids]
            if newly:
                for ev in newly:
                    self._committed_masked_ids.add(ev.id)
                self._batch_commit_count += 1
            return {ev.id for ev, _ in eligible}

        pending = [(ev, text) for ev, text in eligible if ev.id not in self._committed_masked_ids]
        pending_chars = sum(len(text) for _, text in pending)
        if pending and (force_commit or len(pending) >= self.batch_k or pending_chars >= self.char_threshold):
            for ev, _ in pending:
                self._committed_masked_ids.add(ev.id)
            self._batch_commit_count += 1
        return set(self._committed_masked_ids)

    def condense(self, view: View, agent_llm: LLM | None = None) -> View | Condensation:  # noqa: ARG002
        events = list(view.events)
        eligible = self._eligible_older_observations(events)
        text_by_id = {ev.id: text for ev, text in eligible}
        mask_ids = self._decide_mask_ids(eligible, force_commit=bool(view.unhandled_condensation_request))

        for ev, full_text in eligible:
            if ev.id in mask_ids:
                self._store.put(
                    event_id=ev.id, tool_name=ev.tool_name, tool_call_id=ev.tool_call_id, full_text=full_text
                )

        new_events: list[LLMConvertibleEvent] = []
        masked_count = 0
        chars_saved = 0
        for ev in events:
            if isinstance(ev, ObservationEvent) and ev.id in mask_ids:
                if ev.id in text_by_id:
                    orig_len = len(text_by_id[ev.id])
                else:
                    rec = self._store.get(ev.id, count_metric=False)
                    orig_len = rec.char_count if rec is not None else len(_observation_text(ev))
                placeholder = MaskedObservation(
                    event_id=ev.id,
                    original_tool_name=ev.tool_name,
                    original_char_count=orig_len,
                    retrieve_enabled=self.enable_retrieve_tool,
                )
                masked_ev = ev.model_copy(update={"observation": placeholder})
                new_events.append(masked_ev)
                masked_count += 1
                chars_saved += max(0, orig_len - len(_observation_text(masked_ev)))
            else:
                new_events.append(ev)

        self._last_masked_count = masked_count
        self._total_chars_saved = chars_saved
        return View(events=new_events, unhandled_condensation_request=False)
