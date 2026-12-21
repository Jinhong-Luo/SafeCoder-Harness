"""三域全量 OpenHands 执行入口。每个位置仅派发一次，独立目录，按任务轮换。"""
import argparse
import fcntl
import hashlib
import json
import os
import random
import sys
import tempfile
import time
from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED
from dataclasses import asdict
from importlib.metadata import version
from pathlib import Path

from dotenv import dotenv_values
from freeze_sop_public import DATA, ROOT, records, sha

os.environ.setdefault("OPENHANDS_SUPPRESS_BANNER", "1")
sys.path.insert(0, str(ROOT / "src"))
from safecoder_harness.adapters import ecom_sop as sop
from safecoder_harness.adapters.ecom_sop_cases import KEYS, LABELS, project_case
from safecoder_harness.config import MaskingConfig
from safecoder_harness.condensers import observation_masking as om
from openhands.sdk.event.llm_convertible import ActionEvent, ObservationEvent

ARMS = ["full_history", "sliding_mask", "batched_mask"]
SEED = 20261221
MASK = MaskingConfig(recent_window=1, min_mask_chars=500, batch_k=3, char_threshold=14000)
MODEL = "openai/hy4-flash"
LIMIT = 32


def save(path, obj):
    tmp = path.with_suffix(".tmp")
    tmp.write_text(json.dumps(obj, ensure_ascii=False, allow_nan=False) + "\n")
    tmp.replace(path)


def inputs():
    bundle = sop.load_ecom_sop_bundle(ROOT / "benchmarks/ecom_sop/selected_cases.json")
    groups = {}
    for domain in KEYS:
        source = DATA / "data" / domain / "test_set_with_outputs.csv"
        if sha(source) != bundle["provenance"][domain]["csv_sha256"]:
            raise ValueError(domain)
        if source.with_name("sop.txt").read_text().strip() != bundle["sops"][domain].strip():
            raise ValueError("SOP 不一致")
        header, *rows = records(source)
        group = []
        for i, data in enumerate(rows, 1):
            row = dict(zip(header, data, strict=True))
            case = project_case(dict(domain=domain, row=row))
            case.update(index=i, expected_decision=row[LABELS[domain]].strip().lower())
            group.append(case)
        if len(group) != bundle["provenance"][domain]["total_rows"]:
            raise ValueError(domain)
        groups[domain] = group
    return groups, bundle["sops"]


def schedule(groups):
    rng = random.Random(SEED)
    queue = {}
    for domain, cases in groups.items():
        queue[domain] = list(cases)
        rng.shuffle(queue[domain])
    for i in range(max(map(len, queue.values()))):
        for j, cases in enumerate(queue.values()):
            if i < len(cases):
                k = (i+j) % 3
                yield cases[i], ARMS[k:] + ARMS[:k]


def key(case, arm):
    return f"{case['domain']}-{case['index']:04d}-{arm}"


def manifest(plan, endpoint):
    files = [Path(__file__), ROOT / "benchmarks/ecom_sop/selected_cases.json",
             Path(__file__).with_name("freeze_sop_public.py"),
             *sorted((ROOT / "src/safecoder_harness").rglob("*.py"))]
    return dict(protocol="sop-three-v3", model=MODEL, temperature=0, max_output=4096,
                max_iterations=LIMIT, masking=asdict(MASK), seed=SEED,
                gateway=hashlib.sha256(endpoint.encode()).hexdigest(),
                sdk=version("openhands-sdk"), litellm=version("litellm"),
                code={str(f.relative_to(ROOT)): sha(f) for f in files},
                plan=[key(c, a) for c, arms in plan for a in arms])


def paired(events):
    seen, waiting = set(), {}
    for e in events:
        cid = e["call"]
        if not cid:
            return False
        if e["kind"] == "action":
            if cid in seen:
                return False
            seen.add(cid)
            waiting[cid] = (e["id"], e["name"])
        elif waiting.pop(cid, None) != (e["action_id"], e["name"]):
            return False
    return not waiting


def trace(events):
    result = []
    for e in events:
        if isinstance(e, ActionEvent):
            result.append(dict(kind="action", id=e.id, call=e.tool_call_id, name=e.tool_name,
                               args=e.action.model_dump(mode="json") if e.action else None))
        elif isinstance(e, ObservationEvent):
            result.append(dict(kind="observation", id=e.id, call=e.tool_call_id, name=e.tool_name,
                               action_id=e.action_id, error=e.observation.is_error,
                               text=om._observation_text(e)))
    return result


def execute(case, arm, prompt, out):
    env = dotenv_values(ROOT / ".env")
    t0 = time.monotonic()
    store = sop.GovernanceDecisionStore(case, out / "state.json")
    uid = out.name
    sop.register_ecom_context(uid, store, out / "ledger.json", "receipt_and_verify")
    archive = om.ObservationOffloadStore(out / "offload.json")
    om.register_offload_store(uid, archive)
    tracker = sop.PrefixTracker()
    inner = sop.NoOpCondenser()
    if arm != ARMS[0]:
        inner = om.ObservationMaskingCondenser(
            mode=arm.split("_")[0], keep_first=MASK.keep_first, recent_window=MASK.recent_window,
            min_mask_chars=MASK.min_mask_chars, batch_k=MASK.batch_k, char_threshold=MASK.char_threshold)
        inner.attach_store(archive)
    condenser = sop.TracingCondenser(inner=inner)
    condenser.attach_tracker(tracker)
    tools = [sop.Tool(name=n, params={"ctx_id": uid}) for n in store.workflow]
    tools.append(sop.Tool(name=om.RETRIEVE_TOOL_NAME, params={"store_id": uid}))
    llm = sop.LLM(usage_id="sop-v3", model=MODEL, api_key=sop.SecretStr(env["LLM_API_KEY"]),
                  base_url=env["LLM_BASE_URL"], temperature=0, drop_params=True,
                  max_output_tokens=4096, num_retries=5, timeout=100, retry_multiplier=2,
                  retry_min_wait=2, retry_max_wait=60, log_completions_to_file=True,
                  log_completions_folder=str(out / "requests"))
    agent = sop.Agent(llm=llm, tools=tools, condenser=condenser)
    with tempfile.TemporaryDirectory(dir=out) as workspace:
        conv = sop.Conversation(agent=agent, workspace=workspace, max_iteration_per_run=LIMIT, visualizer=None)
        exception = None
        try:
            conv.send_message(prompt)
            conv.run()
        except Exception as exc:
            exception = type(exc).__name__
        elapsed = time.monotonic()-t0
        events = list(conv.state.events)
        history = trace(events)
        status = conv.state.execution_status.name
        codes = [e.code for e in events if type(e).__name__ == "ConversationErrorEvent"]
        save(out / "events.json", [e.model_dump(mode="json") for e in events])
        save(out / "calls.json", history)
        save(out / "prefix.json", tracker.summary())
        usage = [dict(prompt=u.prompt_tokens, output=u.completion_tokens, cache=u.cache_read_tokens)
                 for u in llm.metrics.token_usages]
        save(out / "usage.json", usage)
        conv.close()
    score = store.evaluation(case["expected_decision"])
    ok = paired(history)
    finished = status == "FINISHED" and not exception and not codes
    return dict(key=uid, status=status, codes=codes, exception=exception,
                paired=ok, elapsed=round(elapsed, 4), llm_calls=len(usage),
                exact=score["decision_exact_match"], sop=score["sop_steps_complete"],
                resolved=bool(score["resolved"] and finished and ok),
                commits=getattr(inner, "batch_commit_count", 0))


def worker(case, arms, spec, batch, interval):
    for arm in arms:
        out = batch / key(case, arm)
        out.mkdir(mode=0o700)
        save(out / "started.json", dict(start=time.time(), pid=os.getpid()))
        try:
            result = execute(case, arm, sop.build_case_prompt(case, spec), out)
        except Exception as exc:
            save(out / "interrupted.json", dict(exception=type(exc).__name__))
            raise RuntimeError(f"{out.name} {type(exc).__name__}") from None
        finally:
            with sop._CTX_LOCK:
                sop._CTX_REG.pop(out.name, None)
            with om._STORE_LOCK:
                om._STORE_REGISTRY.pop(out.name, None)
        save(out / "result.json", result)
        print(out.name, result["llm_calls"], result["status"], result["codes"], result["exception"], flush=True)
        if result["exception"] or not result["llm_calls"] or any(
                code != "MaxIterationsReached" for code in result["codes"]):
            raise RuntimeError("运行异常，暂停新派发")
        time.sleep(interval)


def pending(plan, batch, limit):
    for case, arms in plan:
        todo = [a for a in arms if not (batch / key(case, a)).exists()][:limit]
        if todo:
            yield case, todo
            limit -= len(todo)
        if not limit:
            break


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--batch", required=True)
    p.add_argument("--limit", type=int, default=864)
    p.add_argument("--workers", type=int, default=3)
    p.add_argument("--interval", type=float, default=1)
    p.add_argument("--resume", action="store_true")
    p.add_argument("--run", action="store_true")
    args = p.parse_args()
    if (not args.batch.startswith("sop3-") or not args.batch.replace("-", "").isalnum()
            or args.limit <= 0 or not 1 <= args.workers <= 32 or args.interval < 0):
        p.error("批次、并发、间隔或数量无效")
    os.umask(0o077)
    groups, specs = inputs()
    plan = list(schedule(groups))
    env = dotenv_values(ROOT / ".env")
    frozen = manifest(plan, env["LLM_BASE_URL"])
    if len(set(frozen["plan"])) != 864:
        p.error("三域清单异常")
    if not args.run:
        print("会话数", len(frozen["plan"]), frozen["plan"][:9])
        return
    batch = ROOT / "runs" / args.batch
    batch.mkdir(exist_ok=args.resume)
    with (batch / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        path = batch / "manifest.json"
        if args.resume:
            if json.loads(path.read_text()) != frozen:
                p.error("冻结配置变化")
        else:
            save(path, frozen)
        jobs = pending(plan, batch, args.limit)
        with ProcessPoolExecutor(args.workers) as pool:
            running = set()
            while True:
                while len(running) < args.workers and (job := next(jobs, None)):
                    case, arms = job
                    running.add(pool.submit(worker, case, arms, specs[case["domain"]], batch, args.interval))
                if not running:
                    break
                done, running = wait(running, return_when=FIRST_COMPLETED)
                for future in done:
                    future.result()


if __name__ == "__main__":
    main()
