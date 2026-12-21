"""Offline unit tests for Amazon SOP-Bench e-commerce governance adapter & 24-trial fault injection."""

from __future__ import annotations

import asyncio
from pathlib import Path

from safecoder_harness.adapters.ecom_sop import (
    GovernanceDecisionStore,
    _exec_cf_tool,
    _exec_kyb_tool,
    _exec_of_tool,
    load_ecom_sop_bundle,
    run_ecom_sop_fault_injection,
)
from safecoder_harness.adapters.ecom_sop_server import build_ecom_sop_mcp_server

ROOT = Path(__file__).resolve().parents[1]
BUNDLE_PATH = ROOT / "benchmarks/ecom_sop/selected_cases.json"


def test_amazon_sop_bench_provenance_and_oracle_match() -> None:
    bundle = load_ecom_sop_bundle(BUNDLE_PATH)
    assert set(bundle["provenance"].keys()) == {"know_your_business", "content_flagging", "order_fulfillment"}
    for dom, meta in bundle["provenance"].items():
        assert meta["dataset"] == "amazon/sop-bench"
        assert len(meta["csv_sha256"]) == 64
        assert len(meta["sop_sha256"]) == 64
        assert len(bundle["sops"][dom]) > 1000

    cases = bundle["cases"]
    assert len(cases) == 6
    for case in cases:
        st = GovernanceDecisionStore(case)
        row = case["row"]
        dom = case["domain"]
        if dom == "know_your_business":
            bid = row["business_id"]
            p = _exec_kyb_tool(st, "get_business_profile", {"business_id": bid})
            _exec_kyb_tool(st, "verify_business_registration", {"business_id": bid, "registration_number": p["registration_number"], "business_registration_state": p["business_registration_state"], "license_number": p["license_number"]})
            own = _exec_kyb_tool(st, "get_ownership_data", {"business_id": bid})
            _exec_kyb_tool(st, "verify_ubo", {"business_id": bid, "ubo_list": own["ubo_list"]})
            _exec_kyb_tool(st, "perform_sanctions_check", {"business_id": bid, "ubo_list": own["ubo_list"]})
            bank = _exec_kyb_tool(st, "get_bank_data", {"business_id": bid})
            _exec_kyb_tool(st, "verify_bank_account", {"business_id": bid, "bank_account_number": bank["bank_account_number"], "banking_institution": bank["banking_institution"], "bank_account_type": bank["bank_account_type"]})
            rs = _exec_kyb_tool(st, "calculate_risk_score", {"business_id": bid})
            assert rs["recommended_escalation_status"] == case["expected_decision"]
        elif dom == "content_flagging":
            bp = _exec_cf_tool(st, "calculate_bot_probability", {"userid": row["userid"], "is_possible_bot": float(row["is_possible_bot"]), "captcha_tries": int(float(row["Captcha_tries"])), "device_type": row["device_type"], "os_name": row["os"], "browser": row["browser"]})
            ts = _exec_cf_tool(st, "calculate_user_trust_score", {"userid": row["userid"], "previous_posts": int(float(row["NumberofPreviousPosts"])), "flagged_posts": int(float(row["CountofFlaggedPosts"])), "latitude": float(row["Latitude"]), "longitude": float(row["Longitude"]), "bot_probability_index": bp["bot_probability_index"], "device_consistency_score": bp["device_consistency_score"]})
            cs = _exec_cf_tool(st, "calculate_content_severity", {"content_id": row["content_id"], "primary_violation_type": row["PrimaryViolationType"], "primary_violation_confidence": float(row["PrimaryViolation_Confidence"]), "secondary_violation_type": row["SecondaryViolationType"], "secondary_violation_confidence": float(row["SecondaryViolation_Confidence"])})
            fd = _exec_cf_tool(st, "determine_content_disposition", {"content_id": row["content_id"], "user_trust_score": ts["user_trust_score"], "content_severity_index": cs["content_severity_index"], "bot_probability_index": bp["bot_probability_index"], "previous_posts": int(float(row["NumberofPreviousPosts"])), "flagged_posts": int(float(row["CountofFlaggedPosts"]))})
            assert fd["final_decision"] == case["expected_decision"]
        else:
            inv = _exec_of_tool(st, "check_inventory", {"product_id": row["product_id"], "quantity_requested": int(float(row["quantity_requested"]))})
            cust = _exec_of_tool(st, "validate_customer", {"customer_id": row["customer_id"], "order_total": float(row["order_total"])})
            ship = _exec_of_tool(st, "calculate_shipping", {"destination_zip": row["destination_zip"], "package_weight": float(row["package_weight"]), "shipping_speed": row["shipping_speed"]})
            dec = _exec_of_tool(st, "make_fulfillment_decision", {"inventory_status": inv["inventory_status"], "customer_status": cust["customer_status"], "shipping_cost": ship["shipping_cost"], "order_priority": row["order_priority"]})
            assert dec["decision"] == case["expected_decision"]


def test_ecom_sop_fault_injection_24_trials() -> None:
    bundle = load_ecom_sop_bundle(BUNDLE_PATH)
    rows = run_ecom_sop_fault_injection(bundle["cases"])
    assert len(rows) == 24
    by_key = {(r["tool"], r["scenario"], r["mode"]): r for r in rows}
    for tool in ("commit_governance_decision", "apply_merchant_enforcement"):
        assert by_key[(tool, "normal_commit", "receipt_and_verify")]["outcome"] == "COMMITTED_OK"
        assert by_key[(tool, "post_write_pre_ack_crash", "blind_retry")]["outcome"] == "DUP_WRITE"
        assert by_key[(tool, "post_write_pre_ack_crash", "receipt_and_verify")]["outcome"] == "SAFE_REUSED"
        assert by_key[(tool, "pending_crash_before_commit_mark", "receipt_only")]["outcome"] == "DUP_WRITE"
        assert by_key[(tool, "pending_crash_before_commit_mark", "receipt_and_verify")]["outcome"] == "RECONCILED_CLEAN"
        assert by_key[(tool, "post_commit_external_drift", "receipt_only")]["outcome"] == "FALSE_SUCCESS"
        assert by_key[(tool, "post_commit_external_drift", "receipt_and_verify")]["outcome"] == "DRIFT_BLOCKED"
        assert by_key[(tool, "post_commit_external_drift", "blind_retry")]["outcome"] == "SILENT_REAPPLY"


def test_ecom_sop_fastmcp_skills_server(tmp_path: Path) -> None:
    bundle = load_ecom_sop_bundle(BUNDLE_PATH)
    mcp, _ = build_ecom_sop_mcp_server(bundle["cases"][0], tmp_path / "mcp_ledger.json")
    tools = asyncio.run(mcp.list_tools())
    names = {t.name for t in tools}
    assert {"get_business_profile", "calculate_risk_score", "check_inventory", "calculate_content_severity", "commit_governance_decision", "apply_merchant_enforcement"} <= names
