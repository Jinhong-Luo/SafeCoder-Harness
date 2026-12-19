"""MCP+AIOps incident remediation adapter (AIOpsLab / MCP-Bench schema reproduction)."""

from __future__ import annotations

import copy, json, os, tempfile, threading, time, uuid
from collections.abc import Sequence
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import TYPE_CHECKING, Any, ClassVar

from pydantic import Field, SecretStr
from openhands.sdk import LLM, Agent, Conversation, Tool
from openhands.sdk.context.condenser import NoOpCondenser
from openhands.sdk.tool import Action, Observation, ToolAnnotations, ToolDefinition, ToolExecutor, register_tool

from safecoder_harness.condensers import (
    ObservationMaskingCondenser, ObservationOffloadStore, RetrieveObservationTool,
    register_offload_store, verify_tool_call_pairing,
)
from safecoder_harness.config import HarnessConfig, RecoveryMode
from safecoder_harness.telemetry import PrefixTracker, TracingCondenser
from safecoder_harness.tools.reliable_tool import ReliableToolExecutor, SimulatedPreAckCrashError
from safecoder_harness.tools.safe_file_editor import ActionReceiptLedger, FaultInjector, sha256_text

if TYPE_CHECKING:
    from openhands.sdk.conversation import LocalConversation
    from openhands.sdk.conversation.state import ConversationState


def _canonical_json(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class AIOpsClusterState:
    """Deterministic local JSON-backed service config and multi-KB telemetry generator."""

    def __init__(self, task: dict[str, Any], state_path: Path | None = None) -> None:
        self._lock = threading.Lock()
        self.task = task
        self.state_path = state_path
        self.configs: dict[str, dict[str, Any]] = copy.deepcopy(task["initial_configs"])
        self.patch_history: list[dict[str, Any]] = []
        if self.state_path is not None:
            self._save()

    def _save(self) -> None:
        assert self.state_path is not None
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        self.state_path.write_text(json.dumps({"configs": self.configs, "history": self.patch_history}, ensure_ascii=False, indent=2), encoding="utf-8")

    def read_config(self, service: str) -> dict[str, Any] | None:
        with self._lock:
            cfg = self.configs.get(service)
            return copy.deepcopy(cfg) if cfg is not None else None

    def hash_service(self, service: str) -> str | None:
        cfg = self.read_config(service)
        return sha256_text(_canonical_json(cfg)) if cfg is not None else None

    def set_config_key(self, service: str, key: str, value: Any) -> dict[str, Any]:
        with self._lock:
            if service not in self.configs: raise KeyError(f"Unknown service: {service}")
            self.configs[service][key] = value
            self.patch_history.append({"op": "config_patch", "service": service, "key": key, "value": value, "ts": time.time()})
            if self.state_path is not None: self._save()
            return copy.deepcopy(self.configs[service])

    def set_rate_limit(self, service: str, tenant: str, rps_limit: int, burst: int) -> dict[str, Any]:
        with self._lock:
            if service not in self.configs: raise KeyError(f"Unknown service: {service}")
            self.configs[service].setdefault("rate_limits", {})[tenant] = {"rps_limit": rps_limit, "burst": burst}
            self.patch_history.append({"op": "rate_limit", "service": service, "tenant": tenant, "rps_limit": rps_limit, "burst": burst, "ts": time.time()})
            if self.state_path is not None: self._save()
            return copy.deepcopy(self.configs[service])

    def tamper_service(self, service: str, new_config: dict[str, Any]) -> str:
        with self._lock:
            self.configs[service] = copy.deepcopy(new_config)
            if self.state_path is not None: self._save()
            return sha256_text(_canonical_json(self.configs[service]))

    def is_resolved(self) -> bool:
        ep = self.task["expected_patch"]
        cur: Any = self.configs.get(ep["service"])
        for part in ep["path"]:
            if not isinstance(cur, dict) or part not in cur: return False
            cur = cur[part]
        return cur == ep["value"]

    def render_logs(self, service: str, lines: int = 40) -> str:
        is_bad = service == self.task["service"]
        hint = self.task["root_cause_hint"] if is_bad else f"{service} operating normally"
        return "\n".join(
            f"2026-12-20T02:00:{i:02d}Z level={'ERROR' if is_bad and i % 3 == 0 else 'INFO'} service={service} pod={service}-7f9b-{i%3} "
            f"req_id=req-{service[:4]}-{1000+i} msg=\"{hint if (is_bad and i % 5 == 0) else f'handled batch={i} latency_ms={18+(i*17)%420}'}\""
            for i in range(1, max(20, min(lines, 80)) + 1)
        )

    def render_metrics(self, service: str) -> str:
        is_bad = service == self.task["service"]
        rows = [f"# HELP service_metrics Prometheus snapshot for {service} (AIOpsLab schema)", "# TYPE http_error_rate gauge"]
        for i in range(30):
            err = round(0.82 + (i % 5) * 0.03, 3) if is_bad else round(0.002 + (i % 3) * 0.001, 4)
            cpu = round(89.0 + (i % 10), 1) if is_bad else round(18.0 + (i % 8), 1)
            rows.append(f"ts=2026-12-20T01:{i:02d}:00Z service=\"{service}\" error_rate={err} cpu_pct={cpu} p99_ms={3200+i*55 if is_bad else 35+i} mem_mb={1420+(i%6)*30} qps={980 if is_bad else 240}")
        rows.append(f"# NOTE: {self.task['root_cause_hint'] if is_bad else 'baseline healthy'}")
        return "\n".join(rows)

    def render_traces(self, service: str) -> str:
        is_bad = service == self.task["service"]
        spans = [{
            "trace_id": f"tr-{service[:4]}-{2000+i:04d}", "span_id": f"sp-{i:04d}", "service": service,
            "operation": "POST /api/v1/handle" if i % 2 == 0 else "GET /internal/dependency",
            "duration_ms": (2800 + i * 40) if is_bad else (12 + i),
            "status": "ERROR" if (is_bad and i % 2 == 0) else "OK",
            "tags": {"aiopslab_class": self.task["aiopslab_class"] if is_bad else "healthy", "annotation": self.task["root_cause_hint"] if (is_bad and i % 4 == 0) else "normal_hop"},
        } for i in range(24)]
        return json.dumps({"service": service, "spans": spans}, ensure_ascii=False, indent=2)


class QueryLogsAction(Action):
    service: str = Field(description="Target microservice name.")
    lines: int = Field(default=40, ge=10, le=80)

class QueryMetricsAction(Action):
    service: str = Field(description="Target microservice name.")

class GetTracesAction(Action):
    service: str = Field(description="Target microservice name.")

class ReadConfigAction(Action):
    service: str = Field(description="Target microservice name.")

class ConfigPatchAction(Action):
    service: str = Field(description="Target microservice name.")
    key: str = Field(description="Top-level config key to update.")
    value: Any = Field(description="New config value.")

class RateLimitAction(Action):
    service: str = Field(description="Gateway service name.")
    tenant: str = Field(description="Tenant identifier.")
    rps_limit: int = Field(ge=1)
    burst: int = Field(ge=1)

class TelemetryObservation(Observation):
    pass


class ConfigStateProbe:
    def __init__(self, state: AIOpsClusterState) -> None: self.state = state
    def is_mutating(self, action: Action) -> bool: return isinstance(action, (ConfigPatchAction, RateLimitAction))
    def command_name(self, action: Action) -> str: return "apply_service_config_patch" if isinstance(action, ConfigPatchAction) else "update_rate_limit_policy"
    def target_descriptor(self, action: Action) -> str:
        return f"svc:{action.service}/{action.key}" if isinstance(action, ConfigPatchAction) else f"svc:{action.service}/rate_limits/{action.tenant}"
    def compute_action_key(self, action: Action, explicit_key: str | None = None) -> str:
        return explicit_key or sha256_text(_canonical_json({"cmd": self.command_name(action), "args": action.model_dump(mode="json")}))[:24]
    def read_state_hash(self, action: Action) -> str | None: return self.state.hash_service(getattr(action, "service"))
    def predict_expected_hash(self, action: Action) -> str | None:
        cfg = self.state.read_config(getattr(action, "service"))
        if cfg is None: return None
        if isinstance(action, ConfigPatchAction): cfg[action.key] = action.value
        elif isinstance(action, RateLimitAction): cfg.setdefault("rate_limits", {})[action.tenant] = {"rps_limit": action.rps_limit, "burst": action.burst}
        return sha256_text(_canonical_json(cfg))


_AIOPS_LOCK = threading.Lock()
_AIOPS_REGISTRY: dict[str, dict[str, Any]] = {}


def register_aiops_context(ctx_id: str, state: AIOpsClusterState, ledger_path: Path, mode: RecoveryMode) -> None:
    with _AIOPS_LOCK:
        _AIOPS_REGISTRY[ctx_id] = {"state": state, "ledger": ActionReceiptLedger(ledger_path), "mode": mode}


def _get_ctx(ctx_id: str) -> dict[str, Any]:
    with _AIOPS_LOCK:
        return _AIOPS_REGISTRY[ctx_id]


class _LogsExec(ToolExecutor):
    def __init__(self, ctx_id: str): self.ctx_id = ctx_id
    def __call__(self, action: QueryLogsAction, conversation: "LocalConversation | None" = None) -> TelemetryObservation:  # noqa: ARG002
        return TelemetryObservation.from_text(_get_ctx(self.ctx_id)["state"].render_logs(action.service, action.lines))

class _MetricsExec(ToolExecutor):
    def __init__(self, ctx_id: str): self.ctx_id = ctx_id
    def __call__(self, action: QueryMetricsAction, conversation: "LocalConversation | None" = None) -> TelemetryObservation:  # noqa: ARG002
        return TelemetryObservation.from_text(_get_ctx(self.ctx_id)["state"].render_metrics(action.service))

class _TracesExec(ToolExecutor):
    def __init__(self, ctx_id: str): self.ctx_id = ctx_id
    def __call__(self, action: GetTracesAction, conversation: "LocalConversation | None" = None) -> TelemetryObservation:  # noqa: ARG002
        return TelemetryObservation.from_text(_get_ctx(self.ctx_id)["state"].render_traces(action.service))

class _ReadCfgExec(ToolExecutor):
    def __init__(self, ctx_id: str): self.ctx_id = ctx_id
    def __call__(self, action: ReadConfigAction, conversation: "LocalConversation | None" = None) -> TelemetryObservation:  # noqa: ARG002
        cfg = _get_ctx(self.ctx_id)["state"].read_config(action.service)
        return TelemetryObservation.from_text(f"Service '{action.service}' not found.", is_error=True) if cfg is None else TelemetryObservation.from_text(json.dumps(cfg, ensure_ascii=False, indent=2))


def make_reliable_aiops_executor(
    state: AIOpsClusterState, ledger: ActionReceiptLedger, mode: RecoveryMode,
    fault_injector: FaultInjector | None = None,
) -> ReliableToolExecutor[Action, TelemetryObservation]:
    def _inner(action: Action) -> TelemetryObservation:
        try:
            if isinstance(action, ConfigPatchAction):
                updated = state.set_config_key(action.service, action.key, action.value)
                return TelemetryObservation.from_text(f"Patched {action.service}.{action.key}={action.value!r}\n{json.dumps(updated)}")
            if isinstance(action, RateLimitAction):
                updated = state.set_rate_limit(action.service, action.tenant, action.rps_limit, action.burst)
                return TelemetryObservation.from_text(f"Updated rate limit {action.service}/{action.tenant}\n{json.dumps(updated)}")
            return TelemetryObservation.from_text(f"Unsupported action: {type(action).__name__}", is_error=True)
        except Exception as exc:
            return TelemetryObservation.from_text(f"Mutation failed: {exc}", is_error=True)

    return ReliableToolExecutor(
        inner=_inner, state_probe=ConfigStateProbe(state), ledger=ledger, mode=mode, fault_injector=fault_injector,
        make_obs=lambda _a, t, e: TelemetryObservation.from_text(t, is_error=e),
        extract_text=lambda o: o.text, is_error_obs=lambda o: bool(o.is_error),
    )


class _ReliableMutationExec(ToolExecutor):
    def __init__(self, ctx_id: str):
        ctx = _get_ctx(ctx_id)
        self.reliable = make_reliable_aiops_executor(ctx["state"], ctx["ledger"], ctx["mode"])
    def __call__(self, action: Action, conversation: "LocalConversation | None" = None) -> TelemetryObservation:  # noqa: ARG002
        return self.reliable(action)


class QueryLogsTool(ToolDefinition[QueryLogsAction, TelemetryObservation]):
    name: ClassVar[str] = "query_service_logs"
    catalog_description: ClassVar[str] = "Fetch recent structured service logs."
    @classmethod
    def create(cls, conv_state: "ConversationState", ctx_id: str = "default") -> Sequence["QueryLogsTool"]:  # noqa: ARG003
        return [cls(description="Fetch structured error/info logs for a service.", action_type=QueryLogsAction, observation_type=TelemetryObservation, annotations=ToolAnnotations(title=cls.name, readOnlyHint=True), executor=_LogsExec(ctx_id))]

class QueryMetricsTool(ToolDefinition[QueryMetricsAction, TelemetryObservation]):
    name: ClassVar[str] = "query_metrics"
    catalog_description: ClassVar[str] = "Fetch Prometheus-style CPU/latency/error metrics."
    @classmethod
    def create(cls, conv_state: "ConversationState", ctx_id: str = "default") -> Sequence["QueryMetricsTool"]:  # noqa: ARG003
        return [cls(description="Fetch Prometheus-style metrics for a service.", action_type=QueryMetricsAction, observation_type=TelemetryObservation, annotations=ToolAnnotations(title=cls.name, readOnlyHint=True), executor=_MetricsExec(ctx_id))]

class GetTracesTool(ToolDefinition[GetTracesAction, TelemetryObservation]):
    name: ClassVar[str] = "get_trace_spans"
    catalog_description: ClassVar[str] = "Fetch distributed trace spans."
    @classmethod
    def create(cls, conv_state: "ConversationState", ctx_id: str = "default") -> Sequence["GetTracesTool"]:  # noqa: ARG003
        return [cls(description="Fetch Jaeger-style distributed trace spans for a service.", action_type=GetTracesAction, observation_type=TelemetryObservation, annotations=ToolAnnotations(title=cls.name, readOnlyHint=True), executor=_TracesExec(ctx_id))]

class ReadConfigTool(ToolDefinition[ReadConfigAction, TelemetryObservation]):
    name: ClassVar[str] = "read_service_config"
    catalog_description: ClassVar[str] = "Read current service configuration JSON."
    @classmethod
    def create(cls, conv_state: "ConversationState", ctx_id: str = "default") -> Sequence["ReadConfigTool"]:  # noqa: ARG003
        return [cls(description="Read current JSON configuration of a microservice.", action_type=ReadConfigAction, observation_type=TelemetryObservation, annotations=ToolAnnotations(title=cls.name, readOnlyHint=True), executor=_ReadCfgExec(ctx_id))]

class ApplyConfigPatchTool(ToolDefinition[ConfigPatchAction, TelemetryObservation]):
    name: ClassVar[str] = "apply_service_config_patch"
    catalog_description: ClassVar[str] = "Update a service configuration key with receipt ledger & hash verification."
    @classmethod
    def create(cls, conv_state: "ConversationState", ctx_id: str = "default") -> Sequence["ApplyConfigPatchTool"]:  # noqa: ARG003
        return [cls(description="Update a top-level key in a service configuration (protected by receipt ledger + state hash verification).", action_type=ConfigPatchAction, observation_type=TelemetryObservation, annotations=ToolAnnotations(title=cls.name, readOnlyHint=False, destructiveHint=True), executor=_ReliableMutationExec(ctx_id))]

class UpdateRateLimitTool(ToolDefinition[RateLimitAction, TelemetryObservation]):
    name: ClassVar[str] = "update_rate_limit_policy"
    catalog_description: ClassVar[str] = "Update tenant rate limit policy with receipt ledger & hash verification."
    @classmethod
    def create(cls, conv_state: "ConversationState", ctx_id: str = "default") -> Sequence["UpdateRateLimitTool"]:  # noqa: ARG003
        return [cls(description="Update tenant rps_limit and burst quota on a gateway service (protected by receipt ledger + state hash verification).", action_type=RateLimitAction, observation_type=TelemetryObservation, annotations=ToolAnnotations(title=cls.name, readOnlyHint=False, destructiveHint=True), executor=_ReliableMutationExec(ctx_id))]


for _cls in (QueryLogsTool, QueryMetricsTool, GetTracesTool, ReadConfigTool, ApplyConfigPatchTool, UpdateRateLimitTool):
    register_tool(_cls.name, _cls)


@dataclass
class AIOpsRunResult:
    task_id: str
    aiopslab_class: str
    condenser_mode: str
    model: str
    resolved: bool
    events_count: int
    llm_calls: int
    prompt_tokens: int
    completion_tokens: int
    cache_read_tokens: int | str
    cache_read_ratio: float | str
    local_mean_lcp_ratio: float
    local_prefix_breaks: int
    condensation_or_batch_commits: int
    offloaded_events: int
    retrieve_calls: int
    ledger_entries: int
    tool_call_pairing_ok: bool
    elapsed_sec: float
    error: str | None = None
    def to_dict(self) -> dict[str, Any]: return asdict(self)


def load_aiops_tasks(json_path: str | Path) -> list[dict[str, Any]]:
    return json.loads(Path(json_path).read_text(encoding="utf-8"))["tasks"]


def run_aiops_task(task: dict[str, Any], config: HarnessConfig, *, api_key: str, base_url: str, artifact_dir: str | Path | None = None) -> AIOpsRunResult:
    os.environ.setdefault("OPENHANDS_SUPPRESS_BANNER", "1")
    t0 = time.perf_counter()
    run_id = uuid.uuid4().hex[:10]
    tmp_ctx = tempfile.TemporaryDirectory(prefix=f"aiops_{task['id']}_")
    workdir = Path(tmp_ctx.name)
    ledger_path = (Path(artifact_dir) / f"{task['id']}__{config.condenser_mode}__{run_id}__ledger.json") if artifact_dir else (workdir / "ledger.json")
    store_path = (Path(artifact_dir) / f"{task['id']}__{config.condenser_mode}__{run_id}__offload.json") if artifact_dir else None

    state = AIOpsClusterState(task, state_path=workdir / "cluster_state.json")
    ctx_id = f"aiops_ctx_{run_id}"
    register_aiops_context(ctx_id, state, ledger_path, config.recovery.mode)
    store = ObservationOffloadStore(persist_path=store_path)
    store_id = f"aiops_store_{run_id}"
    register_offload_store(store_id, store)

    tracker = PrefixTracker()
    mask_condenser: ObservationMaskingCondenser | None = None
    llm = LLM(usage_id=f"aiops-{config.condenser_mode}", model=config.model, api_key=SecretStr(api_key), base_url=base_url, drop_params=True, max_output_tokens=config.max_output_tokens)

    if config.condenser_mode == "full_history":
        inner = NoOpCondenser()
    elif config.condenser_mode in ("sliding_mask", "batched_mask"):
        is_sl = config.condenser_mode == "sliding_mask"
        mask_condenser = ObservationMaskingCondenser(
            mode="sliding" if is_sl else "batched",
            recent_window=config.masking.recent_window, keep_first=config.masking.keep_first,
            min_mask_chars=config.masking.min_mask_chars,
            batch_k=1 if is_sl else config.masking.batch_k,
            char_threshold=1 if is_sl else config.masking.char_threshold,
            enable_retrieve_tool=config.masking.enable_retrieve_tool,
        )
        mask_condenser.attach_store(store)
        inner = mask_condenser
    else:
        raise ValueError(f"Unsupported mode: {config.condenser_mode}")

    tracing = TracingCondenser(inner=inner)
    tracing.attach_tracker(tracker)

    tools = [Tool(name=t.name, params={"ctx_id": ctx_id}) for t in (QueryLogsTool, QueryMetricsTool, GetTracesTool, ReadConfigTool, ApplyConfigPatchTool, UpdateRateLimitTool)]
    if mask_condenser is not None and config.masking.enable_retrieve_tool:
        tools.append(Tool(name=RetrieveObservationTool.name, params={"store_id": store_id}))

    error_msg: str | None = None
    events_count = 0
    pairing_ok = True
    try:
        agent = Agent(llm=llm, tools=tools, condenser=tracing)
        conv = Conversation(agent=agent, workspace=str(workdir), max_iteration_per_run=config.max_iterations)
        services = ", ".join(task["initial_configs"].keys())
        conv.send_message(
            f"Incident `{task['id']}` (AIOpsLab class: `{task['aiopslab_class']}`)\n"
            f"Symptom: {task['symptom']}\nServices: {services}\n\n"
            "Instructions:\n"
            "1. Call `query_service_logs`, `query_metrics`, `get_trace_spans`, and `read_service_config` ONE AT A TIME for the affected service to gather full evidence.\n"
            "2. Apply the remediation via `apply_service_config_patch` or `update_rate_limit_policy`.\n"
            "3. Call `read_service_config` again to confirm, then reply with a concise summary."
        )
        conv.run()
        events_count = len(list(conv.state.events))
        try: verify_tool_call_pairing(conv.state.view.events)
        except ValueError: pairing_ok = False
    except Exception as exc:
        error_msg = f"{type(exc).__name__}: {exc}"

    resolved = state.is_resolved()
    ledger_entries = len(json.loads(ledger_path.read_text(encoding="utf-8"))) if ledger_path.exists() else 0
    tmp_ctx.cleanup()

    usage = llm.metrics.accumulated_token_usage
    tu = getattr(llm.metrics, "token_usages", [])
    cr_tokens: int | str = "未返回" if (not tu or usage.cache_read_tokens is None) else int(usage.cache_read_tokens)
    cr_ratio: float | str = "未返回" if isinstance(cr_tokens, str) else (round(cr_tokens / usage.prompt_tokens, 4) if usage.prompt_tokens else 0.0)
    ps = tracker.summary()
    commits = mask_condenser.batch_commit_count if mask_condenser else ps["condensation_events"]
    return AIOpsRunResult(
        task_id=task["id"], aiopslab_class=task["aiopslab_class"], condenser_mode=config.condenser_mode,
        model=config.model, resolved=(resolved and error_msg is None), events_count=events_count,
        llm_calls=len(tu), prompt_tokens=int(usage.prompt_tokens or 0), completion_tokens=int(usage.completion_tokens or 0),
        cache_read_tokens=cr_tokens, cache_read_ratio=cr_ratio, local_mean_lcp_ratio=float(ps["mean_lcp_ratio"]),
        local_prefix_breaks=int(ps["prefix_break_count"]), condensation_or_batch_commits=commits,
        offloaded_events=len(store) if mask_condenser else 0, retrieve_calls=store.retrieve_calls if mask_condenser else 0,
        ledger_entries=ledger_entries, tool_call_pairing_ok=pairing_ok,
        elapsed_sec=round(time.perf_counter() - t0, 2), error=error_msg,
    )


def run_aiops_fault_injection(tasks: list[dict[str, Any]]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    scenarios = ("normal_commit", "post_write_pre_ack_crash", "pending_crash_before_commit_mark", "post_commit_external_drift")
    with tempfile.TemporaryDirectory(prefix="aiops_fi_") as tmp:
        tmp_p = Path(tmp)
        for task, act in (
            (tasks[0], ConfigPatchAction(service="user-service", key="target_port", value=8080)),
            (tasks[4], RateLimitAction(service="api-gateway", tenant="bot-cluster-7", rps_limit=20, burst=40)),
        ):
            tool_name = task["expected_tool"]
            for sc in scenarios:
                for mode in ("blind_retry", "receipt_only", "receipt_and_verify"):
                    st = AIOpsClusterState(task)
                    ledger = ActionReceiptLedger(tmp_p / f"{tool_name}_{sc}_{mode}.json")
                    if sc == "normal_commit":
                        ex = make_reliable_aiops_executor(st, ledger, mode)
                        obs = ex(act, action_key="k1")
                        outcome, retry_err = ("COMMITTED_OK" if (not obs.is_error and st.is_resolved()) else "ERROR"), bool(obs.is_error)
                    elif sc == "post_write_pre_ack_crash":
                        ex = make_reliable_aiops_executor(st, ledger, mode, FaultInjector(crash_after_write_before_ack_once=True))
                        try: ex(act, action_key="k2")
                        except SimulatedPreAckCrashError: pass
                        obs2 = ex(act, action_key="k2")
                        outcome, retry_err = ("DUP_WRITE" if ex.underlying_exec_count > 1 else "SAFE_REUSED"), bool(obs2.is_error)
                    elif sc == "pending_crash_before_commit_mark":
                        ex = make_reliable_aiops_executor(st, ledger, mode, FaultInjector(crash_after_write_before_ack_once=True, crash_before_commit_mark=True))
                        try: ex(act, action_key="k3")
                        except SimulatedPreAckCrashError: pass
                        obs2 = ex(act, action_key="k3")
                        outcome, retry_err = ("DUP_WRITE" if ex.underlying_exec_count > 1 else "RECONCILED_CLEAN"), bool(obs2.is_error)
                    else:
                        ex = make_reliable_aiops_executor(st, ledger, mode)
                        ex(act, action_key="k4")
                        st.tamper_service(task["service"], copy.deepcopy(task["initial_configs"][task["service"]]))
                        obs2 = ex(act, action_key="k4")
                        retry_err = bool(obs2.is_error)
                        if mode == "receipt_only" and not retry_err: outcome = "FALSE_SUCCESS"
                        elif mode == "receipt_and_verify" and retry_err and "DRIFT_DETECTED" in obs2.text: outcome = "DRIFT_BLOCKED"
                        elif mode == "blind_retry" and not retry_err: outcome = "SILENT_REAPPLY"
                        else: outcome = "OTHER"
                    rows.append({
                        "tool": tool_name, "scenario": sc, "mode": mode, "underlying_execs": ex.underlying_exec_count,
                        "retry_is_error": retry_err, "drift_blocked": ex.drift_blocked_count,
                        "state_resolved": st.is_resolved(), "outcome": outcome,
                    })
    return rows
