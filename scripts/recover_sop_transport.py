"""只恢复网关明确拒绝且尚未产生任何模型输出和工具动作的请求。"""
import argparse
import fcntl
import json
import os
from pathlib import Path


def eligible(folder):
    def load(name):
        return json.loads((folder / (name + ".json")).read_text())

    r = load("result")
    if r["llm_calls"] or r["codes"] != ["LLMRateLimitError"] or r["exception"] != "ConversationRunError":
        return False
    requests = [json.loads(p.read_text()) for p in folder.glob("requests/**/*.json")]
    state = load("state")
    return (not load("usage") and not load("calls") and not state["audit_log"]
            and not state["decisions"] and not state["violations"] and not (folder / "ledger.json").exists()
            and all(e["kind"] in ("SystemPromptEvent","ConversationErrorEvent") or
                    (e["kind"] == "MessageEvent" and e["source"] == "user") for e in load("events"))
            and bool(requests) and all("error" in q and "response" not in q for q in requests))


def recover(batch):
    with (batch / "lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        plan = json.loads((batch/"manifest.json").read_text())["plan"]
        rejected = batch.parent / (batch.name+"-rejected")
        rejected.mkdir(exist_ok=True, mode=0o700)
        for name in plan:
            if Path(name).name != name:
                raise ValueError(name)
            folder = batch/name
            if (folder/"result.json").exists() and eligible(folder):
                target = rejected/name
                if not target.exists():
                    folder.rename(target)
                    print(name, "429，无模型输出，保留原记录后开放一次补发")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--batch", required=True)
    args = parser.parse_args()
    if not args.batch.startswith("sop3-") or not args.batch.replace("-", "").isalnum():
        parser.error("批次无效")
    os.umask(0o077)
    recover(Path(__file__).resolve().parents[1]/"runs"/args.batch)
