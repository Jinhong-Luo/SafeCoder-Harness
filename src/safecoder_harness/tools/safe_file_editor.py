"""Safe file editor with durable action-receipt ledger & postcondition hash verification.

Implements the runtime/contract boundaries from:
- "Idempotency Is Not Recovery" (arXiv:2611.23353)
- "Safe Continuation in LLM Agents" (arXiv:2612.02524)
"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar, Literal

from openhands.sdk.tool import ToolExecutor, register_tool
from openhands.sdk.tool import ToolAnnotations
from openhands.tools.file_editor.definition import (
    TOOL_DESCRIPTION,
    FileEditorAction,
    FileEditorObservation,
    FileEditorTool,
)
from openhands.tools.file_editor.impl import FileEditorExecutor

from safecoder_harness.config import RecoveryMode

if TYPE_CHECKING:
    from openhands.sdk.conversation import LocalConversation
    from openhands.sdk.conversation.state import ConversationState

MUTATING_COMMANDS = frozenset({"create", "str_replace", "insert", "undo_edit"})


class SimulatedPreAckCrashError(RuntimeError):
    """Raised after disk write succeeds to simulate process crash before tool ack."""


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_text(text: str) -> str:
    return sha256_bytes(text.encode("utf-8"))


def sha256_file(path: Path) -> str | None:
    if not path.exists() or not path.is_file():
        return None
    return sha256_bytes(path.read_bytes())


def compute_action_key(action: FileEditorAction, explicit_key: str | None = None) -> str:
    if explicit_key:
        return explicit_key
    payload = {
        "command": action.command,
        "path": str(Path(action.path).resolve()),
        "file_text": action.file_text,
        "old_str": action.old_str,
        "new_str": action.new_str,
        "insert_line": action.insert_line,
    }
    raw = json.dumps(payload, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return sha256_text(raw)[:24]


def compute_expected_content(action: FileEditorAction, before_text: str | None) -> str | None:
    """Predict exact post-write file text for reconciliation after a PENDING crash."""
    if action.command == "create" and action.file_text is not None:
        return action.file_text
    if action.command == "str_replace" and before_text is not None:
        if action.old_str is not None and before_text.count(action.old_str) == 1:
            return before_text.replace(action.old_str, action.new_str or "", 1)
    if action.command == "insert" and before_text is not None:
        if action.insert_line is not None and action.new_str is not None:
            lines = before_text.split("\n")
            if 0 <= action.insert_line <= len(lines):
                new_lines = action.new_str.split("\n")
                return "\n".join(lines[: action.insert_line] + new_lines + lines[action.insert_line :])
    return None


ReceiptStatus = Literal["PENDING", "COMMITTED", "DRIFT_DETECTED", "FAILED"]


@dataclass
class ReceiptEntry:
    action_key: str
    command: str
    path: str
    before_sha256: str | None
    expected_after_sha256: str | None
    after_sha256: str | None
    status: ReceiptStatus
    observation_text: str
    execution_count: int
    replayed_count: int
    drift_blocks: int
    updated_at: float


class ActionReceiptLedger:
    """Atomic durable JSON ledger storing receipts for mutating file actions."""

    def __init__(self, path: str | Path) -> None:
        self.path = Path(path)
        self._lock = threading.Lock()
        self._entries: dict[str, ReceiptEntry] = {}
        if self.path.exists():
            self._load()

    def _load(self) -> None:
        raw = json.loads(self.path.read_text(encoding="utf-8"))
        self._entries = {k: ReceiptEntry(**v) for k, v in raw.items()}

    def _flush_atomic(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(self.path.suffix + ".tmp")
        data = json.dumps(
            {k: asdict(v) for k, v in self._entries.items()},
            ensure_ascii=False,
            indent=2,
            sort_keys=True,
        )
        with tmp.open("w", encoding="utf-8") as fh:
            fh.write(data)
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp, self.path)

    def get(self, action_key: str) -> ReceiptEntry | None:
        with self._lock:
            entry = self._entries.get(action_key)
            return ReceiptEntry(**asdict(entry)) if entry is not None else None

    def upsert(self, entry: ReceiptEntry) -> None:
        with self._lock:
            self._entries[entry.action_key] = entry
            self._flush_atomic()

    def all_entries(self) -> list[ReceiptEntry]:
        with self._lock:
            return [ReceiptEntry(**asdict(v)) for v in self._entries.values()]


@dataclass
class FaultInjector:
    """Deterministic fault injector for recovery ablation experiments."""

    crash_after_write_before_ack_once: bool = False
    crash_before_commit_mark: bool = False
    _crashes_triggered: int = 0

    @property
    def crashes_triggered(self) -> int:
        return self._crashes_triggered

    def maybe_crash_post_write(self) -> None:
        if self.crash_after_write_before_ack_once:
            self.crash_after_write_before_ack_once = False
            self._crashes_triggered += 1
            raise SimulatedPreAckCrashError(
                "Simulated process crash after file write succeeded, before returning ack."
            )

    @staticmethod
    def tamper_file(path: str | Path, new_content: str) -> str:
        target = Path(path)
        target.write_text(new_content, encoding="utf-8")
        return sha256_text(new_content)


_CONFIG_LOCK = threading.Lock()
_SAFE_EDITOR_CONFIGS: dict[str, dict[str, Any]] = {}


def register_safe_editor_config(
    config_id: str,
    *,
    mode: RecoveryMode,
    ledger_path: str | Path,
    fault_injector: FaultInjector | None = None,
) -> None:
    with _CONFIG_LOCK:
        _SAFE_EDITOR_CONFIGS[config_id] = {
            "mode": mode,
            "ledger_path": str(ledger_path),
            "fault_injector": fault_injector,
        }


class SafeFileEditorExecutor(ToolExecutor):
    """Wraps upstream FileEditorExecutor with receipt ledger & hash verification."""

    def __init__(
        self,
        workspace_root: str | None = None,
        *,
        mode: RecoveryMode = "receipt_and_verify",
        ledger: ActionReceiptLedger | None = None,
        fault_injector: FaultInjector | None = None,
    ) -> None:
        self.inner = FileEditorExecutor(workspace_root=workspace_root)
        self.mode: RecoveryMode = mode
        default_ledger = (
            Path(workspace_root) / ".safecoder_ledger.json"
            if workspace_root
            else Path(".safecoder_ledger.json")
        )
        self.ledger = ledger or ActionReceiptLedger(default_ledger)
        self.fault_injector = fault_injector or FaultInjector()
        self.underlying_exec_count: int = 0
        self.replayed_count: int = 0
        self.drift_blocked_count: int = 0

    def _run_underlying(self, action: FileEditorAction) -> FileEditorObservation:
        self.underlying_exec_count += 1
        return self.inner(action)

    def __call__(
        self,
        action: FileEditorAction,
        conversation: "LocalConversation | None" = None,  # noqa: ARG002
        *,
        action_key: str | None = None,
    ) -> FileEditorObservation:
        if action.command not in MUTATING_COMMANDS:
            return self.inner(action)

        if self.mode == "blind_retry":
            obs = self._run_underlying(action)
            if not obs.is_error:
                self.fault_injector.maybe_crash_post_write()
            return obs

        key = compute_action_key(action, explicit_key=action_key)
        target_path = Path(action.path).resolve()
        existing = self.ledger.get(key)

        if existing is not None:
            if self.mode == "receipt_only":
                if existing.status == "COMMITTED":
                    existing.replayed_count += 1
                    existing.updated_at = time.time()
                    self.ledger.upsert(existing)
                    self.replayed_count += 1
                    return FileEditorObservation.from_text(
                        text=f"[Replayed receipt_only key={key}]\n{existing.observation_text}",
                        command=action.command,
                        path=str(target_path),
                        is_error=False,
                    )
                return self._execute_and_record(action, key, target_path, existing)

            actual_sha = sha256_file(target_path)
            target_expected = existing.after_sha256 or existing.expected_after_sha256

            if existing.status == "COMMITTED":
                if target_expected is not None and actual_sha == target_expected:
                    existing.replayed_count += 1
                    existing.updated_at = time.time()
                    self.ledger.upsert(existing)
                    self.replayed_count += 1
                    return FileEditorObservation.from_text(
                        text=(
                            f"[Verified receipt reused | key={key} | sha256={actual_sha[:12]}]\n"
                            f"{existing.observation_text}"
                        ),
                        command=action.command,
                        path=str(target_path),
                        is_error=False,
                    )
                existing.status = "DRIFT_DETECTED"
                existing.drift_blocks += 1
                existing.updated_at = time.time()
                self.ledger.upsert(existing)
                self.drift_blocked_count += 1
                return FileEditorObservation.from_text(
                    text=(
                        f"[DRIFT_DETECTED — blocked false success | key={key} | "
                        f"path={target_path} | expected_sha256={target_expected} | "
                        f"actual_sha256={actual_sha}]"
                    ),
                    command=action.command,
                    path=str(target_path),
                    is_error=True,
                )

            if existing.status == "PENDING":
                if target_expected is not None and actual_sha == target_expected:
                    existing.status = "COMMITTED"
                    existing.after_sha256 = actual_sha
                    existing.replayed_count += 1
                    existing.updated_at = time.time()
                    self.ledger.upsert(existing)
                    self.replayed_count += 1
                    return FileEditorObservation.from_text(
                        text=(
                            f"[Reconciled PENDING->COMMITTED without rewrite | key={key} | "
                            f"sha256={actual_sha[:12]}]"
                        ),
                        command=action.command,
                        path=str(target_path),
                        is_error=False,
                    )
                if actual_sha == existing.before_sha256:
                    return self._execute_and_record(action, key, target_path, existing)
                existing.status = "DRIFT_DETECTED"
                existing.drift_blocks += 1
                existing.updated_at = time.time()
                self.ledger.upsert(existing)
                self.drift_blocked_count += 1
                return FileEditorObservation.from_text(
                    text=(
                        f"[DRIFT_DETECTED on PENDING recovery — blocked blind retry | key={key} | "
                        f"before_sha256={existing.before_sha256} | "
                        f"expected_after_sha256={target_expected} | actual_sha256={actual_sha}]"
                    ),
                    command=action.command,
                    path=str(target_path),
                    is_error=True,
                )

            if existing.status == "DRIFT_DETECTED":
                self.drift_blocked_count += 1
                return FileEditorObservation.from_text(
                    text=(
                        f"[DRIFT_DETECTED — manual reconciliation required | key={key} | "
                        f"expected_sha256={target_expected} | actual_sha256={actual_sha}]"
                    ),
                    command=action.command,
                    path=str(target_path),
                    is_error=True,
                )

        return self._execute_and_record(action, key, target_path, None)

    def _execute_and_record(
        self,
        action: FileEditorAction,
        key: str,
        target_path: Path,
        previous: ReceiptEntry | None,
    ) -> FileEditorObservation:
        before_text = (
            target_path.read_text(encoding="utf-8")
            if target_path.exists() and target_path.is_file()
            else None
        )
        before_sha = sha256_text(before_text) if before_text is not None else None
        expected_text = compute_expected_content(action, before_text)
        expected_sha = sha256_text(expected_text) if expected_text is not None else None

        entry = ReceiptEntry(
            action_key=key,
            command=action.command,
            path=str(target_path),
            before_sha256=before_sha,
            expected_after_sha256=expected_sha,
            after_sha256=None,
            status="PENDING",
            observation_text="",
            execution_count=(previous.execution_count if previous else 0),
            replayed_count=(previous.replayed_count if previous else 0),
            drift_blocks=(previous.drift_blocks if previous else 0),
            updated_at=time.time(),
        )
        self.ledger.upsert(entry)

        obs = self._run_underlying(action)
        entry.execution_count += 1
        entry.observation_text = obs.text
        entry.updated_at = time.time()

        if obs.is_error:
            entry.status = "FAILED"
            self.ledger.upsert(entry)
            return obs

        if self.fault_injector.crash_before_commit_mark:
            self.fault_injector.crash_before_commit_mark = False
            self.ledger.upsert(entry)
            self.fault_injector.maybe_crash_post_write()

        after_sha = sha256_file(target_path)
        entry.after_sha256 = after_sha
        entry.status = "COMMITTED"
        self.ledger.upsert(entry)

        self.fault_injector.maybe_crash_post_write()
        return obs


class SafeFileEditorTool(FileEditorTool):
    """Drop-in replacement for FileEditorTool backed by SafeFileEditorExecutor."""

    name: ClassVar[str] = "safe_file_editor"
    catalog_description: ClassVar[str] = (
        "View, create and edit files with durable receipt ledger and hash verification."
    )

    @classmethod
    def create(
        cls,
        conv_state: "ConversationState",
        config_id: str = "default",
    ) -> Sequence["SafeFileEditorTool"]:
        with _CONFIG_LOCK:
            cfg = _SAFE_EDITOR_CONFIGS.get(config_id)
        if cfg is not None:
            ledger = ActionReceiptLedger(cfg["ledger_path"])
            mode: RecoveryMode = cfg["mode"]
            fi = cfg.get("fault_injector") or FaultInjector()
        else:
            ledger = ActionReceiptLedger(Path(conv_state.workspace.working_dir) / ".safecoder_ledger.json")
            mode = "receipt_and_verify"
            fi = FaultInjector()

        executor = SafeFileEditorExecutor(
            workspace_root=conv_state.workspace.working_dir,
            mode=mode,
            ledger=ledger,
            fault_injector=fi,
        )
        return [
            cls(
                description=TOOL_DESCRIPTION,
                action_type=FileEditorAction,
                observation_type=FileEditorObservation,
                annotations=ToolAnnotations(
                    title="safe_file_editor",
                    readOnlyHint=False,
                    destructiveHint=True,
                    idempotentHint=False,
                    openWorldHint=False,
                ),
                executor=executor,
            )
        ]


register_tool(SafeFileEditorTool.name, SafeFileEditorTool)
