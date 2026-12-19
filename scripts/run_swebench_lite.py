"""Run lightweight SWE-bench Lite slice (4 real instances x 3 arms) + real-repo fault injection."""

from __future__ import annotations

import argparse
import json
import os
import statistics
import sys
import tempfile
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from safecoder_harness.adapters.swebench_lite import (
    load_swebench_instances,
    prepare_swebench_workspace,
    run_swebench_fault_injection,
    run_swebench_instance,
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
            "f2p_pass": sum(r["fail_to_pass_ok"] for r in sub),
            "p2p_pass": sum(r["pass_to_pass_ok"] for r in sub),
            "resolved": sum(r["resolved"] for r in sub),
            "f2p_str": f"{sum(r['fail_to_pass_ok'] for r in sub)}/{n}",
            "p2p_str": f"{sum(r['pass_to_pass_ok'] for r in sub)}/{n}",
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
        "dataset": "princeton-nlp/SWE-bench_Lite (test split, 4 Oracle-verified pure-Python instances)",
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
        "fault_injection_real_repo": fi_rows,
    }


def _render_md(summary: dict) -> str:
    lines = [
        "# Benchmark Extension 1: SWE-bench Lite (`feat/bench-swebench-lite`)",
        "",
        "Validating **zero-modification cross-benchmark reuse** of `SafeCoder-Harness` core modules on 4 real, Oracle-verified `princeton-nlp/SWE-bench_Lite` instances (Docker-free Python 3.12).",
        "",
        "## 1. Zero-Modification Core Reuse Matrix",
        "",
        "| Core Module | Status in This Branch | Role |",
        "| --- | :---: | --- |",
        "| `src/safecoder_harness/condensers/observation_masking.py` | **0 lines modified** | `ObservationMaskingCondenser`, `ObservationOffloadStore`, `RetrieveObservationTool`, `verify_tool_call_pairing` |",
        "| `src/safecoder_harness/telemetry/prefix_tracker.py` | **0 lines modified** | `TracingCondenser`, `PrefixTracker` |",
        "| `src/safecoder_harness/tools/safe_file_editor.py` | **0 lines modified** | `SafeFileEditorTool`, `SafeFileEditorExecutor`, `ActionReceiptLedger`, `FaultInjector` |",
        "| `src/safecoder_harness/adapters/swebench_lite.py` | Added (thin adapter) | Instance loader, blobless git checkout, isolated pytest venv, post-run `test_patch` evaluation |",
        "",
        "## 2. Selected Real Instances (Oracle-Verified on Python 3.12)",
        "",
        "| `instance_id` | Repo | `base_commit` | F2P | P2P | Deps |",
        "| --- | --- | --- | :---: | :---: | --- |",
        "| `pallets__flask-4992` | `pallets/flask` | `4c288bc97e` | 1 | 18 | `pytest==7.4.4 werkzeug==2.3.7 jinja2==3.1.2 click==8.1.3 itsdangerous==2.1.2 blinker==1.6.2` |",
        "| `sympy__sympy-24909` | `sympy/sympy` | `d3b4158dea` | 1 | 2 | `pytest mpmath` |",
        "| `sympy__sympy-24213` | `sympy/sympy` | `e8c22f6eac` | 1 | 31 | `pytest mpmath` |",
        "| `sympy__sympy-24066` | `sympy/sympy` | `514579c655` | 1 | 30 | `pytest mpmath` |",
        "",
        f"## 3. Real LLM Controlled Run (`{summary['model']}`, {summary['total_runs']} runs)",
        "",
        "| Arm | F2P | P2P | Resolved | Mean Calls | Mean Prompt | Mean Output | Mean Cache Read | Cache Hit % | Local LCP % | Breaks | Commits | Offloaded | Retrieve | Ledger | Pairing OK | Mean Sec |",
        "| --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: |",
    ]
    for arm, st in summary["per_arm"].items():
        lines.append(
            f"| `{arm}` | {st['f2p_str']} | {st['p2p_str']} | {st['resolved_str']} | {st['mean_llm_calls']:.2f} "
            f"| {st['mean_prompt_tokens']:.0f} | {st['mean_completion_tokens']:.0f} | {st['mean_cache_read_tokens']} "
            f"| {st['mean_cache_read_pct']} | {st['mean_local_lcp_pct']:.2f}% | {st['total_local_prefix_breaks']} "
            f"| {st['total_commits']} | {st['total_offloaded']} | {st['total_retrieve_calls']} "
            f"| {st['total_ledger_entries']} | {'OK' if st['all_pairing_ok'] else 'BAD'} | {st['mean_elapsed_sec']:.1f} |"
        )
    lines += [
        "",
        "### Per-Instance Detail",
        "",
        "| `instance_id` | Arm | F2P | P2P | Resolved | Diff Lines | Calls | Prompt | Cache Read | Local LCP % | Breaks | Commits | Offload | Retrieve | Ledger | Sec | Error |",
        "| --- | --- | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | :---: | --- |",
    ]
    for r in summary["runs"]:
        err = (r["error"] or "")[:50]
        lines.append(
            f"| `{r['instance_id']}` | `{r['condenser_mode']}` | {'PASS' if r['fail_to_pass_ok'] else 'FAIL'} "
            f"| {'PASS' if r['pass_to_pass_ok'] else 'FAIL'} | {'YES' if r['resolved'] else 'NO'} "
            f"| {r['patch_diff_lines']} | {r['llm_calls']} | {r['prompt_tokens']} | {r['cache_read_tokens']} "
            f"| {r['local_mean_lcp_ratio']*100:.2f}% | {r['local_prefix_breaks']} "
            f"| {r['condensation_or_batch_commits']} | {r['offloaded_events']} | {r['retrieve_calls']} "
            f"| {r['ledger_entries']} | {r['elapsed_sec']:.1f} | {err} |"
        )
    lines += [
        "",
        "## 4. Deterministic Fault Injection on Real `pallets__flask-4992` (`src/flask/config.py`)",
        "",
        "| Target File | Scenario | Mode | Underlying Execs | Marker Count | Retry Error? | Drift Blocked | Outcome |",
        "| --- | --- | --- | :---: | :---: | :---: | :---: | --- |",
    ]
    for fi in summary["fault_injection_real_repo"]:
        lines.append(
            f"| `{fi['target_file']}` | `{fi['scenario']}` | `{fi['mode']}` | {fi['underlying_execs']} "
            f"| {fi['marker_occurrences']} | {fi['retry_is_error']} | {fi['drift_blocked']} | **`{fi['outcome']}`** |"
        )
    lines += [
        "",
        "## 5. Reproduction Commands",
        "",
        "```bash",
        "git checkout feat/bench-swebench-lite",
        "OPENHANDS_SUPPRESS_BANNER=1 .venv/bin/pytest -v",
        "OPENHANDS_SUPPRESS_BANNER=1 .venv/bin/python scripts/run_swebench_lite.py --resume",
        "```",
        "",
        "## 6. Honest Limitations",
        "",
        "- Only **4 pure-Python instances** out of 300 in `SWE-bench_Lite` are run (Docker-free execution validates Harness module reuse, NOT full-benchmark leaderboard scores).",
        "- Older Flask instance `pallets__flask-5063` hit `pytest` / `werkzeug` collection incompatibilities and was excluded during Oracle pre-flight verification.",
        "- Section 4 fault-injection results are **local deterministic** (no LLM calls), strictly separated from Section 3 real-LLM runs.",
    ]
    return "\n".join(lines) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model", default=None)
    parser.add_argument("--recent-window", type=int, default=2)
    parser.add_argument("--min-mask-chars", type=int, default=200)
    parser.add_argument("--batch-k", type=int, default=3)
    parser.add_argument("--char-threshold", type=int, default=8000)
    parser.add_argument("--max-iterations", type=int, default=16)
    parser.add_argument("--resume", action="store_true")
    args = parser.parse_args()

    load_dotenv(ROOT / ".env")
    api_key = os.getenv("LLM_API_KEY")
    base_url = os.getenv("LLM_BASE_URL")
    model = args.model or os.getenv("LLM_MODEL", "openai/hy4-flash")
    if not api_key or not base_url:
        raise RuntimeError("Missing LLM_API_KEY or LLM_BASE_URL in .env")

    instances = load_swebench_instances(ROOT / "benchmarks" / "swebench_lite" / "selected_instances.jsonl")
    cache_dir = ROOT / "runs" / "swebench_cache"
    run_dir = ROOT / "runs" / "swebench_lite"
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
            done_keys.add((r["instance_id"], r["condenser_mode"]))
        print(f"Resumed {len(rows)} completed SWE-bench runs.", flush=True)

    mask_cfg = MaskingConfig(
        recent_window=args.recent_window,
        keep_first=2,
        min_mask_chars=args.min_mask_chars,
        batch_k=args.batch_k,
        char_threshold=args.char_threshold,
        enable_retrieve_tool=True,
    )

    for inst in instances:
        for arm in ARMS:
            key = (inst.instance_id, arm)
            if key in done_keys:
                print(f"[SKIP] {inst.instance_id} / {arm}", flush=True)
                continue
            print(f"[RUN ] {inst.instance_id} / {arm} ...", flush=True)
            cfg = HarnessConfig(
                condenser_mode=arm,
                masking=mask_cfg,
                recovery=RecoveryConfig(mode="receipt_and_verify"),
                max_iterations=args.max_iterations,
                model=model,
                max_output_tokens=4096,
            )
            res = run_swebench_instance(inst, cfg, api_key=api_key, base_url=base_url, cache_dir=cache_dir, artifact_dir=run_dir)
            r = res.to_dict()
            rows.append(r)
            with ckpt_path.open("a", encoding="utf-8") as fh:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
            print(
                f"[DONE] {inst.instance_id} / {arm}: f2p={res.fail_to_pass_ok} p2p={res.pass_to_pass_ok} "
                f"calls={res.llm_calls} pt={res.prompt_tokens} cr={res.cache_read_tokens} "
                f"lcp={res.local_mean_lcp_ratio:.3f} breaks={res.local_prefix_breaks} "
                f"off={res.offloaded_events} ret={res.retrieve_calls} led={res.ledger_entries} t={res.elapsed_sec}s",
                flush=True,
            )

    flask_inst = next(i for i in instances if i.instance_id == "pallets__flask-4992")
    with tempfile.TemporaryDirectory(prefix="swe_fi_checkout_") as tmp:
        ws, _ = prepare_swebench_workspace(flask_inst, cache_dir, Path(tmp) / "repo")
        fi_rows = run_swebench_fault_injection(ws / "src" / "flask" / "config.py")

    summary = _aggregate(rows, model, mask_cfg, fi_rows)
    (ROOT / "results" / "swebench_lite_summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    md = _render_md(summary)
    (ROOT / "docs" / "BENCHMARK_SWEBENCH_LITE.md").write_text(md, encoding="utf-8")
    print("\n=== SWE-BENCH LITE SUMMARY ===")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
