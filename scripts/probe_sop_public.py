"""只在固定的官方 GitHub 版本上离线检查工具可加载性和字段依赖，排除模型成绩。"""
import ast
import contextlib
import csv
import importlib.util
import io
import json
import random
import subprocess
import sys
from collections import Counter
from freeze_sop_public import DATA, GIT

REPO = DATA / "upstream"
SRC = REPO / "src"
BASE = SRC / "amazon_sop_bench/benchmarks/data"


def inspect_domain(path):
    spec = json.loads((path / "toolspecs.json").read_text())
    meta = json.loads((path / "metadata.json").read_text())
    labels = set(meta["output_columns"])
    text = (path / "tools.py").read_text()
    tree = ast.parse(text)
    refs = {n.value for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)}
    cls = next(n.name for n in tree.body if isinstance(n, ast.ClassDef) and n.name.endswith("Manager"))
    with (path / "test_set_with_outputs.csv").open(newline="", encoding="utf-8-sig") as f:
        rows = list(csv.DictReader(f))
    stats = dict(rows=len(rows), tools=len(spec), label_literals=sorted(labels & refs),
                 missing_outputs=sorted(labels - set(rows[0])), random=text.count("random."),
                 clock=text.count("datetime.now("), uuid=text.count("uuid.uuid4("))
    random.seed(20261221)
    module = importlib.util.spec_from_file_location(path.name, path / "tools.py")
    tools = importlib.util.module_from_spec(module)
    sys.modules[path.name] = tools
    module.loader.exec_module(tools)
    instance = getattr(tools, cls)()
    stats["loaded"] = True
    allowed = set(meta.get("input_columns", [])) - labels
    probes = Counter()
    for item in spec:
        tool = item["toolSpec"]
        schema = tool["inputSchema"]["json"]
        names = schema.get("required", [])
        if not names or not set(names) <= allowed or not set(names) <= set(rows[0]):
            continue
        # 仅用元数据允许的首步字段，绝不以输出列补全依赖。
        try:
            args = {k: {"integer": int, "number": float}.get(
                schema["properties"][k].get("type"), str)(rows[0][k]) for k in names}
            value = instance.process_tool_call(tool["name"], args)
            probes["error_return" if isinstance(value, dict) and "error" in value else "returned"] += 1
        except Exception as e:
            probes[type(e).__name__] += 1
    stats["first_row_probes"] = dict(probes)
    return stats


if __name__ == "__main__":
    def git(*args):
        return subprocess.check_output(["git", "-C", str(REPO), *args], text=True).strip()

    if git("rev-parse", "HEAD") != GIT or git("status", "--porcelain"):
        raise ValueError("需使用干净的固定上游版本")
    sys.path.insert(0, str(SRC))
    result = {}
    for folder in sorted(BASE.iterdir()):
        if (folder / "tools.py").exists():
            with contextlib.redirect_stdout(io.StringIO()):
                try:
                    result[folder.name] = inspect_domain(folder)
                except Exception as e:
                    result[folder.name] = dict(failure=type(e).__name__, dependency=getattr(e, "name", None))
    print(json.dumps(result, indent=2))
