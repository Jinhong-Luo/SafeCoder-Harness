"""Lightweight SWE-bench Lite adapter reusing core SafeCoder-Harness modules with zero edits."""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import tempfile
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from pydantic import SecretStr

from openhands.sdk import LLM, Agent, Conversation, Tool
from openhands.sdk.context.condenser import NoOpCondenser
from openhands.tools.file_editor import FileEditorAction
from openhands.tools.terminal import TerminalTool

from safecoder_harness.condensers import (
    ObservationMaskingCondenser,
    ObservationOffloadStore,
    RetrieveObservationTool,
    register_offload_store,
    verify_tool_call_pairing,
)
from safecoder_harness.config import HarnessConfig
from safecoder_harness.telemetry import PrefixTracker, TracingCondenser
from safecoder_harness.tools import (
    ActionReceiptLedger,
    FaultInjector,
    SafeFileEditorExecutor,
    SafeFileEditorTool,
    SimulatedPreAckCrashError,
    register_safe_editor_config,
)

REPO_DEPS: dict[str, list[str]] = {
    "pallets/flask": [
        "pytest==7.4.4", "werkzeug==2.3.7", "jinja2==3.1.2",
        "click==8.1.3", "itsdangerous==2.1.2", "blinker==1.6.2",
    ],
    "sympy/sympy": ["pytest", "mpmath"],
}


@dataclass(frozen=True)
class SWEBenchInstance:
    dataset_id: str
    split: str
    parquet_sha256: str
    instance_id: str
    repo: str
    version: str
    base_commit: str
    created_at: str
    problem_statement: str
    hints_text: str
    patch: str
    test_patch: str
    fail_to_pass: list[str]
    pass_to_pass: list[str]


@dataclass
class SWEBenchRunResult:
    instance_id: str
    repo: str
    base_commit: str
    condenser_mode: str
    model: str
    fail_to_pass_ok: bool
    pass_to_pass_ok: bool
    resolved: bool
    fail_to_pass_summary: str
    pass_to_pass_summary: str
    patch_diff_lines: int
    events_count: int
    llm_calls: int
    prompt_tokens: int
    completion_tokens: int
    reasoning_tokens: int
    cache_read_tokens: int | str
    cache_read_ratio: float | str
    local_mean_lcp_ratio: float
    local_weighted_lcp_ratio: float
    local_prefix_breaks: int
    condensation_or_batch_commits: int
    offloaded_events: int
    retrieve_calls: int
    ledger_entries: int
    tool_call_pairing_ok: bool
    elapsed_sec: float
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def load_swebench_instances(jsonl_path: str | Path) -> list[SWEBenchInstance]:
    out: list[SWEBenchInstance] = []
    for line in Path(jsonl_path).read_text(encoding="utf-8").splitlines():
        if not line.strip():
            continue
        r = json.loads(line)
        f2p = r["FAIL_TO_PASS"] if isinstance(r["FAIL_TO_PASS"], list) else json.loads(r["FAIL_TO_PASS"])
        p2p = r["PASS_TO_PASS"] if isinstance(r["PASS_TO_PASS"], list) else json.loads(r["PASS_TO_PASS"])
        out.append(SWEBenchInstance(
            dataset_id=r["dataset_id"], split=r["split"], parquet_sha256=r["parquet_sha256"],
            instance_id=r["instance_id"], repo=r["repo"], version=r["version"],
            base_commit=r["base_commit"], created_at=r["created_at"],
            problem_statement=r["problem_statement"], hints_text=r.get("hints_text", ""),
            patch=r["patch"], test_patch=r["test_patch"], fail_to_pass=f2p, pass_to_pass=p2p,
        ))
    return out


def extract_test_files(test_patch: str) -> list[str]:
    return sorted({m.group(1) for m in re.finditer(r"diff --git a/(\S+) b/\S+", test_patch) if m.group(1).endswith(".py")})


def resolve_pytest_targets(instance: SWEBenchInstance) -> tuple[list[str], list[str]]:
    test_files = extract_test_files(instance.test_patch)
    fallback = test_files[0] if test_files else ""
    def _norm(items: list[str]) -> list[str]:
        return [it if ("::" in it or it.endswith(".py") or not fallback) else f"{fallback}::{it}" for it in items]
    return _norm(instance.fail_to_pass), _norm(instance.pass_to_pass)


def build_swebench_prompt(instance: SWEBenchInstance, workspace: Path, test_python: Path) -> str:
    py_path = workspace / "src" if (workspace / "src").is_dir() else workspace
    return (
        f"Repository: `{instance.repo}` (SWE-bench Lite instance `{instance.instance_id}`, workspace `{workspace}`)\n\n"
        f"Issue description:\n{instance.problem_statement.strip()}\n\n"
        "Instructions:\n"
        f"- Inspect relevant files inside `{workspace}` and implement the minimal correct fix.\n"
        f"- Run targeted tests with `PYTHONPATH={py_path} {test_python} -m pytest -q <path>` (do NOT create a venv).\n"
        "- Use `safe_file_editor` for all file edits.\n"
        "- Do NOT edit unrelated files. Conclude with a concise summary."
    )


def _clean_env() -> dict[str, str]:
    return {k: v for k, v in os.environ.items() if k.lower() not in ("http_proxy", "https_proxy", "all_proxy")}


def _find_uv() -> str:
    for cand in ("uv", "/home/luojinghong/DML/.tools/uv"):
        if shutil.which(cand) or Path(cand).exists():
            return cand
    raise RuntimeError("uv binary not found")


def _ensure_repo_cache(repo: str, cache_dir: Path) -> Path:
    repo_cache = cache_dir / "repos" / repo.replace("/", "__")
    if not repo_cache.exists():
        repo_cache.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(
            ["git", "clone", "--filter=blob:none", "--no-checkout", f"https://github.com/{repo}.git", str(repo_cache)],
            check=True, env=_clean_env(),
        )
    return repo_cache


def _ensure_repo_venv(repo: str, cache_dir: Path) -> Path:
    venv_dir = cache_dir / f"venv_{repo.split('/')[-1]}"
    py_bin = venv_dir / "bin" / "python"
    if not py_bin.exists():
        uv = _find_uv()
        subprocess.run([uv, "venv", "--python", "/usr/bin/python3", str(venv_dir)], check=True, env=_clean_env())
        subprocess.run([uv, "pip", "install", "--python", str(py_bin), *REPO_DEPS[repo]], check=True, env=_clean_env())
    return py_bin


def prepare_swebench_workspace(instance: SWEBenchInstance, cache_dir: Path, workspace_dir: Path) -> tuple[Path, Path]:
    repo_cache = _ensure_repo_cache(instance.repo, cache_dir)
    test_python = _ensure_repo_venv(instance.repo, cache_dir)
    # Materialize promisor blobs once into repo_cache snapshot, then copy isolated workspace
    snap_dir = cache_dir / "snapshots" / instance.instance_id
    if not (snap_dir / ".git").exists():
        snap_dir.parent.mkdir(parents=True, exist_ok=True)
        subprocess.run(["git", "-C", str(repo_cache), "checkout", "-f", instance.base_commit], check=True, capture_output=True, env=_clean_env())
        subprocess.run(["git", "-C", str(repo_cache), "clean", "-fd"], check=True, capture_output=True)
        if snap_dir.exists():
            shutil.rmtree(snap_dir)
        shutil.copytree(repo_cache, snap_dir, symlinks=True)
    shutil.copytree(snap_dir, workspace_dir, symlinks=True)
    return workspace_dir, test_python


def _pytest_env(workspace: Path) -> dict[str, str]:
    py_path = str(workspace / "src") if (workspace / "src").is_dir() else str(workspace)
    return {"PATH": os.environ.get("PATH", "/usr/bin:/bin"), "PYTHONPATH": py_path, "PYTHONDONTWRITEBYTECODE": "1"}


def _run_pytest_nodes(workspace: Path, test_python: Path, nodes: list[str], env: dict[str, str]) -> tuple[bool, str]:
    if not nodes:
        return True, "no tests"
    proc = subprocess.run([str(test_python), "-m", "pytest", "-q", *nodes], cwd=workspace, env=env, capture_output=True, text=True, timeout=90)
    out = (proc.stdout + "\n" + proc.stderr).strip()
    return proc.returncode == 0, (out.splitlines()[-1] if out else f"rc={proc.returncode}")


def evaluate_swebench_workspace(instance: SWEBenchInstance, workspace: Path, test_python: Path) -> tuple[bool, bool, str, str, int]:
    diff_lines = len(subprocess.run(["git", "-C", str(workspace), "diff"], capture_output=True, text=True).stdout.splitlines())
    apply_proc = subprocess.run(["git", "-C", str(workspace), "apply", "-"], input=instance.test_patch, text=True, capture_output=True)
    if apply_proc.returncode != 0:
        return False, False, f"test_patch apply failed: {apply_proc.stderr[:120]}", "skipped", diff_lines
    env = _pytest_env(workspace)
    f2p_nodes, p2p_nodes = resolve_pytest_targets(instance)
    f2p_ok, f2p_sum = _run_pytest_nodes(workspace, test_python, f2p_nodes, env)
    p2p_ok, p2p_sum = _run_pytest_nodes(workspace, test_python, p2p_nodes, env)
    return f2p_ok, p2p_ok, f2p_sum, p2p_sum, diff_lines


def run_swebench_instance(
    instance: SWEBenchInstance, config: HarnessConfig, *, api_key: str, base_url: str,
    cache_dir: str | Path, artifact_dir: str | Path | None = None,
) -> SWEBenchRunResult:
    os.environ.setdefault("OPENHANDS_SUPPRESS_BANNER", "1")
    t0 = time.perf_counter()
    run_id = uuid.uuid4().hex[:10]
    tmp_ctx = tempfile.TemporaryDirectory(prefix=f"swe_{instance.instance_id}_")
    workspace = Path(tmp_ctx.name) / "repo"

    error_msg: str | None = None
    events_count = 0
    pairing_ok = True
    ledger_entries = 0
    f2p_ok = p2p_ok = False
    f2p_sum = p2p_sum = "not run"
    diff_lines = 0

    store_path = Path(artifact_dir) / f"{instance.instance_id}__{config.condenser_mode}__{run_id}__offload.json" if artifact_dir else None
    store = ObservationOffloadStore(persist_path=store_path)
    store_id = f"swe_store_{run_id}"
    register_offload_store(store_id, store)

    tracker = PrefixTracker()
    mask_condenser: ObservationMaskingCondenser | None = None
    llm = LLM(usage_id=f"swebench-{config.condenser_mode}", model=config.model, api_key=SecretStr(api_key), base_url=base_url, drop_params=True, max_output_tokens=config.max_output_tokens)

    if config.condenser_mode == "full_history":
        inner_condenser = NoOpCondenser()
    elif config.condenser_mode in ("sliding_mask", "batched_mask"):
        is_sliding = config.condenser_mode == "sliding_mask"
        mask_condenser = ObservationMaskingCondenser(
            mode="sliding" if is_sliding else "batched",
            recent_window=config.masking.recent_window,
            keep_first=config.masking.keep_first,
            min_mask_chars=config.masking.min_mask_chars,
            batch_k=1 if is_sliding else config.masking.batch_k,
            char_threshold=1 if is_sliding else config.masking.char_threshold,
            enable_retrieve_tool=config.masking.enable_retrieve_tool,
        )
        mask_condenser.attach_store(store)
        inner_condenser = mask_condenser
    else:
        raise ValueError(f"Unsupported mode: {config.condenser_mode}")

    tracing = TracingCondenser(inner=inner_condenser)
    tracing.attach_tracker(tracker)

    ledger_path = Path(artifact_dir) / f"{instance.instance_id}__{config.condenser_mode}__{run_id}__ledger.json" if artifact_dir else Path(tmp_ctx.name) / "ledger.json"
    editor_cfg_id = f"swe_editor_{run_id}"
    register_safe_editor_config(editor_cfg_id, mode=config.recovery.mode, ledger_path=ledger_path)

    tools = [Tool(name=TerminalTool.name), Tool(name=SafeFileEditorTool.name, params={"config_id": editor_cfg_id})]
    if mask_condenser is not None and config.masking.enable_retrieve_tool:
        tools.append(Tool(name=RetrieveObservationTool.name, params={"store_id": store_id}))

    try:
        workspace, test_python = prepare_swebench_workspace(instance, Path(cache_dir).resolve(), workspace)
        agent = Agent(llm=llm, tools=tools, condenser=tracing)
        conversation = Conversation(agent=agent, workspace=str(workspace), max_iteration_per_run=config.max_iterations)
        conversation.send_message(build_swebench_prompt(instance, workspace, test_python))
        conversation.run()
        events_count = len(list(conversation.state.events))
        try:
            verify_tool_call_pairing(conversation.state.view.events)
        except ValueError:
            pairing_ok = False
        f2p_ok, p2p_ok, f2p_sum, p2p_sum, diff_lines = evaluate_swebench_workspace(instance, workspace, test_python)
        if ledger_path.exists():
            ledger_entries = len(json.loads(ledger_path.read_text(encoding="utf-8")))
    except Exception as exc:
        error_msg = f"{type(exc).__name__}: {exc}"
    finally:
        tmp_ctx.cleanup()

    usage = llm.metrics.accumulated_token_usage
    token_usages = getattr(llm.metrics, "token_usages", [])
    cr_tokens: int | str = "未返回" if (not token_usages or usage.cache_read_tokens is None) else int(usage.cache_read_tokens)
    cr_ratio: float | str = "未返回" if isinstance(cr_tokens, str) else (round(cr_tokens / usage.prompt_tokens, 4) if usage.prompt_tokens else 0.0)
    prefix_sum = tracker.summary()
    commits = mask_condenser.batch_commit_count if mask_condenser else prefix_sum["condensation_events"]

    result = SWEBenchRunResult(
        instance_id=instance.instance_id, repo=instance.repo, base_commit=instance.base_commit[:10],
        condenser_mode=config.condenser_mode, model=config.model,
        fail_to_pass_ok=f2p_ok, pass_to_pass_ok=p2p_ok, resolved=(f2p_ok and p2p_ok and error_msg is None),
        fail_to_pass_summary=f2p_sum, pass_to_pass_summary=p2p_sum, patch_diff_lines=diff_lines,
        events_count=events_count, llm_calls=len(token_usages),
        prompt_tokens=int(usage.prompt_tokens or 0), completion_tokens=int(usage.completion_tokens or 0),
        reasoning_tokens=int(usage.reasoning_tokens or 0), cache_read_tokens=cr_tokens, cache_read_ratio=cr_ratio,
        local_mean_lcp_ratio=float(prefix_sum["mean_lcp_ratio"]),
        local_weighted_lcp_ratio=float(prefix_sum["weighted_lcp_ratio"]),
        local_prefix_breaks=int(prefix_sum["prefix_break_count"]),
        condensation_or_batch_commits=commits,
        offloaded_events=len(store) if mask_condenser else 0,
        retrieve_calls=store.retrieve_calls if mask_condenser else 0,
        ledger_entries=ledger_entries, tool_call_pairing_ok=pairing_ok,
        elapsed_sec=round(time.perf_counter() - t0, 2), error=error_msg,
    )
    if artifact_dir is not None:
        out_p = Path(artifact_dir) / f"{instance.instance_id}__{config.condenser_mode}__{run_id}__trace.json"
        out_p.parent.mkdir(parents=True, exist_ok=True)
        out_p.write_text(json.dumps({"result": result.to_dict(), "prefix_trace": prefix_sum, "mask_stats": mask_condenser.stats() if mask_condenser else None}, ensure_ascii=False, indent=2), encoding="utf-8")
    return result


def run_swebench_fault_injection(target_file: Path) -> list[dict[str, Any]]:
    original_text = target_file.read_text(encoding="utf-8")
    marker = "# SAFECODER_HARNESS_AUDIT_MARKER"
    rows: list[dict[str, Any]] = []
    scenarios = ("post_write_pre_ack_crash_insert", "post_commit_external_revert", "pending_crash_before_commit_mark")
    with tempfile.TemporaryDirectory(prefix="swe_fi_") as tmp:
        tmp_path = Path(tmp)
        for scenario in scenarios:
            for mode in ("blind_retry", "receipt_only", "receipt_and_verify"):
                workdir = tmp_path / f"{scenario}__{mode}"
                workdir.mkdir(parents=True, exist_ok=True)
                copy_file = workdir / target_file.name
                copy_file.write_text(original_text, encoding="utf-8")
                ledger = ActionReceiptLedger(workdir / "ledger.json")
                act = FileEditorAction(command="insert", path=str(copy_file), insert_line=1, new_str=marker)
                if scenario == "post_write_pre_ack_crash_insert":
                    ex = SafeFileEditorExecutor(str(workdir), mode=mode, ledger=ledger, fault_injector=FaultInjector(crash_after_write_before_ack_once=True))
                    try: ex(act, action_key="swe_f1")
                    except SimulatedPreAckCrashError: pass
                    obs2 = ex(act, action_key="swe_f1")
                    occ = copy_file.read_text(encoding="utf-8").count(marker)
                    outcome = "DUP_WRITE" if occ > 1 else "SAFE_REUSED"
                elif scenario == "post_commit_external_revert":
                    ex = SafeFileEditorExecutor(str(workdir), mode=mode, ledger=ledger)
                    ex(act, action_key="swe_f2")
                    FaultInjector.tamper_file(copy_file, original_text)
                    obs2 = ex(act, action_key="swe_f2")
                    occ = copy_file.read_text(encoding="utf-8").count(marker)
                    if mode == "receipt_only" and not obs2.is_error: outcome = "FALSE_SUCCESS"
                    elif mode == "receipt_and_verify" and obs2.is_error and "DRIFT_DETECTED" in obs2.text: outcome = "DRIFT_BLOCKED"
                    elif mode == "blind_retry" and not obs2.is_error: outcome = "SILENT_REAPPLY"
                    else: outcome = "OTHER"
                else:
                    ex = SafeFileEditorExecutor(str(workdir), mode=mode, ledger=ledger, fault_injector=FaultInjector(crash_after_write_before_ack_once=True, crash_before_commit_mark=True))
                    try: ex(act, action_key="swe_f3")
                    except SimulatedPreAckCrashError: pass
                    obs2 = ex(act, action_key="swe_f3")
                    occ = copy_file.read_text(encoding="utf-8").count(marker)
                    outcome = "DUP_WRITE" if occ > 1 else "RECONCILED_CLEAN"
                rows.append({
                    "target_file": target_file.name, "scenario": scenario, "mode": mode,
                    "underlying_execs": ex.underlying_exec_count, "marker_occurrences": occ,
                    "retry_is_error": bool(obs2.is_error), "drift_blocked": ex.drift_blocked_count, "outcome": outcome,
                })
    return rows
