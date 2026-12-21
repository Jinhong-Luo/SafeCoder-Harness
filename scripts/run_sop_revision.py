"""保留仓库和视频各首题连通记录，后续题采用单独冻结的回包修订。"""
import argparse
import ast
import fcntl

import os

from concurrent.futures import ProcessPoolExecutor, wait, FIRST_COMPLETED
from functools import lru_cache
from pathlib import Path

import audit_sop_extended as audit
import run_sop_extended as engine
from sop_extended import WH, VC, VA, Session, BASE, read_json, run
from freeze_sop_public import sha


@lru_cache
def stubs(domain):
    tree = ast.parse((BASE/domain/"tools.py").read_text())
    return {f.name for f in ast.walk(tree) if isinstance(f, ast.FunctionDef) and isinstance(f.body[-1], ast.Pass)}


class RevisedSession(Session):
    def validate(self, name, args):
        if (self.domain == WH and name == "generateProblemReport"
                and self.values.get("barcode_match") is False and args.get("charge_amount") == 0):
            # 错货短路时没有计费步骤，显式传入上游默认值与省略等价。
            args = {k:v for k,v in args.items() if k != "charge_amount"}
        super().validate(name, args)

    def read(self, name, args):
        if self.domain in (VC, VA) and name in stubs(self.domain):
            with self.lock:
                if any(k in args and args[k] != self.values.get(k) for k in ("video_id", "uploader_id")):
                    self.violations.append((name, "EntityMismatch"))
                    return run.sop.GovernanceObservation.from_text("Rejected: entity mismatch.", is_error=True)
                self.violations.append((name, "UpstreamStub"))
                return run.sop.GovernanceObservation.from_text(
                    "No result: upstream mock tool has no implementation.", is_error=True)
        return super().read(name, args)


def session(case, work):
    if case["index"] == pilot_index(case["domain"]):
        return Session(case, work)
    return RevisedSession(case, work)


@lru_cache
def pilot_index(d):
    return engine.layout(d)[0][0][0]["index"]


def prepare(d, folder, initialize):
    plan, frozen = engine.layout(d)
    if read_json(folder/"manifest.json") != frozen:
        raise ValueError("首版冻结不符")
    revised = dict(protocol="sop-extended-v1.1", original=frozen["plan"][:3],
                   revised=frozen["plan"][3:], module_sha256=sha(Path(__file__)))
    path = folder/"revision.json"
    if not path.exists() and initialize:
        stats = read_json(folder/"audit.json")
        if stats["audited"] != 3 or not all(s["totals"]["sdk_paired"] == 1
                and s["totals"]["api_error"] == 0 for s in stats["arms"].values()):
            raise ValueError("首题尚未完成独立审计")
        if any((folder/k).exists() for k in revised["revised"]):
            raise ValueError("已有其他位置")
        run.save(path, revised)
    if path.exists() and read_json(path) != revised:
        raise ValueError("修订范围变化")
    engine.Session = session
    audit.Session = session
    return plan


def main():
    p = argparse.ArgumentParser()
    p.add_argument("domain", choices=[WH, VC, VA])
    p.add_argument("--workers", type=int, choices=range(1,13), default=6)
    p.add_argument("--stage", choices=["audit","probe","full"], default="audit")
    args = p.parse_args()
    os.umask(0o077)
    engine.check_repo()
    folder = run.ROOT/"runs"/("sop-ext-"+args.domain)
    with (folder/"lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        plan = prepare(args.domain, folder, args.stage != "audit")
        if args.stage != "audit":
            engine.initialize_meter()
            if args.stage == "full":
                for arm in run.ARMS:
                    q = read_json(folder/run.key(plan[1][0],arm)/"result.json")
                    if q["exception"] or not q["llm_calls"]:
                        raise ValueError("修订连通失败")
            todo = run.pending(plan[1:2] if args.stage=="probe" else plan[1:], folder, len(plan)*3)
            with ProcessPoolExecutor(args.workers) as pool:
                active = set()
                while True:
                    while len(active) < args.workers and (job:=next(todo,None)):
                        active.add(pool.submit(engine.worker,*job,folder))
                    if not active:
                        break
                    done, active = wait(active, return_when=FIRST_COMPLETED)
                    for f in done:
                        f.result()
        result = audit.report(args.domain)
        print("AUDITED",args.domain,result["audited"],flush=True)


if __name__ == "__main__":
    main()
