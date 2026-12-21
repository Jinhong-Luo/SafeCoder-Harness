"""全量顺序、断点保护和动作回包绑定。"""
import sys
from collections import Counter
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
import run_sop_full as run


def test_balanced_and_repeat_entities():
    groups = {d: [dict(domain=d, index=i, case_id="same") for i in range(n)]
              for d, n in zip(run.KEYS, [90, 168, 30])}
    plan = list(run.schedule(groups))
    assert plan == list(run.schedule(groups))
    assert len(set(run.key(c, a) for c, arms in plan for a in arms)) == 864
    for d, cases in groups.items():
        for i in range(3):
            assert Counter(a[i] for c, a in plan if c["domain"] == d) == {
                arm: len(cases)//3 for arm in run.ARMS}


def test_skip_unknown_and_scored_out_of_order(tmp_path):
    case = dict(domain="a", index=1)
    for arm in run.ARMS[::2]:
        out = tmp_path / run.key(case, arm)
        out.mkdir()
    run.save(out / "result.json", {"resolved": False})
    assert list(run.pending([(case, run.ARMS)], tmp_path, 3)) == [(case, [run.ARMS[1]])]


def test_strict_pairing():
    a = dict(kind="action", id="1", name="t", call="b")
    b = dict(kind="observation", action_id="1", name="t", call="b")
    assert run.paired([a, b])
    for bad in ([a], [b,a], [a,b,a,b], [a,dict(b,name="q")], [a,dict(b,action_id="3")]):
        assert not run.paired(bad)


def test_transport_requires_evidence(tmp_path):
    from recover_sop_transport import eligible
    for name, data in {
        "result": dict(llm_calls=0, codes=["LLMRateLimitError"], exception="ConversationRunError"),
        "usage": [], "calls": [], "state": dict(audit_log=[], decisions={}, violations=[]),
        "events": [dict(kind="SystemPromptEvent", source="agent"),
                   dict(kind="MessageEvent", source="user"),
                   dict(kind="ConversationErrorEvent", source="environment")]
    }.items():
        run.save(tmp_path/(name+".json"), data)
    assert not eligible(tmp_path)
    (tmp_path/"requests").mkdir()
    run.save(tmp_path/"requests"/"one.json", dict(error="rate"))
    assert eligible(tmp_path)
    run.save(tmp_path/"usage.json", [dict(prompt=31)])
    assert not eligible(tmp_path)
    run.save(tmp_path/"usage.json", [])
    run.save(tmp_path/"calls.json", [dict(kind="action")])
    assert not eligible(tmp_path)
    run.save(tmp_path/"calls.json", [])
    run.save(tmp_path/"requests"/"two.json", dict(response={}))
    assert not eligible(tmp_path)


def test_no_duplicate_plan_from_content(tmp_path):
    case = dict(domain="test", index=7, expected_decision="approve")
    assert run.key(case, run.ARMS[0]) == run.key(dict(case, expected_decision="reject"), run.ARMS[0])


def test_freeze_does_not_add_unlabelled_rows(tmp_path):
    import freeze_sop_public as ds
    a = tmp_path/"data"
    a.mkdir()
    run.save(tmp_path/"meta.json", dict(sha=ds.REV, siblings=[
        {"rfilename": f"data/test/test_set_{label}.csv"} for label in ("with_outputs","without_outputs")]))
    for name in ds.inventory(tmp_path):
        (tmp_path/name).parent.mkdir(exist_ok=True)
        (tmp_path/name).write_text("key,value\na,1\na,1\n")
        assert len(ds.records(tmp_path/name)) == 3
    assert len([n for n in ds.inventory(tmp_path) if n.endswith("/test_set_with_outputs.csv")]) == 1
