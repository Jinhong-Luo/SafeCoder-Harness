"""三题 A/F 配对。默认只做离线检查，显式批准金额并启用独立私有转发后才允许联网。"""

import fcntl
import hashlib
import json
import os
import subprocess
import sys
import tempfile
from contextlib import ExitStack, contextmanager
from pathlib import Path

import run_gemini_stage2 as api

BASE = api.FOLDER / "gemini-fast3"
# 原题编号只用于沿用 DA 和 Commerce 的动作边界，不复用旧工作目录或配额。
ORDER = {
    13: (15, "A"),
    14: (15, "F"),
    19: (20, "F"),
    20: (20, "A"),
    22: (22, "A"),
    23: (22, "F"),
}
MAX_JPY = 250


def plan():
    raw = (api.FOLDER / "dev15.private.json").read_bytes()
    if (
        hashlib.sha256(raw).hexdigest()
        != "db4ee7314b43237ca88af8a6780f5881b40c61a84a4d6cd6bd8f9c5c15cb2006"
    ):
        raise ValueError("排期变化")
    positions = json.loads(raw)["phases"][1]["positions"]
    expected = [
        "dacomp-034",
        "cli-commerce-skincare-order-reconciliation",
        "cli-jira-supplier-defect-triage",
    ]
    items = {}
    for index, (source, arm) in ORDER.items():
        p = positions[source - 1]
        if (
            p["arm"] != "full_history"
            or p["task"] != expected[[15, 20, 22].index(source)]
        ):
            raise ValueError("三题身份不匹配")
        items[index] = {**p, "arm": arm}
    return items


def serve(index, check):
    from pair_worker import prepared, serve as serve_tools
    from safecoder_harness.condensers.fast_archive import EntrySession

    prepared()
    row = plan()[index]
    sys.path.insert(1, str(api.FOLDER / "sources" / row["dataset"]))
    with ExitStack() as stack:
        if check:
            private = Path(
                stack.enter_context(tempfile.TemporaryDirectory(dir=api.FOLDER))
            )
        else:
            private = BASE / f"{index:02}"
            private.mkdir(mode=0o700, exist_ok=False)
        archive = EntrySession(private / "observations") if row["arm"] == "F" else None
        serve_tools({**row, "arm": "full_history"}, private, stack, archive=archive)


@contextmanager
def worker(index, check):
    env = dict(
        HOME=str(api.FOLDER),
        PATH="/usr/bin:/bin",
        LANG="C.UTF-8",
        OPENHANDS_SUPPRESS_BANNER="1",
        LITELLM_LOCAL_MODEL_COST_MAP="True",
        KPI_ENGINE="v2",
        OPENBLAS_NUM_THREADS="1",
        OMP_NUM_THREADS="1",
        PYTHONPATH=f"{api.FOLDER}/deps:{api.ROOT}/src",
    )
    with subprocess.Popen(
        [
            str(api.ROOT / ".venv/bin/python"),
            "-B",
            str(Path(__file__).resolve()),
            str(index),
            "check-worker" if check else "live-worker",
        ],
        env=env,
        cwd=api.ROOT,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        encoding="utf-8",
    ) as proc:

        def call(**data):
            if data:
                proc.stdin.write(json.dumps(data) + "\n")
                proc.stdin.flush()
            line = proc.stdout.readline()
            if not line:
                raise RuntimeError("工作进程中止")
            return json.loads(line)

        try:
            yield call
        finally:
            proc.stdin.close()
            if proc.wait(timeout=120):
                raise RuntimeError("工作进程退出异常")


def check_only():
    # 只启动断网环境，核验两臂的工具定义与初始消息，不派发模型请求或业务动作。
    seen = {}
    for i, r in plan().items():
        with worker(i, True) as call:
            init = call()
            if seen.setdefault(r["task"], init) != init or call(view=True) != {}:
                raise ValueError("配对初始输入不一致")
            if not any(t["name"] == "retrieve_observation" for t in init["specs"]):
                raise ValueError("回读工具不可用")
        print(i, r["arm"], r["task"], "ready", flush=True)


def live(cap):
    if not 0 < cap <= MAX_JPY or os.getenv("P0_PRIVATE_SOCKET") != "1":
        raise ValueError("需单独批准本次日元上限及私有连接")
    if (
        BASE.resolve() != BASE
        or BASE.stat().st_uid != os.getuid()
        or BASE.stat().st_mode & 0o077
    ):
        raise PermissionError("目录权限不正确")
    if not (BASE / "google-stage2.sock").is_socket():
        raise ValueError("没有私有连接")
    api.BASE = BASE
    api.LOG = BASE / "ledger.jsonl"
    api.LIMIT = cap * 1_000_000_000 // 200
    with (BASE / ".lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        manifest = dict(
            positions=list(plan().items()),
            model=api.MODEL,
            limit_jpy=cap,
            rate=200,
            entry=4000,
            judges=False,
        )
        path = BASE / "plan.json"
        if path.exists():
            if path.read_text() != json.dumps(manifest):
                raise ValueError("预算或计划改变")
        else:
            with path.open("x") as f:
                f.write(json.dumps(manifest))
        for index in ORDER:
            folder = BASE / f"{index:02}"
            if (folder / "end.json").exists():
                continue
            if folder.exists():
                raise RuntimeError("存在未结束的会话，禁止自动重复执行")
            if api.spent() + api.RESERVE > api.LIMIT or (BASE / "STOP").exists():
                break
            with worker(index, False) as call:
                api.episode(index, call)


if __name__ == "__main__":
    os.umask(0o077)
    args = sys.argv[1:]
    if args == ["--check"]:
        check_only()
    elif len(args) == 2 and args[1] in {"live-worker", "check-worker"}:
        serve(int(args[0]), args[1] == "check-worker")
    elif len(args) == 2 and args[0] == "--approved-fast3-jpy":
        live(int(args[1]))
    else:
        print(json.dumps(plan()))
