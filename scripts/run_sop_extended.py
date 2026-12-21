"""按域运行官方工具适配的 OpenHands 会话。只允许已离线验证的域。"""
import argparse
import fcntl
import json
import os
import sqlite3
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED
from dataclasses import asdict
from pathlib import Path

from sop_extended import (DOMAINS, Session, cases, config, prompt, register, run, check_repo,
                          grade, read_json, BASE, GIT)
from freeze_sop_public import DATA, ROOT, sha

sop, om = run.sop, run.om
METER = ROOT / "runs/sop-public/usage.sqlite"
FIRST = ROOT / "runs/sop3-dec21"
# 使用未命中缓存刊例价，按 10^-6 元记账。预留 1M 输入及单次最大输出。
CEILING = 400_000_000
RESERVE = 540_000


def micro(usage):
    return (int(usage.prompt_tokens)+1)//2 + int(usage.completion_tokens)*2


def initialize_meter():
    recorded = list(FIRST.glob("*/usage.json"))
    if len(recorded) != 864:
        raise ValueError("须先完成第一阶段")
    first = sum((u["prompt"]+1)//2 + 2*u["output"] for f in recorded for u in read_json(f))
    with sqlite3.connect(METER) as db:
        db.execute("create table if not exists meter (id integer primary key, used integer, pending integer)")
        db.execute("insert or ignore into meter values (1, ?, 0)", [first])
        print("预算账本（微元）", db.execute("select used,pending from meter").fetchone(), flush=True)


def charge(before, cost=0):
    with sqlite3.connect(METER, timeout=30) as db:
        cursor = db.execute("update meter set used=used+?, pending=pending+? where used+pending+?<=?",
                            (cost, RESERVE if before else -RESERVE, RESERVE if before else 0, CEILING))
        if not cursor.rowcount:
            raise RuntimeError("预算余量不足")


class MeteredLLM(sop.LLM):
    def completion(self, *args, **kwargs):
        charge(True)
        n = len(self.metrics.token_usages)
        # 异常且用量不明保留预留，禁止按零费用无限重试。
        answer = super().completion(*args, **kwargs)
        usage = self.metrics.token_usages[n:]
        if len(usage) != 1:
            raise RuntimeError("无法核定用量")
        charge(False, micro(usage[0]))
        return answer


def run_one(case, arm, out):
    d, uid = case["domain"], out.name
    env = run.dotenv_values(ROOT / ".env")
    actions = register(d)
    session = Session(case, out)
    with sop._CTX_LOCK:
        sop._CTX_REG[uid] = session, None
    archive = om.ObservationOffloadStore(out / "offload.json")
    om.register_offload_store(uid, archive)
    tracker = sop.PrefixTracker()
    inner = sop.NoOpCondenser()
    mask = run.MASK
    if arm != run.ARMS[0]:
        inner = om.ObservationMaskingCondenser(
            mode=arm.split("_")[0], keep_first=mask.keep_first, recent_window=mask.recent_window,
            min_mask_chars=mask.min_mask_chars, batch_k=mask.batch_k, char_threshold=mask.char_threshold)
        inner.attach_store(archive)
    condenser = sop.TracingCondenser(inner=inner)
    condenser.attach_tracker(tracker)
    tools = [sop.Tool(name=n, params={"ctx_id": uid}) for n in actions]
    tools.append(sop.Tool(name=om.RETRIEVE_TOOL_NAME, params={"store_id": uid}))
    llm = MeteredLLM(usage_id="sop-extended", model=run.MODEL, api_key=sop.SecretStr(env["LLM_API_KEY"]),
                     base_url=env["LLM_BASE_URL"], temperature=0, drop_params=True,
                     max_output_tokens=4096, num_retries=6, timeout=100, retry_multiplier=2,
                     retry_min_wait=3, retry_max_wait=75, log_completions_to_file=True,
                     log_completions_folder=str(out / "requests"))
    agent = sop.Agent(llm=llm, tools=tools, condenser=condenser)
    start = time.monotonic()
    with tempfile.TemporaryDirectory(dir=out) as workspace:
        conv = sop.Conversation(agent=agent, workspace=workspace, max_iteration_per_run=run.LIMIT, visualizer=None)
        exception = None
        try:
            conv.send_message(prompt(case))
            conv.run()
        except Exception as e:
            exception = type(e).__name__
        elapsed = time.monotonic()-start
        events = list(conv.state.events)
        history = run.trace(events)
        status = conv.state.execution_status.name
        codes = [e.code for e in events if type(e).__name__ == "ConversationErrorEvent"]
        run.save(out / "events.json", [e.model_dump(mode="json") for e in events])
        run.save(out / "calls.json", history)
        run.save(out / "prefix.json", tracker.summary())
        usage = [dict(prompt=u.prompt_tokens, output=u.completion_tokens, cache=u.cache_read_tokens)
                 for u in llm.metrics.token_usages]
        run.save(out / "usage.json", usage)
        conv.close()
    run.save(out / "state.json", dict(results=session.results, violations=session.violations))
    answer = final_answer(read_json(out / "events.json"))
    score = grade(session, answer, case["expected"])
    paired = run.paired(history)
    finished = status == "FINISHED" and not exception and not codes
    return dict(key=uid, status=status, codes=codes, exception=exception, paired=paired,
                elapsed=round(elapsed, 4), llm_calls=len(usage), **score,
                resolved=bool(score["exact"] and score["sop"] and finished and paired),
                commits=getattr(inner, "batch_commit_count", 0))


def final_answer(events):
    last = events[-1]
    if last["kind"] == "MessageEvent" and last["source"] == "agent":
        return "".join(x["text"] for x in last["llm_message"]["content"] if x["type"]=="text")
    if last["kind"] == "ObservationEvent" and last["tool_name"] == "finish":
        last = events[-2]
    if last["kind"] == "ActionEvent" and last["tool_name"] == "finish":
        return (last["action"] or {}).get("message", "")
    return ""


def worker(case, arms, batch):
    for arm in arms:
        out = batch / run.key(case, arm)
        out.mkdir(mode=0o700)
        run.save(out/"started.json", dict(start=time.time(), pid=os.getpid()))
        try:
            result = run_one(case, arm, out)
            run.save(out/"result.json", result)
        except Exception as exc:
            run.save(out/"interrupted.json", dict(exception=type(exc).__name__))
            raise RuntimeError(f"{out.name} {type(exc).__name__}") from None
        finally:
            with sop._CTX_LOCK:
                sop._CTX_REG.pop(out.name, None)
            with om._STORE_LOCK:
                om._STORE_REGISTRY.pop(out.name, None)
        print(out.name, result["llm_calls"], result["status"], result["codes"], result["format"], flush=True)
        if result["exception"] or not result["llm_calls"] or any(
                code != "MaxIterationsReached" for code in result["codes"]):
            raise RuntimeError("运行异常，停止派发")
        time.sleep(1)


def layout(d):
    plan = list(run.schedule({d:list(cases(d))}))
    frozen = run.manifest(plan, run.dotenv_values(ROOT/".env")["LLM_BASE_URL"])
    frozen.update(protocol="sop-extended-v1", upstream=GIT, domain=d)
    for name in ("sop_extended", "probe_sop_public", "run_sop_extended", "run_sop_full"):
        path = ROOT/"scripts"/(name+".py")
        frozen["code"][str(path.relative_to(ROOT))] = sha(path)
    return plan, frozen


def run_domain(d, workers, probe):
    status = read_json(DATA / "offline_extended.json")[d]
    plan, frozen = layout(d)
    if status["rows"] != len(plan):
        raise ValueError("缺少全域离线检查")
    batch = ROOT/"runs"/("sop-ext-"+d)
    batch.mkdir(exist_ok=True, mode=0o700)
    with (batch/"lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        path = batch/"manifest.json"
        if not path.exists():
            run.save(path, frozen)
        if read_json(path) != frozen:
            raise ValueError("配置变化")
        if not probe:
            for name in frozen["plan"][:3]:
                r = read_json(batch/name/"result.json")
                if not r["llm_calls"] or r["exception"] or not r["paired"]:
                    raise ValueError("连通异常")
        tasks = run.pending(plan[:1] if probe else plan, batch, len(plan)*3)
        with ProcessPoolExecutor(workers) as pool:
            active = set()
            while True:
                while len(active) < workers and (job := next(tasks, None)):
                    active.add(pool.submit(worker, *job, batch))
                if not active:
                    break
                done, active = wait(active, return_when=FIRST_COMPLETED)
                for f in done:
                    f.result()


if __name__ == "__main__":
    p = argparse.ArgumentParser()
    p.add_argument("domain", choices=DOMAINS)
    p.add_argument("--workers", type=int, default=8, choices=range(1,17))
    p.add_argument("--stage", choices=["plan","probe","full"], default="plan")
    args = p.parse_args()
    os.umask(0o077)
    check_repo()
    if args.stage=="plan":
        print(args.domain, len(layout(args.domain)[0]))
    else:
        initialize_meter()
        run_domain(args.domain, args.workers, args.stage=="probe")
