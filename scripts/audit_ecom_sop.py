"""SOP 修复后的离线核验，不接入模型或外部服务。"""

import argparse
import csv
import hashlib
import json
import sys
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from safecoder_harness.adapters.ecom_sop import (
    GovernanceDecisionStore, SKILL_REGISTRY, _READ_ACTIONS, build_case_prompt, load_ecom_sop_bundle,
)
from safecoder_harness.adapters.ecom_sop_cases import CF, KEYS, LABELS, OF, project_case

BUNDLE = ROOT / "benchmarks/ecom_sop/selected_cases.json"
MARKER = "AUDIT_HIDDEN_21"
PRIVATE_FIELDS = ("expected_output", "recommended_escalation_status", "raw_record_snapshot",
                  "expected_decision", "expected_enforcement", "oracle_metrics", "final_decision",
                  "escalation_status")


def check(condition, reason):
    if not condition:
        raise ValueError(reason)


def disposition(score):
    if score > 80:
        return "user_banned"
    if score > 60:
        return "removed"
    if score > 40:
        return "warning"
    return "allowed"


def csv_label_feasible(row):
    """仅做标注诊断。固定 CSV 两列中间分，BPI 从 0 到 1，总分单调不减。"""
    history = 1 - int(row["CountofFlaggedPosts"]) / max(int(row["NumberofPreviousPosts"]), 1)
    base = 0.35 * float(row["user_trust_score"]) + 25 * history
    severity = 0.40 * float(row["content_severity_index"])
    lo, hi = base + severity, base + 1.5 * severity
    candidates = [lo, hi, *(s for s in (40, 60, 80) if lo <= s <= hi)]
    return row["final_decision"] in {disposition(s) for s in candidates}


def tool_label(domain, results):
    """按 SOP 第 5.4.2 节从工具实算总分推导，商家审核需判断文本证据。"""
    if domain == OF:
        return results["make_fulfillment_decision"]["decision"]
    if domain == CF:
        return disposition(results["determine_content_disposition"]["final_score"])
    return None


def check_domains(data: Path, bundle: dict) -> dict:
    counts = {}
    for domain, key in KEYS.items():
        total = Counter()
        with (data / f"{domain}.csv").open(encoding="utf-8-sig", newline="") as source:
            for row in csv.DictReader(source):
                total["rows"] += 1
                clean = project_case({"domain": domain, "row": row})
                blinded = dict(row)
                for field in (*PRIVATE_FIELDS, "unknown_column", "user_trust_score", "content_severity_index"):
                    blinded[field] = MARKER
                altered = {"domain": domain, "row": blinded, "case_id": MARKER, "expected_decision": MARKER}
                store = GovernanceDecisionStore(altered)
                check(store.case == clean, "非业务字段改变了模型输入")
                check(MARKER not in build_case_prompt(altered, bundle["sops"][domain]), "提示中含参考信息")
                for tool in SKILL_REGISTRY[domain]:
                    action = _READ_ACTIONS[tool](**store._expected_args(tool))
                    obs = store.read(tool, action.model_dump())
                    check(not obs.is_error and not any(s in obs.text for s in (*PRIVATE_FIELDS, MARKER)),
                          "回包包含禁用标签或执行失败")
                    total["checked_replies"] += 1
                expected = row[LABELS[domain]].lower().strip()
                for case in bundle["cases"]:
                    if case["domain"] == domain and case["upstream_id"] == row[key[0]]:
                        check(expected == case["expected_decision"] and clean == project_case(case),
                              "小样本与上游版本不一致")
                        total["selected_matched"] += 1
                        total["selected_tool_conflicts"] += int(
                            domain != "know_your_business" and tool_label(domain, store._results) != expected)
                if domain == CF:
                    total["infeasible_with_csv_subscores"] += int(not csv_label_feasible(row))
                computed = tool_label(domain, store._results)
                if computed is not None:
                    total["label_checked"] += 1
                    total["label_matches"] += int(computed == expected)
        check(total["rows"] == bundle["provenance"][domain]["total_rows"] and total["selected_matched"] == 3,
              "分母或抽样不符")
        counts[domain] = dict(total)
    return counts


def check_positions(batch: Path, bundle: dict) -> dict:
    """从私有状态日志、回执和遮蔽内容复算，公开文件只保留计数。"""
    results = json.loads((batch / "positions.json").read_text(encoding="utf-8"))
    summary = json.loads((batch / "summary.json").read_text(encoding="utf-8"))
    cases = {c["case_id"]: c for c in bundle["cases"]}
    rows = results["rows"]
    check(results["manifest"] == summary["manifest"], "运行条件不符")
    manifest = results["manifest"]
    check(hashlib.sha256(json.dumps(bundle, sort_keys=True).encode()).hexdigest() == manifest["inputs"],
          "输入与运行时不符")
    for path in (ROOT / "scripts/run_ecom_sop_governance.py",
                 ROOT / "src/safecoder_harness/adapters/ecom_sop.py",
                 ROOT / "src/safecoder_harness/adapters/ecom_sop_cases.py"):
        check(hashlib.sha256(path.read_bytes()).hexdigest() == manifest["code"][path.name], "源码版本不符")
    keys = [(r["case_id"], r["condenser_mode"]) for r in rows]
    check(keys == [(cid, arm) for cid in cases for arm in summary["arms"]][:len(keys)], "断点位置不符")
    stats = Counter()
    domains = {}
    conflicts = Counter()
    arms = {}
    failed_pairs = []
    for row in rows:
        stats["started"] += 1
        if "llm_calls" not in row:
            stats["missing_results"] += 1
            continue
        cid, domain, arm = row["case_id"], row["domain"], row["condenser_mode"]
        case = cases[cid]
        prefix = f"{cid}__{arm}__*__"
        states = list(batch.glob(prefix + "state.json"))
        check(len(states) == 1 and case["domain"] == domain, "状态记录缺失或重复")
        state = json.loads(states[0].read_text(encoding="utf-8"))
        audit = state["audit_log"]
        reads = [a["tool"] for a in audit if a["op"] == "read"]
        writes = [a["record"] for a in audit if a["op"] == "commit_decision"]
        check(state["case_id"] == cid and state["domain"] == domain and not state["enforcements"],
              "状态串单或出现越权处置")
        check(len(writes) <= 1 and state["violations"] == row["violations"], "重复提交或违规记录不符")
        if writes:
            check(writes[0] == state["decisions"][cid] and writes[0]["domain"] == domain
                  and writes[0]["case_id"] == cid and audit[-1]["op"] == "commit_decision",
                  "提交与状态不一致")
            ledger = json.loads(states[0].with_name(states[0].name.replace("__state.", "__ledger.")).read_text())
            check(len(ledger) == 1 and next(iter(ledger.values()))["status"] == "COMMITTED", "缺少真实回执")
            entry = next(iter(ledger.values()))
            canonical = json.dumps(writes[0], sort_keys=True, ensure_ascii=False, separators=(",", ":"))
            digest = hashlib.sha256(canonical.encode()).hexdigest()
            check(entry["execution_count"] == 1 and entry["expected_after_sha256"] == digest
                  and entry["after_sha256"] == digest, "提交指纹或执行次数不符")
            stats["receipts"] += 1
        exact = bool(writes) and writes[0]["decision"] == case["expected_decision"]
        domain_counts = domains.setdefault(domain, Counter())
        domain_counts["completed_runs"] += 1
        domain_counts["resolved"] += int(row["resolved"])
        domain_counts["sop"] += int(row["sop_steps_complete"])
        if reads == SKILL_REGISTRY[domain] and domain in (CF, OF):
            result = {a["tool"]: a["summary"] for a in audit if a["op"] == "read"}
            computed = tool_label(domain, result)
            conforms = bool(writes) and writes[0]["decision"] == computed
            domain_counts["tool_checked"] += 1
            domain_counts["tool_match"] += int(conforms)
            if computed != case["expected_decision"]:
                conflicts["conflicting_positions"] += 1
                conflicts["tool_match"] += int(conforms)
                conflicts["resolved"] += int(row["resolved"])
        sop = bool(writes) and not state["violations"] and reads == SKILL_REGISTRY[domain]
        check((exact, sop, exact and sop and not row["error"]) ==
              (row["decision_exact_match"], row["sop_steps_complete"], row["resolved"]), "逐题分数不符")
        counts = arms.setdefault(arm, Counter())
        counts["positions"] += 1
        counts["resolved_and_paired"] += int(row["resolved"] and row["tool_call_pairing_ok"])
        if not row["tool_call_pairing_ok"]:
            failed_pairs.append({"case": cid, "arm": arm})
        for field in ("llm_calls", "prompt_tokens", "completion_tokens", "local_prefix_breaks"):
            counts[field] += row[field]
        if type(row["cache_read_tokens"]) is int:
            counts["cache_read_tokens"] += row["cache_read_tokens"]
        else:
            counts["cache_unknown"] += 1
        stats["scored"] += 1
        stats["resolved"] += int(row["resolved"])
        stats["llm_calls"] += row["llm_calls"]
        stats["prompt_tokens"] += row["prompt_tokens"]
        stats["completion_tokens"] += row["completion_tokens"]
        stats["checked_reads"] += len(reads)
        stats["paired"] += int(row["tool_call_pairing_ok"])
        evidence = [a["summary"] for a in audit if a["op"] == "read"]
        check(not any(s in json.dumps(evidence) for s in PRIVATE_FIELDS), "私有审计含参考列")
        offloaded = 0
        for off in batch.glob(prefix + "offload.json"):
            text = off.read_text(encoding="utf-8")
            check(not any(s in text for s in PRIVATE_FIELDS), "遮蔽回读文件含参考列")
            offloaded += len(json.loads(text))
        check(offloaded == row["offloaded_events"], "回读文件与遮蔽记录数量不符")
        stats["checked_offloads"] += offloaded
    check(len(rows) == summary["started"] and stats["resolved"] ==
          sum(g["resolved"] for s in summary["coverage"].values() for g in s.values()), "汇总不符")
    for arm, counts in arms.items():
        if counts["prompt_tokens"] and not counts["cache_unknown"]:
            counts["weighted_cache_read_ratio"] = round(counts["cache_read_tokens"] / counts["prompt_tokens"], 6)
        check(counts["local_prefix_breaks"] == summary["per_arm"][arm]["total_local_prefix_breaks"],
              "前缀中断计数与汇总不符")
    return {**stats, "domains": domains, "tool_vs_csv": conflicts,
            "arms": arms, "failed_pairs": failed_pairs}


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--batch", type=Path, required=True)
    parser.add_argument("--extra-csv-dir", type=Path, required=True)
    parser.add_argument("--tools-only", action="store_true")
    args = parser.parse_args()
    frozen = load_ecom_sop_bundle(BUNDLE, args.extra_csv_dir)
    audit = {"offline": check_domains(args.extra_csv_dir, frozen)}
    if not args.tools_only:
        audit["live"] = check_positions(args.batch, frozen)
    print(json.dumps(audit, indent=2, sort_keys=True))
