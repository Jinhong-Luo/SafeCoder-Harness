"""冻结 Amazon SOP-Bench 发布文件，保留有冲突的 CSV 槽位，不用无标签副本扩充分母。"""
import argparse
import csv
import hashlib
import json
import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import urlopen
from time import sleep

REV = "92633eae202fbf66cceb374c6ad55da41ca693b6"
GIT = "f6d43858b94cf439854038101bce0eecd3e16eae"
URL = "https://huggingface.co/datasets/amazon/sop-bench/resolve/" + REV + "/"
ROOT = Path(__file__).resolve().parents[1]
DATA = ROOT / "runs/sop-public"
LOCK = ROOT / "results/sop_public_lock.json"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def fetch(name):
    path = DATA / name
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    for attempt in range(4):
        try:
            with urlopen(URL + name, timeout=35) as response:
                raw = response.read()
                if not raw or (name.endswith(".jpg") and not raw.startswith(b"\xff\xd8")):
                    raise ValueError(name)
            tmp = path.with_suffix(".part")
            tmp.write_bytes(raw)
            tmp.replace(path)
            return
        except OSError:
            if attempt == 3:
                raise
            sleep(2 ** attempt)


def inventory(root):
    meta = json.loads((root / "meta.json").read_text())
    if meta["sha"] != REV:
        raise ValueError("数据版本变化")
    return sorted(s["rfilename"] for s in meta["siblings"] if s["rfilename"].startswith("data/"))


def records(path):
    with path.open(encoding="utf-8-sig", newline="") as f:
        return list(csv.reader(f, strict=True))


def freeze(root):
    files = {name: sha(root / name) for name in inventory(root)}
    tasks, domains = [], {}
    for name in files:
        if not name.endswith("/test_set_with_outputs.csv"):
            continue
        path = root / name
        domain = path.parent.name
        table = records(path)
        email = domain == "email_intent"
        if email:
            github = root / "upstream/src/amazon_sop_bench/benchmarks" / name
            if (len(table) != 196 or [len(r) for r in table] != [1]+[21]*6+[1]+[10]*187+[1]
                    or table[8:195] != records(github)):
                raise ValueError("邮件冲突结构或 GitHub 对照发生变化")
        elif any(len(r) != len(table[0]) for r in table):
            raise ValueError(name)
        domains[domain] = dict(slots=len(table)-1, fields=table[8 if email else 0],
                               alternative_fields=table[1] if email else [])
        for i in range(1, len(table)):
            status = "record"
            if email and i <= 8 or email and i == 195:
                status = "other_schema" if 2 <= i <= 6 else "conflict_marker_or_header"
            key = hashlib.sha256(f"{REV}/{domain}/{i}".encode()).hexdigest()[:20]
            tasks.append(dict(key=key, domain=domain, index=i, status=status))
    if len(domains) != 14 or len(tasks) != 2163 or len(set(t["key"] for t in tasks)) != len(tasks):
        raise ValueError("发布清单异常")
    return dict(revision=REV, upstream=GIT, files=files, domains=domains,
                tasks_sha256=hashlib.sha256(json.dumps(tasks, sort_keys=True).encode()).hexdigest()), tasks


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--download", action="store_true")
    parser.add_argument("--init", action="store_true")
    args = parser.parse_args()
    os.umask(0o077)
    DATA.mkdir(exist_ok=True, parents=True)
    if args.download:
        if not (DATA / "meta.json").exists():
            with urlopen("https://huggingface.co/api/datasets/amazon/sop-bench/revision/" + REV) as r:
                (DATA / "meta.json").write_bytes(r.read())
        with ThreadPoolExecutor(5) as pool:
            list(pool.map(fetch, inventory(DATA)))
    lock, tasks = freeze(DATA)
    if args.init:
        with LOCK.open("x") as f:
            json.dump(lock, f, indent=2)
            f.write("\n")
    if lock != json.loads(LOCK.read_text()):
        raise ValueError("冻结清单不符")
    (DATA / "tasks.json").write_text(json.dumps(tasks, indent=2))
    print(len(lock["files"]), len(tasks), lock["tasks_sha256"])
