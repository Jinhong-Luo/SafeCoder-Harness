"""Mix-ECom 售后 A_10 参考动作回放。仅在隔离的本地模拟账本执行。"""

from __future__ import annotations

import hashlib
import json
import re
from collections import Counter
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import NamedTuple

from safecoder_harness.config import RecoveryMode
from safecoder_harness.tools import ActionReceiptLedger, FaultInjector, SimulatedPreAckCrashError
from safecoder_harness.tools.reliable_tool import ReliableToolExecutor

SHA256 = "c81012739cdb7bfab5a329179a887b6ac7732e134ca54b2dc9df865b75870fc3"
INTERCEPT = "modify_logistics_state"
CANCEL = "modify_order_state"
MODES = ("blind_retry", "receipt_only", "receipt_and_verify")
SCENARIOS = ("normal", "pending_intercept", "pending_cancel", "lost_ack_intercept",
             "lost_ack_cancel", "drift_intercept", "drift_cancel")


class Action(NamedTuple):
    tool: str
    entity: str
    target: str

    def as_step(self) -> dict:
        key = "logistics_id" if self.tool == INTERCEPT else "order_id"
        return {"tool": self.tool, "args": {key: self.entity, "new_state": self.target}}


@dataclass(frozen=True)
class Plan:
    task_id: str
    order_id: str
    logistics_id: str
    write: bool

    @property
    def actions(self) -> tuple[Action, ...]:
        if not self.write:
            return ()
        return (Action(INTERCEPT, self.logistics_id, "拦截"), Action(CANCEL, self.order_id, "已取消"))

    def as_record(self) -> dict:
        return {
            "schema": "mix-ecom.intercept.v1", "task_id": self.task_id,
            "order_id": self.order_id, "logistics_id": self.logistics_id,
            "steps": [a.as_step() for a in self.actions],
        }


def _reference(row: dict) -> Plan:
    db = row["database"]
    calls = [json.loads(s) for s in re.findall(r"<Action_input>(.*?)</Action_input>", row["trajectory"], re.S)]
    steps = [{"tool": o["Tool name"], "args": o["Args"]} for o in calls
             if o["Tool name"].startswith("modify_")]
    plan = Plan(row["task_id"], db["order_id"], db["logistics_id"], bool(steps))
    order = row["database_gt"]["order_info"]
    parcel = row["database_gt"]["logistics_info"]
    target = ("已取消", "拦截") if plan.write else ("", "在途")
    if (steps != plan.as_record()["steps"]
            or order["order_id"] != plan.order_id or parcel["order_id"] != plan.order_id
            or parcel["logistics_id"] != plan.logistics_id
            or (order["order_state"], parcel["logistics_state"]) != target):
        raise ValueError("参考轨迹、实体与目标状态不符")
    return plan


def _unique_fields(pairs: list[tuple]) -> dict:
    fields = dict(pairs)
    if len(fields) != len(pairs):
        raise ValueError("交接记录内有重复字段")
    return fields


def validate_handoff(plans: list[Plan], path: Path) -> None:
    """交接文件只接受完整的 A_10 参考计划，逐条验证后才启动首个沙箱。"""
    remaining = {p.task_id: p.as_record() for p in plans}
    for line in path.read_text(encoding="utf-8").splitlines():
        row = json.loads(line, object_pairs_hook=_unique_fields)
        if not isinstance(row, dict) or not isinstance(row.get("task_id"), str):
            raise ValueError("交接记录缺少合法题号")
        if remaining.pop(row["task_id"], None) != row:
            raise ValueError("交接记录重复、越界，或动作与参考不符")
    if remaining:
        raise ValueError("交接记录缺题")


def load_plans(path: Path, handoff: Path | None = None) -> list[Plan]:
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != SHA256:
        raise ValueError("请使用固定版本的 Mix-ECom eval_gt_a.json 原始字节")
    rows = [json.loads(line) for line in raw.splitlines()]
    plans = [_reference(row) for row in rows if row["question_type"][0] == "A_10"]
    if (len(rows), len(plans), len({p.task_id for p in plans}), sum(p.write for p in plans)) != (91, 16, 16, 13):
        raise ValueError("公开样本分母异常")
    if handoff is not None:
        validate_handoff(plans, handoff)
    return plans


class Observation(NamedTuple):
    text: str
    error: bool


class Sandbox:
    """一个沙箱只处理一对订单与包裹。每笔工具调用都模拟产生一次独立副作用。"""

    def __init__(self, root: Path, plan: Plan):
        self.path = root / "effects.jsonl"
        self.plan = plan

    def history(self) -> list[dict]:
        if not self.path.exists():
            return []
        return [json.loads(line) for line in self.path.read_text(encoding="utf-8").splitlines()]

    def apply(self, action: Action, *, external: bool = False) -> Observation:
        if action not in self.plan.actions:
            raise ValueError("动作超出本单范围")
        value = action.target
        if external:
            value = "已签收" if action.tool == INTERCEPT else "人工复核"
        event = {"tool": action.tool, "value": value, "external": external}
        with self.path.open("a", encoding="utf-8") as out:
            out.write(json.dumps(event) + "\n")
        return Observation(value, False)

    def state(self, tool: str) -> tuple[int, str]:
        # 分开核验两个实体。正常取消订单不会使此前的物流回执失效。
        values = [e["value"] for e in self.history() if e["tool"] == tool]
        initial = "在途" if tool == INTERCEPT else ""
        return len(values), values[-1] if values else initial

    def is_mutating(self, action: Action) -> bool:
        return True

    def target_descriptor(self, action: Action) -> str:
        return action.entity

    def command_name(self, action: Action) -> str:
        return action.tool

    def compute_action_key(self, action: Action, explicit_key: str | None = None) -> str:
        key = [self.plan.task_id, self.plan.order_id, self.plan.logistics_id, action]
        return hashlib.sha256(json.dumps(key).encode()).hexdigest()

    def read_state_hash(self, action: Action) -> str:
        return hashlib.sha256(json.dumps(self.state(action.tool)).encode()).hexdigest()

    def predict_expected_hash(self, action: Action) -> str:
        revision, _ = self.state(action.tool)
        return hashlib.sha256(json.dumps((revision + 1, action.target)).encode()).hexdigest()


def _attempt(root: Path, plan: Plan, mode: RecoveryMode, fault: str) -> bool:
    # 每次恢复都从磁盘重读回执与业务状态，按原流程重试。
    store = Sandbox(root, plan)
    injector = FaultInjector()
    execute = ReliableToolExecutor(
        inner=store.apply, state_probe=store, ledger=ActionReceiptLedger(root / "ledger.json"),
        mode=mode, fault_injector=injector,
        make_obs=lambda action, text, error: Observation(text, error),
        extract_text=lambda obs: obs.text, is_error_obs=lambda obs: obs.error,
    )
    for action in plan.actions:
        if fault.endswith("_intercept" if action.tool == INTERCEPT else "_cancel"):
            injector.crash_after_write_before_ack_once = True
            injector.crash_before_commit_mark = fault.startswith("pending_")
        if execute(action).error:
            return False
    return True


def trial(plan: Plan, mode: RecoveryMode, scenario: str) -> dict:
    if mode not in MODES or scenario not in (SCENARIOS if plan.write else ("no_write",)):
        raise ValueError("无效模式或故障场景")
    drift = scenario.startswith("drift_")
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        store = Sandbox(root, plan)
        try:
            ok = _attempt(root, plan, mode, scenario)
            if scenario not in ("normal", "no_write"):
                raise RuntimeError("故障注入未触发")
        except SimulatedPreAckCrashError:
            if drift:
                store.apply(plan.actions[0 if scenario == "drift_intercept" else 1], external=True)
            ok = _attempt(root, plan, mode, "")
        events = store.history()
        writes = [e["tool"] for e in events if not e["external"]]
        final = (store.state(INTERCEPT)[1], store.state(CANCEL)[1])
        expected = ("拦截", "已取消") if plan.write else ("在途", "")
        exact = writes == [a.tool for a in plan.actions]
        after_drift = sum(len(events) - i - 1 for i, e in enumerate(events) if e["external"])
        return {
            "trials": 1,
            "writes": len(writes),
            "duplicate_writes": len(writes) - len(set(writes)),
            "writes_after_drift": after_drift,
            "false_success": int(ok and final != expected),
            "false_block": int(not drift and not ok),
            "drift_trials": int(drift),
            "drift_blocked": int(drift and not ok and after_drift == 0),
            "completion_trials": int(plan.write and not drift),
            "completed_once": int(plan.write and not drift and ok and exact and final == expected),
            "no_write_trials": int(not plan.write),
            "no_write_ok": int(not plan.write and ok and exact and final == expected),
        }


def report(plans: list[Plan]) -> dict:
    modes = {}
    for mode in MODES:
        total = Counter()
        cases = {}
        for plan in plans:
            for scenario in SCENARIOS if plan.write else ("no_write",):
                result = trial(plan, mode, scenario)
                total.update(result)
                cases.setdefault(scenario, Counter()).update(result)
        modes[mode] = {"total": total, "scenarios": cases}
    return {
        "scope": "Mix-ECom A_10 offline reference replay", "sha256": SHA256,
        "tasks": len(plans), "write_tasks": sum(p.write for p in plans), "modes": modes,
    }
