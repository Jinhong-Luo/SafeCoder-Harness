"""在冻结的 τ-Bench 零售对话上离线回放 SafeCoder 上下文，不执行任何业务工具。"""

from __future__ import annotations

import hashlib
import json
from collections import Counter
from pathlib import Path

from openhands.sdk.context.view import View
from openhands.sdk.event.llm_convertible import ActionEvent, MessageEvent, ObservationEvent
from openhands.sdk.llm import Message, MessageToolCall, TextContent, content_to_str
from openhands.sdk.tool import Observation

from safecoder_harness.condensers import (
    MaskedObservation, ObservationMaskingCondenser, verify_tool_call_pairing,
)
from safecoder_harness.telemetry import PrefixTracker

MODES = ("full_history", "sliding_mask", "batched_mask")
MASK = dict(keep_first=2, recent_window=1, min_mask_chars=500, batch_k=3, char_threshold=14000)


class RetailObservation(Observation):
    """原工具的文本回包。"""


def _check(ok: bool, reason: str) -> None:
    if not ok:
        raise ValueError(reason)


def _pairs(events) -> int:
    """除原校验器外，拒绝重复 ID、先回后调、错绑动作或错工具。"""
    pending, seen = {}, set()
    for event in events:
        if isinstance(event, ActionEvent):
            key = event.tool_call_id
            _check(key and key not in seen, "工具调用 ID 为空或重复")
            seen.add(key)
            pending[key] = (event.id, event.tool_name)
        elif isinstance(event, ObservationEvent):
            _check(pending.pop(event.tool_call_id, None) == (event.action_id, event.tool_name),
                   "工具回包缺少匹配的调用")
    _check(not pending, "可见历史缺少工具回包")
    return verify_tool_call_pairing(events)["action_count"]


def project(messages: list) -> tuple[list, list[int], Counter]:
    """保存每次助手输出前的历史边界。只接受半双工文本零售轨迹。"""
    _check(isinstance(messages, list) and messages, "空轨迹")
    events, ends, pending, seen = [], [], {}, set()
    counts = Counter(calls=0, replies=0, tool_errors=0, initial_greetings=0)
    for i, msg in enumerate(messages):
        _check(isinstance(msg, dict), "消息格式错误")
        role = msg["role"]
        _check(role in ("assistant", "user", "tool") and not msg.get("is_audio"),
               "不支持该消息类型")
        calls = msg.get("tool_calls") or []
        _check(isinstance(calls, list), "调用列表格式错误")
        if (role == "user" and calls) or (role == "tool" and msg.get("requestor") == "user"):
            continue  # 用户模拟器私有工具与回包不属于助手视图。
        text = msg.get("content")
        _check(text is None or isinstance(text, str), "消息不是文本")
        if role == "tool":
            _check(msg.get("requestor", "assistant") == "assistant" and not calls,
                   "未知工具回包来源")
            action = pending.pop(msg["id"], None)
            _check(action is not None, "工具回包缺少匹配的调用")
            error = msg.get("error", False)
            _check(isinstance(error, bool), "回包错误标记异常")
            events.append(ObservationEvent(
                observation=RetailObservation.from_text(text=text or "", is_error=error),
                action_id=action.id, tool_name=action.tool_name, tool_call_id=action.tool_call_id,
            ))
            counts.update(replies=1, tool_errors=int(error))
            continue

        _check(not pending, "新对话轮次开始前仍有未配对的调用")
        if role == "assistant":
            if i == 0 and not calls:
                counts["initial_greetings"] += 1  # 平台固定问候保留在历史中。
            else:
                ends.append(len(events))
        content = [TextContent(text=text)] if text else []
        if not calls:
            events.append(MessageEvent(source="user" if role == "user" else "agent",
                                       llm_message=Message(role=role, content=content)))
        for j, call in enumerate(calls):
            key, name, args = call["id"], call["name"], call["arguments"]
            _check(isinstance(key, str) and key.strip() and key not in seen,
                   "工具调用 ID 为空或重复")
            _check(call.get("requestor", "assistant") == "assistant" and
                   isinstance(name, str) and name.strip() and isinstance(args, dict), "非法工具调用")
            seen.add(key)
            # 仅保留可见的助手文字。并行调用同属一个响应，文字只附在首个动作。
            action = ActionEvent(
                thought=content if j == 0 else [], action=None, tool_name=name, tool_call_id=key,
                llm_response_id=f"turn_{i}", tool_call=MessageToolCall(
                    id=key, name=name, origin="completion",
                    arguments=json.dumps(args, ensure_ascii=False, separators=(",", ":"), sort_keys=True),
                ),
            )
            events.append(action)
            pending[key] = action
            counts["calls"] += 1

    # 达到轮次上限时可能止于待执行的调用，不能为它伪造回复或下一次推理。
    counts.update(unanswered_at_end=len(pending), traces_with_unanswered=int(bool(pending)),
                  without_calls=int(not seen), without_views=int(not ends))
    if not pending:
        _pairs(events)
    return events, ends, counts


def _replay(events, ends, mode) -> Counter:
    tracker = PrefixTracker()
    condenser = None if mode == "full_history" else ObservationMaskingCondenser(
        mode=mode.removesuffix("_mask"), **MASK
    )
    verified = set()
    stats = Counter(paired_views=0, masked_views=0, masked_appearances=0)
    for end in ends:
        history = events[:end]
        view = View(events=history)
        if condenser is not None:
            view = condenser.condense(view)
        _pairs(view.events)
        stats["paired_views"] += 1
        masked = 0
        for before, after in zip(history, view.events, strict=True):
            if not isinstance(after, ObservationEvent) or not isinstance(after.observation, MaskedObservation):
                _check(before == after, "未遮蔽事件被改写")
                continue
            masked += 1
            key = after.observation.event_id
            _check(before.id == after.id == key and before.tool_call_id == after.tool_call_id,
                   "遮蔽后事件标识不一致")
            if key not in verified:
                record = condenser.store.get(key, count_metric=False)
                original = "".join(content_to_str(before.observation.to_llm_content))
                _check(record is not None and record.full_text == original and
                       record.tool_name == before.tool_name and record.tool_call_id == before.tool_call_id,
                       "遮蔽回包回读不一致")
                verified.add(key)
        stats.update(masked_views=int(masked > 0), masked_appearances=masked)
        tracker.record_view(view)

    if condenser is not None:
        _check(verified == condenser.committed_masked_ids and len(verified) == len(condenser.store),
               "遮蔽集合与回读集合不一致")
    stats.update(
        traces_masked=int(bool(verified)), unique_readbacks=len(verified),
        unique_masks=len(condenser.store) if condenser else 0,
        commits=condenser.batch_commit_count if condenser else 0,
        prompt_chars=sum(t.prompt_chars for t in tracker.turns),
        previous_chars=sum(t.prev_prompt_chars for t in tracker.turns),
        lcp_chars=sum(t.lcp_chars for t in tracker.turns),
        transitions=max(0, len(tracker.turns) - 1),
        prefix_breaks=sum(t.prefix_broken for t in tracker.turns),
    )
    return stats


def replay_directory(folder: Path, expected_count: int) -> dict:
    """核对输入并返回纯汇总。114 题时强制匹配 retail/base 的完整任务编号集合。"""
    files = sorted(folder.glob("*.json"))
    _check(expected_count > 0 and len(files) == expected_count, "轨迹数量与预期不符")
    if expected_count == 114:
        _check({path.stem for path in files} == {str(i) for i in range(114)}, "零售任务编号不全")
    totals, arms = Counter(), {mode: Counter() for mode in MODES}
    digest = hashlib.sha256()
    for path in files:
        raw = path.read_bytes()
        digest.update(hashlib.sha256(raw).digest())
        row = json.loads(raw)
        _check(row["task_id"] == path.stem, "文件名与任务编号不一致")
        events, ends, counts = project(row["messages"])
        totals.update(counts)
        for mode in MODES:
            arms[mode].update(_replay(events, ends, mode))

    baseline = arms["full_history"]["prompt_chars"]
    for stats in arms.values():
        prev = stats["previous_chars"]
        stats["weighted_lcp_ratio"] = round(stats["lcp_chars"] / prev, 6) if prev else None
        stats["char_reduction"] = round(1 - stats["prompt_chars"] / baseline, 6) if baseline else None
    return {"protocol": "tau2-retail-context-replay-v1", "input_sha256": digest.hexdigest(),
            "traces": len(files), "source": dict(totals), "masking": MASK, "modes": arms}
