"""Unit tests for ReliableToolExecutor, AIOps adapter, and FastMCP server schema."""

import asyncio
from pathlib import Path

from openhands.sdk.context.view import View
from openhands.sdk.event.llm_convertible import ActionEvent, MessageEvent, ObservationEvent, SystemPromptEvent
from openhands.sdk.llm import Message, MessageToolCall, TextContent

from safecoder_harness.adapters.mcp_aiops import (
    AIOpsClusterState,
    TelemetryObservation,
    load_aiops_tasks,
    run_aiops_fault_injection,
)
from safecoder_harness.adapters.mcp_aiops_server import build_mcp_server
from safecoder_harness.condensers import ObservationMaskingCondenser, verify_tool_call_pairing
from safecoder_harness.telemetry import PrefixTracker, TracingCondenser

ROOT = Path(__file__).resolve().parents[1]
TASKS_JSON = ROOT / "benchmarks" / "mcp_aiops" / "tasks.json"


def test_five_aiops_tasks_fail_before_patch():
    tasks = load_aiops_tasks(TASKS_JSON)
    assert len(tasks) == 5
    for t in tasks:
        st = AIOpsClusterState(t)
        assert not st.is_resolved(), f"{t['id']} should start unresolved"
        assert len(st.render_logs(t["service"])) > 1500
        assert len(st.render_metrics(t["service"])) > 1500
        assert len(st.render_traces(t["service"])) > 2000


def test_generic_reliable_tool_fault_injection_matrix():
    tasks = load_aiops_tasks(TASKS_JSON)
    rows = run_aiops_fault_injection(tasks)
    assert len(rows) == 24
    by_key = {(r["tool"], r["scenario"], r["mode"]): r["outcome"] for r in rows}
    for tool in ("apply_service_config_patch", "update_rate_limit_policy"):
        assert by_key[(tool, "normal_commit", "receipt_and_verify")] == "COMMITTED_OK"
        assert by_key[(tool, "post_write_pre_ack_crash", "blind_retry")] == "DUP_WRITE"
        assert by_key[(tool, "post_write_pre_ack_crash", "receipt_and_verify")] == "SAFE_REUSED"
        assert by_key[(tool, "pending_crash_before_commit_mark", "receipt_only")] == "DUP_WRITE"
        assert by_key[(tool, "pending_crash_before_commit_mark", "receipt_and_verify")] == "RECONCILED_CLEAN"
        assert by_key[(tool, "post_commit_external_drift", "receipt_only")] == "FALSE_SUCCESS"
        assert by_key[(tool, "post_commit_external_drift", "receipt_and_verify")] == "DRIFT_BLOCKED"


def test_zero_edit_masking_reuses_on_aiops_telemetry():
    t = load_aiops_tasks(TASKS_JSON)[0]
    st = AIOpsClusterState(t)
    payloads = [
        ("query_service_logs", st.render_logs(t["service"])),
        ("query_metrics", st.render_metrics(t["service"])),
        ("get_trace_spans", st.render_traces(t["service"])),
        ("query_service_logs", st.render_logs("api-gateway")),
        ("query_metrics", st.render_metrics("api-gateway")),
        ("get_trace_spans", st.render_traces("api-gateway")),
    ]

    def _sim(mode: str, batch_k: int = 3) -> tuple[int, float]:
        evs = [
            SystemPromptEvent(system_prompt=TextContent(text="aiops sys"), tools=[]),
            MessageEvent(source="user", llm_message=Message(role="user", content=[TextContent(text="triage")])),
        ]
        tr = PrefixTracker()
        cond = TracingCondenser(inner=ObservationMaskingCondenser(mode=mode, recent_window=1, keep_first=2, min_mask_chars=300, batch_k=batch_k, char_threshold=50000))  # type: ignore[arg-type]
        cond.attach_tracker(tr)
        for i, (tname, text) in enumerate(payloads):
            cid = f"aiops_c_{i}"
            act = ActionEvent(thought=[TextContent(text="check")], action=None, tool_name=tname, tool_call_id=cid, tool_call=MessageToolCall(id=cid, name=tname, arguments="{}", origin="completion"), llm_response_id=f"r_{i}", source="agent")
            obs = ObservationEvent(observation=TelemetryObservation.from_text(text), action_id=act.id, tool_name=tname, tool_call_id=cid)
            evs.extend([act, obs])
            out = cond.condense(View(events=list(evs)))
            assert verify_tool_call_pairing(out.events)["action_count"] == i + 1
        s = tr.summary()
        return s["prefix_break_count"], s["weighted_lcp_ratio"]

    sl_breaks, sl_lcp = _sim("sliding", batch_k=1)
    bt_breaks, bt_lcp = _sim("batched", batch_k=3)
    assert bt_breaks < sl_breaks
    assert bt_lcp > sl_lcp


def test_fastmcp_server_exposes_six_tools(tmp_path: Path):
    t = load_aiops_tasks(TASKS_JSON)[0]
    mcp = build_mcp_server(t, ledger_path=tmp_path / "mcp_ledger.json")
    tools = asyncio.run(mcp.list_tools())
    names = {tool.name for tool in tools}
    assert names == {
        "query_service_logs",
        "query_metrics",
        "get_trace_spans",
        "read_service_config",
        "apply_service_config_patch",
        "update_rate_limit_policy",
    }
