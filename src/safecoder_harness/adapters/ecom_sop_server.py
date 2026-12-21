"""Standard FastMCP stdio Skills server exposing E-Commerce SOP Governance tools."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastmcp import FastMCP

from safecoder_harness.adapters.ecom_sop import (
    CommitDecisionAction,
    GovernanceDecisionStore,
    _READ_ACTIONS,
    SKILL_REGISTRY,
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

    # 按域注册同一套动作模型，避免 FastMCP 和 OpenHands 走不同的字段与顺序校验。
    def register_read(name: str):
        def read(arguments):
            return store.read(name, arguments.model_dump()).text

        read.__annotations__ = {"arguments": _READ_ACTIONS[name], "return": str}
        mcp.tool(name=name)(read)

    for name in SKILL_REGISTRY[store.case["domain"]]:
        register_read(name)

    @mcp.tool()
    def commit_governance_decision(
        case_id: str, domain: str, decision: str, score: float = 0.0, rationale: str = ""
    ) -> str:
        obs = store.submit(
            CommitDecisionAction(case_id=case_id, domain=domain, decision=decision, score=score, rationale=rationale),
            reliable_exec,
        )
        return obs.text

    return mcp, store


if __name__ == "__main__":
    root = Path(__file__).resolve().parents[3]
    bundle = load_ecom_sop_bundle(root / "benchmarks/ecom_sop/selected_cases.json")
    server, _ = build_ecom_sop_mcp_server(bundle["cases"][0], root / "runs/ecom_sop_mcp_ledger.json")
    server.run()
