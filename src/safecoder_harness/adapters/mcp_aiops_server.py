"""Standard FastMCP stdio server exposing the 6 AIOps observability & remediation tools.

Run standalone with:
    .venv/bin/python -m safecoder_harness.adapters.mcp_aiops_server
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from fastmcp import FastMCP

from safecoder_harness.adapters.mcp_aiops import (
    AIOpsClusterState,
    ConfigPatchAction,
    RateLimitAction,
    load_aiops_tasks,
    make_reliable_aiops_executor,
)
from safecoder_harness.tools.safe_file_editor import ActionReceiptLedger


def build_mcp_server(task: dict[str, Any], ledger_path: str | Path = ".aiops_mcp_ledger.json") -> FastMCP:
    mcp = FastMCP("safecoder-aiops-mcp")
    state = AIOpsClusterState(task)
    ledger = ActionReceiptLedger(ledger_path)
    reliable = make_reliable_aiops_executor(state, ledger, mode="receipt_and_verify")

    @mcp.tool()
    def query_service_logs(service: str, lines: int = 40) -> str:
        """Fetch recent structured error/info logs for a microservice."""
        return state.render_logs(service, lines)

    @mcp.tool()
    def query_metrics(service: str) -> str:
        """Fetch Prometheus-style CPU/latency/error metrics for a microservice."""
        return state.render_metrics(service)

    @mcp.tool()
    def get_trace_spans(service: str) -> str:
        """Fetch Jaeger-style distributed trace spans for a microservice."""
        return state.render_traces(service)

    @mcp.tool()
    def read_service_config(service: str) -> str:
        """Read current JSON configuration of a microservice."""
        cfg = state.read_config(service)
        return json.dumps(cfg, ensure_ascii=False, indent=2) if cfg is not None else f"Service '{service}' not found."

    @mcp.tool()
    def apply_service_config_patch(service: str, key: str, value: Any) -> str:
        """Update a service configuration key with durable receipt + state-hash verification."""
        return reliable(ConfigPatchAction(service=service, key=key, value=value)).text

    @mcp.tool()
    def update_rate_limit_policy(service: str, tenant: str, rps_limit: int, burst: int) -> str:
        """Update tenant rate-limit policy with durable receipt + state-hash verification."""
        return reliable(RateLimitAction(service=service, tenant=tenant, rps_limit=rps_limit, burst=burst)).text

    return mcp


if __name__ == "__main__":
    tasks_file = Path(__file__).resolve().parents[3] / "benchmarks" / "mcp_aiops" / "tasks.json"
    server = build_mcp_server(load_aiops_tasks(tasks_file)[0])
    server.run()
