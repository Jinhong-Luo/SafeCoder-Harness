"""依赖私有上游的集成测试，常规 pytest 不需要下载数据。"""
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
from freeze_sop_public import DATA

if not (DATA/"upstream").exists():
    pytest.skip("未安装冻结上游", allow_module_level=True)
pytest.importorskip("pandas")

import run_sop_extended as ext
import sop_extended as adapter
from audit_sop_full import paired_stats, ratio


@pytest.mark.parametrize("domain", adapter.DOMAINS)
def test_blind_projection(domain):
    row = next(adapter.cases(domain))
    assert not set(row["expected"]) & set(row["inputs"])
    assert adapter.prompt(row) == adapter.prompt(dict(row, expected={"future": "hidden"}))


def test_foreign_entity_and_repeat(tmp_path):
    s = adapter.Session(next(adapter.cases(adapter.R1)), tmp_path)
    with pytest.raises(ValueError):
        s.invoke("investigate_account", {"account_id": "other"})
    with pytest.raises(ValueError):
        s.invoke("determine_enforcement_action", s.initial)
    result = s.invoke("investigate_account", s.initial)
    assert "enforcement_action" not in result
    with pytest.raises(ValueError):
        s.invoke("investigate_account", s.initial)


def test_report_pairing_and_direction():
    def row(x):
        return dict.fromkeys(("success joint prompt output llm tools breaks chars retrieve cache seconds").split(), x)
    pairs = [dict(full_history=row(0), sliding_mask=row(1)), dict(full_history=row(1))]
    r = paired_stats(pairs)["sliding_mask minus full_history"]
    assert r["n"] == r["success"]["mean"] == 1
    assert ratio(1, 0) is None


def test_budget_reservation(tmp_path, monkeypatch):
    monkeypatch.setattr(ext, "METER", tmp_path/"test.db")
    with ext.sqlite3.connect(ext.METER) as db:
        db.execute("create table meter(id integer primary key, used integer, pending integer)")
        db.execute("insert into meter values(1,?,0)", [ext.CEILING-ext.RESERVE])
    ext.charge(True)
    with pytest.raises(RuntimeError):
        ext.charge(True)
    ext.charge(False, 15)
    with ext.sqlite3.connect(ext.METER) as db:
        assert db.execute("select pending from meter").fetchone()[0] == 0


def test_finish_answer():
    pair = [dict(kind="ActionEvent", tool_name="finish", action={"message":"abc"}),
            dict(kind="ObservationEvent", tool_name="finish")]
    assert ext.final_answer(pair) == "abc"


def test_unstable_fields_and_label_filtered():
    assert adapter.project(adapter.WH, "generateProblemReport", {"report_id":"unique"}) == {"report_generated":True}
    assert adapter.project(adapter.WH, "validateBarcode",
                           {"barcode_match":False, "resolution_status":"leak"}) == {"barcode_match":False}
    assert adapter.project(adapter.CS, "validateAccount",
                           {"reason":"ok","final_resolution_status":"leak"}) == {"reason":"ok"}


def test_sdk_rejection_is_not_regular_observation():
    from audit_sop_full import sdk_pairing
    action = dict(kind="ActionEvent", id="a", tool_name="query", tool_call_id="k")
    failure = dict(kind="AgentErrorEvent", parent_id="a", tool_name="query", tool_call_id="k")
    assert sdk_pairing([action, failure]) == (True, 1)
    assert not sdk_pairing([action])[0]
    assert not sdk_pairing([action, dict(failure, parent_id="other")])[0]
    assert not sdk_pairing([action, failure, failure])[0]


def test_warehouse_zero_default_and_wrong_charge(tmp_path):
    from run_sop_revision import RevisedSession
    c = list(adapter.cases(adapter.WH))[137]
    s = RevisedSession(c, tmp_path)
    data = s.invoke("validateBarcode", {k:s.values[k] for k in (
        "po_number", "received_product_bar_code", "confirmed_product_id")})
    assert not data["barcode_match"]
    args = {k:s.values[k] for k in ("po_number", "vendor_id", "vendor_name")}
    args.update(problem_type=s.problems, resolution_status="Returned to Vendor", charge_amount=1)
    with pytest.raises(ValueError):
        s.validate("generateProblemReport", args)
    args["charge_amount"] = 0
    assert s.invoke("generateProblemReport", args) == {"report_generated": True}


def test_video_stub_returns_error(tmp_path):
    from run_sop_revision import RevisedSession, stubs
    assert len(stubs(adapter.VC)) == 5 and len(stubs(adapter.VA)) == 20
    s = RevisedSession(next(adapter.cases(adapter.VC)), tmp_path)
    assert s.read("detectExplicitContent", {"video_id":"other"}).is_error
    assert s.violations[-1][1] == "EntityMismatch"
    assert s.read("detectExplicitContent", {"video_id":s.initial["video_id"]}).is_error
    assert s.violations[-1][1] == "UpstreamStub"
    assert not s.results



def test_probe_requires_one_complete_healthy_triplet():
    from summarize_sop_public import probe_summary, ARMS
    rows = {f"{adapter.TR}-0001-{a}": dict(index=1, domain=adapter.TR, sdk_paired=1, api_error=0)
            for a in ARMS}
    manifest = dict(domain=adapter.TR, plan=list(rows))
    audit = dict(audited=3, arms={})
    assert probe_summary(rows, audit, manifest)["index"] == 1
    first = rows[manifest["plan"][0]]
    first["index"] = 2
    with pytest.raises(ValueError, match="不配对"):
        probe_summary(rows, audit, manifest)
    first.update(index=1, api_error=1)
    with pytest.raises(ValueError, match="审计未通过"):
        probe_summary(rows, audit, manifest)


def test_paired_tokens_short_and_long():
    from summarize_sop_public import cost_contrasts, ARMS
    def pair(n):
        return {a: dict(prompt=100+i*n, output=20-i) for i,a in enumerate(ARMS)}
    out = cost_contrasts(dict(baseline_calls_le7=[pair(2)], baseline_calls_gt7=[pair(5)]))
    diff = out["batched_mask minus full_history"]
    assert diff["short"]["mean"] == 2
    assert diff["long"]["mean"] == 8
    assert diff["long_minus_short"]["bootstrap95"] == [6, 6]
