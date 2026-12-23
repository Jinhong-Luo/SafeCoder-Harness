"""三题改进的合成边界用例，不需要密钥或真实回包。"""

import json
import pytest
from safecoder_harness.condensers.adaptive_evidence import Evidence
from safecoder_harness.condensers.fast_archive import fast_archive, DiskStore
from safecoder_harness.condensers.fast_evidence import fast_review
from safecoder_harness.condensers.fast_archive import EntrySession


def test_entry_uses_new_only_and_protects_verification(tmp_path):
    session = EntrySession(tmp_path / "session")
    raw = "exit=0\n" + "SKU error amount\n" * 350
    assert session.view() == {}
    for command in ("jira issue move QA-12 Done", "cat workspace/data.csv"):
        session.add("commerce_cli", {"command": command}, raw, 1)
    first = session.view()
    assert set(first) == {"1"}
    for command in ("jira issue view QA-12", "cat outputs/result.json"):
        session.add("commerce_cli", {"command": command}, raw, 2)
    assert session.view() == first
    assert session.read({"event_id": "bad"}).startswith("Invalid")
    session.add("retrieve_observation", {}, raw, 3)
    assert session.view() == first


def classify(
    cmd, output="exit=0\nerror SKU amount refund order_id\n" * 90, meta=Evidence()
):
    return fast_review("commerce_cli", {"command": cmd}, output, meta, p0=True)


@pytest.mark.parametrize(
    "cmd",
    [
        "cat report.csv",
        "head -n 20 x | cut -f 1",
        "jira issue list --raw",
        "jira issue view DEMO-2",
        """python3 -c 'import csv; print(list(csv.DictReader(open("sales.csv"))))'""",
    ],
)
def test_read(cmd):
    assert classify(cmd).digest


@pytest.mark.parametrize(
    "cmd",
    [
        "cat <<EOF > write.py",
        "cat a > b",
        "ls && touch f",
        "jira issue move DEMO-1 Done",
        """python -c 'open("file","w")'""",
        """python -c 'import subprocess;print(subprocess.check_output(["jira","issue","edit"]))'""",
    ],
)
def test_writes(cmd):
    assert not classify(cmd).digest


def test_protect():
    for effect in ("verify", "write"):
        assert not classify("cat a", meta=Evidence(effect)).digest
    for status in ("exit=-1", "exit_code=3"):
        assert not classify("cat a", status + "\nlisted error").digest
    assert classify("cat a", "exit=0\nexit=3 error amount").digest
    table = dict(
        columns=["status", "amount"], rows=[["ok", 20], ["error", 70]], truncated=True
    )
    digest = json.loads(
        classify("cat a", "exit=0\n" + json.dumps(table)).digest.split("\n", 1)[1]
    )
    assert digest["truncated"] and digest["stats"][1]["min_medianLower_max"] == [
        20,
        20,
        70,
    ]


def test_durable_and_boundary(tmp_path):
    raw = "exit=0\n" + ("SKU error 金额\n" * 500)
    path = tmp_path / "run"
    arc = fast_archive(path, "entry")
    arc.view(1, lambda _: ("", "initial"), remaining=3)
    arc.add("Bash", dict(code="cat file"), raw, 1)
    mask = arc.view(2, lambda m: ("initial", m.get("0", raw)), remaining=2)
    assert "0" in mask and arc.last.choice.tail == 0
    event = arc.items[0].event
    again = fast_archive(path, "entry")
    assert (
        again.read(dict(event_id=event, offset=7, max_chars=27)).split("\n", 1)[1]
        == raw[7:34]
    )
    assert again.store.get(event).full_text == raw
    assert again.store.path(event).stat().st_mode & 0o077 == 0
    assert DiskStore(tmp_path / "other").get(event) is None
    with pytest.raises(KeyError):
        again.store.get("../escape")
    with pytest.raises(ValueError):
        again.store.put(
            event_id=event, tool_name="x", tool_call_id="call_0", full_text="different"
        )
