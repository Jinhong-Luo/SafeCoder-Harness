"""Run MCP+AIOps 5-task x 3-arm real-LLM ablation + 24-trial deterministic fault-injection matrix."""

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

from safecoder_harness.adapters.mcp_aiops import (
    load_aiops_tasks,
    run_aiops_fault_injection,
    run_aiops_task,
)
from safecoder_harness.config import CondenserMode, HarnessConfig, MaskingConfig, RecoveryConfig

ARMS: list[CondenserMode] = ["full_history", "sliding_mask", "batched_mask"]


def _aggregate(rows: list[dict], model: str, mask_cfg: MaskingConfig, fi_rows: list[dict]) -> dict:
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
        "benchmark": "MCP+AIOps Local Repro (AIOpsLab / MCP-Bench schema, NOT live K8s cluster)",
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
        "# Benchmark Extension 2: MCP + AIOps (`feat/bench-mcp-aiops`)",
        "",
        "> **Honest Scope Disclosure**: This is a **local deterministic reproduction** modeled after `microsoft/AIOpsLab` fault classes and `Accenture/mcp-bench` multi-tool schemas — **NOT** a live Kubernetes cluster or remote authenticated MCP service. It mounts **ZERO Coding tools** (no `TerminalTool`, no `FileEditorTool`), proving `SafeCoder-Harness` core modules generalize cleanly beyond Coding.",
        "",
        "## 1. Zero-Modification Core Reuse Matrix",
        "",
        "| Module | Status in This Branch | Role |",
        "| --- | :---: | --- |",
        "| `src/safecoder_harness/condensers/observation_masking.py` | **0 lines modified** | Masks multi-KB logs/metrics/traces; `retrieve_observation` on demand |",
        "| `src/safecoder_harness/telemetry/prefix_tracker.py` | **0 lines modified** | Measures exact char LCP & prefix breaks across AIOps turns |",
        "| `src/safecoder_harness/tools/safe_file_editor.py` | **0 lines modified** | Supplies `ActionReceiptLedger`, `ReceiptEntry`, `FaultInjector` verbatim |",
        "| `src/safecoder_harness/tools/reliable_tool.py` | Added (thin generic abstraction) | `StateProbe` Protocol + `ReliableToolExecutor(inner, state_probe)` |",
        "| `src/safecoder_harness/adapters/mcp_aiops.py` & `mcp_aiops_server.py` | Added (thin adapter + FastMCP) | 4 large-output telemetry tools + 2 reliable write tools (also exposed via FastMCP stdio server) |",
        "",
        f"## 2. Real LLM Controlled Run (`{summary['model']}`, {summary['total_runs']} runs, NO Coding Tools)",
        "",
        "| Arm | Resolved | Mean Calls | Mean Prompt | Mean Output | Mean Cache Read | Cache Hit % | Local LCP % | Breaks | Commits | Offloaded | Retrieve | Ledger | Pairing OK | Mean Sec |",
        "| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for arm, st in summary["per_arm"].items():
        lines.append(
            f"| `{arm}` | {st['resolved_str']} | {st['mean_llm_calls']:.2f} | {st['mean_prompt_tokens']:.0f} "
            f"| {st['mean_completion_tokens']:.0f} | {st['mean_cache_read_tokens']} | {st['mean_cache_read_pct']} "
            f"| {st['mean_local_lcp_pct']:.2f}% | {st['total_local_prefix_breaks']} | {st['total_commits']} "
            f"| {st['total_offloaded']} | {st['total_retrieve_calls']} | {st['total_ledger_entries']} "
            f"| {'OK' if st['all_pairing_ok'] else 'BAD'} | {st['mean_elapsed_sec']:.1f} |"
        )
    lines += [
        "",
        "### Per-Task Detail",
        "",
        "| Task | Arm | Resolved | Calls | Prompt | Cache Read | Local LCP % | Breaks | Commits | Offload | Retrieve | Ledger | Pairing | Sec |",
        "| --- | --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for r in summary["runs"]:
        lines.append(
            f"| `{r['task_id']}` | `{r['condenser_mode']}` | {'YES' if r['resolved'] else 'NO'} "
            f"| {r['llm_calls']} | {r['prompt_tokens']} | {r['cache_read_tokens']} | {r['local_mean_lcp_ratio']*100:.2f}% "
            f"| {r['local_prefix_breaks']} | {r['condensation_or_batch_commits']} | {r['offloaded_events']} "
            f"| {r['retrieve_calls']} | {r['ledger_entries']} | {'OK' if r['tool_call_pairing_ok'] else 'BAD'} | {r['elapsed_sec']:.1f} |"
        )
    lines += [
        "",
        "## 3. Deterministic Fault-Injection Matrix (Both Write Tools, No LLM Calls)",
        "",
        "| Write Tool | Scenario | Mode | Underlying Execs | Retry Error? | Drift Blocked | Resolved? | Outcome |",
        "| --- | --- | --- | :---: | :---: | :---: | :---: | --- |",
    ]
    for fi in summary["fault_injection_matrix"]:
        lines.append(
            f"| `{fi['tool']}` | `{fi['scenario']}` | `{fi['mode']}` | {fi['underlying_execs']} "
            f"| {fi['retry_is_error']} | {fi['drift_blocked']} | {fi['state_resolved']} | **`{fi['outcome']}`** |"
        )
    lines += [
        "",
        "## 4. Reproduction Commands",
        "",
        "```bash",
        "git checkout feat/bench-mcp-aiops",
        "OPENHANDS_SUPPRESS_BANNER=1 .venv/bin/pytest -v",
        "OPENHANDS_SUPPRESS_BANNER=1 .venv/bin/python scripts/run_mcp_aiops.py --resume",
        "```",
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default=None)
    parser.add_argument("--recent-window", type=int, default=1)
    parser.add_argument("--min-mask-chars", type=int, default=300)
    parser.add_argument("--batch-k", type=int, default=3)
    parser.add_argument("--char-threshold", type=int, default=8000)
    parser.add_argument("--max-iterations", type=int, default=12)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()

    load_dotenv(ROOT / ".env")
    api_key = os.getenv("LLM_API_KEY")
    base_url = os.getenv("LLM_BASE_URL")
    model = args.model or os.getenv("LLM_MODEL", "openai/hy4-flash")
    if not api_key or not base_url:
        raise RuntimeError("Missing LLM_API_KEY or LLM_BASE_URL in .env")

    tasks = load_aiops_tasks(ROOT / "benchmarks" / "mcp_aiops" / "tasks.json")
    run_dir = ROOT / "runs" / "mcp_aiops"
    run_dir.mkdir(parents=True, exist_ok=True)
    ckpt_path = run_dir / "checkpoint.jsonl"

    rows: list[dict] = []
    done_keys: set[tuple[str, str]] = set()
    if args.resume and ckpt_path.exists():
        for line in ckpt_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            r = json.loads(line)
            rows.append(r)
            done_keys.add((r["task_id"], r["condenser_mode"]))
        print(f"Resumed {len(rows)} completed AIOps runs.", flush=True)

    mask_cfg = MaskingConfig(
        recent_window=args.recent_window, keep_first=2, min_mask_chars=args.min_mask_chars,
        batch_k=args.batch_k, char_threshold=args.char_threshold, enable_retrieve_tool=True,
    )

    for task in tasks:
        for arm in ARMS:
            key = (task["id"], arm)
            if key in done_keys:
                print(f"[SKIP] {task['id']} / {arm}", flush=True)
                continue
            print(f"[RUN ] {task['id']} / {arm} ...", flush=True)
            cfg = HarnessConfig(
                condenser_mode=arm, masking=mask_cfg,
                recovery=RecoveryConfig(mode="receipt_and_verify"),
                max_iterations=args.max_iterations, model=model, max_output_tokens=4096,
            )
            res = run_aiops_task(task, cfg, api_key=api_key, base_url=base_url, artifact_dir=run_dir)
            r = res.to_dict()
            rows.append(r)
            with ckpt_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            print(
                f"[DONE] {task['id']} / {arm}: resolved={res.resolved} calls={res.llm_calls} pt={res.prompt_tokens} "
                f"cr={res.cache_read_tokens} lcp={res.local_mean_lcp_ratio:.3f} breaks={res.local_prefix_breaks} "
                f"off={res.offloaded_events} ret={res.retrieve_calls} led={res.ledger_entries} t={res.elapsed_sec}s",
                flush=True,
            )

    fi_rows = run_aiops_fault_injection(tasks)
    summary = _aggregate(rows, model, mask_cfg, fi_rows)
    (ROOT / "results" / "mcp_aiops_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    md = _render_md(summary)
    (ROOT / "docs" / "BENCHMARK_MCP_AIOPS.md").write_text(md, encoding="utf-8")
    print("\n=== MCP+AIOPS SUMMARY ===")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
