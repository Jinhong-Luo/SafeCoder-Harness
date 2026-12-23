"""只对已返回的文本分类。此处的规则不能用于授权命令执行、跳过核验或复用写操作。"""

from __future__ import annotations

import ast
import json
import math
import re
import shlex
from dataclasses import dataclass
from typing import Literal


@dataclass(frozen=True)
class Evidence:
    """元信息应由执行器提供，不能从模型参数或工具正文认领只读权限。"""

    effect: Literal["read", "write", "verify", "unknown"] = "unknown"
    entity: str = ""
    version: str = ""
    verified: bool = False
    pin: bool = False


@dataclass(frozen=True)
class Review:
    reason: str
    digest: str = ""  # 空串代表整条保护


def dump(value) -> str:
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _query_script(command: str) -> bool:
    """仅 P0 的只读 /input.sqlite 快照。限定单个带引号的 python -c 及已知分析调用。"""
    # shlex 仅作语法检查。拒绝额外 shell 语句、变量和命令替换，允许引号内转义。
    if (
        "$" in command
        or "\x60" in command
        or not re.fullmatch(r"""python3?\s+-c\s+(?:"(?:[^"\\]|\\.)*"|'[^']*')""", command, re.S)
    ):
        return False
    argv = shlex.split(command)
    if len(argv) != 3:
        return False
    tree = ast.parse(argv[2])
    calls = set()
    allowed = set(
        (
            "print len str int float round range list sorted sum min max "
            "head merge groupby mean sum to_string astype to_datetime corr "
            "value_counts reset_index sort_values unique tolist nunique "
            "median count isin size copy crosstab describe isnull dropna "
            "read_sql read_sql_query connect cursor execute fetchall fetchone"
        ).split()
    )
    literals = {
        n.targets[0].id: n.value.value
        for n in tree.body
        if isinstance(n, ast.Assign)
        and len(n.targets) == 1
        and isinstance(n.targets[0], ast.Name)
        and isinstance(n.value, ast.Constant)
        and isinstance(n.value.value, str)
    }
    for node in ast.walk(tree):
        if isinstance(
            node,
            (
                ast.ImportFrom,
                ast.With,
                ast.AsyncWith,
                ast.FunctionDef,
                ast.ClassDef,
                ast.Lambda,
                ast.Delete,
                ast.AsyncFunctionDef,
            ),
        ):
            return False
        if isinstance(node, ast.Import):
            if any(a.name not in {"pandas", "sqlite3", "numpy"} for a in node.names):
                return False
        if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            return False
        if not isinstance(node, ast.Call):
            continue
        fn = node.func
        method = fn.attr if isinstance(fn, ast.Attribute) else fn.id if isinstance(fn, ast.Name) else ""
        if method not in allowed or any(
            k.arg in {None, "file", "buf", "out", "inplace"} for k in node.keywords
        ):
            return False
        calls.add(method)
        arg = node.args[0].value if node.args and isinstance(node.args[0], ast.Constant) else None
        if method == "connect" and (arg != "/input.sqlite" or len(node.args) != 1 or node.keywords):
            return False
        if method in {"execute", "read_sql", "read_sql_query"}:
            if node.args and isinstance(node.args[0], ast.Name):
                label = node.args[0].id
                if (
                    sum(
                        isinstance(n, ast.Name) and n.id == label and isinstance(n.ctx, ast.Store)
                        for n in ast.walk(tree)
                    )
                    == 1
                ):
                    arg = literals.get(label)
            if not isinstance(arg, str) or not re.match(r"(?i)^\s*select\b", arg):
                return False
            if ";" in arg.rstrip().rstrip(";") or re.search(
                r"(?i)\b(load_extension|writefile|attach)\b", arg
            ):
                return False
        if method == "to_string" and node.args:
            return False
    return {"print", "connect"} <= calls and bool(calls & {"execute", "read_sql", "read_sql_query"})


def read_kind(name: str, args: dict, meta: Evidence, p0: bool) -> str:
    if meta.effect == "read":
        return "declared"
    if not p0:
        return ""
    if name == "LOCAL_DB_SQL":
        return "sql"
    if name not in ("Bash", "commerce_cli"):
        return ""
    cmd = args.get("code" if name == "Bash" else "command", "").strip()
    if re.fullmatch(r"(cat|head|tail|ls|wc|stat)(?:[ \t]+[A-Za-z0-9_./-]+)*", cmd):
        if re.search(r"(?i)readme|instructions|specification|requirements|\.md\b", cmd):
            return ""
        return "listing"
    if name == "commerce_cli" and re.fullmatch(
        r"jira issue list(?:[ \t]+--(?:json|all|plain|raw))*", cmd
    ):
        return "entities"
    if name == "Bash" and len(cmd) < 16000 and _query_script(cmd):
        return "snapshot"
    return ""


def table_digest(value: dict) -> str:
    cols, rows = value["columns"], value["rows"]
    if not isinstance(cols, list) or not cols or not isinstance(rows, list) or not rows:
        return ""
    if any(not isinstance(row, list) or len(row) != len(cols) for row in rows):
        return ""
    stats = []
    for col in zip(*rows):
        nums = sorted(v for v in col if type(v) in (int, float) and math.isfinite(v))
        stat = {"nulls": col.count(None)}
        if nums and len(nums) == len(col) - col.count(None):
            stat["min_medianLower_max"] = [nums[0], nums[(len(nums) - 1) // 2], nums[-1]]
        stats.append(stat)
    return dump(
        dict(
            scope="returned rows only",
            columns=cols,
            returned=len(rows),
            truncated=value.get("truncated", "unknown"),
            stats=stats,
        )
    )


def entities_digest(items: list) -> str:
    if not items or not all(isinstance(r, dict) for r in items):
        return ""
    # 对齐同构字段，保留每个实体及其所有值。可逆检查失败则整条保留。
    if not all(r.get("key") or r.get("id") or r.get("order_id") or r.get("sku_id") for r in items):
        return ""
    nested = all(set(r) == {"key", "fields"} and isinstance(r["fields"], dict) for r in items)
    values = [r["fields"] for r in items] if nested else items
    columns = list(values[0])
    if not all(list(v) == columns for v in values):
        return ""
    rows = [[v[k] for k in columns] for v in values]
    rebuilt = [dict(zip(columns, row)) for row in rows]
    data = dict(scope="all returned entities, fields aligned by column", columns=columns, rows=rows)
    if nested:
        data["keys_in_row_order"] = [r["key"] for r in items]
        rebuilt = [dict(key=r["key"], fields=v) for r, v in zip(items, rebuilt)]
    return dump(data) if rebuilt == items else ""


CRITICAL = re.compile(
    r"(?i)evidence[_ -]?id|do not|must not|forbidden|exclude[d]?|duplicate[_ -]?(?:of|by)|"
    r"rollback|unverified|conflict|traceback|exception|failed|error\b|anomal(?:y|ies)|"
    r"refund|settlement|commission|chargeback|禁止|未核验|冲突|退款|异常|不得|排除|结算|佣金"
)


def review(name: str, args: dict, output: str, meta: Evidence, *, p0: bool = False) -> Review:
    if (
        meta.pin
        or meta.effect in ("write", "verify")
        or name
        in {"retrieve_observation", "CreateFile", "EditFile", "Terminate", "submit_report", "make_chart"}
    ):
        return Review("receipt")
    # 工单描述中的故障词不代表工具失败，仅允许可逆的实体列表表示。
    entity_list = output.startswith("exit=0\n[") or output.lstrip().startswith("[")
    if (CRITICAL.search(output) and not entity_list) or "[truncated]" in output:
        return Review("critical")
    try:
        kind = read_kind(name, args, meta, p0)
        if not kind:
            return Review("unknown")
        body = output
        if name in ("Bash", "commerce_cli") or output.startswith("exit="):
            if not output.startswith("exit=0\n"):
                return Review("failure")
            body = output[7:]
        body = body.strip()
        if body.startswith(("{", "[")):
            obj = json.loads(body)
            if isinstance(obj, dict) and {"columns", "rows"} <= obj.keys():
                if set(obj) - {"columns", "rows", "truncated"}:
                    return Review("extra_fields")
                if any(
                    re.search(r"(?i)(^id$|_id$|key|sku|status|currency|amount|state|assignee)", str(col))
                    for col in obj["columns"]
                ):
                    return Review("business")
                text = table_digest(obj)
            elif isinstance(obj, list):
                text = entities_digest(obj)
            else:
                return Review("opaque")
        else:
            # 文本只作定位。键、工单关系、状态和金额行不能仅凭首尾片段代替。
            if re.search(
                r"(?i)\b(?:status|state|version|sku|currency|amount|order_id|priority|assignee)\b|[A-Z]{2,}-\d+|\.png\b",
                body,
            ):
                return Review("business")
            text = dump(
                dict(
                    scope="partial text", lines=len(body.splitlines()), start=body[:340], end=body[-180:]
                )
            )
        if text and output.startswith("exit=0\n"):
            text = "exit=0\n" + text
        return Review(kind, text) if text else Review("opaque")
    except (ValueError, ArithmeticError, SyntaxError, RecursionError, TypeError, AttributeError):
        return Review("parse_error")
