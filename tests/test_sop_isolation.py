"""隔离标签、绑定证据、拒绝不合规的写入。"""

import copy
import json
from pathlib import Path

import pytest

from safecoder_harness.adapters.ecom_sop import (
    ActionReceiptLedger, CommitDecisionAction, GovernanceDecisionStore, _READ_ACTIONS,
    build_case_prompt, load_ecom_sop_bundle, make_reliable_governance_executor,
)
from safecoder_harness.adapters.ecom_sop_cases import LABELS

BUNDLE = load_ecom_sop_bundle(Path(__file__).resolve().parents[1] / "benchmarks/ecom_sop/selected_cases.json")


def advance(store):
    records = []
    for name in store.workflow[:-1]:
        args = store._expected_args(name)
        assert set(_READ_ACTIONS[name].__annotations__) <= args.keys()
        action = _READ_ACTIONS[name](**args)
        obs = store.read(name, action.model_dump())
        assert not obs.is_error, obs.text
        records.append(obs.text)
    return records


@pytest.mark.parametrize("case", BUNDLE["cases"], ids=lambda c: c["case_id"])
def test_prompt_and_replies_are_blind(case):
    altered = copy.deepcopy(case)
    marker = "HIDDEN_LABEL_SENTINEL"
    for k in ("expected_decision", "expected_enforcement", "oracle_metrics", "case_id", "upstream_id"):
        altered[k] = marker
    altered["row"] = {k: marker for k in [*LABELS.values(), "user_trust_score",
                                           "content_severity_index", "future_label"]} | altered["row"]
    sop = BUNDLE["sops"][case["domain"]]
    prompt = build_case_prompt(altered, sop)
    assert prompt == build_case_prompt(case, sop)
    model = GovernanceDecisionStore(altered)
    assert marker not in prompt + json.dumps(model.case)
    assert advance(model) == advance(GovernanceDecisionStore(case))
    assert marker not in json.dumps(model.audit_log)
    for name, data in model._results.items():
        dossier = model.format_audit_dossier(name, {**data, "expected_output": marker})
        assert marker not in dossier and "raw_record_snapshot" not in dossier


def test_step_gating_and_bad_commit(tmp_path):
    case = BUNDLE["cases"][-1]
    store = GovernanceDecisionStore(case)
    ex = make_reliable_governance_executor(store, ActionReceiptLedger(tmp_path / "ledger.json"))
    commit = CommitDecisionAction(case_id=case["case_id"], domain=case["domain"],
                                  decision="reject", rationale="blocked", score=1.0)
    assert store.submit(commit, ex).is_error
    assert store.read("validate_customer", {}).is_error
    args = store._expected_args("check_inventory")
    assert store.read("check_inventory", {**args, "product_id": "other"}).is_error
    assert not store.called_tools and not store.decisions
    advance(store)
    for update in ({"case_id": "other"}, {"domain": "wrong"}, {"decision": "other"}, {"score": -1}):
        assert store.submit(commit.model_copy(update=update), ex).is_error
    assert not store.decisions and not ex.underlying_exec_count
    commit = commit.model_copy(update={"score": store._results["calculate_shipping"]["shipping_cost"]})
    assert not store.submit(commit, ex).is_error
    assert store.evaluation("reject")["decision_exact_match"]
    assert not store.evaluation("reject")["resolved"]
    assert store.submit(commit, ex).is_error
    assert "DUPLICATE_COMMIT" in store.violations
    assert ex.underlying_exec_count == 1


def test_wrong_evidence_and_clean_commit(tmp_path):
    case = BUNDLE["cases"][0]
    wrong = GovernanceDecisionStore(case)
    wrong.read("get_business_profile", wrong._expected_args("get_business_profile"))
    args = wrong._expected_args("verify_business_registration")
    assert wrong.read("verify_business_registration", {**args, "license_number": "x"}).is_error
    assert len(wrong.called_tools) == 1
    clean = GovernanceDecisionStore(case)
    ex = make_reliable_governance_executor(clean, ActionReceiptLedger(tmp_path / "ledger.json"))
    advance(clean)
    commit = CommitDecisionAction(case_id=case["case_id"], domain=case["domain"],
                                  decision="approve", rationale="verified", score=float(case["row"]["risk_score"]))
    assert not clean.submit(commit, ex).is_error
    assert clean.evaluation("approve")["resolved"]
    assert not clean.evaluation("escalate")["resolved"]
    assert clean.submit(commit, ex).is_error
    assert not clean.evaluation("approve")["sop_steps_complete"]
