"""Generic durable-receipt + state-hash-verification wrapper for any stateful tool.

Extracts the 4-state machine (PENDING / COMMITTED / DRIFT_DETECTED / FAILED) into
a scenario-agnostic `ReliableToolExecutor(inner, state_probe)` without modifying
`safe_file_editor.py`, reusing `ActionReceiptLedger`, `ReceiptEntry`, `FaultInjector`,
and `SimulatedPreAckCrashError` verbatim.
"""

from __future__ import annotations

import time
from collections.abc import Callable
from typing import Generic, Protocol, TypeVar

from safecoder_harness.config import RecoveryMode
from safecoder_harness.tools.safe_file_editor import (
    ActionReceiptLedger,
    FaultInjector,
    ReceiptEntry,
    SimulatedPreAckCrashError,
)

ActionT = TypeVar("ActionT")
ObsT = TypeVar("ObsT")


class StateProbe(Protocol[ActionT]):
    """Domain-specific state hashing hook plugged into ReliableToolExecutor."""

    def is_mutating(self, action: ActionT) -> bool: ...
    def compute_action_key(self, action: ActionT, explicit_key: str | None = None) -> str: ...
    def target_descriptor(self, action: ActionT) -> str: ...
    def command_name(self, action: ActionT) -> str: ...
    def read_state_hash(self, action: ActionT) -> str | None: ...
    def predict_expected_hash(self, action: ActionT) -> str | None: ...


class ReliableToolExecutor(Generic[ActionT, ObsT]):
    """Wraps any stateful tool executor with WAL receipt ledger and postcondition verification."""

    def __init__(
        self,
        *,
        inner: Callable[[ActionT], ObsT],
        state_probe: StateProbe[ActionT],
        ledger: ActionReceiptLedger,
        mode: RecoveryMode = "receipt_and_verify",
        fault_injector: FaultInjector | None = None,
        make_obs: Callable[[ActionT, str, bool], ObsT],
        extract_text: Callable[[ObsT], str],
        is_error_obs: Callable[[ObsT], bool],
    ) -> None:
        self.inner = inner
        self.state_probe = state_probe
        self.ledger = ledger
        self.mode: RecoveryMode = mode
        self.fault_injector = fault_injector or FaultInjector()
        self._make_obs = make_obs
        self._extract_text = extract_text
        self._is_error_obs = is_error_obs
        self.underlying_exec_count: int = 0
        self.replayed_count: int = 0
        self.drift_blocked_count: int = 0

    def _run_inner(self, action: ActionT) -> ObsT:
        self.underlying_exec_count += 1
        return self.inner(action)

    def __call__(self, action: ActionT, *, action_key: str | None = None) -> ObsT:
        if not self.state_probe.is_mutating(action):
            return self.inner(action)

        if self.mode == "blind_retry":
            obs = self._run_inner(action)
            if not self._is_error_obs(obs):
                self.fault_injector.maybe_crash_post_write()
            return obs

        key = self.state_probe.compute_action_key(action, explicit_key=action_key)
        existing = self.ledger.get(key)

        if existing is not None:
            if self.mode == "receipt_only":
                if existing.status == "COMMITTED":
                    existing.replayed_count += 1
                    existing.updated_at = time.time()
                    self.ledger.upsert(existing)
                    self.replayed_count += 1
                    return self._make_obs(
                        action, f"[Replayed receipt_only key={key}]\n{existing.observation_text}", False
                    )
                return self._execute_and_record(action, key, existing)

            actual_hash = self.state_probe.read_state_hash(action)
            expected_hash = existing.after_sha256 or existing.expected_after_sha256

            if existing.status == "COMMITTED":
                if expected_hash is not None and actual_hash == expected_hash:
                    existing.replayed_count += 1
                    existing.updated_at = time.time()
                    self.ledger.upsert(existing)
                    self.replayed_count += 1
                    return self._make_obs(
                        action,
                        f"[Verified receipt reused | key={key} | state_hash={actual_hash[:12]}]\n{existing.observation_text}",
                        False,
                    )
                existing.status = "DRIFT_DETECTED"
                existing.drift_blocks += 1
                existing.updated_at = time.time()
                self.ledger.upsert(existing)
                self.drift_blocked_count += 1
                return self._make_obs(
                    action,
                    f"[DRIFT_DETECTED — blocked false success | key={key} | expected_hash={expected_hash} | actual_hash={actual_hash}]",
                    True,
                )

            if existing.status == "PENDING":
                if expected_hash is not None and actual_hash == expected_hash:
                    existing.status = "COMMITTED"
                    existing.after_sha256 = actual_hash
                    existing.replayed_count += 1
                    existing.updated_at = time.time()
                    self.ledger.upsert(existing)
                    self.replayed_count += 1
                    return self._make_obs(
                        action,
                        f"[Reconciled PENDING->COMMITTED without rewrite | key={key} | state_hash={actual_hash[:12]}]",
                        False,
                    )
                if actual_hash == existing.before_sha256:
                    return self._execute_and_record(action, key, existing)
                existing.status = "DRIFT_DETECTED"
                existing.drift_blocks += 1
                existing.updated_at = time.time()
                self.ledger.upsert(existing)
                self.drift_blocked_count += 1
                return self._make_obs(
                    action,
                    f"[DRIFT_DETECTED on PENDING recovery — blocked blind retry | key={key} | before={existing.before_sha256} | expected={expected_hash} | actual={actual_hash}]",
                    True,
                )

            if existing.status == "DRIFT_DETECTED":
                self.drift_blocked_count += 1
                return self._make_obs(
                    action,
                    f"[DRIFT_DETECTED — manual reconciliation required | key={key} | expected={expected_hash} | actual={actual_hash}]",
                    True,
                )

        return self._execute_and_record(action, key, None)

    def _execute_and_record(self, action: ActionT, key: str, previous: ReceiptEntry | None) -> ObsT:
        before_hash = self.state_probe.read_state_hash(action)
        expected_hash = self.state_probe.predict_expected_hash(action)

        entry = ReceiptEntry(
            action_key=key,
            command=self.state_probe.command_name(action),
            path=self.state_probe.target_descriptor(action),
            before_sha256=before_hash,
            expected_after_sha256=expected_hash,
            after_sha256=None,
            status="PENDING",
            observation_text="",
            execution_count=(previous.execution_count if previous else 0),
            replayed_count=(previous.replayed_count if previous else 0),
            drift_blocks=(previous.drift_blocks if previous else 0),
            updated_at=time.time(),
        )
        self.ledger.upsert(entry)

        obs = self._run_inner(action)
        entry.execution_count += 1
        entry.observation_text = self._extract_text(obs)
        entry.updated_at = time.time()

        if self._is_error_obs(obs):
            entry.status = "FAILED"
            self.ledger.upsert(entry)
            return obs

        if self.fault_injector.crash_before_commit_mark:
            self.fault_injector.crash_before_commit_mark = False
            self.ledger.upsert(entry)
            self.fault_injector.maybe_crash_post_write()

        entry.after_sha256 = self.state_probe.read_state_hash(action)
        entry.status = "COMMITTED"
        self.ledger.upsert(entry)
        self.fault_injector.maybe_crash_post_write()
        return obs


__all__ = ["ReliableToolExecutor", "StateProbe", "SimulatedPreAckCrashError"]
