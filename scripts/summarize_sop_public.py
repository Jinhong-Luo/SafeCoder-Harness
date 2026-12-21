"""只发布聚合计数、差值和按配置的缺失原因，不导出任何对话或原始业务字段。"""
import argparse
import json
import math
import statistics
from collections import defaultdict, Counter
from pathlib import Path

from audit_sop_full import read, summarize, paired_stats, check, ratio
from run_sop_full import ROOT, ARMS, save
from sop_extended import DOMAINS, config, VA, DG
from freeze_sop_public import DATA

STAGE = ROOT/"runs/sop3-dec21"
EXCLUDED = {"aircraft_inspection":112, "patient_intake":66}
DISPLAY = {"full_history":"完整历史", "sliding_mask":"逐次遮蔽", "batched_mask":"分批遮蔽"}


def currency(counts, discount=True):
    if discount and counts["cache"] is None:
        return None
    return round((.5*counts["prompt"] + 2*counts["output"] - (.48*counts["cache"] if discount else 0))/1e6, 6)


def wilson(s, n):
    if not n:
        return None
    p = s/n
    z = 1.959964
    mid = p+z*z/(2*n)
    err = z*math.sqrt((p*(1-p)+z*z/(4*n))/n)
    return [round(max(0, mid-err)/(1+z*z/n),6), round(min(1+z*z/n, mid+err)/(1+z*z/n),6)]


def group(pairs):
    result = {}
    for arm in ARMS:
        stats = summarize([p[arm] for p in pairs])
        totals = stats["totals"]
        stats["tsr95"] = wilson(totals["success"], stats["n"])
        stats["estimate_cny"] = currency(totals)
        stats["uncached_cny"] = currency(totals, False)
        result[arm] = stats
    return dict(arms=result, paired=paired_stats(pairs))


def collect(extended):
    folders = [STAGE] + ([ROOT/"runs"/("sop-ext-"+d) for d in DOMAINS] if extended else [])
    private, buckets, domains = {}, defaultdict(list), defaultdict(list)
    oracle = {}
    for f in folders:
        audit, manifest, rows = [read(f/(s+".json")) for s in ("audit","manifest","audit_rows")]
        check(not audit["missing"] and len(rows)==audit["audited"]==audit["planned"]
              and set(rows)==set(manifest["plan"]), "缺失位置，不发布全量报告")
        for name, row in rows.items():
            domain, index, arm = name.split("-")
            check(row["domain"]==domain and int(index)==row["index"], "领域或行号不一致")
            check(arm not in private.setdefault((domain,index),{}), "重复位置")
            private[domain,index][arm] = row
            if row["api_error"]:
                raise ValueError("存在通信异常，需先分析")
            oracle[domain] = (len(config(domain)[2]) if domain in DOMAINS else
                              8 if domain=="know_your_business" else 4)
    for (domain, index), p in private.items():
        check(set(p)==set(ARMS), "配对不齐")
        domains[domain].append(p)
        buckets["all"].append(p)
        buckets["tool_count_le4" if oracle[domain]<=4 else "tool_count_5to7" if oracle[domain]<8 else "tool_count_ge8"].append(p)
        buckets["baseline_calls_le7" if p[ARMS[0]]["llm"]<=7 else "baseline_calls_gt7"].append(p)
        buckets["sliding_reread" if p[ARMS[1]]["retrieve"] else "sliding_no_reread"].append(p)
        buckets["batched_reread" if p[ARMS[2]]["retrieve"] else "batched_no_reread"].append(p)
    check(len(private) == (1976 if extended else 288), "任务分母")
    missing = []
    for task in read(DATA/"tasks.json"):
        d, i = task["domain"], task["index"]
        canonical = i-8 if d=="email_intent" else i
        if task["status"] != "record":
            reason = task["status"]
        elif d in EXCLUDED:
            reason = "tools_read_reference_columns"
        elif (d, str(canonical).zfill(4)) not in private:
            reason = "phase_two"
        else:
            continue
        missing.append(dict(domain=d, index=i, reason=reason))
    check(len(missing)+len(private)==2163, "清单分母")
    save(STAGE/("missing_public_"+str(len(private))+".json"), missing)
    return dict(tasks=len(private), positions=3*len(private),
                missing=Counter(x["reason"] for x in missing),
                domains={k:group(v) for k,v in domains.items()},
                slices={k:group(v) for k,v in buckets.items() if v})


def pct(x):
    return "—" if x is None else f"{100*x:.2f}%"


def chart(data):
    arms = data["slices"]["all"]["arms"]
    parts = ['<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 960 472">',
             '<rect width="960" height="472" fill="#f5f7fa"/>',
             '<g font-family="Arial,Microsoft YaHei,sans-serif" fill="#12243b">',
             f'<text x="32" y="42" font-size="22" font-weight="bold">SOP-Bench · {data["tasks"]} 题配对对照</text>']
    for i, (k, title) in enumerate([("joint","联合通过率"),("avg_tokens","每题输入与输出 token"),
                                    ("prefix_break","本地前缀中断率"),("cache_read","API 加权缓存读取占比")]):
        x, y = 32+(i%2)*460, 88+(i//2)*190
        parts.append(f'<text x="{x}" y="{y}" font-size="17" font-weight="bold">{title}</text>')
        vals = [r["avg_tokens"] if k=="avg_tokens" else r["rates"][k] for r in arms.values()]
        m = max(vals) if k=="avg_tokens" else 1
        for j, (label, value, fill) in enumerate(zip(DISPLAY.values(), vals, ["#536782","#c56b20","#007869"])):
            yy = y+22+36*j
            display = f"{value:,.0f}" if k=="avg_tokens" else pct(value)
            parts.extend([f'<text x="{x}" y="{yy+15}" font-size="14">{label}</text>',
                          f'<rect x="{x+78}" y="{yy}" width="250" height="18" fill="#e2e8ef"/>',
                          f'<rect x="{x+78}" y="{yy}" width="{250*(value or 0)/m:.2f}" height="18" fill="{fill}"/>',
                          f'<text x="{x+343}" y="{yy+15}" font-size="14">{display}</text>'])
    parts.append('<text x="32" y="452" font-size="13">比率轴为 0–100%，token 轴从零起。前缀中断来自本地视图，缓存读取来自 API 回包。</text></g></svg>')
    return "\n".join(parts)


def tables(data):
    lines = [f'# 三种历史策略的实测结果（{data["tasks"]} 题，{data["positions"]} 次会话）',
             '', '![配对实验图](sop_'+str(data["tasks"])+'.svg)', '',
             '详见[冻结协议与计分定义](SOP_PUBLIC_PROTOCOL.md)。所有数值来自逐会话审计，未重答模型失败题。TSR 使用官方比较器，联合通过要求正常结束、精确匹配、工具配对和流程合规。费用为刊例价估算。', '',
             '## 业务结果', '',
             '| 配置 | 历史 | 题数 | TSR | ECR | C-TSR | 业务流程 / 严格流程 | 精确 | 证据一致 | 联合 | 工具错误 | 耗尽 | 重复提交 |',
             '|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|']
    for d, group_data in [("合计",data["slices"]["all"]), *data["domains"].items()]:
        for a,s in group_data["arms"].items():
            rates = s["rates"]
            lines.append(f'| {d} | {DISPLAY[a]} | {s["n"]} | '+" | ".join((pct(rates[k])+" / "+pct(rates["strict_sop"])) if k=="sop" else pct(rates[k]) for k in
                ("success","completed","conditional","sop","exact","evidence","joint","tool_error","exhausted","duplicate"))+" |")
    lines.extend(["", "## 上下文与延迟", "",
        "| 分组 | 历史 | 输入 | 输出 | 缓存读取 | 加权占比 | 每题 token | 每题模型 / 工具调用 | 字符总量 / 峰值 | 中断 / 相邻视图 | LCP | 遮蔽 | 成功回读 / 请求 | P50 / P95 秒 | 估算元 |",
        "|---|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"])
    for d,g in [*data["slices"].items(), *data["domains"].items()]:
        for a,s in g["arms"].items():
            t, r = s["totals"], s["rates"]
            lines.append(f'| {d} | {DISPLAY[a]} | {t["prompt"]:,} | {t["output"]:,} | {t["cache"]} | {pct(r["cache_read"])} | '
                         f'{s["avg_tokens"]:,.1f} | {s["avg_calls"]:.2f} / {s["avg_tools"]:.2f} | {t["chars"]:,} / {s["peak"]:,} | '
                         f'{t["breaks"]} / {t["adjacent"]} | {pct(r["weighted_lcp"])} | {t["masked"]} | {t["retrieved"]} / {t["retrieve"]} | '
                         f'{s["p50"]:.2f} / {s["p95"]:.2f} | {s["estimate_cny"]} |')
    lines.extend(["", "## 逐题配对差值", "", "正数表示前一组更高。区间为按题重采样的 95% 百分位区间，未对多重比较校正。", "",
                  "| 分组 | 对比 | 题数 | TSR 差 / 95% 区间（百分点） | 联合通过净增题数 | 平均 token 差 | 平均模型调用差 | 平均中断差 |",
                  "|---|---|---:|---:|---:|---:|---:|---:|"])
    for d,g in [*data["slices"].items(), *data["domains"].items()]:
        for pair, p in g["paired"].items():
            x, y = pair.split(" minus ")
            lo, hi = p["success"]["bootstrap95"]
            lines.append(f'| {d} | {DISPLAY[x]} − {DISPLAY[y]} | {p["n"]} | {100*p["success"]["mean"]:+.2f} [{100*lo:.2f}, {100*hi:.2f}] | '
                         f'{p["joint"]["positive"]-p["joint"]["negative"]:+d} | {p["prompt"]["mean"]+p["output"]["mean"]:+.1f} | '
                         f'{p["llm"]["mean"]:+.2f} | {p["breaks"]["mean"]:+.2f} |')
    return "\n".join(lines)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--extended", action="store_true")
    args = parser.parse_args()
    obj = collect(args.extended)
    stem = "sop_"+str(obj["tasks"])
    save(ROOT/"results"/(stem+".json"),obj)
    (ROOT/"docs"/(stem+".svg")).write_text(chart(obj)+"\n")
    (ROOT/"docs"/(stem+".md")).write_text(tables(obj)+"\n")
