"""只使用内存消息与伪造的工具结果，不连接业务环境。"""

import json
import pytest

from safecoder_harness.condensers.adaptive_evidence import Evidence, review
from safecoder_harness.condensers.adaptive_masking import AdaptiveArchive, Policy, common

READ = Evidence("read")
TEXT = "row " * 900


def query(arc, t, n=15):
    def render(mask):
        old, fresh = "header", ""
        for j, v in enumerate(arc.items):
            piece = "x" * v.command_chars + mask.get(str(j), v.raw)
            if v.turn == t - 1:
                fresh += piece
            else:
                old += piece
        return old, fresh

    return arc.view(t, render, remaining=n)


def make(**kw):
    arc = AdaptiveArchive(Policy(**dict(dict(budget=65536, ratio=1, start=0, recent=1, batch=1), **kw)))
    query(arc, 1)
    return arc


def step(arc, t, output=TEXT, args=None, meta=READ, n=15):
    arc.add("table", args or {}, output, t, meta=meta)
    return query(arc, t + 1, n)


def test_boundary_and_restore():
    a = make()
    assert not step(a, 1)
    mask = step(a, 2)
    assert set(mask) == {"0"} and a.last.reason == "profitable"
    assert query(a, 3) == mask and len(a.store) == 1
    assert a.store.get(a.items[0].event).full_text == TEXT
    event = a.items[0].event
    assert a.read(dict(event_id=event, offset=3, max_chars=9)).split("\n", 1)[1] == TEXT[3:12]
    with pytest.raises(KeyError):
        make().read(dict(event_id=event))
    mask.clear()
    assert query(a, 3)
    assert common("abc", "abd") == 2


def test_cost_rejection_and_feedback():
    a = make()
    step(a, 1)
    assert not step(a, 2, n=1)
    assert a.last.reason == "cost_veto" and not len(a.store)
    assert step(a, 3, n=30)
    a.observe_usage(10000, 1000)
    assert a.penalty > 0
    with pytest.raises(ValueError):
        a.observe_usage(10, 11)


def test_wall_and_capacity():
    a = make(batch=3, barrier=900)
    step(a, 1)
    step(a, 2, args={"cmd": "x" * 1500})
    step(a, 3)
    assert not step(a, 4)
    assert a.last.blocked == 1
    mask = step(a, 5, n=50)
    assert "0" not in mask and "1" in mask
    b = make(budget=6000, reserve=200, threshold=9000, batch=10)
    step(b, 1)
    assert step(b, 2, n=1) and b.last.reason == "capacity"
    c = make(budget=4000, reserve=500)
    assert not step(c, 1, meta=Evidence("write"))
    assert c.last.infeasible and not len(c.store)


def test_skip_early_result():
    a = make(batch=2, barrier=20000)
    step(a, 1)
    step(a, 2, args={"cmd": "x" * 12000})
    mask = step(a, 3, n=8)
    assert set(mask) == {"1"} and len(a.last.options) == 2


def test_protected_version():
    a = make()
    step(a, 1, meta=Evidence("write", "id1", "v3"))
    step(a, 2, meta=Evidence("read", "id1"))
    assert not step(a, 3, meta=Evidence("verify", "id1", "v1", True))
    mask = step(a, 4, meta=Evidence("verify", "id1", "v3", True), n=60)
    assert set(mask) == {"1"} and not a.pending


@pytest.mark.parametrize(
    "value", ["evidence_id=991", "conflict", "refund", "do not change", "SKU", "[truncated]"]
)
def test_pin_content(value):
    assert not review("table", {}, TEXT + value, READ).digest


def test_entry_protects_writes_and_unknown():
    a = make(mode="entry", entry=2000)
    assert not step(a, 1, meta=Evidence("unknown"))
    assert not step(a, 2, meta=Evidence("write"))
    assert set(step(a, 3)) == {"2"}
    assert set(step(a, 4, "ok")) == {"2"}
    assert not review("retrieve_observation", {}, TEXT, READ).digest


def test_structured():
    tab = dict(columns=["value"], rows=[[2], [None], [900], [-1]], truncated=True)
    value = json.loads(review("sql", {}, json.dumps(tab), READ).digest)
    assert value["stats"][0]["min_medianLower_max"] == [-1, 2, 900]
    assert value["truncated"] and value["returned"] == 4
    obj = dict(key="ABC-111", fields=dict(status="open", links=["ABC-201"], description="x" * 400))
    compact = json.loads(review("query", {}, json.dumps([obj]), READ).digest)
    assert compact["keys_in_row_order"] == ["ABC-111"]
    assert dict(zip(compact["columns"], compact["rows"][0])) == obj["fields"]
    assert not review("query", {}, "{bad", READ).digest


def test_shell_allowlist():
    def allowed(cmd):
        return bool(review("Bash", {"code": cmd}, "exit=0\n" + TEXT, Evidence(), p0=True).digest)

    assert allowed("head -n 5 input.csv")
    assert not allowed("cat input.csv > output.csv")
    assert not allowed("cat README.md")
    assert not allowed('python3 -c "print($(ls))"')
    assert not allowed('python3 -c "print(123)" > log')
    assert not allowed('python -c \'open("x","w")\'')
    assert not allowed("python -c 'print(1)' && ls")
    sql = 'import sqlite3; db=sqlite3.connect("/input.sqlite"); print(db.execute("select 1").fetchall())'
    assert allowed("python -c '" + sql + "'")
    assert not allowed("python -c '" + sql.replace("select 1", "delete from data") + "'")
    assert not allowed("python -c '" + sql + "; import os'")
    assert not review("Bash", {"code": "cat x"}, "exit=1\n" + TEXT, Evidence(), p0=True).digest


def test_entity_failure_word_not_a_failed_read():
    payload = [
        {"key": "CASE-2", "fields": {"description": "error " + TEXT, "link": "CASE-7", "state": "open"}}
    ]
    raw = json.dumps(payload, indent=4)
    verdict = review(
        "commerce_cli", {"command": "jira issue list --raw"}, "exit=0\n" + raw, Evidence(), p0=True
    )
    assert verdict.reason == "entities"
    data = json.loads(verdict.digest.split("\n", 1)[1])
    assert dict(zip(data["columns"], data["rows"][0])) == payload[0]["fields"]
    assert not review(
        "commerce_cli", {"command": "jira issue edit"}, "exit=0\n" + raw, Evidence(), p0=True
    ).digest


def test_capacity_failure_never_commits_an_inadequate_candidate():
    arc = make(budget=3100, reserve=100)
    step(arc, 1)
    assert not step(arc, 2)
    assert arc.last.reason == "insufficient" and arc.last.infeasible and not len(arc.store)


def test_combined_and_feedback():
    a = make(mode="combined", entry=5000)
    a.observe_usage(2100, 0)
    assert a.ratio == 1.25
    with pytest.raises(ValueError):
        a.observe_usage(2100, 0)
    assert step(a, 1, TEXT * 2) and a.last.reason == "entry"
    step(a, 2)
    assert set(step(a, 3)) == {"0", "1"} and a.last.reason == "profitable"
    with pytest.raises(ValueError):
        query(a, 6)


def test_small_context_and_ablation():
    a = make(start=0.5)
    step(a, 1)
    assert not step(a, 2) and a.last.reason == "low_pressure"
    b = make(cost_gate=False)
    step(b, 1)
    assert step(b, 2, n=1) and b.last.reason == "ungated"
    assert not review("table", {}, TEXT, Evidence("read", pin=True)).digest
    with pytest.raises(ValueError):
        Policy(128)
