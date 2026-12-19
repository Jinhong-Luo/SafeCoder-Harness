"""Single-task runner connecting OpenHands SDK V1, condensers, telemetry, and tests."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
import uuid
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from pydantic import SecretStr

from openhands.sdk import LLM, Agent, Conversation, Tool
from openhands.sdk.context.condenser import LLMSummarizingCondenser, NoOpCondenser
from openhands.tools.file_editor import FileEditorTool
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
from safecoder_harness.tools import SafeFileEditorTool, register_safe_editor_config


@dataclass
class RunResult:
    task_id: str
    condenser_mode: str
    model: str
    public_passed: bool
    hidden_passed: bool
    overall_passed: bool
    public_summary: str
    hidden_summary: str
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
    tool_call_pairing_ok: bool
    elapsed_sec: float
    error: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def _run_pytest(cwd: Path, test_target: str, timeout: int = 30) -> tuple[bool, str]:
    proc = subprocess.run(
        [sys.executable, "-m", "pytest", "-q", test_target],
        cwd=cwd,
        capture_output=True,
        text=True,
        timeout=timeout,
    )
    out = (proc.stdout + "\n" + proc.stderr).strip()
    last_line = out.splitlines()[-1] if out else f"rc={proc.returncode}"
    return proc.returncode == 0, last_line


def _extract_cache_read(llm: LLM) -> tuple[int | str, float | str]:
    """Read cache_read_tokens honestly from llm.metrics without fabricating values."""
    usage = llm.metrics.accumulated_token_usage
    token_usages = getattr(llm.metrics, "token_usages", [])
    if not token_usages:
        return "未返回", "未返回"
    raw_val = usage.cache_read_tokens
    if raw_val is None:
        return "未返回", "未返回"
    prompt_tokens = usage.prompt_tokens or 0
    ratio = round(raw_val / prompt_tokens, 4) if prompt_tokens > 0 else 0.0
    return int(raw_val), ratio


def run_task(
    task_dir: str | Path,
    config: HarnessConfig,
    *,
    api_key: str,
    base_url: str,
    use_safe_file_editor: bool = False,
    artifact_dir: str | Path | None = None,
) -> RunResult:
    os.environ.setdefault("OPENHANDS_SUPPRESS_BANNER", "1")
    task_path = Path(task_dir).resolve()
    meta = json.loads((task_path / "task.json").read_text(encoding="utf-8"))
    task_id = meta["id"]
    pytest_bin = str(Path(sys.executable).parent / "pytest")

    t0 = time.perf_counter()
    run_id = uuid.uuid4().hex[:10]
    tmp_ctx = tempfile.TemporaryDirectory(prefix=f"safecoder_{task_id}_")
    workspace = Path(tmp_ctx.name) / "repo"
    shutil.copytree(task_path / "repo", workspace)

    store_path = (
        Path(artifact_dir) / f"{task_id}__{config.condenser_mode}__{run_id}__offload.json"
        if artifact_dir
        else None
    )
    store = ObservationOffloadStore(persist_path=store_path)
    store_id = f"store_{run_id}"
    register_offload_store(store_id, store)

    tracker = PrefixTracker()
    mask_condenser: ObservationMaskingCondenser | None = None

    llm = LLM(
        usage_id=f"agent-{config.condenser_mode}",
        model=config.model,
        api_key=SecretStr(api_key),
        base_url=base_url,
        drop_params=True,
        max_output_tokens=config.max_output_tokens,
    )

    if config.condenser_mode == "full_history":
        inner_condenser = NoOpCondenser()
    elif config.condenser_mode == "upstream_summary":
        inner_condenser = LLMSummarizingCondenser(
            llm=llm.model_copy(update={"usage_id": f"condenser-{config.condenser_mode}"}),
            max_size=config.masking.summary_max_size,
            keep_first=config.masking.keep_first,
        )
    elif config.condenser_mode == "sliding_mask":
        mask_condenser = ObservationMaskingCondenser(
            mode="sliding",
            recent_window=config.masking.recent_window,
            keep_first=config.masking.keep_first,
            min_mask_chars=config.masking.min_mask_chars,
            batch_k=1,
            char_threshold=1,
            enable_retrieve_tool=config.masking.enable_retrieve_tool,
        )
        mask_condenser.attach_store(store)
        inner_condenser = mask_condenser
    elif config.condenser_mode == "batched_mask":
        mask_condenser = ObservationMaskingCondenser(
            mode="batched",
            recent_window=config.masking.recent_window,
            keep_first=config.masking.keep_first,
            min_mask_chars=config.masking.min_mask_chars,
            batch_k=config.masking.batch_k,
            char_threshold=config.masking.char_threshold,
            enable_retrieve_tool=config.masking.enable_retrieve_tool,
        )
        mask_condenser.attach_store(store)
        inner_condenser = mask_condenser
    else:
        raise ValueError(f"Unknown condenser_mode: {config.condenser_mode}")

    tracing = TracingCondenser(inner=inner_condenser)
    tracing.attach_tracker(tracker)

    tools: list[Tool] = [Tool(name=TerminalTool.name)]
    if use_safe_file_editor:
        ledger_path = (
            Path(artifact_dir) / f"{task_id}__{run_id}__ledger.json"
            if artifact_dir
            else Path(tmp_ctx.name) / "ledger.json"
        )
        editor_cfg_id = f"safe_editor_{run_id}"
        register_safe_editor_config(
            editor_cfg_id,
            mode=config.recovery.mode,
            ledger_path=ledger_path,
        )
        tools.append(Tool(name=SafeFileEditorTool.name, params={"config_id": editor_cfg_id}))
    else:
        tools.append(Tool(name=FileEditorTool.name))

    if mask_condenser is not None and config.masking.enable_retrieve_tool:
        tools.append(Tool(name=RetrieveObservationTool.name, params={"store_id": store_id}))

    error_msg: str | None = None
    events_count = 0
    pairing_ok = True
    try:
        agent = Agent(llm=llm, tools=tools, condenser=tracing)
        conversation = Conversation(
            agent=agent,
            workspace=str(workspace),
            max_iteration_per_run=config.max_iterations,
        )
        editor_hint = "- Use the `safe_file_editor` tool for all file edits.\n" if use_safe_file_editor else ""
        prompt = (
            f"{meta['prompt']}\n\n"
            "Environment notes:\n"
            f"- Run tests directly with `{pytest_bin} -v` (do NOT create a venv or install packages).\n"
            "- First inspect the repository files and read diagnostics.txt if present.\n"
            f"{editor_hint}"
            "- Only edit files inside the current workspace to fix the bugs cleanly.\n"
            "- When public tests pass, give a concise final summary."
        )
        conversation.send_message(prompt)
        conversation.run()
        events_count = len(list(conversation.state.events))
        try:
            verify_tool_call_pairing(conversation.state.view.events)
        except ValueError:
            pairing_ok = False
    except Exception as exc:  # pragma: no cover
        error_msg = f"{type(exc).__name__}: {exc}"

    try:
        pub_ok, pub_sum = _run_pytest(workspace, "tests/test_public.py")
        shutil.copytree(task_path / "hidden_tests", workspace / "hidden_tests")
        hid_ok, hid_sum = _run_pytest(workspace, "hidden_tests/test_hidden.py")
    finally:
        tmp_ctx.cleanup()

    usage = llm.metrics.accumulated_token_usage
    cache_read, cache_ratio = _extract_cache_read(llm)
    prefix_sum = tracker.summary()

    if mask_condenser is not None:
        commits = mask_condenser.batch_commit_count
        offloaded = len(store)
        retrieves = store.retrieve_calls
    else:
        commits = prefix_sum["condensation_events"]
        offloaded = 0
        retrieves = 0

    result = RunResult(
        task_id=task_id,
        condenser_mode=config.condenser_mode,
        model=config.model,
        public_passed=pub_ok,
        hidden_passed=hid_ok,
        overall_passed=(pub_ok and hid_ok and error_msg is None),
        public_summary=pub_sum,
        hidden_summary=hid_sum,
        events_count=events_count,
        llm_calls=len(getattr(llm.metrics, "token_usages", [])),
        prompt_tokens=int(usage.prompt_tokens or 0),
        completion_tokens=int(usage.completion_tokens or 0),
        reasoning_tokens=int(usage.reasoning_tokens or 0),
        cache_read_tokens=cache_read,
        cache_read_ratio=cache_ratio,
        local_mean_lcp_ratio=float(prefix_sum["mean_lcp_ratio"]),
        local_weighted_lcp_ratio=float(prefix_sum["weighted_lcp_ratio"]),
        local_prefix_breaks=int(prefix_sum["prefix_break_count"]),
        condensation_or_batch_commits=commits,
        offloaded_events=offloaded,
        retrieve_calls=retrieves,
        tool_call_pairing_ok=pairing_ok,
        elapsed_sec=round(time.perf_counter() - t0, 2),
        error=error_msg,
    )

    if artifact_dir is not None:
        out_path = Path(artifact_dir) / f"{task_id}__{config.condenser_mode}__{run_id}__trace.json"
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(
            json.dumps(
                {
                    "result": result.to_dict(),
                    "prefix_trace": prefix_sum,
                    "mask_stats": mask_condenser.stats() if mask_condenser else None,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
    return result
