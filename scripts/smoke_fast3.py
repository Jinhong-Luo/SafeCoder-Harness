"""只回放第二阶段三道指定任务的完整历史；不执行原命令，不连接外部服务。"""

import json, sys, os, tempfile
from pathlib import Path


def offline(event, args):
    if event in {
        "socket.connect",
        "socket.getaddrinfo",
        "subprocess.Popen",
        "os.system",
    }:
        raise RuntimeError("禁止联网和子进程")


if __name__ == "__main__":
    sys.addaudithook(offline)

from replay_adaptive import ROOT, LOCKS, stream, rows, sha
from safecoder_harness.condensers.fast_archive import (
    fast_archive,
    DiskStore,
    EntrySession,
)

TASKS = {
    15: "dacomp-034",
    20: "cli-commerce-skincare-order-reconciliation",
    22: "cli-jira-supplier-defect-triage",
}
MODES = {"E": "adaptive", "F": "entry", "EF": "combined"}
# 事前步数先验统一，不能用本次会话的未来总轮次。
HORIZON = 40


def load3():
    base = ROOT / "gemini-stage2"
    manifest = (base / "frozen.sha256").read_bytes()
    assert sha(manifest) == LOCKS[1]
    hashes = {
        f.removeprefix("./"): h
        for h, f in (v.split(maxsplit=1) for v in manifest.decode().splitlines())
    }

    def checked(path):
        assert sha((base / path).read_bytes()) == hashes[path]
        return base / path

    requests = {
        (r["index"], r["turn"]): r["request_hash"]
        for r in rows(checked("ledger.jsonl"))
        if r["kind"] == "reserve"
    }
    for e in json.loads(checked("analysis.json").read_bytes())["episodes"]:
        i = e["index"]
        if i not in TASKS:
            continue
        assert e["arm"] == "A" and e["task"] == TASKS[i]
        yield dict(
            i=i,
            ans=rows(checked(f"{i}/responses.jsonl")),
            hist=rows(checked(f"{i}/history.jsonl")),
            init=json.loads(checked(f"{i}/init.json").read_bytes()),
            trace=rows(checked(f"{i}/tools.jsonl")),
            hashes=requests,
        )


def smoke(d, root):
    adapter = EntrySession(root / "entry")
    runs = {
        f"{k}{n}": fast_archive(root / f"{k}{n}", mode, n)
        for k, mode in MODES.items()
        for n in ((4000,) if k == "E" else (4000, 5000, 6000))
    }
    report = {
        k: dict(inputs=0, peak=0, over=0, arch=0, rew=0, hit=0, out=0)
        for k in ["A", *runs]
    }
    for t, render, batch in stream(d):
        left = max(1, min(d["init"]["steps"] - t + 1, max(3, HORIZON - t + 1)))
        original = "".join(render({}))
        usage = d["ans"][t - 1]["usage"]
        actual = usage["promptTokenCount"]
        for k, r in report.items():
            mask = {}
            if k != "A":
                arc = runs[k]
                mask = arc.view(t, render, remaining=left)
                if k == "F4000":
                    assert adapter.view() == mask
                if not mask:
                    arc.observe_usage(actual, usage.get("cachedContentTokenCount", 0))
                if arc.last.choice:
                    r["rew"] += int(arc.last.reason != "entry")
                    for j in arc.last.choice.ids:
                        item = arc.items[j]
                        assert item.verdict.digest and item.event in mask[str(j)]
                        assert (
                            item.turn == t - 1
                            if arc.last.reason == "entry"
                            else item.turn < t - 1
                        )
                        store = DiskStore(arc.store.root)
                        assert (
                            store.get(item.event).full_text == d["trace"][j]["output"]
                        )
                        assert (
                            "".join(
                                arc.read(
                                    dict(event_id=item.event, offset=i, max_chars=4000)
                                ).split("\n", 1)[1]
                                for i in range(0, len(item.raw), 4000)
                            )
                            == item.raw
                        )
            amount = round(actual * len("".join(render(mask))) / len(original))
            r["inputs"] += amount
            r["peak"] = max(r["peak"], amount)
            r["over"] += int(amount > 32768)
            r["arch"] = len(mask)
            if k == "A":
                r["hit"] += usage.get("cachedContentTokenCount", 0)
                r["out"] += usage["totalTokenCount"] - actual
        for tr in batch:
            adapter.add(**tr)
            for arc in runs.values():
                arc.add(**tr)
    pool = [x for x in runs["E4000"].items if len(x.raw) >= 1200]
    eligible = [x for x in pool if x.verdict.digest and len(x.replacement) < len(x.raw)]
    for k, arc in runs.items():
        assert report[k]["arch"] == len(list(arc.store.root.glob("*.txt")))
        if k.startswith("F"):
            assert report[k]["rew"] == 0
    return dict(
        task=TASKS[d["i"]],
        turns=len(d["ans"]),
        large=len(pool),
        candidates=len(eligible),
        eligible_at={
            n: sum(len(x.raw) >= n for x in eligible) for n in [4000, 5000, 6000]
        },
        runs=report,
    )


def main():
    if not __debug__:
        raise RuntimeError("禁止禁用校验")
    os.umask(0o077)
    root = ROOT / "fast3-offline"
    root.mkdir(mode=0o700, exist_ok=True)
    if root.resolve() != root or root.stat().st_mode & 0o077:
        raise ValueError()
    root = Path(tempfile.mkdtemp(dir=root))
    results = []
    for d in load3():
        sub = root / str(d["i"])
        sub.mkdir(mode=0o700, exist_ok=True)
        results.append(smoke(d, sub))
    assert len(results) == 3
    print(json.dumps(results))


if __name__ == "__main__":
    main()
