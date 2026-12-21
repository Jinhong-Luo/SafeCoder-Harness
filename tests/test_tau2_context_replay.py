"""只测试离线投影和诊断，不加载仿真器、模型或真实轨迹。"""

import json

import pytest

from safecoder_harness.adapters.tau2_context import _pairs, _replay, project, replay_directory
from safecoder_harness.condensers import ObservationOffloadStore


def call(key):
    return {"name": "lookup", "id": key, "arguments": {"order": 123}, "requestor": "assistant"}


def sample(n=5):
    messages = [{"role": "assistant", "content": "Hello"}, {"role": "user", "content": "查订单"}]
    for i in range(n):
        messages.extend([
            {"role": "assistant", "tool_calls": [call(str(i))]},
            {"role": "tool", "id": str(i), "content": "私有回包" * 160, "error": i == 1},
        ])
    return messages + [{"role": "assistant", "content": "已查询"}]


def test_fixed_prefixes_and_retrieval(tmp_path):
    for k in ("0", "1"):
        row = {"task_id": k, "messages": sample(), "reward_info": {"expected": "保密标签"}}
        row["messages"][3]["content"] += "附加文字" * (int(k) * 120)
        (tmp_path / f"{k}.json").write_text(json.dumps(row))
    result = replay_directory(tmp_path, 2)
    assert result == replay_directory(tmp_path, 2)
    assert result["source"]["initial_greetings"] == 2
    assert result["source"]["calls"] == result["source"]["replies"] == 10
    assert result["source"]["tool_errors"] == 2
    full, slide, batch = result["modes"].values()
    assert all(s["paired_views"] == 12 and s["transitions"] == 10 for s in (full, slide, batch))
    assert full["weighted_lcp_ratio"] == 1 and full["prefix_breaks"] == 0
    assert slide["prefix_breaks"] == 8 and batch["prefix_breaks"] == 2
    assert slide["unique_readbacks"] == 8 and batch["unique_readbacks"] == 6
    assert all(s["unique_readbacks"] == s["unique_masks"] for s in (full, slide, batch))
    assert slide["prompt_chars"] < batch["prompt_chars"] < full["prompt_chars"]
    assert all(s["weighted_lcp_ratio"] == round(s["lcp_chars"] / s["previous_chars"], 6)
               for s in (slide, batch))
    for marker in ("保密标签", "私有回包", "lookup", "查订单"):
        assert marker not in json.dumps(result, ensure_ascii=False)


def test_parallel_calls_and_private_messages():
    data = sample(1)
    data[2].update(tool_calls=[call("0"), call("1")], content="查询两单", raw_data="不应可见")
    data.insert(3, {"role": "tool", "id": "1", "content": "第二单"})
    data[1:1] = [
        {"role": "user", "tool_calls": [{"id": "secret"}], "content": "不应可见"},
        {"role": "tool", "id": "secret", "requestor": "user", "content": "不应可见"},
    ]
    events, ends, counts = project(data)
    assert ends == [2, 6] and counts["calls"] == _pairs(events) == 2
    assert "不应可见" not in str(events)
    assert _replay(events, ends, "full_history")["paired_views"] == 2
    with pytest.raises(ValueError):
        _pairs([*events[:-2], events[-2].model_copy(update={"action_id": "wrong"}), events[-1]])


def test_terminal_cut_and_no_tools(tmp_path):
    cut = sample(2)[:-2]
    events, ends, counts = project(cut)
    assert counts["unanswered_at_end"] == counts["traces_with_unanswered"] == 1
    assert _replay(events, ends, "sliding_mask")["paired_views"] == 2
    row = {"task_id": "a", "messages": sample(0)}
    (tmp_path / "a.json").write_text(json.dumps(row))
    result = replay_directory(tmp_path, 1)
    assert result["source"]["without_calls"] == 1
    assert result["modes"]["full_history"]["weighted_lcp_ratio"] is None
    with pytest.raises(ValueError):
        replay_directory(tmp_path, 2)
    (tmp_path / "b.json").write_text(json.dumps(row))
    with pytest.raises(ValueError):
        replay_directory(tmp_path, 2)


@pytest.mark.parametrize("variant", ["duplicate", "blank", "orphan", "repeated_reply", "missing"])
def test_malformed_pair_rejected(variant):
    data = sample(2)
    if variant == "duplicate":
        data[4]["tool_calls"][0]["id"] = data[5]["id"] = "0"
    if variant == "blank":
        data[2]["tool_calls"][0]["id"] = data[3]["id"] = ""
    if variant == "orphan":
        data[3]["id"] = "unknown"
    if variant == "repeated_reply":
        data.insert(4, data[3])
    if variant == "missing":
        data.pop(3)
    with pytest.raises(ValueError):
        project(data)


def test_missing_readback_blocks_summary(monkeypatch):
    events, ends, _ = project(sample())
    monkeypatch.setattr(ObservationOffloadStore, "get", lambda *args, **kwargs: None)
    with pytest.raises(ValueError, match="回读"):
        _replay(events, ends, "sliding_mask")


def test_base_split_requires_exact_task_set(tmp_path):
    for i in range(1, 115):
        (tmp_path / f"{i}.json").touch()
    with pytest.raises(ValueError, match="编号"):
        replay_directory(tmp_path, 114)
