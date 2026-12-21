"""从每次调用的提供方用量、SDK 事件、状态日志及写入回执复核全量批次。"""
import argparse
import hashlib
import itertools
import json
import math
import os
import random
import statistics
import sys
from collections import Counter, defaultdict

import run_sop_full as run
from audit_ecom_sop import check, tool_label, PRIVATE_FIELDS
from freeze_sop_public import DATA, ROOT, LOCK, freeze

sys.path.insert(0, str(DATA / "upstream/src"))
from amazon_sop_bench.evaluation.parser import OutputParser


def read(path):
    return json.loads(path.read_text())


def digest(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                     separators=(",", ":")).encode()).hexdigest()


def sdk_pairing(events):
    """SDK 校验失败也必须有同名、同 ID、同父动作的错误回包。保留原普通回包判定。"""
    seen, pending, errors = set(), {}, 0
    for event in events:
        kind = event["kind"]
        if kind not in ("ActionEvent", "ObservationEvent", "AgentErrorEvent"):
            continue
        cid = event.get("tool_call_id")
        if not cid:
            return False, errors
        if kind == "ActionEvent":
            if cid in seen:
                return False, errors
            seen.add(cid)
            pending[cid] = (event["id"], event["tool_name"])
        else:
            failed = kind == "AgentErrorEvent"
            errors += failed
            parent = event.get("parent_id" if failed else "action_id")
            if pending.pop(cid, None) != (parent, event["tool_name"]):
                return False, errors
    return not pending, errors


def validate_trace(events, calls, archive):
    raw = [e for e in events if e["kind"] in ("ActionEvent", "ObservationEvent")]
    check(len(raw) == len(calls), "事件数量")
    actions, replies, by_id = {}, {}, {}
    paired = True
    for e, c in zip(raw, calls):
        cid = e["tool_call_id"]
        check((cid, e["id"], e["tool_name"]) == (c["call"], c["id"], c["name"]), "调用身份")
        if e["kind"] == "ActionEvent":
            check(c["kind"] == "action" and e["action"] == c["args"], "动作记录")
            paired &= bool(cid) and cid not in actions
            actions[cid] = c
        else:
            obs = e["observation"]
            check(c["kind"] == "observation" and c["action_id"] == e["action_id"]
                  and c["error"] == obs["is_error"], "回包记录")
            if not c["error"]:
                check("".join(t["text"] for t in obs["content"]) == c["text"], "回包正文")
            a = actions.get(cid)
            paired &= (a is not None and (a["id"], a["name"]) == (c["action_id"], c["name"])
                       and cid not in replies)
            replies[cid] = c
            by_id[e["id"]] = c
    for uid, record in archive.items():
        c = by_id[uid]
        check(record["event_id"] == uid and record["tool_call_id"] == c["call"]
              and record["tool_name"] == c["name"] and record["full_text"] == c["text"]
              and not any(k in record["full_text"] for k in PRIVATE_FIELDS), "遮蔽内容")
    return paired and actions.keys() == replies.keys(), actions, replies


def audit_one(folder, case, signatures, parser):
    r, state, events, calls, usage, prefix = [read(folder / (n+".json")) for n in
        ("result", "state", "events", "calls", "usage", "prefix")]
    archive = read(folder / "offload.json") if (folder / "offload.json").exists() else {}
    domain, cid = case["domain"], case["case_id"]
    check(r["key"] == folder.name and state["case_id"] == cid and state["domain"] == domain
          and not state["enforcements"], "任务状态")
    paired, actions, replies = validate_trace(events, calls, archive)
    check(paired == r["paired"], "配对判定")
    replay = run.sop.GovernanceDecisionStore(case)
    log = state["audit_log"]
    submits = [a["record"] for a in log if a["op"] == "commit_decision"]
    check(len(submits) <= 1 and state["decisions"] == ({cid: submits[0]} if submits else {}), "提交状态")
    retrieve_ok = 0
    if paired or sdk_pairing(events)[0]:
        for call, obs in replies.items():
            a = actions[call]
            name, args = a["name"], a["args"]
            if obs["error"]:
                continue
            if name == "retrieve_observation":
                rec = archive[args["event_id"]]
                i = args["offset"]
                text = rec["full_text"][i:i+args["max_chars"]]
                check(obs["text"].partition("\n")[2] == text, "回读不一致")
                retrieve_ok += bool(text)
            elif name in replay.workflow[:-1]:
                check(replay.read(name, args).text == obs["text"], "工具复算")
            elif name == "commit_governance_decision":
                check(len(submits) == 1 and args["case_id"] == cid and args["domain"] == domain
                      and args["decision"].strip().lower() == submits[0]["decision"]
                      and round(args["score"], 4) == submits[0]["score"]
                      and args["rationale"].strip() == submits[0]["rationale"], "提交身份")
        check([(a["tool"], a["summary"]) for a in log if a["op"] == "read"]
              == list(replay._results.items()), "步骤或证据不符")
    names = [a["tool"] for a in log if a["op"] == "read"]
    decision = submits[0]["decision"] if submits else None
    evidence = {a["tool"]: a["summary"] for a in log if a["op"] == "read"}
    if submits:
        ledger = read(folder / "ledger.json")
        entry = next(iter(ledger.values()))
        check(len(ledger) == 1 and entry["status"] == "COMMITTED" and entry["execution_count"] == 1
              and entry["expected_after_sha256"] == entry["after_sha256"] == digest(submits[0])
              and log[-1]["op"] == "commit_decision" and names == replay.workflow[:-1], "回执")
        source = {"know_your_business": ("calculate_risk_score", "risk_score"),
                  "content_flagging": ("determine_content_disposition", "final_score"),
                  "order_fulfillment": ("calculate_shipping", "shipping_cost")}[domain]
        check(math.isclose(evidence[source[0]][source[1]], submits[0]["score"], abs_tol=0.000051), "提交分值")
    predicted = tool_label(domain, evidence) if submits else None
    exact = decision == case["expected_decision"]
    valid = bool(submits) and not state["violations"] and names == replay.workflow[:-1]
    finished = r["status"] == "FINISHED" and not r["exception"] and not r["codes"]
    success = finished and bool(submits) and parser.compare_decisions(decision, case["expected_decision"])
    joint = finished and paired and exact and valid
    check((exact, valid, joint) == (r["exact"], r["sop"], r["resolved"]), "重算分数")
    return measurements(folder, case, signatures, r, calls, usage, prefix, archive, finished, paired,
                        success, valid, exact, joint, retrieve_ok, predicted is not None,
                        predicted is not None and predicted == decision,
                        predicted is not None and predicted != case["expected_decision"])


def measurements(folder, case, signatures, r, calls, usage, prefix, archive, finished, paired,
                 success, valid, exact, joint, retrieve_ok, checked, consistent, conflict):
    domain = case["domain"]
    requests = sorted((read(f) for f in folder.glob("requests/**/*.json")), key=lambda q:q["timestamp"])
    check(all("response" in q or "error" in q for q in requests), "模型回包结构")
    requests = [q for q in requests if "response" in q]
    check(len(requests) == len(usage) == r["llm_calls"], "模型调用数")
    if requests:
        first = requests[0]
        signature = digest([first["messages"], first["tools"]])
        check(signatures.setdefault((domain, case["index"]), signature) == signature, "组间输入或工具不一致")
    for q, u in zip(requests, usage):
        resp = q["response"]
        v = resp["usage"]
        cache = (v.get("prompt_tokens_details") or {}).get("cached_tokens")
        check(first["tools"] == q["tools"], "工具定义漂移")
        check(resp["model"] == "hy4-flash" and q["kwargs"]["temperature"] == 0, "模型或采样")
        check(u["prompt"] == v["prompt_tokens"] and u["output"] == v["completion_tokens"]
              and (cache is None or cache == u["cache"]), "模型用量")
        u["cache"] = cache
    turns = prefix["turns"]
    check(all(t["prev_prompt_chars"] == prev["prompt_chars"] for t, prev in zip(turns[1:], turns)),
          "前缀相邻视图")
    tools = [a for a in calls if a["kind"] == "action"]
    bound, rejected = sdk_pairing(read(folder/'events.json'))
    return dict(sdk_paired=int(bound), validation_errors=rejected, strict_sop=int(valid and paired and bound),
                domain=domain, index=case["index"], success=int(success), completed=int(finished),
                sop=int(valid), exact=int(exact), joint=int(joint), paired=int(paired),
                tool_checked=int(checked), consistent=int(consistent),
                conflict=int(conflict),
                errors=rejected+sum(c.get("error", False) for c in calls), tools=len(tools),
                duplicate=int(sum(a["name"] == "commit_governance_decision" for a in tools) > 1),
                exhausted=int("MaxIterationsReached" in r["codes"]),
                api_error=int(bool(r["exception"] or [c for c in r["codes"] if c != "MaxIterationsReached"])),
                prompt=sum(u["prompt"] for u in usage), output=sum(u["output"] for u in usage),
                cache=sum(u["cache"] for u in usage) if all(u["cache"] is not None for u in usage) else None,
                llm=len(usage), chars=sum(t["prompt_chars"] for t in turns),
                peak=max((t["prompt_chars"] for t in turns), default=0),
                breaks=sum(t["lcp_chars"] < t["prev_prompt_chars"] for t in turns),
                adjacent=max(0, len(turns)-1), lcp=sum(t["lcp_chars"] for t in turns),
                previous=sum(t["prev_prompt_chars"] for t in turns), masked=len(archive), commits=r["commits"],
                retrieve=sum(t["name"] == "retrieve_observation" for t in tools), retrieved=retrieve_ok,
                seconds=r["elapsed"])


def ratio(a, b):
    return round(a/b, 7) if a is not None and b else None


def summarize(rows):
    n = len(rows)
    if not n:
        return {"n": 0}
    counts = {k: sum(r[k] for r in rows) if all(r[k] is not None for r in rows) else None
              for k in rows[0] if k not in ("domain", "index", "seconds", "peak")}
    latency = sorted(r["seconds"] for r in rows if r["completed"])
    rates = {k: ratio(counts[k], n) for k in
             ("success", "completed", "sop", "strict_sop", "exact", "joint", "duplicate", "exhausted")}
    for k, num, den in [("conditional", "success", "completed"), ("evidence", "consistent", "tool_checked"),
                        ("tool_error", "errors", "tools"), ("cache_read", "cache", "prompt"),
                        ("prefix_break", "breaks", "adjacent"), ("weighted_lcp", "lcp", "previous"),
                        ("retrieval", "retrieved", "retrieve")]:
        rates[k] = ratio(counts[num], counts[den])
    return dict(n=n, totals=counts, rates=rates, peak=max(r["peak"] for r in rows),
                avg_tokens=ratio(counts["prompt"]+counts["output"], n),
                avg_calls=ratio(counts["llm"], n), avg_tools=ratio(counts["tools"], n),
                p50=statistics.median(latency) if latency else None,
                p95=latency[math.ceil(.95*len(latency))-1] if latency else None)


def paired_stats(pairs):
    out = {}
    for left, right in itertools.combinations(run.ARMS, 2):
        data = [(p[left], p[right]) for p in pairs if left in p and right in p]
        if not data:
            continue
        result = dict(n=len(data))
        for k in ("success", "joint", "prompt", "output", "llm", "tools", "breaks", "chars", "retrieve", "cache", "seconds"):
            diff = [b[k]-a[k] for a,b in data if a[k] is not None and b[k] is not None]
            if not diff:
                continue
            stat = dict(n=len(diff), mean=statistics.mean(diff), median=statistics.median(diff),
                        positive=sum(x>0 for x in diff), negative=sum(x<0 for x in diff))
            if k in ("success", "joint"):
                rng = random.Random(run.SEED)
                samples = sorted(sum(rng.choices(diff, k=len(diff)))/len(diff) for _ in range(2000))
                stat["bootstrap95"] = [samples[49], samples[1949]]
            result[k] = stat
        out[right+" minus "+left] = result
    return out


def report(batch):
    lock, tasks = freeze(DATA)
    check(lock == read(LOCK), "数据版本")
    groups, specs = run.inputs()
    plan = list(run.schedule(groups))
    manifest = read(batch / "manifest.json")
    check(manifest == run.manifest(plan, run.dotenv_values(ROOT/".env")["LLM_BASE_URL"]), "运行版本")
    check({p.name for p in batch.iterdir() if p.is_dir()} <= set(manifest["plan"]), "未登记位置")
    parse = OutputParser()
    signatures, missing, all_rows = {}, [], {}
    slices = defaultdict(list)
    for c, arms in plan:
        rows = {}
        for arm in arms:
            name = run.key(c, arm)
            path = batch / name
            if not (path/"result.json").exists():
                missing.append(dict(key=name, status="unknown" if path.exists() else "not_started"))
                continue
            rows[arm] = audit_one(path, c, signatures, parse)
            all_rows[name] = rows[arm]
        if rows:
            slices["all"].append(rows)
            slices[c["domain"]].append(rows)
            slices["reads_"+str(len(run.sop.SKILL_REGISTRY[c["domain"]]))].append(rows)
            if run.ARMS[0] in rows:
                slices["baseline_calls_le7" if rows[run.ARMS[0]]["llm"] <= 7 else "baseline_calls_gt7"].append(rows)
    run.save(batch/"audit_rows.json", all_rows)
    run.save(batch/"missing.json", missing)
    check(len(all_rows)+len(missing)==864, "覆盖")
    return dict(planned=864, audited=len(all_rows), missing=Counter(m["status"] for m in missing),
                groups={k: dict(arms={a: summarize([r[a] for r in values if a in r]) for a in run.ARMS},
                                paired=paired_stats(values)) for k, values in slices.items()})


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("--batch", required=True)
    args = p.parse_args()
    if not args.batch.startswith("sop3-") or not args.batch.replace("-", "").isalnum():
        p.error("批次无效")
    os.umask(0o077)
    batch = ROOT / "runs" / args.batch
    result = report(batch)
    run.save(batch/"audit.json", result)
    print(result["audited"], result["missing"])
    print(json.dumps(result["groups"]["all"]["arms"], ensure_ascii=False))
