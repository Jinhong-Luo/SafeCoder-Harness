"""Unit tests for Paper 3: Receipt Ledger + Target State Hash Verification."""

import pytest
from pathlib import Path

from openhands.tools.file_editor.definition import FileEditorAction

from safecoder_harness.tools import (
    ActionReceiptLedger,
    FaultInjector,
    SafeFileEditorExecutor,
    SimulatedPreAckCrashError,
)


def _insert_action(target: Path, line: int = 1, text: str = "AUDIT_ENTRY = True") -> FileEditorAction:
    return FileEditorAction(command="insert", path=str(target), insert_line=line, new_str=text)


def _replace_action(target: Path, old: str = "return a - b", new: str = "return a + b") -> FileEditorAction:
    return FileEditorAction(command="str_replace", path=str(target), old_str=old, new_str=new)


def test_post_write_pre_ack_crash_insert_ablation(tmp_path: Path):
    # 1. blind_retry duplicates inserted line
    f_blind = tmp_path / "blind.py"
    f_blind.write_text("x = 1\ny = 2\n", encoding="utf-8")
    ex_blind = SafeFileEditorExecutor(
        str(tmp_path), mode="blind_retry", fault_injector=FaultInjector(crash_after_write_before_ack_once=True)
    )
    act_b = _insert_action(f_blind)
    with pytest.raises(SimulatedPreAckCrashError):
        ex_blind(act_b, action_key="k_ins")
    ex_blind(act_b, action_key="k_ins")
    assert f_blind.read_text(encoding="utf-8").count("AUDIT_ENTRY = True") == 2

    # 2. receipt_only avoids duplicate write
    f_rec = tmp_path / "rec.py"
    f_rec.write_text("x = 1\ny = 2\n", encoding="utf-8")
    ex_rec = SafeFileEditorExecutor(
        str(tmp_path),
        mode="receipt_only",
        ledger=ActionReceiptLedger(tmp_path / "rec_ledger.json"),
        fault_injector=FaultInjector(crash_after_write_before_ack_once=True),
    )
    act_r = _insert_action(f_rec)
    with pytest.raises(SimulatedPreAckCrashError):
        ex_rec(act_r, action_key="k_ins")
    obs_r = ex_rec(act_r, action_key="k_ins")
    assert not obs_r.is_error
    assert f_rec.read_text(encoding="utf-8").count("AUDIT_ENTRY = True") == 1
    assert ex_rec.underlying_exec_count == 1

    # 3. receipt_and_verify also avoids duplicate write AND verifies digest
    f_ver = tmp_path / "ver.py"
    f_ver.write_text("x = 1\ny = 2\n", encoding="utf-8")
    ex_ver = SafeFileEditorExecutor(
        str(tmp_path),
        mode="receipt_and_verify",
        ledger=ActionReceiptLedger(tmp_path / "ver_ledger.json"),
        fault_injector=FaultInjector(crash_after_write_before_ack_once=True),
    )
    act_v = _insert_action(f_ver)
    with pytest.raises(SimulatedPreAckCrashError):
        ex_ver(act_v, action_key="k_ins")
    obs_v = ex_ver(act_v, action_key="k_ins")
    assert not obs_v.is_error
    assert "Verified receipt reused" in obs_v.text
    assert f_ver.read_text(encoding="utf-8").count("AUDIT_ENTRY = True") == 1
    assert ex_ver.underlying_exec_count == 1


def test_drift_after_commit_receipt_only_false_success_vs_verify_blocked(tmp_path: Path):
    # receipt_only blindly returns FALSE SUCCESS after file reverted externally
    f_rec = tmp_path / "drift_rec.py"
    f_rec.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    ex_rec = SafeFileEditorExecutor(
        str(tmp_path), mode="receipt_only", ledger=ActionReceiptLedger(tmp_path / "l1.json")
    )
    act_r = _replace_action(f_rec)
    assert not ex_rec(act_r, action_key="fix_add").is_error
    FaultInjector.tamper_file(f_rec, "def add(a, b):\n    return a - b\n")
    obs_r = ex_rec(act_r, action_key="fix_add")
    assert not obs_r.is_error  # FALSE SUCCESS!

    # receipt_and_verify detects hash mismatch and BLOCKS false success
    f_ver = tmp_path / "drift_ver.py"
    f_ver.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    ex_ver = SafeFileEditorExecutor(
        str(tmp_path), mode="receipt_and_verify", ledger=ActionReceiptLedger(tmp_path / "l2.json")
    )
    act_v = _replace_action(f_ver)
    assert not ex_ver(act_v, action_key="fix_add").is_error
    FaultInjector.tamper_file(f_ver, "def add(a, b):\n    return a - b\n")
    obs_v = ex_ver(act_v, action_key="fix_add")
    assert obs_v.is_error is True
    assert "DRIFT_DETECTED" in obs_v.text
    assert ex_ver.drift_blocked_count == 1


def test_pending_crash_reconciles_without_rewrite(tmp_path: Path):
    target = tmp_path / "pending.py"
    target.write_text("def add(a, b):\n    return a - b\n", encoding="utf-8")
    ledger = ActionReceiptLedger(tmp_path / "pending_ledger.json")
    fi = FaultInjector(crash_after_write_before_ack_once=True, crash_before_commit_mark=True)
    ex = SafeFileEditorExecutor(str(tmp_path), mode="receipt_and_verify", ledger=ledger, fault_injector=fi)
    act = _replace_action(target)

    with pytest.raises(SimulatedPreAckCrashError):
        ex(act, action_key="p_key")
    assert ledger.get("p_key").status == "PENDING"
    assert "a + b" in target.read_text(encoding="utf-8")

    # Recovery reconciles PENDING -> COMMITTED purely by matching expected_after_sha256
    obs = ex(act, action_key="p_key")
    assert not obs.is_error
    assert "Reconciled PENDING->COMMITTED" in obs.text
    assert ledger.get("p_key").status == "COMMITTED"
    assert ex.underlying_exec_count == 1
