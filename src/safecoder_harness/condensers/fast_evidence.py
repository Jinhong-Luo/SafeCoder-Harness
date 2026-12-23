"""仅分类已经返回的观察，不执行命令，不改变工具权限。"""

import ast
from collections import Counter
import csv
import io
import json
import re
import shlex
from .adaptive_evidence import Evidence, Review, dump, table_digest

# 白名单只用于判定输出是否适合首次缩短。写入和核验由执行器元信息优先指定。
SIMPLE = set(
    "cat head tail ls wc stat pwd cut sort uniq grep rg tr column file du tree jq".split()
)
METHODS = set(
    """print len str int float round range list sorted sum min max head merge
groupby mean std sum to_string astype to_datetime corr value_counts reset_index
sort_values unique tolist nunique median count isin size copy crosstab describe
isnull dropna read_sql read_sql_query connect cursor execute fetchall fetchone
agg cut nlargest nsmallest to_dict DataFrame OLS add_constant fit log summary
append DictReader reader open check_output decode loads split splitlines strip
get lower upper intersection set items keys values enumerate zip join replace""".split()
)
IMPORTS = set(
    "pandas sqlite3 numpy statsmodels.api csv json subprocess collections re".split()
)


def jira_read(args):
    return (
        len(args) >= 3
        and args[:2] == ["jira", "issue"]
        and args[2] in {"list", "view"}
        and all(
            not t.startswith("-")
            or t.split("=")[0]
            in {
                "--json",
                "--all",
                "--plain",
                "--raw",
                "--columns",
                "--no-headers",
                "-q",
                "--jql",
                "-p",
                "--project",
                "--paginate",
                "-s",
                "--status",
            }
            for t in args[3:]
        )
    )


def read_script(src):
    tree = ast.parse(src)
    nodes = list(ast.walk(tree))
    values = {
        n.targets[0].id: n.value.value
        for n in nodes
        if isinstance(n, ast.Assign)
        and len(n.targets) == 1
        and isinstance(n.targets[0], ast.Name)
        and isinstance(n.value, ast.Constant)
    }
    stores = Counter(
        n.id for n in nodes if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)
    )
    sources = set()
    for node in nodes:
        if isinstance(
            node,
            (ast.ImportFrom, ast.FunctionDef, ast.Lambda, ast.ClassDef, ast.Delete),
        ):
            return ""
        if isinstance(node, ast.Import) and any(
            a.name not in IMPORTS for a in node.names
        ):
            return ""
        if isinstance(node, ast.Attribute) and node.attr.startswith("_"):
            return ""
        if not isinstance(node, ast.Call):
            continue
        fn = getattr(node.func, "attr", getattr(node.func, "id", ""))
        if fn not in METHODS or any(
            k.arg
            in {
                None,
                "file",
                "buf",
                "out",
                "inplace",
                "shell",
                "executable",
                "stdout",
                "stderr",
            }
            for k in node.keywords
        ):
            return ""
        args = node.args
        arg = args[0] if args else None
        if fn == "check_output":
            argv = ast.literal_eval(arg)
            if (
                len(args) != 1
                or node.keywords
                or not isinstance(argv, list)
                or not jira_read(argv)
            ):
                return ""
            sources.add("jira")
        elif fn == "open":
            if (
                not args
                or len(args) > 2
                or any(
                    k.arg not in ("mode", "encoding", "newline", "errors")
                    for k in node.keywords
                )
            ):
                return ""
            modes = args[1:] + [k.value for k in node.keywords if k.arg == "mode"]
            if any(ast.literal_eval(m) not in ("r", "rt", "rb") for m in modes):
                return ""
            sources.add("file")
        elif fn == "connect":
            if (
                len(args) != 1
                or node.keywords
                or ast.literal_eval(arg) != "/input.sqlite"
            ):
                return ""
            sources.add("db")
        elif fn in ("execute", "read_sql", "read_sql_query"):
            if isinstance(arg, ast.Name) and stores[arg.id] == 1:
                sql = values.get(arg.id)
            elif isinstance(arg, ast.JoinedStr) and all(
                isinstance(v, ast.Constant)
                or (isinstance(v, ast.FormattedValue) and isinstance(v.value, ast.Name))
                for v in arg.values
            ):
                sql = "".join(
                    v.value if isinstance(v, ast.Constant) else "field"
                    for v in arg.values
                )
            else:
                sql = ast.literal_eval(arg)
            if (
                not isinstance(sql, str)
                or not re.match(r"(?is)^\s*(select|with)\b", sql)
                or re.search(
                    r"(?i);|\b(insert|update|delete|create|attach|load_extension|writefile|drop|pragma)\b",
                    sql.strip().removesuffix(";"),
                )
            ):
                return ""
            sources.add("sql")
        elif fn == "to_string" and args:
            return ""
    if "sql" in sources and "db" not in sources:
        return ""
    return "query" if sources else ""


def operation(name, args):
    if name == "LOCAL_DB_SQL":
        return "sql"
    if name not in {"Bash", "commerce_cli"}:
        return ""
    cmd = args.get("code" if name == "Bash" else "command", "").strip()
    if not cmd or "$" in cmd or chr(96) in cmd:
        return ""
    # 多行 python -c 可以含有比较式。禁止在引号之外追加 shell 操作。
    if re.fullmatch(r"""python3?\s+-c\s+(?:"(?:[^"\\]|\\.)*"|'[^']*')""", cmd, re.S):
        return read_script(shlex.split(cmd)[2])
    if re.search(r"[\r\n;&<>]", cmd):
        return ""
    for pipe in cmd.split("|"):
        parts = shlex.split(pipe)
        if not parts:
            return ""
        if jira_read(parts):
            continue
        if parts[0] not in SIMPLE:
            return ""
        if any(
            re.match(r"^(-o|--output|--pre|--files-from|--compress-program)", a)
            for a in parts[1:]
        ):
            return ""
    return "listing"


def entity_index(items):
    if not items or not all(isinstance(x, dict) for x in items):
        return ""
    fields = [x.get("fields", x) for x in items]
    if not all(isinstance(x, dict) for x in fields):
        return ""
    keys = [
        next((x[k] for k in ("key", "id", "order_id", "sku_id") if k in x), None)
        for x in items
    ]
    if any(k is None for k in keys):
        return ""

    def scalar(value):
        if isinstance(value, dict):
            return value.get("name", value.get("key", value))
        return value

    columns = list(dict.fromkeys(k for x in fields for k in x))
    keep = [
        k
        for k in columns
        if re.search(
            r"(?i)status|state|duplicate|link|amount|currency|priority|assignee|order_id|sku|refund|summary",
            k,
        )
    ]
    index = []
    for key, x in zip(keys, fields):
        row = [scalar(x.get(k)) for k in keep]
        index.append([key, *row])
    return dump(
        dict(
            scope="returned entities, selected fields; retrieve full details before editing",
            count=len(items),
            schema=columns,
            columns=["id", *keep],
            rows=index,
        )
    )


def digest(body):
    text = body.strip()
    if text.startswith(("{", "[")):
        try:
            obj = json.loads(text)
        except json.JSONDecodeError:
            obj = None
        if (
            isinstance(obj, dict)
            and {"columns", "rows"} <= obj.keys()
            and not set(obj) - {"columns", "rows", "truncated"}
        ):
            return table_digest(obj)
        if isinstance(obj, list):
            value = entity_index(obj)
            if value:
                return value
    lines = text.splitlines()
    # 只缩短可见视图，带编号的正文始终可回读。指定样例范围，避免把截取行当全量统计。
    if len(lines) > 2 and "," in lines[0]:
        rows = list(csv.reader(io.StringIO(text)))
        if rows and len(rows[0]) >= 2 and all(len(r) == len(rows[0]) for r in rows):
            return dump(
                dict(
                    scope="returned CSV, examples only",
                    columns=rows[0],
                    returned=len(rows) - 1,
                    first=rows[1:3],
                    last=rows[-1:],
                )
            )
    clean = "\n".join(re.sub(r"[ \t]+", " ", x).strip() for x in lines)
    if len(clean) <= 1000:
        return dump(dict(scope="whitespace normalized", text=clean))
    signals = list(
        dict.fromkeys(
            x[:160]
            for x in clean.splitlines()
            if re.search(
                r"(?i)\b(must not|do not|forbidden|exclude|duplicate[s_ ]|error|exception|failed)\b|禁止|不得|排除",
                x,
            )
        )
    )
    return dump(
        dict(
            scope="partial text; retrieve for exact values",
            lines=len(lines),
            start=clean[:420],
            signals=signals[:3],
            end=clean[-220:],
        )
    )


def fast_review(name, args, output, meta: Evidence, *, p0=False):
    if (
        meta.pin
        or meta.effect in ("write", "verify")
        or name
        in {
            "retrieve_observation",
            "CreateFile",
            "EditFile",
            "Terminate",
            "submit_report",
            "make_chart",
        }
    ):
        return Review("receipt")
    try:
        head, sep, body = output.partition("\n")
        status = re.fullmatch(r"(?:exit|exit_code)\s*[:=]\s*(-?\d+)", head.strip())
        if status and int(status[1]) != 0:
            return Review("failure")
        if name in {"commerce_cli", "Bash"} and not status:
            return Review("missing_exit")
        kind = (
            "declared" if meta.effect == "read" else operation(name, args) if p0 else ""
        )
        if not kind:
            return Review("unclassified")
        summary = digest(body if status else output)
        return (
            Review(kind, ("exit=0\n" if status else "") + summary)
            if summary
            else Review("opaque")
        )
    except (
        SyntaxError,
        ValueError,
        TypeError,
        AttributeError,
        RecursionError,
        csv.Error,
        OverflowError,
    ):
        return Review("parse_error")
