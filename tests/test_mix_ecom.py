"""模拟单据完整回放、故障对照和跨仓交接校验。"""

import json

import pytest

from safecoder_harness.adapters.mix_ecom import (
    Plan, _reference, load_plans, report, trial, validate_handoff,
)

WRITE = Plan("sample-a", "order-a", "parcel-a", True)
HOLD = Plan("sample-b", "order-b", "parcel-b", False)


def test_recovery_matrix():
    summary = report([WRITE, HOLD])
    assert "order-a" not in json.dumps(summary)
    for mode in summary["modes"].values():
        total = mode["total"]
        assert total["trials"] == 8
        assert total["no_write_trials"] == total["no_write_ok"] == 1
        assert mode["scenarios"]["no_write"]["writes"] == 0
        assert mode["scenarios"]["normal"]["completed_once"] == 1

    checked = summary["modes"]["receipt_and_verify"]["total"]
    assert checked["duplicate_writes"] == checked["false_success"] == checked["false_block"] == 0
    assert checked["completed_once"] == checked["completion_trials"] == 5
    assert checked["drift_blocked"] == checked["drift_trials"] == 2
    assert checked["writes_after_drift"] == 0
    assert summary["modes"]["blind_retry"]["total"]["duplicate_writes"] == 9
    receipts = summary["modes"]["receipt_only"]["total"]
    assert receipts["duplicate_writes"] == 2
    assert receipts["false_success"] == 2


@pytest.mark.parametrize("action,n_writes", [("intercept", 1), ("cancel", 2)])
def test_both_write_boundaries(action, n_writes):
    for fault in ("pending_", "lost_ack_"):
        assert trial(WRITE, "receipt_and_verify", fault + action)["writes"] == 2
        assert trial(WRITE, "blind_retry", fault + action)["duplicate_writes"] == n_writes
    blocked = trial(WRITE, "receipt_and_verify", "drift_" + action)
    assert blocked["drift_blocked"] == 1 and blocked["writes"] == n_writes


def test_reference_projection():
    calls = [{"Tool name": a.tool, "Args": a.as_step()["args"]} for a in WRITE.actions]
    row = {
        **WRITE.as_record(),
        "database": {"order_id": WRITE.order_id, "logistics_id": WRITE.logistics_id},
        "database_gt": {
            "order_info": {"order_id": WRITE.order_id, "order_state": "已取消"},
            "logistics_info": {"order_id": WRITE.order_id, "logistics_id": WRITE.logistics_id,
                               "logistics_state": "拦截"},
        },
        "trajectory": "".join(f"<Action_input>{json.dumps(c)}</Action_input>" for c in calls),
    }
    assert _reference(row) == WRITE
    row["database_gt"]["order_info"]["order_state"] = ""
    with pytest.raises(ValueError):
        _reference(row)


def test_coverage_and_handoff_validation(tmp_path):
    path = tmp_path / "handoff.jsonl"
    accept, hold = WRITE.as_record(), HOLD.as_record()

    def check(*rows):
        path.write_text("".join(json.dumps(r) + "\n" for r in rows), encoding="utf-8")
        validate_handoff([WRITE, HOLD], path)

    check(hold, accept)
    with pytest.raises(ValueError, match="固定版本"):
        load_plans(path)
    with pytest.raises(ValueError, match="缺题"):
        check(accept)
    with pytest.raises(ValueError):
        check(accept, hold, accept)
    for bad in (
        dict(accept, order_id="other"), dict(accept, logistics_id="other"),
        dict(accept, steps=accept["steps"][::-1]), dict(accept, steps=[]),
        dict(accept, extra=True), dict(accept, schema="other"),
    ):
        with pytest.raises(ValueError):
            check(bad, hold)
    with pytest.raises(ValueError):
        check(accept, dict(hold, steps=accept["steps"]))
