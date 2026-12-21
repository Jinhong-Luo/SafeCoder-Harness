"""Run E-Commerce SOP Governance 6-case x 3-arm real-LLM ablation + 24-trial fault-injection matrix."""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
from pathlib import Path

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
        "runs": rows,
        "fault_injection_matrix": fi_rows,
    }


def _render_md(summary: dict) -> str:
    lines = [
        "# Benchmark Extension 3: Cross-Border E-Commerce SOP Governance (`feat/bench-ecom-sop-governance`)",
        "",
        "> **Official Public Benchmark**: Grounded directly in Amazon Science **`amazon/sop-bench`** (HuggingFace, `gated=False`) across 3 e-commerce governance & fulfillment SOP domains: **`know_your_business`** (merchant KYB onboarding, 8 skills), **`content_flagging`** (moderation & bot risk, 4 skills), and **`order_fulfillment`** (4 skills). Mounts **ZERO Coding tools** (no `TerminalTool` / `FileEditorTool`).",
        "",
        "## 1. Zero-Modification Core Reuse Matrix",
        "",
        "| Module | Status in This Branch | Role |",
        "| --- | :---: | --- |",
        "| `src/safecoder_harness/condensers/observation_masking.py` | **0 lines modified** | Masks multi-KB governance evidence dossiers; `retrieve_observation` on demand |",
        "| `src/safecoder_harness/telemetry/prefix_tracker.py` | **0 lines modified** | Measures exact char LCP & prefix breaks over long official SOP system prompts |",
        "| `src/safecoder_harness/tools/safe_file_editor.py` | **0 lines modified** | Supplies `ActionReceiptLedger`, `ReceiptEntry`, `FaultInjector` verbatim |",
        "| `src/safecoder_harness/tools/reliable_tool.py` | Reused verbatim from `feat/bench-mcp-aiops` | Generic `StateProbe` + `ReliableToolExecutor(inner, state_probe)` |",
        "| `src/safecoder_harness/adapters/ecom_sop.py` & `ecom_sop_server.py` | Added (thin adapter + FastMCP Skills) | 16 official SOP investigation skills + 2 WAL-verified governance commit skills |",
        "",
        f"## 2. Real LLM Controlled Ablation (`{summary['model']}`, {summary['total_runs']} runs, NO Coding Tools)",
        "",
        "| Arm | Exact Decision | SOP Complete | Resolved | Mean Calls | Mean Prompt | Mean Cache Read | Cache Hit % | Local LCP % | Prefix Breaks | Commits | Offloaded | Retrieve | Ledger | Mean Sec |",
        "| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for arm in ARMS:
        st = summary["per_arm"].get(arm)
        if not st:
            continue
        lines.append(
            f"| `{arm}` | {st['decision_exact']}/{st['runs']} | {st['sop_complete']}/{st['runs']} | {st['resolved_str']} | "
            f"{st['mean_llm_calls']:.2f} | {st['mean_prompt_tokens']:.0f} | {st['mean_cache_read_tokens']} | "
            f"{st['mean_cache_read_pct']} | {st['mean_local_lcp_pct']:.2f}% | {st['total_local_prefix_breaks']} | "
            f"{st['total_commits']} | {st['total_offloaded']} | {st['total_retrieve_calls']} | "
            f"{st['total_ledger_entries']} | {st['mean_elapsed_sec']:.1f} |"
        )
    lines.extend(
        [
            "",
            "### Per-Case Breakdown",
            "",
            "| Case | Domain | Arm | Expected | Actual | SOP OK | Resolved | Calls | Prompt | Cache Read | LCP % | Breaks | Offload | Retrieve | Sec |",
            "| --- | --- | --- | --- | --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
        ]
    )
    for r in summary["runs"]:
        lines.append(
            f"| `{r['case_id']}` | `{r['domain']}` | `{r['condenser_mode']}` | `{r['expected_decision']}` | "
            f"`{r['actual_decision']}` | {'YES' if r['sop_steps_complete'] else 'NO'} | "
            f"{'YES' if r['resolved'] else 'NO'} | {r['llm_calls']} | {r['prompt_tokens']} | "
            f"{r['cache_read_tokens']} | {r['local_mean_lcp_ratio']*100:.2f}% | {r['local_prefix_breaks']} | "
            f"{r['offloaded_events']} | {r['retrieve_calls']} | {r['elapsed_sec']:.1f} |"
        )
    lines.extend(
        [
            "",
            "## 3. Deterministic Fault-Injection Matrix (24 Trials Across Both Write Skills, No LLM Calls)",
            "",
            "| Write Skill | Scenario | Mode | Underlying Execs | Retry Error? | Drift Blocked | Outcome |",
            "| --- | --- | --- | :---: | :---: | :---: | --- |",
        ]
    )
    for r in summary["fault_injection_matrix"]:
        lines.append(
            f"| `{r['tool']}` | `{r['scenario']}` | `{r['mode']}` | {r['underlying_execs']} | "
            f"{r['retry_error']} | {r['drift_blocked']} | **`{r['outcome']}`** |"
        )
    lines.extend(
        [
            "",
            "## 4. One-Click Reproduction",
            "",
            "```bash",
            "git checkout feat/bench-ecom-sop-governance",
            "OPENHANDS_SUPPRESS_BANNER=1 .venv/bin/pytest -v",
            "OPENHANDS_SUPPRESS_BANNER=1 .venv/bin/python scripts/run_ecom_sop_governance.py --resume",
            "```",
        ]
    )
    return "\n".join(lines) + "\n"


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--bundle", default=str(ROOT / "benchmarks/ecom_sop/selected_cases.json"))
    parser.add_argument("--env-file", default=str(ROOT / ".env"))
    parser.add_argument("--model", default=None)
    parser.add_argument("--max-iterations", type=int, default=16)
    parser.add_argument("--recent-window", type=int, default=1)
    parser.add_argument("--min-mask-chars", type=int, default=500)
    parser.add_argument("--batch-k", type=int, default=3)
    parser.add_argument("--char-threshold", type=int, default=14000)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()

    load_dotenv(args.env_file)
    api_key = os.environ["LLM_API_KEY"]
    base_url = os.environ["LLM_BASE_URL"]
    model = args.model or os.environ.get("LLM_MODEL", "openai/hy4-flash")

    bundle = load_ecom_sop_bundle(args.bundle)
    cases = bundle["cases"]
    sops = bundle["sops"]

    fi_rows = run_ecom_sop_fault_injection(cases)
    out_json = ROOT / "results/ecom_sop_governance_summary.json"
    out_md = ROOT / "docs/BENCHMARK_ECOM_SOP_GOVERNANCE.md"
    art_dir = ROOT / "runs/ecom_sop_governance"
    art_dir.mkdir(parents=True, exist_ok=True)
    out_json.parent.mkdir(parents=True, exist_ok=True)

    rows: list[dict] = []
    done_keys: set[tuple[str, str]] = set()
    if args.resume and out_json.exists():
        prev = json.loads(out_json.read_text(encoding="utf-8"))
        rows = [r for r in prev.get("runs", []) if r.get("error") is None]
        done_keys = {(r["case_id"], r["condenser_mode"]) for r in rows}

    mask_cfg = MaskingConfig(
        keep_first=2,
        recent_window=args.recent_window,
        min_mask_chars=args.min_mask_chars,
        batch_k=args.batch_k,
        char_threshold=args.char_threshold,
    )

    for case in cases:
        for arm in ARMS:
            key = (case["case_id"], arm)
            if key in done_keys:
                print(f"[SKIP] {key}")
                continue
            cfg = HarnessConfig(
                model=model,
                condenser_mode=arm,
                max_iterations=args.max_iterations,
                masking=mask_cfg,
                recovery=RecoveryConfig(mode="receipt_and_verify"),
            )
            print(f"[RUN] {case['case_id']} ({case['domain']}) | {arm} ...", flush=True)
            res = run_ecom_sop_task(
                case,
                sops[case["domain"]],
                cfg,
                api_key=api_key,
                base_url=base_url,
                artifact_dir=art_dir,
            )
            rows.append(res.to_dict())
            print(
                f"  -> exact={res.decision_exact_match} ({res.actual_decision}/{res.expected_decision}) "
                f"sop={res.sop_steps_complete} calls={res.llm_calls} pt={res.prompt_tokens} "
                f"cr={res.cache_read_tokens} lcp={res.local_mean_lcp_ratio:.3f} breaks={res.local_prefix_breaks} "
                f"sec={res.elapsed_sec}",
                flush=True,
            )
            summary = _aggregate(rows, model, mask_cfg, fi_rows, bundle["provenance"])
            out_json.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
            out_md.write_text(_render_md(summary), encoding="utf-8")

    summary = _aggregate(rows, model, mask_cfg, fi_rows, bundle["provenance"])
    out_json.write_text(json.dumps(summary, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    out_md.write_text(_render_md(summary), encoding="utf-8")
    print(f"Done. Wrote {out_json} and {out_md}.")


if __name__ == "__main__":
    main()
