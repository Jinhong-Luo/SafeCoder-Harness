"""Controlled 4-arm context-management ablation on 6 isolated Python repair tasks.

Arms:
1. full_history      — NoOpCondenser (baseline)
2. upstream_summary  — LLMSummarizingCondenser (OpenHands upstream default)
3. sliding_mask      — ObservationMaskingCondenser(mode="sliding")  [arXiv:2508.21433]
4. batched_mask      — ObservationMaskingCondenser(mode="batched")  [arXiv:2612.11419]

Supports incremental JSONL checkpointing under `runs/context_ablation/` so no
completed run is lost. Writes `results/context_ablation_summary.json` and
`results/context_ablation_report.md`.
"""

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

from safecoder_harness.config import CondenserMode, HarnessConfig, MaskingConfig
from safecoder_harness.harness import run_task

ARMS: list[CondenserMode] = [
    "full_history",
    "upstream_summary",
    "sliding_mask",
    "batched_mask",
]


def _render_markdown(summary: dict) -> str:
    lines = [
        "# Context Management Ablation Report (Real LLM API)",
        "",
        f"- **Model**: `{summary['model']}`",
        f"- **Tasks**: {summary['task_count']} isolated Python repair repos (including `task_01_timeguard_cutoff` read-only copy)",
        f"- **Runs**: {summary['total_runs']} ({summary['task_count']} tasks × {len(summary['arms'])} arms)",
        f"- **Masking config**: `recent_window={summary['config']['recent_window']}`, `keep_first={summary['config']['keep_first']}`, `min_mask_chars={summary['config']['min_mask_chars']}`, `batch_k={summary['config']['batch_k']}`, `char_threshold={summary['config']['char_threshold']}`, `summary_max_size={summary['config']['summary_max_size']}`",
        "",
        "## Per-Arm Aggregate Results",
        "",
        "| Arm | Public Pass | Hidden Pass | Overall Pass | Mean LLM Calls | Mean Prompt Tokens | Mean Output Tokens | Mean API Cache Read | Mean Cache Hit % | Mean Local LCP % | Total Prefix Breaks | Total Condense/Mask Commits | Retrieve Calls | Mean Elapsed (s) |",
        "| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for arm, st in summary["per_arm"].items():
        lines.append(
            f"| `{arm}` | {st['public_pass_str']} | {st['hidden_pass_str']} | {st['overall_pass_str']} "
            f"| {st['mean_llm_calls']:.2f} | {st['mean_prompt_tokens']:.0f} | {st['mean_completion_tokens']:.0f} "
            f"| {st['mean_cache_read_tokens']} | {st['mean_cache_read_pct']} "
            f"| {st['mean_local_lcp_pct']:.2f}% | {st['total_local_prefix_breaks']} "
            f"| {st['total_commits']} | {st['total_retrieve_calls']} | {st['mean_elapsed_sec']:.1f} |"
        )
    lines += [
        "",
        "## Per-Task Detail",
        "",
        "| Task | Arm | Pub | Hid | Calls | Prompt | Output | API Cache Read | Local LCP % | Breaks | Commits | Pairing OK | Sec | Error |",
        "| --- | --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | --- |",
    ]
    for r in summary["runs"]:
        cr = r["cache_read_tokens"]
        err = (r["error"] or "")[:60]
        lines.append(
            f"| `{r['task_id']}` | `{r['condenser_mode']}` | {'PASS' if r['public_passed'] else 'FAIL'} "
            f"| {'PASS' if r['hidden_passed'] else 'FAIL'} | {r['llm_calls']} | {r['prompt_tokens']} "
            f"| {r['completion_tokens']} | {cr} | {r['local_mean_lcp_ratio'] * 100:.2f}% "
            f"| {r['local_prefix_breaks']} | {r['condensation_or_batch_commits']} "
            f"| {'OK' if r['tool_call_pairing_ok'] else 'BAD'} | {r['elapsed_sec']:.1f} | {err} |"
        )
    return "\n".join(lines) + "\n"


def _aggregate(rows: list[dict], model: str, cfg: MaskingConfig, task_count: int) -> dict:
    per_arm: dict[str, dict] = {}
    for arm in ARMS:
        sub = [r for r in rows if r["condenser_mode"] == arm]
        if not sub:
            continue
        n = len(sub)
        numeric_cr = [r["cache_read_tokens"] for r in sub if isinstance(r["cache_read_tokens"], int)]
        total_prompt = sum(r["prompt_tokens"] for r in sub)
        if numeric_cr and len(numeric_cr) == n and total_prompt > 0:
            mean_cr: str | int = int(round(statistics.mean(numeric_cr)))
            mean_cr_pct = f"{sum(numeric_cr) / total_prompt * 100:.2f}%"
        elif numeric_cr:
            mean_cr = f"部分未返回({len(numeric_cr)}/{n})"
            mean_cr_pct = "部分未返回"
        else:
            mean_cr = "未返回"
            mean_cr_pct = "未返回"
        per_arm[arm] = {
            "runs": n,
            "public_pass": sum(r["public_passed"] for r in sub),
            "hidden_pass": sum(r["hidden_passed"] for r in sub),
            "overall_pass": sum(r["overall_passed"] for r in sub),
            "public_pass_str": f"{sum(r['public_passed'] for r in sub)}/{n}",
            "hidden_pass_str": f"{sum(r['hidden_passed'] for r in sub)}/{n}",
            "overall_pass_str": f"{sum(r['overall_passed'] for r in sub)}/{n}",
            "mean_llm_calls": round(statistics.mean(r["llm_calls"] for r in sub), 2),
            "mean_prompt_tokens": round(statistics.mean(r["prompt_tokens"] for r in sub), 1),
            "mean_completion_tokens": round(statistics.mean(r["completion_tokens"] for r in sub), 1),
            "total_prompt_tokens": total_prompt,
            "total_completion_tokens": sum(r["completion_tokens"] for r in sub),
            "mean_cache_read_tokens": mean_cr,
            "mean_cache_read_pct": mean_cr_pct,
            "mean_local_lcp_pct": round(statistics.mean(r["local_mean_lcp_ratio"] for r in sub) * 100, 2),
            "mean_local_weighted_lcp_pct": round(statistics.mean(r["local_weighted_lcp_ratio"] for r in sub) * 100, 2),
            "total_local_prefix_breaks": sum(r["local_prefix_breaks"] for r in sub),
            "total_commits": sum(r["condensation_or_batch_commits"] for r in sub),
            "total_offloaded": sum(r["offloaded_events"] for r in sub),
            "total_retrieve_calls": sum(r["retrieve_calls"] for r in sub),
            "all_pairing_ok": all(r["tool_call_pairing_ok"] for r in sub),
            "mean_elapsed_sec": round(statistics.mean(r["elapsed_sec"] for r in sub), 2),
        }
    return {
        "model": model,
        "task_count": task_count,
        "total_runs": len(rows),
        "arms": ARMS,
        "config": {
            "recent_window": cfg.recent_window,
            "keep_first": cfg.keep_first,
            "min_mask_chars": cfg.min_mask_chars,
            "batch_k": cfg.batch_k,
            "char_threshold": cfg.char_threshold,
            "summary_max_size": cfg.summary_max_size,
        },
        "per_arm": per_arm,
        "runs": rows,
    }


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default=None)
    parser.add_argument("--recent-window", type=int, default=2)
    parser.add_argument("--min-mask-chars", type=int, default=250)
    parser.add_argument("--batch-k", type=int, default=3)
    parser.add_argument("--char-threshold", type=int, default=4000)
    parser.add_argument("--summary-max-size", type=int, default=10)
    parser.add_argument("--max-iterations", type=int, default=16)
    parser.add_argument("--resume", action="store_true")
    parser.add_argument("--tasks", nargs="*", default=None)
    args = parser.parse_args()

    load_dotenv(ROOT / ".env")
    api_key = os.getenv("LLM_API_KEY")
    base_url = os.getenv("LLM_BASE_URL")
    model = args.model or os.getenv("LLM_MODEL", "openai/hy4-flash")
    if not api_key or not base_url:
        raise RuntimeError("Missing LLM_API_KEY or LLM_BASE_URL in .env")

    tasks_dir = ROOT / "benchmarks" / "tasks"
    all_tasks = sorted(p for p in tasks_dir.iterdir() if p.is_dir())
    if args.tasks:
        wanted = set(args.tasks)
        all_tasks = [p for p in all_tasks if p.name in wanted]

    run_dir = ROOT / "runs" / "context_ablation"
    run_dir.mkdir(parents=True, exist_ok=True)
    ckpt_path = run_dir / "checkpoint.jsonl"
    results_dir = ROOT / "results"
    results_dir.mkdir(parents=True, exist_ok=True)

    rows: list[dict] = []
    done_keys: set[tuple[str, str]] = set()
    if args.resume and ckpt_path.exists():
        for line in ckpt_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            row = json.loads(line)
            rows.append(row)
            done_keys.add((row["task_id"], row["condenser_mode"]))
        print(f"Resumed {len(rows)} completed runs from checkpoint.", flush=True)

    mask_cfg = MaskingConfig(
        recent_window=args.recent_window,
        keep_first=2,
        min_mask_chars=args.min_mask_chars,
        batch_k=args.batch_k,
        char_threshold=args.char_threshold,
        summary_max_size=args.summary_max_size,
        enable_retrieve_tool=True,
    )

    for task_path in all_tasks:
        for arm in ARMS:
            key = (task_path.name, arm)
            if key in done_keys:
                print(f"[SKIP] {task_path.name} / {arm}", flush=True)
                continue
            print(f"[RUN ] {task_path.name} / {arm} ...", flush=True)
            cfg = HarnessConfig(
                condenser_mode=arm,
                masking=mask_cfg,
                max_iterations=args.max_iterations,
                model=model,
                max_output_tokens=4096,
            )
            res = run_task(
                task_path,
                cfg,
                api_key=api_key,
                base_url=base_url,
                artifact_dir=run_dir,
            )
            row = res.to_dict()
            rows.append(row)
            with ckpt_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(row, ensure_ascii=False) + "\n")
            print(
                f"[DONE] {task_path.name} / {arm}: pub={res.public_passed} hid={res.hidden_passed} "
                f"calls={res.llm_calls} pt={res.prompt_tokens} cr={res.cache_read_tokens} "
                f"lcp={res.local_mean_lcp_ratio:.3f} breaks={res.local_prefix_breaks} "
                f"commits={res.condensation_or_batch_commits} t={res.elapsed_sec}s",
                flush=True,
            )

    summary = _aggregate(rows, model, mask_cfg, len(all_tasks))
    (results_dir / "context_ablation_summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    (results_dir / "context_ablation_report.md").write_text(
        _render_markdown(summary),
        encoding="utf-8",
    )
    print("\n=== SUMMARY ===")
    print(_render_markdown(summary))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
