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
