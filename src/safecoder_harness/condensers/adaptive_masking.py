"""单会话历史视图。只读候选渲染，选择后才归档；原始事件、调用 ID 和签名不变。"""

from __future__ import annotations

import hashlib
import math
from dataclasses import dataclass
from typing import Callable, Literal

from .adaptive_evidence import Evidence, Review, dump, review
from .observation_masking import ObservationOffloadStore

# 渲染器返回旧消息（含固定前缀）与本轮新增消息的紧凑序列化。
Render = Callable[[dict[str, str]], tuple[str, str]]


@dataclass(frozen=True)
class Policy:
    budget: int
    mode: Literal["adaptive", "entry", "combined"] = "adaptive"
    recent: int = 2
    minimum: int = 1200
    batch: int = 3
    threshold: int = 14000
    entry: int = 8000
    barrier: int = 4096
    reserve: int = 2048
    ratio: float = 3.5
    alpha: float = 1.5
    cached_price: float = 0.03
    input_price: float = 0.30
    start: float = 0.50
    p0: bool = False
    cost_gate: bool = True

    def __post_init__(self):
        if (
            self.mode not in ("adaptive", "entry", "combined")
            or not 0 <= self.reserve < self.budget
        ):
            raise ValueError("预算或模式无效")
        if (
            min(
                self.recent,
                self.minimum,
                self.batch,
                self.threshold,
                self.entry,
                self.barrier,
            )
            < 1
        ):
            raise ValueError("阈值必须为正")
        if not (
            0 <= self.start <= 1
            and 0 < self.ratio < math.inf
            and 1 <= self.alpha < math.inf
            and 0 <= self.cached_price <= self.input_price < math.inf
        ):
            raise ValueError("价格或校准参数无效")


@dataclass(frozen=True)
class Item:
    turn: int
    tool: str
    raw: str
    command_chars: int
    meta: Evidence
    verdict: Review
    event: str
    replacement: str


@dataclass(frozen=True)
class Option:
    ids: tuple[int, ...]
    saved: int
    tail: int
    removed: int
    risk: int
    after: int
    gain: float  # 美元/百万的单价乘 Token 数，除以一百万才是美元


@dataclass(frozen=True)
class Decision:
    reason: str
    before: int
    after: int
    blocked: int
    remaining: int
    options: tuple[Option, ...]
    choice: Option | None
    infeasible: bool


def common(x: str, y: str) -> int:
    lo, hi = 0, min(len(x), len(y))
    while lo < hi:
        m = (lo + hi + 1) // 2
        if x[:m] == y[:m]:
            lo = m
        else:
            hi = m - 1
    return lo


class AdaptiveArchive:
    """与 pair_worker.Archive 相同的位置键。每会话独享归档库，调用者提供真实序列化。"""

    def __init__(self, policy: Policy, *, reviewer=review, store=None):
        self.policy = policy
        self.reviewer = reviewer
        self.store = ObservationOffloadStore() if store is None else store
        self.items: list[Item] = []
        self.pending: dict[str, str] = {}
        self._mask: dict[str, str] = {}
        self.last_turn = 0
        self.last: Decision | None = None
        self.penalty = 0.0
        self.ratio = policy.ratio
        self._last_chars = 0
        self._observed = 0

    def add(
        self,
        name: str,
        args: dict,
        output: str,
        turn: int,
        *,
        meta: Evidence = Evidence(),
    ) -> None:
        if turn != self.last_turn or turn < 1:
            raise ValueError("观察乱序")
        if meta.effect == "write" and meta.entity:
            self.pending[meta.entity] = meta.version
        if (
            meta.effect == "verify"
            and meta.verified
            and meta.entity
            and meta.version
            and self.pending.get(meta.entity) == meta.version
        ):
            del self.pending[meta.entity]
        verdict = self.reviewer(name, args, output, meta, p0=self.policy.p0)
        event = hashlib.sha256(f"call_{len(self.items)}".encode()).hexdigest()[:32]
        short = (
            f"[Masked observation | event_id={event} | tool={name} | orig_chars={len(output)} | "
            f"retrieve_observation(event_id='{event}')]\n" + verdict.digest
        )
        self.items.append(
            Item(turn, name, output, len(dump(args)), meta, verdict, event, short)
        )

    def observe_usage(self, inp: int, hit: int) -> None:
        """可选。只能在该请求返回后记录自己的实测反馈，固定回放不传别的策略的 usage。"""
        if not self.last or not 0 <= hit <= inp or not inp:
            raise ValueError("用量无效")
        if self._observed == self.last_turn:
            raise ValueError("同一轮用量重复")
        self._observed = self.last_turn
        if self._last_chars and inp >= 2048:
            # 上轮实际输入更新下一轮长度尺度，避免用当前或未来的用量做决定。
            measured = min(6.0, max(1.5, self._last_chars / inp))
            self.ratio = (self.ratio + measured) / 2
        if self.last.choice and self.last.reason != "entry":
            self.penalty = 0.5 * self.penalty + 0.5 * max(0, 1 - hit / inp - 0.25)

    def read(self, args: dict) -> str:
        """按当前会话 event_id 分页，回读只访问归档内容。"""
        from .observation_masking import RetrieveObservationAction

        req = RetrieveObservationAction(**args)
        record = self.store.get(req.event_id)
        if record is None:
            raise KeyError("当前会话无此观察")
        chunk = record.full_text[req.offset : req.offset + req.max_chars]
        return (
            f"[Retrieved observation event_id={record.event_id} tool={record.tool_name} "
            f"chars={req.offset}:{req.offset + len(chunk)}/{record.char_count}]\n"
            + chunk
        )

    def _eligible(self, j: int) -> bool:
        item = self.items[j]
        return (
            str(j) not in self._mask
            and bool(item.verdict.digest)
            and item.meta.entity not in self.pending
            and len(item.raw) >= self.policy.minimum
            and len(item.replacement) < len(item.raw)
        )

    def view(self, turn: int, render: Render, *, remaining: int) -> dict[str, str]:
        """先 add 前一轮的所有结果，再生成一次新视图。同轮重试不重复决策。"""
        if turn == self.last_turn and self.last:
            return self._mask.copy()
        if (
            turn != self.last_turn + 1
            or remaining < 1
            or self.items
            and self.items[-1].turn >= turn
        ):
            raise ValueError("请求顺序或剩余步数无效")
        p = self.policy
        old, fresh = render(self._mask.copy())

        def size(n):
            return math.ceil(n / self.ratio)

        before = size(len(old) + len(fresh))
        target = p.budget - p.reserve
        eligible = [j for j in range(len(self.items)) if self._eligible(j)]
        blocked = 0
        options = []
        chosen = None
        reason = "keep"
        incoming = tuple(
            j
            for j in eligible
            if self.items[j].turn == turn - 1 and len(self.items[j].raw) >= p.entry
        )
        entry = p.mode == "entry" or (p.mode == "combined" and bool(incoming))
        if entry:
            groups = [incoming] if incoming else []
        else:
            # 已发送的长命令形成分界。刚追加的命令尚无缓存，不计入旧后缀。
            wall = max(
                (
                    j
                    for j, v in enumerate(self.items)
                    if v.turn < turn - 1 and v.command_chars >= p.barrier
                ),
                default=-1,
            )
            candidates = [
                j
                for j in eligible
                if j < len(self.items) - p.recent and self.items[j].turn < turn - 1
            ]
            blocked = sum(j < wall for j in candidates)
            ids = tuple(j for j in candidates if j >= wall)
            pressure = before > target
            ready = (
                len(ids) >= p.batch
                or sum(len(self.items[j].raw) for j in ids) >= p.threshold
                or any(len(self.items[j].raw) >= p.entry for j in ids)
            )
            if pressure or (ready and before + p.reserve >= p.start * p.budget):
                # 越靠后的起点越先比较。同一起点之后合并所有合格回包，只算一次前缀损失。
                # 限制每次视图试渲染次数，同时保留最近一条及整批候选。
                starts = (
                    sorted(
                        {round(k * (len(ids) - 1) / 15) for k in range(16)},
                        reverse=True,
                    )
                    if ids
                    else []
                )
                groups = [ids[k:] for k in starts]
            else:
                groups = []
                reason = "low_pressure" if ready else "waiting"
        for group in groups:
            trial = {**self._mask, **{str(j): self.items[j].replacement for j in group}}
            past, new = render(trial)
            if (entry and past != old) or (not entry and new != fresh):
                raise ValueError("改写越过允许的消息范围")
            after = size(len(past) + len(new))
            saved = before - after
            if saved <= 0:
                continue
            lcp = common(old, past)
            tail = len(past) - lcp
            removed = len(old) - lcp
            # 服务真实损失未知。用保留后缀、首改跨度的四分之一及可选历史反馈估计风险。
            risk = (
                size(max(tail, 0.25 * removed, self.penalty * len(old)))
                if removed
                else 0
            )
            gain = (
                remaining * p.cached_price * saved
                - p.alpha * (p.input_price - p.cached_price) * risk
            )
            options.append(Option(group, saved, tail, removed, risk, after, gain))
        if options:
            if entry:
                chosen, reason = options[0], "entry"
            elif before > target:
                fits = [v for v in options if v.after <= target]
                # 无批次能放下时不破坏历史，交给上层报告容量失败。
                chosen = min(fits, key=lambda v: (v.removed, v.saved)) if fits else None
                reason = "capacity" if fits else "insufficient"
            elif not p.cost_gate:
                chosen, reason = options[-1], "ungated"
            else:
                best = max(options, key=lambda v: v.gain)
                if best.gain > 0:
                    chosen, reason = best, "profitable"
                else:
                    reason = "cost_veto"
        if chosen:
            for j in chosen.ids:
                v = self.items[j]
                self.store.put(
                    event_id=v.event,
                    tool_name=v.tool,
                    tool_call_id=f"call_{j}",
                    full_text=v.raw,
                )
                self._mask[str(j)] = v.replacement
        after = chosen.after if chosen else before
        self.last = Decision(
            reason,
            before,
            after,
            blocked,
            remaining,
            tuple(options),
            chosen,
            after > target,
        )
        self._last_chars = len("".join(render(self._mask.copy())))
        self.last_turn = turn
        return self._mask.copy()
