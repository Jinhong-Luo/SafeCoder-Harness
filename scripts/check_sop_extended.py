"""无模型的扩展配置工具契约检查。不会被真实运行器导入。"""
import tempfile
import csv
from collections import Counter
from sop_extended import (DOMAINS, CS, EM, WH, Session, check_repo, cases, register,
                          config, prompt, Path, json, run, read_json, BASE)


def check_domain(d):
    actions = register(d)
    counts = Counter()
    for case in cases(d):
        counts["rows"] += 1
        assert not set(case["inputs"]) & set(case["expected"])
        assert prompt(case) == prompt({**case, "expected": {"unseen": "x"}})
        with tempfile.TemporaryDirectory() as work:
            s = Session(case, Path(work))
            if d == EM:
                with open(s.manager.dataset_file_path, newline="") as f:
                    source = next(csv.DictReader(f))
                assert all(source[k] == v for k,v in s.initial.items())
            while True:
                steps = s.expected_steps()
                if d == EM:
                    steps = [t for t in actions if "image" not in t]
                remaining = [n for n in steps if n not in s.results]
                if not remaining:
                    if "predicted_object" in s.values and s.values["predicted_object"] is None:
                        counts["missing_predicted_object"] += 1
                    else:
                        counts["complete"] += 1
                    if s.no_sds:
                        counts["missing_sds"] += 1
                    break
                name = remaining[0]
                values = s.values.copy()
                if d == WH:
                    values.update(problem_type=s.problems, current_status="Pending")
                required = config(d)[2][name]["inputSchema"]["json"]["required"]
                try:
                    args = actions[name](**{k:values[k] for k in required})
                    result = s.invoke(name, args.model_dump(exclude_none=True, exclude={"kind"}))
                    counts["replies"] += 1
                except Exception as exc:
                    counts[name+"_"+type(exc).__name__] += 1
                    break
    return dict(counts)


if __name__ == "__main__":
    import subprocess, sys
    check_repo()
    if len(sys.argv)>1:
        print(json.dumps(check_domain(sys.argv[1])))
    else:
        result = {}
        for d in DOMAINS:
            result[d] = json.loads(subprocess.check_output([sys.executable, __file__, d]))
            print(d, result[d], flush=True)
        run.save(run.DATA / "offline_extended.json", result)
