"""扩展领域逐会话审计，重跑工具取证，独立读取模型终答与提供方用量。"""
import argparse
import json
import os
import tempfile
from collections import Counter
from pathlib import Path

from audit_sop_full import check, measurements, validate_trace, summarize, paired_stats
from run_sop_extended import layout, final_answer
from sop_extended import Session, DOMAINS, check_repo, read_json, run, grade, config, WH


def audit_one(folder, case, signatures):
    r, state, events, calls, usage, prefix = [read_json(folder / (n+".json")) for n in
        ("result", "state", "events", "calls", "usage", "prefix")]
    archive = read_json(folder/"offload.json") if (folder/"offload.json").exists() else {}
    paired, actions, replies = validate_trace(events, calls, archive)
    check(r["key"] == folder.name and paired == r["paired"], "位置或配对")
    retrieve_ok = 0
    with tempfile.TemporaryDirectory() as work:
        session = Session(case, Path(work))
        for cid, obs in replies.items():
            if cid not in actions:
                continue
            a = actions[cid]
            name, args = a["name"], a["args"]
            if name == "retrieve_observation" and not obs["error"]:
                body = archive[args["event_id"]]["full_text"]
                part = body[args["offset"]:args["offset"]+args["max_chars"]]
                check(obs["text"].partition("\n")[2] == part, "回读")
                retrieve_ok += bool(part)
            elif name in session.specs and args is not None:
                test = session.read(name, args)
                check(test.is_error == obs["error"], "错误状态")
                if not obs["error"]:
                    check(json.loads(test.text) == json.loads(obs["text"]), "工具复算")
        check(state["results"] == session.results and [tuple(x) for x in state["violations"]] == session.violations,
              "状态日志")
        score = grade(session, final_answer(events), case["expected"])
        check(all(r[k] == v for k,v in score.items()), "分数复算")
    finished = r["status"] == "FINISHED" and not r["exception"] and not r["codes"]
    joint = bool(paired and score["sop"] and score["exact"] and finished)
    check(joint == r["resolved"], "联合通过")
    evidence = None
    if case["domain"] == WH:
        evidence = ("Returned to Vendor" if session.values.get("barcode_match") is False
                    else session.values.get("resolution_status"))
    result = measurements(folder, case, signatures, r, calls, usage, prefix, archive, finished, paired,
                          finished and score["match"], score["sop"], score["exact"], joint, retrieve_ok,
                          evidence is not None, score["consistency"] is True,
                          evidence is not None and evidence != case["expected"]["resolution_status"])
    attempts = Counter(c["name"] for c in calls if c["kind"]=="action")
    result["duplicate"] = int(any(attempts[k]>1 for k in ("ExecuteEnforcementAction", "createEscalation",
        "updateResolutionStatus", "generateProblemReport", "submitContentModeration", "createSessionAndOpenTicket")))
    return result


def report(domain):
    folder = run.ROOT/"runs"/("sop-ext-"+domain)
    plan, manifest = layout(domain)
    check(read_json(folder/"manifest.json") == manifest, "冻结条件")
    check({p.name for p in folder.iterdir() if p.is_dir()} <= set(manifest["plan"]), "未登记位置")
    signatures, rows, missing, pairs = {}, {}, [], []
    for c, arms in plan:
        group = {}
        for arm in arms:
            name = run.key(c, arm)
            path = folder/name
            if not (path/"result.json").exists():
                missing.append(dict(key=name, status="unknown" if path.exists() else "not_started"))
                continue
            rows[name] = group[arm] = audit_one(path, c, signatures)
        if group:
            pairs.append(group)
    run.save(folder/"audit_rows.json", rows)
    run.save(folder/"missing.json", missing)
    result = dict(planned=len(plan)*3, audited=len(rows), missing=Counter(m["status"] for m in missing),
                  arms={a:summarize([g[a] for g in pairs if a in g]) for a in run.ARMS}, paired=paired_stats(pairs))
    run.save(folder/"audit.json", result)
    return result


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("domain", choices=DOMAINS)
    args = p.parse_args()
    os.umask(0o077)
    check_repo()
    r = report(args.domain)
    print(r["audited"], r["missing"])
    print({a:s.get("rates") for a,s in r["arms"].items()})
