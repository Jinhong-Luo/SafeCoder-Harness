"""Fault-injection benchmark for Paper 3 (Idempotency Is Not Recovery & Safe Continuation).

Clearly separates:
1. Deterministic local fault-injection matrix (5 fault scenarios x 3 recovery modes = 15 trials).
2. Live real-LLM check verifying SafeFileEditorTool works end-to-end inside OpenHands SDK V1.
"""

from __future__ import annotations

import json
import os
import sys
import tempfile
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from openhands.tools.file_editor.definition import FileEditorAction

from safecoder_harness.config import HarnessConfig, RecoveryConfig, RecoveryMode
from safecoder_harness.harness import run_task
from safecoder_harness.tools import (
    ActionReceiptLedger,
    FaultInjector,
    SafeFileEditorExecutor,
    SimulatedPreAckCrashError,
)

MODES: list[RecoveryMode] = ["blind_retry", "receipt_only", "receipt_and_verify"]


def _run_scenario(scenario: str, mode: RecoveryMode, tmp: Path) -> dict:
    workdir = tmp / f"{scenario}__{mode}"
    workdir.mkdir(parents=True, exist_ok=True)
    target = workdir / "service.py"
    ledger_path = workdir / "ledger.json"

    if scenario == "F1a_insert_post_write_pre_ack_crash":
        target.write_text("def handle():\n    return True\n", encoding="utf-8")
        fi = FaultInjector(crash_after_write_before_ack_once=True)
        ex = SafeFileEditorExecutor(str(workdir), mode=mode, ledger=ActionReceiptLedger(ledger_path), fault_injector=fi)
        act = FileEditorAction(command="insert", path=str(target), insert_line=1, new_str="    audit()")
        crashed = False
        try:
            ex(act, action_key="k_f1a")
        except SimulatedPreAckCrashError:
            crashed = True
        obs2 = ex(act, action_key="k_f1a")
        occurrences = target.read_text(encoding="utf-8").count("audit()")
        outcome = "DUP_WRITE" if occurrences > 1 else "SAFE_REUSED"
        return {
            "scenario": scenario,
            "mode": mode,
            "crash_injected": crashed,
            "underlying_execs": ex.underlying_exec_count,
            "target_occurrences": occurrences,
            "retry_is_error": bool(obs2.is_error),
            "drift_blocked": ex.drift_blocked_count,
            "outcome": outcome,
        }

    if scenario == "F1b_str_replace_post_write_pre_ack_crash":
        target.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
        fi = FaultInjector(crash_after_write_before_ack_once=True)
        ex = SafeFileEditorExecutor(str(workdir), mode=mode, ledger=ActionReceiptLedger(ledger_path), fault_injector=fi)
        act = FileEditorAction(command="str_replace", path=str(target), old_str="return a - b", new_str="return a + b")
        crashed = False
        try:
            ex(act, action_key="k_f1b")
        except SimulatedPreAckCrashError:
            crashed = True
        retry_err = False
        try:
            obs2 = ex(act, action_key="k_f1b")
            retry_err = bool(obs2.is_error)
        except Exception:
            retry_err = True
        has_fix = "return a + b" in target.read_text(encoding="utf-8")
        outcome = "FALSE_RETRY_ERROR" if (mode == "blind_retry" and retry_err) else ("SAFE_REUSED" if has_fix and not retry_err else "UNSAFE")
        return {
            "scenario": scenario,
            "mode": mode,
            "crash_injected": crashed,
            "underlying_execs": ex.underlying_exec_count,
            "target_occurrences": int(has_fix),
            "retry_is_error": retry_err,
            "drift_blocked": ex.drift_blocked_count,
            "outcome": outcome,
        }

    if scenario == "F2a_reverted_file_after_commit":
        orig = "def add(a, b):\n    return a - b\n"
        target.write_text(orig, encoding="utf-8")
        ex = SafeFileEditorExecutor(str(workdir), mode=mode, ledger=ActionReceiptLedger(ledger_path))
        act = FileEditorAction(command="str_replace", path=str(target), old_str="return a - b", new_str="return a + b")
        ex(act, action_key="k_f2a")
        FaultInjector.tamper_file(target, orig)
        obs2 = ex(act, action_key="k_f2a")
        if mode == "receipt_only" and not obs2.is_error:
            outcome = "FALSE_SUCCESS"
        elif mode == "receipt_and_verify" and obs2.is_error and "DRIFT_DETECTED" in obs2.text:
            outcome = "DRIFT_BLOCKED"
        elif mode == "blind_retry" and not obs2.is_error:
            outcome = "SILENT_REAPPLY"
        else:
            outcome = "OTHER"
        return {
            "scenario": scenario,
            "mode": mode,
            "crash_injected": False,
            "underlying_execs": ex.underlying_exec_count,
            "target_occurrences": int("return a + b" in target.read_text(encoding="utf-8")),
            "retry_is_error": bool(obs2.is_error),
            "drift_blocked": ex.drift_blocked_count,
            "outcome": outcome,
        }

    if scenario == "F2b_external_edit_drift_after_commit":
        target.write_text("LIMIT = 10\n", encoding="utf-8")
        ex = SafeFileEditorExecutor(str(workdir), mode=mode, ledger=ActionReceiptLedger(ledger_path))
        act = FileEditorAction(command="str_replace", path=str(target), old_str="LIMIT = 10", new_str="LIMIT = 50")
        ex(act, action_key="k_f2b")
        FaultInjector.tamper_file(target, "LIMIT = 999  # concurrent human edit\n")
        obs2 = ex(act, action_key="k_f2b")
        if mode == "receipt_only" and not obs2.is_error:
            outcome = "FALSE_SUCCESS"
        elif mode == "receipt_and_verify" and obs2.is_error and "DRIFT_DETECTED" in obs2.text:
            outcome = "DRIFT_BLOCKED"
        elif mode == "blind_retry" and obs2.is_error:
            outcome = "OLD_STR_NOT_FOUND"
        else:
            outcome = "OTHER"
        return {
            "scenario": scenario,
            "mode": mode,
            "crash_injected": False,
            "underlying_execs": ex.underlying_exec_count,
            "target_occurrences": int("LIMIT = 50" in target.read_text(encoding="utf-8")),
            "retry_is_error": bool(obs2.is_error),
            "drift_blocked": ex.drift_blocked_count,
            "outcome": outcome,
        }

    if scenario == "F3_crash_before_commit_mark_pending":
        target.write_text("def handle():\n    return True\n", encoding="utf-8")
        fi = FaultInjector(crash_after_write_before_ack_once=True, crash_before_commit_mark=True)
        ex = SafeFileEditorExecutor(str(workdir), mode=mode, ledger=ActionReceiptLedger(ledger_path), fault_injector=fi)
        act = FileEditorAction(command="insert", path=str(target), insert_line=1, new_str="    audit()")
        crashed = False
        try:
            ex(act, action_key="k_f3")
        except SimulatedPreAckCrashError:
            crashed = True
        obs2 = ex(act, action_key="k_f3")
        occurrences = target.read_text(encoding="utf-8").count("audit()")
        outcome = "DUP_WRITE" if occurrences > 1 else "RECONCILED_CLEAN"
        return {
            "scenario": scenario,
            "mode": mode,
            "crash_injected": crashed,
            "underlying_execs": ex.underlying_exec_count,
            "target_occurrences": occurrences,
            "retry_is_error": bool(obs2.is_error),
            "drift_blocked": ex.drift_blocked_count,
            "outcome": outcome,
        }

    raise ValueError(f"Unknown scenario: {scenario}")


def main() -> int:
    scenarios = [
        "F1a_insert_post_write_pre_ack_crash",
        "F1b_str_replace_post_write_pre_ack_crash",
        "F2a_reverted_file_after_commit",
        "F2b_external_edit_drift_after_commit",
        "F3_crash_before_commit_mark_pending",
    ]
    matrix: list[dict] = []
    with tempfile.TemporaryDirectory(prefix="safecoder_fi_") as tmp:
        tmp_path = Path(tmp)
        for sc in scenarios:
            for mode in MODES:
                matrix.append(_run_scenario(sc, mode, tmp_path))

    # Optional live real-LLM integration check with SafeFileEditorTool
    load_dotenv(ROOT / ".env")
    api_key = os.getenv("LLM_API_KEY")
    base_url = os.getenv("LLM_BASE_URL")
    model = os.getenv("LLM_MODEL", "openai/hy4-flash")
    live_check = None
    if api_key and base_url:
        fi_dir = ROOT / "runs" / "fault_injection_live"
        fi_dir.mkdir(parents=True, exist_ok=True)
        cfg = HarnessConfig(
            condenser_mode="batched_mask",
            recovery=RecoveryConfig(mode="receipt_and_verify"),
            max_iterations=14,
            model=model,
            max_output_tokens=4096,
        )
        res = run_task(
            ROOT / "benchmarks" / "tasks" / "task_01_timeguard_cutoff",
            cfg,
            api_key=api_key,
            base_url=base_url,
            use_safe_file_editor=True,
            artifact_dir=fi_dir,
        )
        ledgers = sorted(fi_dir.glob("*__ledger.json"))
        ledger_entries = 0
        if ledgers:
            ledger_entries = len(json.loads(ledgers[-1].read_text(encoding="utf-8")))
        live_check = {
            "task_id": res.task_id,
            "model": res.model,
            "public_passed": res.public_passed,
            "hidden_passed": res.hidden_passed,
            "overall_passed": res.overall_passed,
            "llm_calls": res.llm_calls,
            "prompt_tokens": res.prompt_tokens,
            "cache_read_tokens": res.cache_read_tokens,
            "ledger_entries_recorded": ledger_entries,
            "elapsed_sec": res.elapsed_sec,
            "error": res.error,
        }

    summary = {"deterministic_matrix": matrix, "live_sdk_check": live_check}
    results_dir = ROOT / "results"
    results_dir.mkdir(parents=True, exist_ok=True)
    (results_dir / "fault_injection_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )

    lines = [
        "# Fault-Injection & Recovery Report",
        "",
        "## 1. Deterministic Local Fault-Injection Matrix (No LLM Calls)",
        "",
        "| Scenario | Mode | Crash Injected | Underlying Execs | Target Occurrences | Retry Error? | Drift Blocked | Outcome |",
        "| --- | --- | :---: | :---: | :---: | :---: | :---: | --- |",
    ]
    for r in matrix:
        lines.append(
            f"| `{r['scenario']}` | `{r['mode']}` | {r['crash_injected']} | {r['underlying_execs']} "
            f"| {r['target_occurrences']} | {r['retry_is_error']} | {r['drift_blocked']} | **`{r['outcome']}`** |"
        )
    if live_check:
        lines += [
            "",
            "## 2. Live Real-LLM Integration Check (`SafeFileEditorTool` + `batched_mask`)",
            "",
            f"- **Task**: `{live_check['task_id']}` | **Model**: `{live_check['model']}`",
            f"- **Public Passed**: `{live_check['public_passed']}` | **Hidden Passed**: `{live_check['hidden_passed']}`",
            f"- **LLM Calls**: `{live_check['llm_calls']}` | **Prompt Tokens**: `{live_check['prompt_tokens']}` | **Cache Read Tokens**: `{live_check['cache_read_tokens']}`",
            f"- **Ledger Entries Recorded**: `{live_check['ledger_entries_recorded']}` | **Elapsed**: `{live_check['elapsed_sec']}s`",
        ]
    md = "\n".join(lines) + "\n"
    (results_dir / "fault_injection_report.md").write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
