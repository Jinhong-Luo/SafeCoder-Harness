"""Standard FastMCP stdio Skills server exposing E-Commerce SOP Governance tools."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastmcp import FastMCP

from safecoder_harness.adapters.ecom_sop import (
    CommitDecisionAction,
    EnforcementAction,
    GovernanceDecisionStore,
    _exec_cf_tool,
    _exec_kyb_tool,
    _exec_of_tool,
    load_ecom_sop_bundle,
    make_reliable_governance_executor,
)
from safecoder_harness.config import RecoveryMode
from safecoder_harness.tools.safe_file_editor import ActionReceiptLedger


def build_ecom_sop_mcp_server(
    case: dict[str, Any],
    ledger_path: Path,
    recovery_mode: RecoveryMode = "receipt_and_verify",
) -> tuple[FastMCP, GovernanceDecisionStore]:
    store = GovernanceDecisionStore(case)
    reliable_exec = make_reliable_governance_executor(store, ActionReceiptLedger(ledger_path), mode=recovery_mode)
    mcp = FastMCP("safecoder-ecom-sop-governance")

    @mcp.tool()
    def get_business_profile(business_id: str) -> str:
        res = _exec_kyb_tool(store, "get_business_profile", {"business_id": business_id})
        store.record_read("get_business_profile", res)
        return store.format_audit_dossier("get_business_profile", res)

    @mcp.tool()
    def calculate_risk_score(business_id: str) -> str:
        res = _exec_kyb_tool(store, "calculate_risk_score", {"business_id": business_id})
        store.record_read("calculate_risk_score", res)
        return store.format_audit_dossier("calculate_risk_score", res)

    @mcp.tool()
    def check_inventory(product_id: str, quantity_requested: int) -> str:
        res = _exec_of_tool(store, "check_inventory", {"product_id": product_id, "quantity_requested": quantity_requested})
        store.record_read("check_inventory", res)
        return store.format_audit_dossier("check_inventory", res)

    @mcp.tool()
    def calculate_content_severity(
        content_id: str,
        primary_violation_type: str,
        primary_violation_confidence: float,
        secondary_violation_type: str = "",
        secondary_violation_confidence: float = 0.0,
    ) -> str:
        res = _exec_cf_tool(
            store,
            "calculate_content_severity",
            {
                "content_id": content_id,
                "primary_violation_type": primary_violation_type,
                "primary_violation_confidence": primary_violation_confidence,
                "secondary_violation_type": secondary_violation_type,
                "secondary_violation_confidence": secondary_violation_confidence,
            },
        )
        store.record_read("calculate_content_severity", res)
        return store.format_audit_dossier("calculate_content_severity", res)

    @mcp.tool()
    def commit_governance_decision(
        case_id: str, domain: str, decision: str, score: float = 0.0, rationale: str = ""
    ) -> str:
        obs = reliable_exec(
            CommitDecisionAction(case_id=case_id, domain=domain, decision=decision, score=score, rationale=rationale)
        )
        return obs.text

    @mcp.tool()
    def apply_merchant_enforcement(case_id: str, target_entity: str, action_type: str, reason: str = "") -> str:
        obs = reliable_exec(
            EnforcementAction(case_id=case_id, target_entity=target_entity, action_type=action_type, reason=reason)
        )
        return obs.text

    return mcp, store


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[3]
    bundle = load_ecom_sop_bundle(root / "benchmarks/ecom_sop/selected_cases.json")
    server, _ = build_ecom_sop_mcp_server(bundle["cases"][0], root / "runs/ecom_sop_mcp_ledger.json")
    server.run()
