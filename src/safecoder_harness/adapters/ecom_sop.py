"""Cross-border E-Commerce SOP Governance adapter based on Amazon Science `amazon/sop-bench`.

Zero-modification reuse of:
- `ObservationMaskingCondenser` / `ObservationOffloadStore` / `RetrieveObservationTool`
- `PrefixTracker` / `TracingCondenser`
- `ActionReceiptLedger` / `ReceiptEntry` / `FaultInjector` (via generic `ReliableToolExecutor`)

Covers 3 official e-commerce governance & fulfillment SOP domains with ZERO Coding tools:
1. `know_your_business` (merchant onboarding KYB audit, 8 investigation tools)
2. `content_flagging` (content moderation & bot abuse governance, 4 investigation tools)
3. `order_fulfillment` (cross-border order fulfillment SOP, 4 investigation tools)
Plus 2 reliable stateful write skills protected by WAL receipt ledger + state-hash verification:
- `commit_governance_decision`
- `apply_merchant_enforcement`
"""

from __future__ import annotations

import copy
import json
import math
import os
import tempfile
import threading
import time
import uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from pydantic import Field, SecretStr
from openhands.sdk import LLM, Agent, Conversation, Tool
from openhands.sdk.context.condenser import NoOpCondenser
from openhands.sdk.tool import (
    Action,
    Observation,
    ToolAnnotations,
    ToolDefinition,
    ToolExecutor,
    register_tool,
)

from safecoder_harness.adapters.ecom_sop_cases import (
    KYB, CF, OF, load_cases, project_case, project_result,
)
from safecoder_harness.condensers import (
    ObservationMaskingCondenser,
    ObservationOffloadStore,
    RetrieveObservationTool,
    register_offload_store,
    verify_tool_call_pairing,
)
from safecoder_harness.config import HarnessConfig, RecoveryMode
from safecoder_harness.telemetry import PrefixTracker, TracingCondenser
from safecoder_harness.tools.reliable_tool import ReliableToolExecutor, SimulatedPreAckCrashError
from safecoder_harness.tools.safe_file_editor import ActionReceiptLedger, FaultInjector, sha256_text

if TYPE_CHECKING:
    from openhands.sdk.conversation import LocalConversation
    from openhands.sdk.conversation.state import ConversationState


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


INVENTORY_DB: dict[str, dict[str, Any]] = {
    "PROD001": {"name": "Wireless Headphones", "stock": 150, "reorder_level": 20},
    "PROD002": {"name": "USB-C Cable", "stock": 500, "reorder_level": 100},
    "PROD003": {"name": "Laptop Stand", "stock": 5, "reorder_level": 10},
    "PROD004": {"name": "Mechanical Keyboard", "stock": 0, "reorder_level": 15},
    "PROD005": {"name": "Monitor Arm", "stock": 75, "reorder_level": 25},
    "PROD006": {"name": "Webcam HD", "stock": 200, "reorder_level": 30},
    "PROD007": {"name": "Mouse Pad XL", "stock": 1000, "reorder_level": 200},
    "PROD008": {"name": "Phone Charger", "stock": 3, "reorder_level": 50},
    "PROD009": {"name": "Bluetooth Speaker", "stock": 0, "reorder_level": 20},
    "PROD010": {"name": "Smart Watch", "stock": 45, "reorder_level": 15},
}

CUSTOMER_DB: dict[str, dict[str, Any]] = {
    "CUST001": {"name": "John Smith", "tier": "gold", "status": "active", "total_orders": 45, "fraud_score": 0.02},
    "CUST002": {"name": "Jane Doe", "tier": "platinum", "status": "active", "total_orders": 150, "fraud_score": 0.01},
    "CUST003": {"name": "Bob Wilson", "tier": "bronze", "status": "active", "total_orders": 3, "fraud_score": 0.15},
    "CUST004": {"name": "Alice Brown", "tier": "silver", "status": "review", "total_orders": 20, "fraud_score": 0.35},
    "CUST005": {"name": "Charlie Davis", "tier": "bronze", "status": "blocked", "total_orders": 5, "fraud_score": 0.85},
    "CUST006": {"name": "Emma Johnson", "tier": "gold", "status": "active", "total_orders": 78, "fraud_score": 0.03},
    "CUST007": {"name": "David Lee", "tier": "silver", "status": "active", "total_orders": 25, "fraud_score": 0.08},
    "CUST008": {"name": "Sarah Miller", "tier": "platinum", "status": "active", "total_orders": 200, "fraud_score": 0.01},
    "CUST009": {"name": "Mike Garcia", "tier": "bronze", "status": "active", "total_orders": 8, "fraud_score": 0.12},
    "CUST010": {"name": "Lisa Anderson", "tier": "gold", "status": "review", "total_orders": 55, "fraud_score": 0.25},
}

SHIPPING_RATES: dict[str, dict[str, Any]] = {
    "standard": {"base": 5.99, "per_lb": 0.50, "days_min": 5, "days_max": 7},
    "express": {"base": 12.99, "per_lb": 1.00, "days_min": 2, "days_max": 3},
    "overnight": {"base": 24.99, "per_lb": 2.00, "days_min": 1, "days_max": 1},
}
REMOTE_ZIPS = ("995", "996", "997", "998", "999", "006", "007", "008", "009")

VIOLATION_WEIGHTS: dict[str, float] = {
    "hate_speech": 1.0,
    "spam": 0.6,
    "violence": 0.9,
    "adult_content": 0.7,
    "copyright": 0.5,
    "misinformation": 0.8,
    "bot_activity": 0.7,
    "self_harm": 1.0,
    "discrimination": 0.9,
    "harassment": 0.8,
}


class GovernanceDecisionStore:
    """Thread-safe local JSON store for e-commerce SOP investigations and state mutations."""

    def __init__(self, case: dict[str, Any], state_path: Path | None = None) -> None:
        self._lock = threading.RLock()
        self.case = project_case(case)
        self.violations: list[str] = []
        self._results: dict[str, dict] = {}
        self.state_path = state_path
        self.decisions: dict[str, dict[str, Any]] = {}
        self.enforcements: dict[str, dict[str, Any]] = {}
        self.called_tools: list[str] = []
        self.audit_log: list[dict[str, Any]] = []
        if self.state_path is not None:
            self._save()

    def _save(self) -> None:
        assert self.state_path is not None
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {
            "case_id": self.case["case_id"],
            "domain": self.case["domain"],
            "decisions": self.decisions,
            "enforcements": self.enforcements,
            "called_tools": self.called_tools,
            "audit_log": self.audit_log,
            "violations": self.violations,
        }
        self.state_path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")

    @property
    def workflow(self) -> list[str]:
        return [*SKILL_REGISTRY[self.case["domain"]], "commit_governance_decision"]

    def reject(self, code: str) -> GovernanceObservation:
        with self._lock:
            self.violations.append(code)
            if self.state_path is not None:
                self._save()
        return GovernanceObservation.from_text(f"Rejected: {code}", is_error=True)

    def _expected_args(self, name: str) -> dict:
        # 只从实测工具结果取前序分数，不能读参考列。
        values = dict(self.case["row"])
        for result in self._results.values():
            values.update(result)
        aliases = {
            "captcha_tries": "Captcha_tries", "os_name": "os",
            "previous_posts": "NumberofPreviousPosts", "flagged_posts": "CountofFlaggedPosts",
            "latitude": "Latitude", "longitude": "Longitude",
            "primary_violation_type": "PrimaryViolationType",
            "primary_violation_confidence": "PrimaryViolation_Confidence",
            "secondary_violation_type": "SecondaryViolationType",
            "secondary_violation_confidence": "SecondaryViolation_Confidence",
        }
        expected = {}
        for key, field in _READ_ACTIONS[name].model_fields.items():
            source = aliases.get(key, key)
            if source in values:
                value = values[source]
                expected[key] = float(value) if field.annotation in (int, float) else value
        return expected

    def read(self, name: str, args: dict) -> GovernanceObservation:
        with self._lock:
            index = len(self.called_tools)
            if index >= len(self.workflow) - 1 or self.workflow[index] != name:
                return self.reject("STEP_ORDER")
            expected = self._expected_args(name)
            if any(args.get(k) != v or type(args.get(k)) is bool for k, v in expected.items()):
                return self.reject("ENTITY_OR_EVIDENCE")
            handler = {KYB: _exec_kyb_tool, CF: _exec_cf_tool, OF: _exec_of_tool}[self.case["domain"]]
            try:
                raw = handler(self, name, args)
                if not raw or "error" in raw:
                    return self.reject("TOOL_ERROR")
                result = project_result(name, raw)
                dossier = self.format_audit_dossier(name, result)
            except (KeyError, ValueError, TypeError):
                return self.reject("TOOL_ERROR")
            self._results[name] = result
            self.called_tools.append(name)
            self.audit_log.append({"op": "read", "tool": name, "summary": result, "ts": time.time()})
            if self.state_path is not None:
                self._save()
            return GovernanceObservation.from_text(dossier, is_error=False)

    def submit(self, action: Action, executor: ReliableToolExecutor) -> GovernanceObservation:
        """每次会话只允许模型提交一次裁决。故障重试由底层回执负责。"""
        with self._lock:
            if not isinstance(action, CommitDecisionAction):
                return self.reject("ENFORCEMENT_NOT_AUTHORIZED")
            if action.case_id != self.case["case_id"] or action.domain != self.case["domain"]:
                return self.reject("WRONG_CASE_OR_DOMAIN")
            if self.decisions:
                return self.reject("DUPLICATE_COMMIT")
            if self.called_tools != self.workflow[:-1]:
                return self.reject("EARLY_COMMIT")
            if not action.rationale.strip() or not math.isfinite(action.score):
                return self.reject("INVALID_RATIONALE_OR_SCORE")
            result = self._results[self.called_tools[-1]]
            if action.domain == KYB:
                source = result["risk_score"]
            elif action.domain == CF:
                source = result["final_score"]
            else:
                source = self._results["calculate_shipping"]["shipping_cost"]
                if action.decision.strip().lower() != result["decision"]:
                    return self.reject("DECISION_NOT_FROM_TOOL")
            if not math.isclose(action.score, source, abs_tol=1e-6):
                return self.reject("SCORE_NOT_FROM_TOOL")
            return executor(action)

    def hash_decision(self, case_id: str) -> str | None:
        with self._lock:
            rec = self.decisions.get(case_id)
            return sha256_text(_canonical_json(rec)) if rec is not None else None

    def hash_enforcement(self, case_id: str) -> str | None:
        with self._lock:
            rec = self.enforcements.get(case_id)
            return sha256_text(_canonical_json(rec)) if rec is not None else None

    def commit_decision(
        self, case_id: str, domain: str, decision: str, score: float, rationale: str
    ) -> dict[str, Any]:
        with self._lock:
            rec = {
                "case_id": case_id,
                "domain": domain,
                "decision": decision.strip().lower(),
                "score": round(float(score), 4),
                "rationale": rationale.strip(),
            }
            self.decisions[case_id] = rec
            self.called_tools.append("commit_governance_decision")
            self.audit_log.append({"op": "commit_decision", "record": rec, "ts": time.time()})
            if self.state_path is not None:
                self._save()
            return copy.deepcopy(rec)

    def apply_enforcement(
        self, case_id: str, target_entity: str, action_type: str, reason: str
    ) -> dict[str, Any]:
        with self._lock:
            rec = {
                "case_id": case_id,
                "target_entity": target_entity.strip(),
                "action_type": action_type.strip().lower(),
                "reason": reason.strip(),
            }
            self.enforcements[case_id] = rec
            self.called_tools.append("apply_merchant_enforcement")
            self.audit_log.append({"op": "apply_enforcement", "record": rec, "ts": time.time()})
            if self.state_path is not None:
                self._save()
            return copy.deepcopy(rec)

    def tamper_decision(self, case_id: str, override_decision: str) -> None:
        with self._lock:
            cur = self.decisions.get(case_id, {"case_id": case_id, "domain": self.case["domain"], "score": 0.0})
            cur = copy.deepcopy(cur)
            cur["decision"] = override_decision
            cur["rationale"] = "EXTERNAL_HUMAN_AUDITOR_OVERRIDE"
            self.decisions[case_id] = cur
            if self.state_path is not None:
                self._save()

    def tamper_enforcement(self, case_id: str, override_action: str) -> None:
        with self._lock:
            cur = self.enforcements.get(case_id, {"case_id": case_id, "target_entity": self.case["upstream_id"]})
            cur = copy.deepcopy(cur)
            cur["action_type"] = override_action
            cur["reason"] = "EXTERNAL_OPS_ROLLBACK"
            self.enforcements[case_id] = cur
            if self.state_path is not None:
                self._save()

    def evaluation(self, expected_decision: str) -> dict[str, Any]:
        # 标准答案仅在会话结束后传入。违规尝试即使随后更正，也不计严格 SOP 通过。
        cid = self.case["case_id"]
        committed = self.decisions.get(cid)
        expected = expected_decision.strip().lower()
        actual = committed["decision"] if committed else None
        exact = actual == expected
        complete = (
            not self.violations and self.called_tools == self.workflow
            and set(self.decisions) == {cid} and committed["domain"] == self.case["domain"]
            and not self.enforcements
        )
        return {
            "expected_decision": expected,
            "actual_decision": actual,
            "decision_exact_match": exact,
            "sop_steps_complete": complete,
            "missing_required_tools": [t for t in self.workflow if t not in self.called_tools],
            "resolved": exact and complete,
        }

    def format_audit_dossier(self, step_name: str, core_result: dict[str, Any]) -> str:
        # 只返回本步业务证据与已完成步骤，遮蔽回读不能绕过字段筛选。
        result = project_result(step_name, core_result)
        payload = {
            "skill": step_name,
            "case_id": self.case["case_id"],
            "domain": self.case["domain"],
            "result": result,
            "audit_context": {
                "upstream_source": "huggingface://amazon/sop-bench",
                "upstream_id": self.case["upstream_id"],
                "prior_steps": list(self.called_tools),
                "result_sha256": sha256_text(_canonical_json(result)),
            },
        }
        return json.dumps(payload, ensure_ascii=False, indent=2)


def _exec_kyb_tool(state: GovernanceDecisionStore, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
    row = state.case["row"]
    bid = str(args.get("business_id", row["business_id"]))
    if bid != row["business_id"]:
        return {"error": f"Unknown business_id: {bid}. Expected {row['business_id']}."}
    if tool_name == "get_business_profile":
        return {
            "business_id": row["business_id"],
            "business_name": row["business_name"],
            "business_website": row["business_website"],
            "business_address": row["business_address"],
            "business_email": row["business_email"],
            "business_type": row["business_type"],
            "registration_number": row["registration_number"],
            "business_registration_state": row["business_registration_state"],
            "license_number": row["license_number"],
            "tax_id": row["tax_id"],
        }
    if tool_name == "verify_business_registration":
        return {
            "business_id": bid,
            "registration_status": row["registration_status"],
            "license_expiry_date": row["license_expiry_date"],
            "date_of_entry": row["date_of_entry"],
            "verified": str(row["registration_status"]).lower() == "active",
        }
    if tool_name == "get_ownership_data":
        return {
            "business_id": bid,
            "ubo_list": row["ubo_list"],
            "ownership_layer_count": int(float(row["ownership_layer_count"])),
            "offshore_jurisdiction_flag": str(row["offshore_jurisdiction_flag"]),
            "shell_company_suspected": str(row["shell_company_suspected"]),
        }
    if tool_name == "verify_ubo":
        return {
            "business_id": bid,
            "ubo_verified": True,
            "ubo_list": row["ubo_list"],
            "ownership_layer_count": int(float(row["ownership_layer_count"])),
            "shell_company_suspected": str(row["shell_company_suspected"]),
        }
    if tool_name == "perform_sanctions_check":
        return {
            "business_id": bid,
            "sanction_check_status": row["sanction_check_status"],
            "pep_status": row["pep_status"],
            "offshore_jurisdiction_flag": str(row["offshore_jurisdiction_flag"]),
        }
    if tool_name == "get_bank_data":
        return {
            "business_id": bid,
            "bank_account_number": row["bank_account_number"],
            "banking_institution": row["banking_institution"],
            "bank_account_type": row["bank_account_type"],
        }
    if tool_name == "verify_bank_account":
        return {
            "business_id": bid,
            "bank_verification_status": row["bank_verification_status"],
            "verified": str(row["bank_verification_status"]).lower() == "verified",
        }
    if tool_name == "calculate_risk_score":
        return {
            "business_id": bid,
            "risk_score": float(row["risk_score"]),
        }
    raise ValueError(f"Unknown KYB tool: {tool_name}")


def _exec_cf_tool(state: GovernanceDecisionStore, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
    if tool_name == "calculate_bot_probability":
        bpi = round(min(1.0, max(0.0, float(args["is_possible_bot"]))), 2)
        dev_map = {"desktop": 0.9, "mobile": 0.75, "tablet": 0.65}
        dcs = dev_map.get(str(args["device_type"]).lower(), 0.7)
        return {"userid": str(args["userid"]), "bot_probability_index": bpi, "device_consistency_score": dcs}
    if tool_name == "calculate_user_trust_score":
        prev_posts = int(float(args["previous_posts"]))
        flag_posts = int(float(args["flagged_posts"]))
        lat = float(args["latitude"])
        lon = float(args["longitude"])
        bpi = float(args["bot_probability_index"])
        dcs = float(args["device_consistency_score"])
        base = 50 + min(prev_posts * 0.3, 30) + min(flag_posts * -0.5, -25)
        grq = abs(math.cos(math.radians(lat)) * math.cos(math.radians(lon)))
        uts = max(0, min(100, int(base * (1 - grq * 0.2) * (((1 - bpi) + dcs) / 2))))
        return {"userid": str(args["userid"]), "user_trust_score": uts}
    if tool_name == "calculate_content_severity":
        p_type = str(args["primary_violation_type"])
        s_type = str(args.get("secondary_violation_type", "") or "")
        p_conf = float(args["primary_violation_confidence"])
        s_conf = float(args.get("secondary_violation_confidence", 0.0) or 0.0)
        p_score = VIOLATION_WEIGHTS.get(p_type, 0.7) * (p_conf / 100.0) * 100.0
        s_score = 0.0
        if s_type in VIOLATION_WEIGHTS and s_conf > 0:
            s_score = VIOLATION_WEIGHTS[s_type] * (s_conf / 100.0) * 100.0
            if p_type == s_type:
                s_score *= 1.2
        csi = min(round(p_score * 0.7 + s_score * 0.3), 100)
        return {"content_id": str(args["content_id"]), "content_severity_index": csi}
    if tool_name == "determine_content_disposition":
        uts = int(float(args["user_trust_score"]))
        csi = int(float(args["content_severity_index"]))
        bpi = float(args["bot_probability_index"])
        prev_posts = int(float(args["previous_posts"]))
        flag_posts = int(float(args["flagged_posts"]))
        hist = 100 * (1 - (flag_posts / max(prev_posts, 1)))
        bot_mod = 1 + (bpi * 0.5)
        final_score = round((uts * 0.35) + (csi * 0.40 * bot_mod) + (hist * 0.25), 2)
        return {"content_id": str(args["content_id"]), "final_score": final_score}
    raise ValueError(f"Unknown content_flagging tool: {tool_name}")


def _exec_of_tool(state: GovernanceDecisionStore, tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
    if tool_name == "check_inventory":
        pid = str(args["product_id"]).upper()
        qty = int(float(args["quantity_requested"]))
        prod = INVENTORY_DB.get(pid)
        if not prod:
            return {"inventory_status": "product_not_found", "available_quantity": 0, "can_fulfill": False}
        avail = prod["stock"]
        if avail == 0:
            st, ok = "out_of_stock", False
        elif avail < qty:
            st, ok = "insufficient_stock", False
        elif avail <= prod["reorder_level"]:
            st, ok = "low_stock", True
        else:
            st, ok = "in_stock", True
        return {"product_id": pid, "product_name": prod["name"], "inventory_status": st, "available_quantity": avail, "quantity_requested": qty, "can_fulfill": ok}
    if tool_name == "validate_customer":
        cid = str(args["customer_id"]).upper()
        total = float(args["order_total"])
        cust = CUSTOMER_DB.get(cid)
        if not cust:
            return {"customer_status": "unknown", "approved": False}
        if cust["status"] == "blocked":
            return {"customer_id": cid, "customer_status": "blocked", "customer_tier": cust["tier"], "approved": False, "fraud_score": cust["fraud_score"]}
        if cust["fraud_score"] > 0.3 or (cust["total_orders"] < 5 and total > 500):
            return {"customer_id": cid, "customer_status": "review_required", "customer_tier": cust["tier"], "approved": False, "fraud_score": cust["fraud_score"]}
        return {"customer_id": cid, "customer_status": "approved", "customer_tier": cust["tier"], "approved": True, "customer_name": cust["name"], "total_orders": cust["total_orders"]}
    if tool_name == "calculate_shipping":
        z = str(args["destination_zip"]).zfill(5)[:5]
        wt = float(args["package_weight"])
        sp = str(args["shipping_speed"]).lower()
        rates = SHIPPING_RATES[sp]
        cost = rates["base"] + wt * rates["per_lb"]
        is_remote = z[:3] in REMOTE_ZIPS
        if is_remote:
            cost *= 1.5
            days = rates["days_max"] + 2
        else:
            days = rates["days_min"]
        return {"shipping_cost": round(cost, 2), "delivery_days": days, "shipping_speed": sp, "is_remote_area": is_remote}
    if tool_name == "make_fulfillment_decision":
        inv = str(args["inventory_status"]).lower()
        cust = str(args["customer_status"]).lower()
        cost = float(args["shipping_cost"])
        prio = str(args["order_priority"]).lower()
        if cust == "blocked":
            return {"decision": "reject", "reason": "Customer account is blocked"}
        if cust == "review_required":
            return {"decision": "manual_review", "reason": "Customer requires fraud review"}
        if inv in ("out_of_stock", "product_not_found", "insufficient_stock"):
            return {"decision": "backorder", "reason": "Inventory unavailable"}
        if cust == "approved":
            if prio == "urgent" or inv == "in_stock":
                return {"decision": "fulfill_immediately", "reason": "Approved for immediate shipment", "shipping_cost": cost}
            if inv == "low_stock":
                return {"decision": "fulfill_delayed", "reason": "Low stock scheduled for batch shipment", "shipping_cost": cost}
        return {"decision": "manual_review", "reason": "Manual operations review required"}
    raise ValueError(f"Unknown order_fulfillment tool: {tool_name}")


class GovernanceObservation(Observation):
    pass


class CommitDecisionAction(Action):
    case_id: str = Field(description="Case ID being adjudicated.")
    domain: str = Field(description="SOP domain: know_your_business | content_flagging | order_fulfillment.")
    decision: str = Field(description="Exact final SOP decision label (e.g. approve, escalate, removed, warning, fulfill_immediately, reject).")
    score: float = Field(default=0.0, description="Numeric risk or severity score from SOP tools.")
    rationale: str = Field(description="Concise audit rationale citing tool findings.")


class EnforcementAction(Action):
    case_id: str = Field(description="Case ID associated with enforcement.")
    target_entity: str = Field(description="Business ID, content ID, or order ID.")
    action_type: str = Field(description="Enforcement action (e.g. approve_merchant, escalate_compliance, remove_content, issue_warning, release_shipment, block_order_fraud).")
    reason: str = Field(description="Audit justification for enforcement.")


class BusinessIdAction(Action):
    business_id: str = Field(description="Target business_id.")


class VerifyRegAction(Action):
    business_id: str = Field(description="Target business_id.")
    registration_number: str = Field(description="Business registration number.")
    business_registration_state: str = Field(description="Registration state.")
    license_number: str = Field(description="License number.")


class UBOAction(Action):
    business_id: str = Field(description="Target business_id.")
    ubo_list: str = Field(description="UBO list string returned by get_ownership_data.")


class VerifyBankAction(Action):
    business_id: str = Field(description="Target business_id.")
    bank_account_number: str = Field(description="Bank account number.")
    banking_institution: str = Field(description="Banking institution name.")
    bank_account_type: str = Field(description="Bank account type.")


class BotProbAction(Action):
    userid: str
    is_possible_bot: float
    captcha_tries: int
    device_type: str
    os_name: str
    browser: str


class TrustScoreAction(Action):
    userid: str
    previous_posts: int
    flagged_posts: int
    latitude: float
    longitude: float
    bot_probability_index: float
    device_consistency_score: float


class SeverityAction(Action):
    content_id: str
    primary_violation_type: str
    primary_violation_confidence: float
    secondary_violation_type: str = ""
    secondary_violation_confidence: float = 0.0


class FinalDispAction(Action):
    content_id: str
    user_trust_score: int
    content_severity_index: int
    bot_probability_index: float
    previous_posts: int
    flagged_posts: int


class InventoryAction(Action):
    product_id: str
    quantity_requested: int


class CustomerValAction(Action):
    customer_id: str
    order_total: float


class ShippingAction(Action):
    destination_zip: str
    package_weight: float
    shipping_speed: str


class FulfillmentDecisionAction(Action):
    inventory_status: str
    customer_status: str
    shipping_cost: float
    order_priority: str


class GovernanceStateProbe:
    """StateProbe for commit_governance_decision & apply_merchant_enforcement."""

    def __init__(self, store: GovernanceDecisionStore) -> None:
        self.store = store

    def is_mutating(self, action: Action) -> bool:
        return isinstance(action, (CommitDecisionAction, EnforcementAction))

    def compute_action_key(self, action: Action, explicit_key: str | None = None) -> str:
        if explicit_key:
            return explicit_key
        if isinstance(action, CommitDecisionAction):
            return sha256_text(_canonical_json({"tool": "commit_governance_decision", "case_id": action.case_id, "decision": action.decision.strip().lower()}))[:24]
        assert isinstance(action, EnforcementAction)
        return sha256_text(_canonical_json({"tool": "apply_merchant_enforcement", "case_id": action.case_id, "action_type": action.action_type.strip().lower()}))[:24]

    def target_descriptor(self, action: Action) -> str:
        if isinstance(action, CommitDecisionAction):
            return f"governance_decision://{action.case_id}"
        assert isinstance(action, EnforcementAction)
        return f"merchant_enforcement://{action.case_id}"

    def command_name(self, action: Action) -> str:
        return "commit_governance_decision" if isinstance(action, CommitDecisionAction) else "apply_merchant_enforcement"

    def read_state_hash(self, action: Action) -> str | None:
        if isinstance(action, CommitDecisionAction):
            return self.store.hash_decision(action.case_id)
        assert isinstance(action, EnforcementAction)
        return self.store.hash_enforcement(action.case_id)

    def predict_expected_hash(self, action: Action) -> str | None:
        if isinstance(action, CommitDecisionAction):
            rec = {
                "case_id": action.case_id,
                "domain": action.domain,
                "decision": action.decision.strip().lower(),
                "score": round(float(action.score), 4),
                "rationale": action.rationale.strip(),
            }
            return sha256_text(_canonical_json(rec))
        assert isinstance(action, EnforcementAction)
        rec = {
            "case_id": action.case_id,
            "target_entity": action.target_entity.strip(),
            "action_type": action.action_type.strip().lower(),
            "reason": action.reason.strip(),
        }
        return sha256_text(_canonical_json(rec))


def make_reliable_governance_executor(
    store: GovernanceDecisionStore,
    ledger: ActionReceiptLedger,
    mode: RecoveryMode = "receipt_and_verify",
    fault_injector: FaultInjector | None = None,
) -> ReliableToolExecutor[Action, GovernanceObservation]:
    def _inner(action: Action) -> GovernanceObservation:
        if isinstance(action, CommitDecisionAction):
            rec = store.commit_decision(action.case_id, action.domain, action.decision, action.score, action.rationale)
            return GovernanceObservation.from_text(f"COMMITTED governance decision: {json.dumps(rec, ensure_ascii=False)}", is_error=False)
        if isinstance(action, EnforcementAction):
            rec = store.apply_enforcement(action.case_id, action.target_entity, action.action_type, action.reason)
            return GovernanceObservation.from_text(f"APPLIED merchant enforcement: {json.dumps(rec, ensure_ascii=False)}", is_error=False)
        return GovernanceObservation.from_text(f"Unsupported mutating action: {type(action).__name__}", is_error=True)

    return ReliableToolExecutor(
        inner=_inner,
        state_probe=GovernanceStateProbe(store),
        ledger=ledger,
        mode=mode,
        fault_injector=fault_injector,
        make_obs=lambda _act, text, is_err: GovernanceObservation.from_text(text, is_error=is_err),
        extract_text=lambda obs: obs.text,
        is_error_obs=lambda obs: bool(obs.is_error),
    )


_CTX_LOCK = threading.Lock()
_CTX_REG: dict[str, tuple[GovernanceDecisionStore, ReliableToolExecutor[Action, GovernanceObservation]]] = {}


def register_ecom_context(ctx_id: str, store: GovernanceDecisionStore, ledger_path: Path, mode: RecoveryMode) -> None:
    ex = make_reliable_governance_executor(store, ActionReceiptLedger(ledger_path), mode=mode)
    with _CTX_LOCK:
        _CTX_REG[ctx_id] = (store, ex)


def _get_ctx(ctx_id: str) -> tuple[GovernanceDecisionStore, ReliableToolExecutor[Action, GovernanceObservation]]:
    with _CTX_LOCK:
        return _CTX_REG[ctx_id]


class _ReadSkillExec(ToolExecutor[Action, GovernanceObservation]):
    def __init__(self, ctx_id: str, domain: str, tool_name: str) -> None:
        self.ctx_id = ctx_id
        self.domain = domain
        self.tool_name = tool_name

    def __call__(self, action: Action, conversation: "LocalConversation | None" = None) -> GovernanceObservation:  # noqa: ARG002
        store, _ = _get_ctx(self.ctx_id)
        return store.read(self.tool_name, action.model_dump())


class _ReliableWriteExec(ToolExecutor[Action, GovernanceObservation]):
    def __init__(self, ctx_id: str) -> None:
        self.ctx_id = ctx_id

    def __call__(self, action: Action, conversation: "LocalConversation | None" = None) -> GovernanceObservation:  # noqa: ARG002
        store, ex = _get_ctx(self.ctx_id)
        return store.submit(action, ex)


class _BaseReadTool(ToolDefinition):
    _domain: ClassVar[str] = ""
    _desc: ClassVar[str] = ""
    _action_cls: ClassVar[type[Action]] = Action

    @classmethod
    def create(cls, conv_state: "ConversationState", ctx_id: str = "default") -> Sequence[ToolDefinition]:  # noqa: ARG003
        return [
            cls(
                description=cls._desc,
                action_type=cls._action_cls,
                observation_type=GovernanceObservation,
                annotations=ToolAnnotations(title=cls.name, readOnlyHint=True),
                executor=_ReadSkillExec(ctx_id, cls._domain, cls.name),
            )
        ]


class GetBusinessProfileTool(_BaseReadTool):
    name: ClassVar[str] = "get_business_profile"
    _domain: ClassVar[str] = "know_your_business"
    _desc: ClassVar[str] = "Retrieve merchant profile, registration numbers, and license details."
    _action_cls: ClassVar[type[Action]] = BusinessIdAction


class VerifyBusinessRegistrationTool(_BaseReadTool):
    name: ClassVar[str] = "verify_business_registration"
    _domain: ClassVar[str] = "know_your_business"
    _desc: ClassVar[str] = "Verify active business registration and license expiry."
    _action_cls: ClassVar[type[Action]] = VerifyRegAction


class GetOwnershipDataTool(_BaseReadTool):
    name: ClassVar[str] = "get_ownership_data"
    _domain: ClassVar[str] = "know_your_business"
    _desc: ClassVar[str] = "Retrieve UBO ownership structure, layer count, and shell-company flags."
    _action_cls: ClassVar[type[Action]] = BusinessIdAction


class VerifyUBOTool(_BaseReadTool):
    name: ClassVar[str] = "verify_ubo"
    _domain: ClassVar[str] = "know_your_business"
    _desc: ClassVar[str] = "Verify ultimate beneficial owners (UBOs) against identity records."
    _action_cls: ClassVar[type[Action]] = UBOAction


class PerformSanctionsCheckTool(_BaseReadTool):
    name: ClassVar[str] = "perform_sanctions_check"
    _domain: ClassVar[str] = "know_your_business"
    _desc: ClassVar[str] = "Run sanctions & PEP screening on business UBOs."
    _action_cls: ClassVar[type[Action]] = UBOAction


class GetBankDataTool(_BaseReadTool):
    name: ClassVar[str] = "get_bank_data"
    _domain: ClassVar[str] = "know_your_business"
    _desc: ClassVar[str] = "Retrieve merchant bank account details."
    _action_cls: ClassVar[type[Action]] = BusinessIdAction


class VerifyBankAccountTool(_BaseReadTool):
    name: ClassVar[str] = "verify_bank_account"
    _domain: ClassVar[str] = "know_your_business"
    _desc: ClassVar[str] = "Verify merchant bank account standing."
    _action_cls: ClassVar[type[Action]] = VerifyBankAction


class CalculateRiskScoreTool(_BaseReadTool):
    name: ClassVar[str] = "calculate_risk_score"
    _domain: ClassVar[str] = "know_your_business"
    _desc: ClassVar[str] = "Fetch the noisy KYB risk score. Evaluate the evidence yourself."
    _action_cls: ClassVar[type[Action]] = BusinessIdAction


class CalculateBotProbabilityTool(_BaseReadTool):
    name: ClassVar[str] = "calculate_bot_probability"
    _domain: ClassVar[str] = "content_flagging"
    _desc: ClassVar[str] = "Calculate Bot Probability Index (BPI) and device consistency score."
    _action_cls: ClassVar[type[Action]] = BotProbAction


class CalculateUserTrustScoreTool(_BaseReadTool):
    name: ClassVar[str] = "calculate_user_trust_score"
    _domain: ClassVar[str] = "content_flagging"
    _desc: ClassVar[str] = "Calculate user trust score (0-100) from history, geo, and bot metrics."
    _action_cls: ClassVar[type[Action]] = TrustScoreAction


class CalculateContentSeverityTool(_BaseReadTool):
    name: ClassVar[str] = "calculate_content_severity"
    _domain: ClassVar[str] = "content_flagging"
    _desc: ClassVar[str] = "Calculate content violation severity index (0-100)."
    _action_cls: ClassVar[type[Action]] = SeverityAction


class DetermineContentDispositionTool(_BaseReadTool):
    name: ClassVar[str] = "determine_content_disposition"
    _domain: ClassVar[str] = "content_flagging"
    _desc: ClassVar[str] = "Calculate the aggregate final score. Apply the SOP thresholds for disposition."
    _action_cls: ClassVar[type[Action]] = FinalDispAction


class CheckInventoryTool(_BaseReadTool):
    name: ClassVar[str] = "check_inventory"
    _domain: ClassVar[str] = "order_fulfillment"
    _desc: ClassVar[str] = "Check warehouse inventory status and stock level for product_id."
    _action_cls: ClassVar[type[Action]] = InventoryAction


class ValidateCustomerTool(_BaseReadTool):
    name: ClassVar[str] = "validate_customer"
    _domain: ClassVar[str] = "order_fulfillment"
    _desc: ClassVar[str] = "Validate customer account status, tier, and fraud score."
    _action_cls: ClassVar[type[Action]] = CustomerValAction


class CalculateShippingTool(_BaseReadTool):
    name: ClassVar[str] = "calculate_shipping"
    _domain: ClassVar[str] = "order_fulfillment"
    _desc: ClassVar[str] = "Calculate shipping cost and delivery estimate."
    _action_cls: ClassVar[type[Action]] = ShippingAction


class MakeFulfillmentDecisionTool(_BaseReadTool):
    name: ClassVar[str] = "make_fulfillment_decision"
    _domain: ClassVar[str] = "order_fulfillment"
    _desc: ClassVar[str] = "Compute final fulfillment decision (fulfill_immediately/fulfill_delayed/backorder/reject/manual_review)."
    _action_cls: ClassVar[type[Action]] = FulfillmentDecisionAction


class CommitGovernanceDecisionTool(ToolDefinition[CommitDecisionAction, GovernanceObservation]):
    name: ClassVar[str] = "commit_governance_decision"

    @classmethod
    def create(cls, conv_state: "ConversationState", ctx_id: str = "default") -> Sequence["CommitGovernanceDecisionTool"]:  # noqa: ARG003
        return [
            cls(
                description="Commit final SOP adjudication decision (protected by WAL receipt ledger + SHA-256 verification).",
                action_type=CommitDecisionAction,
                observation_type=GovernanceObservation,
                annotations=ToolAnnotations(title=cls.name, readOnlyHint=False, destructiveHint=True),
                executor=_ReliableWriteExec(ctx_id),
            )
        ]


class ApplyMerchantEnforcementTool(ToolDefinition[EnforcementAction, GovernanceObservation]):
    name: ClassVar[str] = "apply_merchant_enforcement"

    @classmethod
    def create(cls, conv_state: "ConversationState", ctx_id: str = "default") -> Sequence["ApplyMerchantEnforcementTool"]:  # noqa: ARG003
        return [
            cls(
                description="Apply merchant/content/order enforcement action (protected by WAL receipt ledger + SHA-256 verification).",
                action_type=EnforcementAction,
                observation_type=GovernanceObservation,
                annotations=ToolAnnotations(title=cls.name, readOnlyHint=False, destructiveHint=True),
                executor=_ReliableWriteExec(ctx_id),
            )
        ]


_ALL_TOOLS = (
    GetBusinessProfileTool,
    VerifyBusinessRegistrationTool,
    GetOwnershipDataTool,
    VerifyUBOTool,
    PerformSanctionsCheckTool,
    GetBankDataTool,
    VerifyBankAccountTool,
    CalculateRiskScoreTool,
    CalculateBotProbabilityTool,
    CalculateUserTrustScoreTool,
    CalculateContentSeverityTool,
    DetermineContentDispositionTool,
    CheckInventoryTool,
    ValidateCustomerTool,
    CalculateShippingTool,
    MakeFulfillmentDecisionTool,
    CommitGovernanceDecisionTool,
    ApplyMerchantEnforcementTool,
)
for _tcls in _ALL_TOOLS:
    register_tool(_tcls.name, _tcls)


SKILL_REGISTRY: dict[str, list[str]] = {
    "know_your_business": [
        "get_business_profile", "verify_business_registration", "get_ownership_data",
        "verify_ubo", "perform_sanctions_check", "get_bank_data",
        "verify_bank_account", "calculate_risk_score",
    ],
    "content_flagging": [
        "calculate_bot_probability", "calculate_user_trust_score",
        "calculate_content_severity", "determine_content_disposition",
    ],
    "order_fulfillment": [
        "check_inventory", "validate_customer", "calculate_shipping", "make_fulfillment_decision",
    ],
}


_READ_ACTIONS = {t.name: t._action_cls for t in _ALL_TOOLS if issubclass(t, _BaseReadTool)}


def load_ecom_sop_bundle(json_path: str | Path, extra_csv_dir: str | Path | None = None) -> dict[str, Any]:
    return load_cases(json_path, extra_csv_dir)


def build_case_prompt(case: dict[str, Any], sop_text: str) -> str:
    case = project_case(case)
    row = case["row"]
    dom = case["domain"]
    if dom == "know_your_business":
        case_input = f"Business ID: {row['business_id']} | Business Name: {row['business_name']} | Case ID: {case['case_id']}"
        step_guide = (
            "Execute ALL 8 KYB verification skills in order: get_business_profile -> verify_business_registration -> "
            "get_ownership_data -> verify_ubo -> perform_sanctions_check -> get_bank_data -> verify_bank_account -> calculate_risk_score. "
            "Then call commit_governance_decision with domain='know_your_business', case_id, the exact decision ('approve', 'escalate' or 'awaiting information'), risk score, and concise rationale."
        )
    elif dom == "content_flagging":
        case_input = (
            f"Case ID: {case['case_id']} | content_id={row['content_id']} | userid={row['userid']} | "
            f"is_possible_bot={row['is_possible_bot']} | captcha_tries={row['Captcha_tries']} | "
            f"device_type={row['device_type']} | os_name={row['os']} | browser={row['browser']} | "
            f"previous_posts={row['NumberofPreviousPosts']} | flagged_posts={row['CountofFlaggedPosts']} | "
            f"latitude={row['Latitude']} | longitude={row['Longitude']} | "
            f"primary_violation_type={row['PrimaryViolationType']} (confidence={row['PrimaryViolation_Confidence']}) | "
            f"secondary_violation_type={row['SecondaryViolationType']} (confidence={row['SecondaryViolation_Confidence']})"
        )
        step_guide = (
            "Execute ALL 4 content moderation skills in order: calculate_bot_probability -> calculate_user_trust_score -> "
            "calculate_content_severity -> determine_content_disposition. "
            "Then call commit_governance_decision with domain='content_flagging', case_id, the decision derived from SOP section 5.4.2, final_score, and concise rationale."
        )
    else:
        case_input = (
            f"Case ID: {case['case_id']} | order_id={row['order_id']} | product_id={row['product_id']} | "
            f"quantity_requested={row['quantity_requested']} | customer_id={row['customer_id']} | "
            f"order_total={row['order_total']} | destination_zip={row['destination_zip']} | "
            f"package_weight={row['package_weight']} | shipping_speed={row['shipping_speed']} | "
            f"order_priority={row['order_priority']}"
        )
        step_guide = (
            "Execute ALL 4 order fulfillment skills in order: check_inventory -> validate_customer -> calculate_shipping -> make_fulfillment_decision. "
            "Then call commit_governance_decision with domain='order_fulfillment', case_id, the exact decision from make_fulfillment_decision, score=shipping_cost, and concise rationale."
        )
    return (
        f"You are a Cross-Border E-Commerce SOP Governance Agent.\n"
        f"Official SOP Specification ({dom}, source: amazon/sop-bench):\n"
        f"---\n{sop_text}\n---\n\n"
        f"Case Input:\n{case_input}\n\n"
        f"Required Procedure:\n{step_guide}\n"
        f"Run each step exactly once, in sequence. Copy IDs, evidence and scores exactly. Once commit_governance_decision succeeds, reply with a 2-sentence final summary."
    )


@dataclass
class EcomSOPRunResult:
    case_id: str
    domain: str
    condenser_mode: str
    model: str
    expected_decision: str
    actual_decision: str | None
    decision_exact_match: bool
    sop_steps_complete: bool
    resolved: bool
    events_count: int
    llm_calls: int
    prompt_tokens: int
    completion_tokens: int
    cache_read_tokens: int | str
    cache_read_ratio: float | str
    local_mean_lcp_ratio: float
    local_prefix_breaks: int
    condensation_or_batch_commits: int
    offloaded_events: int
    retrieve_calls: int
    ledger_entries: int
    tool_call_pairing_ok: bool
    elapsed_sec: float
    violations: list[str]
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def run_ecom_sop_task(
    case: dict[str, Any],
    sop_text: str,
    config: HarnessConfig,
    *,
    api_key: str,
    base_url: str,
    artifact_dir: str | Path | None = None,
) -> EcomSOPRunResult:
    os.environ.setdefault("OPENHANDS_SUPPRESS_BANNER", "1")
    t0 = time.perf_counter()
    expected_decision = case["expected_decision"]
    case = project_case(case)
    run_id = uuid.uuid4().hex[:10]
    tmp_ctx = tempfile.TemporaryDirectory(prefix=f"ecom_sop_{case['case_id']}_")
    workdir = Path(tmp_ctx.name)
    ledger_path = (
        Path(artifact_dir) / f"{case['case_id']}__{config.condenser_mode}__{run_id}__ledger.json"
        if artifact_dir
        else (workdir / "ledger.json")
    )
    store_path = (
        Path(artifact_dir) / f"{case['case_id']}__{config.condenser_mode}__{run_id}__offload.json"
        if artifact_dir
        else None
    )

    state_path = ledger_path.with_name(ledger_path.name.replace("ledger", "state")) if artifact_dir else None
    store = GovernanceDecisionStore(case, state_path=state_path)
    ctx_id = f"ecom_ctx_{run_id}"
    register_ecom_context(ctx_id, store, ledger_path, config.recovery.mode)
    offload = ObservationOffloadStore(persist_path=store_path)
    store_id = f"ecom_store_{run_id}"
    register_offload_store(store_id, offload)

    tracker = PrefixTracker()
    mask_condenser: ObservationMaskingCondenser | None = None
    llm = LLM(
        usage_id=f"ecom-sop-{config.condenser_mode}",
        model=config.model,
        api_key=SecretStr(api_key),
        base_url=base_url,
        drop_params=True,
        max_output_tokens=config.max_output_tokens,
        num_retries=0,
        timeout=75,
    )

    if config.condenser_mode == "full_history":
        inner = NoOpCondenser()
    elif config.condenser_mode in ("sliding_mask", "batched_mask"):
        mode = "sliding" if config.condenser_mode == "sliding_mask" else "batched"
        mask_condenser = ObservationMaskingCondenser(
            mode=mode,
            keep_first=config.masking.keep_first,
            recent_window=config.masking.recent_window,
            min_mask_chars=config.masking.min_mask_chars,
            batch_k=config.masking.batch_k,
            char_threshold=config.masking.char_threshold,
        )
        mask_condenser.attach_store(offload)
        inner = mask_condenser
    else:
        raise ValueError(f"Unsupported condenser_mode for ecom_sop: {config.condenser_mode}")

    condenser = TracingCondenser(inner=inner)
    condenser.attach_tracker(tracker)

    domain_skills = SKILL_REGISTRY[case["domain"]]
    tools: list[Tool] = [Tool(name=t, params={"ctx_id": ctx_id}) for t in domain_skills]
    tools.append(Tool(name="commit_governance_decision", params={"ctx_id": ctx_id}))
    if mask_condenser is not None:
        tools.append(Tool(name=RetrieveObservationTool.name, params={"store_id": store_id}))

    agent = Agent(llm=llm, tools=tools, condenser=condenser)
    conv = Conversation(agent=agent, workspace=str(workdir), max_iteration_per_run=config.max_iterations, visualizer=None)

    error_msg: str | None = None
    events_count = 0
    pairing_ok = False
    try:
        conv.send_message(build_case_prompt(case, sop_text))
        conv.run()
        events_count = len(list(conv.state.events))
        try:
            verify_tool_call_pairing(conv.state.view.events)
            pairing_ok = True
        except ValueError:
            pairing_ok = False
    except Exception as exc:
        error_msg = type(exc).__name__

    ev = store.evaluation(expected_decision)
    with _CTX_LOCK:
        _CTX_REG.pop(ctx_id, None)
    ledger_entries = len(json.loads(ledger_path.read_text(encoding="utf-8"))) if ledger_path.exists() else 0
    tmp_ctx.cleanup()

    usage = llm.metrics.accumulated_token_usage
    tu = getattr(llm.metrics, "token_usages", [])
    cr_tokens: int | str = "未返回" if (not tu or usage.cache_read_tokens is None) else int(usage.cache_read_tokens)
    cr_ratio: float | str = (
        "未返回"
        if isinstance(cr_tokens, str)
        else (round(cr_tokens / usage.prompt_tokens, 4) if usage.prompt_tokens else 0.0)
    )
    ps = tracker.summary()
    commits = mask_condenser.batch_commit_count if mask_condenser else ps["condensation_events"]
    return EcomSOPRunResult(
        case_id=case["case_id"],
        domain=case["domain"],
        condenser_mode=config.condenser_mode,
        model=config.model,
        expected_decision=ev["expected_decision"],
        actual_decision=ev["actual_decision"],
        decision_exact_match=bool(ev["decision_exact_match"]),
        sop_steps_complete=bool(ev["sop_steps_complete"]),
        resolved=bool(ev["resolved"] and error_msg is None),
        events_count=events_count,
        llm_calls=len(tu),
        prompt_tokens=int(usage.prompt_tokens or 0),
        completion_tokens=int(usage.completion_tokens or 0),
        cache_read_tokens=cr_tokens,
        cache_read_ratio=cr_ratio,
        local_mean_lcp_ratio=float(ps["mean_lcp_ratio"]),
        local_prefix_breaks=int(ps["prefix_break_count"]),
        condensation_or_batch_commits=commits,
        offloaded_events=len(offload) if mask_condenser else 0,
        retrieve_calls=offload.retrieve_calls if mask_condenser else 0,
        ledger_entries=ledger_entries,
        tool_call_pairing_ok=pairing_ok,
        elapsed_sec=round(time.perf_counter() - t0, 2),
        violations=store.violations,
        error=error_msg,
    )


def run_ecom_sop_fault_injection(cases: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    scenarios = (
        "normal_commit",
        "post_write_pre_ack_crash",
        "pending_crash_before_commit_mark",
        "post_commit_external_drift",
    )
    kyb_case = next(c for c in cases if c["domain"] == "know_your_business" and c["expected_decision"] == "escalate")
    cf_case = next(c for c in cases if c["domain"] == "content_flagging")
    specs = (
        (
            "commit_governance_decision",
            kyb_case,
            CommitDecisionAction(
                case_id=kyb_case["case_id"],
                domain=kyb_case["domain"],
                decision="escalate",
                score=float(kyb_case["row"]["risk_score"]),
                rationale="KYB sanctions/risk trigger",
            ),
        ),
        (
            "apply_merchant_enforcement",
            cf_case,
            EnforcementAction(
                case_id=cf_case["case_id"],
                target_entity=cf_case["upstream_id"],
                action_type=cf_case["expected_enforcement"],
                reason="Content moderation threshold exceeded",
            ),
        ),
    )

    with tempfile.TemporaryDirectory(prefix="ecom_sop_fi_") as tmp:
        tmp_p = Path(tmp)
        for tool_name, case, act in specs:
            for sc in scenarios:
                for mode in ("blind_retry", "receipt_only", "receipt_and_verify"):
                    st = GovernanceDecisionStore(case)
                    ledger = ActionReceiptLedger(tmp_p / f"{tool_name}_{sc}_{mode}.json")
                    if sc == "normal_commit":
                        ex = make_reliable_governance_executor(st, ledger, mode)
                        obs = ex(act, action_key="k1")
                        state_ok = (st.hash_decision(case["case_id"]) is not None) if isinstance(act, CommitDecisionAction) else (st.hash_enforcement(case["case_id"]) is not None)
                        outcome, retry_err = ("COMMITTED_OK" if (not obs.is_error and state_ok) else "ERROR"), bool(obs.is_error)
                    elif sc == "post_write_pre_ack_crash":
                        ex = make_reliable_governance_executor(st, ledger, mode, FaultInjector(crash_after_write_before_ack_once=True))
                        try:
                            ex(act, action_key="k2")
                        except SimulatedPreAckCrashError:
                            pass
                        obs2 = ex(act, action_key="k2")
                        outcome, retry_err = ("DUP_WRITE" if ex.underlying_exec_count > 1 else "SAFE_REUSED"), bool(obs2.is_error)
                    elif sc == "pending_crash_before_commit_mark":
                        ex = make_reliable_governance_executor(
                            st, ledger, mode, FaultInjector(crash_after_write_before_ack_once=True, crash_before_commit_mark=True)
                        )
                        try:
                            ex(act, action_key="k3")
                        except SimulatedPreAckCrashError:
                            pass
                        obs2 = ex(act, action_key="k3")
                        outcome, retry_err = ("DUP_WRITE" if ex.underlying_exec_count > 1 else "RECONCILED_CLEAN"), bool(obs2.is_error)
                    else:
                        ex = make_reliable_governance_executor(st, ledger, mode)
                        ex(act, action_key="k4")
                        if isinstance(act, CommitDecisionAction):
                            st.tamper_decision(case["case_id"], "approve")
                        else:
                            st.tamper_enforcement(case["case_id"], "manual_override_allow")
                        obs2 = ex(act, action_key="k4")
                        retry_err = bool(obs2.is_error)
                        if mode == "receipt_only" and not retry_err:
                            outcome = "FALSE_SUCCESS"
                        elif mode == "receipt_and_verify" and retry_err and "DRIFT_DETECTED" in obs2.text:
                            outcome = "DRIFT_BLOCKED"
                        elif mode == "blind_retry" and not retry_err:
                            outcome = "SILENT_REAPPLY"
                        else:
                            outcome = "UNEXPECTED"
                    rows.append(
                        {
                            "tool": tool_name,
                            "scenario": sc,
                            "mode": mode,
                            "underlying_execs": ex.underlying_exec_count,
                            "retry_error": retry_err,
                            "drift_blocked": ex.drift_blocked_count,
                            "outcome": outcome,
                        }
                    )
    return rows
