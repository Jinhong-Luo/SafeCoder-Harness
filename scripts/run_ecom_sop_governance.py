"""独立运行修订版 SOP 小样本。逐题记录只落在 runs，公开报告仅收录汇总。"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import statistics
import sys
from pathlib import Path
from dataclasses import asdict

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from safecoder_harness.adapters.ecom_sop import (
    load_ecom_sop_bundle,
    run_ecom_sop_fault_injection,
    run_ecom_sop_task,
)
from safecoder_harness.config import CondenserMode, HarnessConfig, MaskingConfig, RecoveryConfig

ARMS: list[CondenserMode] = ["full_history", "sliding_mask", "batched_mask"]


def _aggregate(rows: list[dict], model: str, mask_cfg: MaskingConfig, fi_rows: list[dict], provenance: dict) -> dict:
    per_arm: dict[str, dict] = {}
    for arm in ARMS:
        sub = [r for r in rows if r["condenser_mode"] == arm]
        if not sub:
            continue
        n = len(sub)
        numeric_cr = [r["cache_read_tokens"] for r in sub if isinstance(r["cache_read_tokens"], int)]
        total_pt = sum(r["prompt_tokens"] for r in sub)
        if numeric_cr and len(numeric_cr) == n and total_pt > 0:
            mean_cr: int | str = int(round(statistics.mean(numeric_cr)))
            cr_pct = f"{sum(numeric_cr) / total_pt * 100:.2f}%"
        else:
            mean_cr, cr_pct = "未返回", "未返回"
        per_arm[arm] = {
            "runs": n,
            "errors": sum(r["error"] is not None for r in sub),
            "policy_violations": sum(bool(r["violations"]) for r in sub),
            "decision_exact": sum(r["decision_exact_match"] for r in sub),
            "sop_complete": sum(r["sop_steps_complete"] for r in sub),
            "resolved": sum(r["resolved"] for r in sub),
            "resolved_str": f"{sum(r['resolved'] for r in sub)}/{n}",
            "mean_llm_calls": round(statistics.mean(r["llm_calls"] for r in sub), 2),
            "mean_prompt_tokens": round(statistics.mean(r["prompt_tokens"] for r in sub), 1),
            "mean_completion_tokens": round(statistics.mean(r["completion_tokens"] for r in sub), 1),
            "mean_cache_read_tokens": mean_cr,
            "mean_cache_read_pct": cr_pct,
            "mean_local_lcp_pct": round(statistics.mean(r["local_mean_lcp_ratio"] for r in sub) * 100, 2),
            "total_local_prefix_breaks": sum(r["local_prefix_breaks"] for r in sub),
            "total_commits": sum(r["condensation_or_batch_commits"] for r in sub),
            "total_offloaded": sum(r["offloaded_events"] for r in sub),
            "total_retrieve_calls": sum(r["retrieve_calls"] for r in sub),
            "total_ledger_entries": sum(r["ledger_entries"] for r in sub),
            "all_pairing_ok": all(r["tool_call_pairing_ok"] for r in sub),
            "mean_elapsed_sec": round(statistics.mean(r["elapsed_sec"] for r in sub), 2),
        }
    return {
        "benchmark": "Amazon Science SOP-Bench (know_your_business + content_flagging + order_fulfillment)",
        "provenance": provenance,
        "model": model,
        "total_runs": len(rows),
        "arms": ARMS,
        "config": {
            "recent_window": mask_cfg.recent_window,
            "keep_first": mask_cfg.keep_first,
            "min_mask_chars": mask_cfg.min_mask_chars,
            "batch_k": mask_cfg.batch_k,
            "char_threshold": mask_cfg.char_threshold,
        },
        "per_arm": per_arm,

        "fault_injection_matrix": fi_rows,
    }


def _save(path: Path, data: dict):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(path)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle", type=Path, default=ROOT / "benchmarks/ecom_sop/selected_cases.json")
    parser.add_argument("--extra-csv-dir", type=Path)
    parser.add_argument("--batch", default="sop-v2")
    parser.add_argument("--env-file", default=str(ROOT / ".env"))
    parser.add_argument("--model", default="openai/hy4-flash")
    parser.add_argument("--max-iterations", type=int, choices=range(1, 17), default=16)
    parser.add_argument("--recent-window", type=int, default=1)
    parser.add_argument("--min-mask-chars", type=int, default=500)
    parser.add_argument("--batch-k", type=int, default=3)
    parser.add_argument("--char-threshold", type=int, default=14000)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--limit", type=int, default=27, help="本次最多执行多少个新增位置")
    parser.add_argument("--aggregate-only", action="store_true")
    args = parser.parse_args()
    if not args.batch.replace("-", "").isalnum() or not 1 <= args.limit <= 27:
        parser.error("无效批次或调用上限")
    bundle = load_ecom_sop_bundle(args.bundle, args.extra_csv_dir)
    cases = bundle["cases"]
    plan = [(case, arm) for case in cases for arm in ARMS]
    if len(plan) not in (18, 27):
        parser.error("必须为原六题，或原六题加三题")
    out = ROOT / "runs" / args.batch
    out.mkdir(mode=0o700, parents=True, exist_ok=True)
    private = out / "positions.json"
    mask = MaskingConfig(keep_first=2, recent_window=args.recent_window, min_mask_chars=args.min_mask_chars,
                         batch_k=args.batch_k, char_threshold=args.char_threshold)
    manifest = {
        "protocol": "sop-v2",
        "model": args.model,
        "max_iterations": args.max_iterations,
        "masking": asdict(mask),
        "arms": ARMS,
        "inputs": hashlib.sha256(json.dumps(bundle, sort_keys=True).encode()).hexdigest(),
        "code": {p.name: hashlib.sha256(p.read_bytes()).hexdigest() for p in (
            Path(__file__), ROOT / "src/safecoder_harness/adapters/ecom_sop.py",
            ROOT / "src/safecoder_harness/adapters/ecom_sop_cases.py")},
    }
    if private.exists():
        saved = json.loads(private.read_text(encoding="utf-8"))
        if not (args.resume or args.aggregate_only) or manifest != saved["manifest"]:
            parser.error("批次已存在或冻结条件不符")
        rows = saved["rows"]
        keys = [(r["case_id"], r["condenser_mode"]) for r in rows]
        if keys != [(c["case_id"], arm) for c, arm in plan[:len(rows)]]:
            parser.error("断点位置或顺序不符")
    else:
        rows = []
    if not args.aggregate_only:
        load_dotenv(args.env_file)
        api_key = os.environ["LLM_API_KEY"]
        base_url = os.environ["LLM_BASE_URL"]
        for case, arm in plan[len(rows):len(rows)+args.limit]:
            config = HarnessConfig(model=args.model, condenser_mode=arm, max_iterations=args.max_iterations,
                                   masking=mask, recovery=RecoveryConfig(mode="receipt_and_verify"))
            # 请求前登记位置，断线留下未知结果，不重复消费已派发位置。
            rows.append({"case_id": case["case_id"], "condenser_mode": arm, "split": case["split"],
                         "error": "INTERRUPTED"})
            _save(private, {"manifest": manifest, "rows": rows})
            try:
                result = run_ecom_sop_task(case, bundle["sops"][case["domain"]], config,
                                           api_key=api_key, base_url=base_url, artifact_dir=out)
                rows[-1].update(result.to_dict())
            except Exception as exc:
                rows[-1]["error"] = type(exc).__name__
            _save(private, {"manifest": manifest, "rows": rows})
            last = rows[-1]
            print(len(rows), arm, last.get("resolved"), last.get("llm_calls"), last["error"], flush=True)
            if last["error"] or not last.get("llm_calls"):
                break

    matrix = run_ecom_sop_fault_injection(cases)
    complete = [r for r in rows if "llm_calls" in r]
    summary = _aggregate(complete, args.model, mask, matrix, bundle["provenance"])
    summary["manifest"] = manifest
    summary["planned"] = len(plan)
    summary["started"] = len(rows)
    summary["coverage"] = {}
    for split in sorted({c["split"] for c in cases}):
        group = {}
        for arm in ARMS:
            planned = sum(c["split"] == split for c in cases)
            sub = [r for r in rows if r["split"] == split and r["condenser_mode"] == arm]
            group[arm] = {
                "planned": planned, "started": len(sub),
                "missing_or_error": planned - sum(not r["error"] for r in sub),
                "exact": sum(bool(r.get("decision_exact_match")) for r in sub),
                "sop": sum(bool(r.get("sop_steps_complete")) for r in sub),
                "resolved": sum(bool(r.get("resolved")) for r in sub),
            }
        summary["coverage"][split] = group
    _save(out / "summary.json", summary)


if __name__ == "__main__":
    main()
