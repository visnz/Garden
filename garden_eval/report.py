"""Offline blind-review exports. Private identities and tariffs live in the mapping."""

import csv
import html
import json
import statistics
from collections import defaultdict
from decimal import Decimal
from itertools import groupby

from .api import ZERO, encode


ROLES = {"check": "连通测试", "character": "角色", "world": "世界", "summary": "摘要", "state": "状态"}


def labeled(job, meta):
    character, world = meta["pairs"][job["pair"]]
    aliases = meta["aliases"]
    return (f"{aliases[character]} / {aliases[world]}", aliases[character if job["role"] == "character" else world])


def anon(obj, names):
    if isinstance(obj, str):
        for name in sorted(names, key=len, reverse=True):
            obj = obj.replace(name, names[name])
        return obj
    if isinstance(obj, list):
        return [anon(value, names) for value in obj]
    if isinstance(obj, dict):
        return {key: anon(value, names) for key, value in obj.items()}
    return obj


def write(path, content):
    path.write_text(content, encoding="utf-8")


def markdown_text(text):
    return text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def outcome(check):
    return "；".join(check.get("hard", []) + check.get("errors", [])) or "通过机器断言"


def report(ledger):
    meta = ledger.metadata
    out = ledger.out
    aliases = meta["aliases"]
    aliases_by_name = {}
    mapping = {}
    for name, alias in aliases.items():
        profile = meta["models"][name]
        aliases_by_name.update({name: alias, profile["model_id"]: alias, profile["version"]: alias})
        mapping[alias] = profile
    for provider, p in meta["providers"].items():
        aliases_by_name[p["base_url"]] = "[已隐藏接入点]"
        aliases_by_name[p["api_key_env"]] = "[已隐藏凭据名]"
        if provider != "deepseek":
            aliases_by_name[provider] = "[已隐藏供应商]"
    aliases_by_name.update({"deepseek": "[已隐藏供应商]", "DeepSeek": "[已隐藏供应商]",
                            "Qwen": "[已隐藏供应商]", "qwen": "[已隐藏供应商]"})

    raw_dir = out / "raw"
    raw_dir.mkdir(exist_ok=True)
    totals = defaultdict(list)
    attempts = []
    for row in ledger.rows():
        identity = json.loads(row["identity"])
        pair, label = labeled(identity, meta)
        req = anon(json.loads(row["request"]), aliases_by_name)
        req.pop("profile", None)
        if "thinking" in req:
            req["reasoning_mode"] = req.pop("thinking").get("type")
        if "enable_thinking" in req:
            req["reasoning_mode"] = "enabled" if req.pop("enable_thinking") else "disabled"
        res = anon(json.loads(row["result"]), aliases_by_name) if row["result"] else None
        attempt = {**{k: v for k, v in identity.items() if k != "pair"}, "pair": pair, "model": label,
                   "attempt": row["attempt"], "started_utc": row["started"], "request": req,
                   "reserved_cny": row["reserved"], "budget_used_cny": row["charged"] or row["reserved"],
                   "response": res}
        totals[label].append(attempt)
        attempts.append(attempt)
    attempts.sort(key=lambda row: (row["case"], row["pair"], row["sample"], row["day"], row["role"], row["attempt"]))
    write(raw_dir / "attempts.jsonl", "".join(encode(row) + "\n" for row in attempts))
    rows = []
    for check in ledger.checks():
        pair, label = labeled(check, meta)
        rows.append(anon({**check, "pair": pair, "model": label}, aliases_by_name))
    rows.sort(key=lambda row: (row["case"], row["pair"], row["sample"], row["day"], row["role"]))
    write(raw_dir / "checks.jsonl", "".join(encode(row) + "\n" for row in rows))
    review_html = generate_review(out, attempts, rows)
    write(out / "model_mapping.json", json.dumps(mapping, ensure_ascii=False, indent=2))
    keep = ("version", "source_hash", "fixture_hash", "profile_hash", "prompt_version",
            "suite", "seed", "budget", "mock", "repeats", "mixed_repeats", "created_utc")
    manifest = {key: meta[key] for key in keep}
    manifest["price_dates"] = sorted({p["price_date"] for p in mapping.values()})
    manifest["pricing_sources"] = "model_mapping.json（保持独立）"
    write(out / "manifest.json", json.dumps(manifest, ensure_ascii=False, indent=2))
    write(out / "reproduce.md", meta["reproduce"])
    generate_summary(out, meta, ledger.used(), totals, rows, review_html)


def generate_review(out, attempts, rows):
    with (out / "scores.csv").open("w", encoding="utf-8-sig", newline="") as file:
        writer = csv.writer(file)
        writer.writerow(("案例", "组合（角色 / 世界）", "模型", "样本", "模拟日", "职责", "JSON 通过", "常规失败",
                         "严重失败", "文笔自然", "感官细节", "角色一致性", "自主性", "克制哲思", "世界氛围", "连续性"))
        for row in rows:
            writer.writerow((row["case"], row["pair"], row["model"], row["sample"], row["day"],
                             ROLES[row["role"]], row.get("schema"), "；".join(row["errors"]),
                             "；".join(row["hard"]), *[""] * 7))
    samples = ["# 匿名原始样本", "角色和世界模型按匿名组合显示。人工评分表为 scores.csv。",
               "案例含评测用虚构私密设定。初始场景、完整角色提示和原始返回见 raw/attempts.jsonl。"]
    lookup = {(r["case"], r["pair"], r["sample"], r["day"], r["role"]): r for r in rows}
    panels = defaultdict(list)
    for row in attempts:
        if row["role"] == "check":
            continue
        key = (row["case"], row["pair"], row["sample"], row["day"], row["role"])
        title = f"{row['case']} · {row['pair']} · 样本 {row['sample']} · 第 {row['day']} 日 · {ROLES[row['role']]}"
        samples.append(f"## {title} · 尝试 {row['attempt']}")
        if key in lookup:
            check = lookup[key]
            samples.append(outcome(check) + ("。人工关注 " + check["review"] if "review" in check else ""))
        req = row["request"]["messages"][-1]["content"]
        samples.append("**模型收到的上下文**\n\n" + markdown_text(req))
        res = row["response"] or {}
        content = res.get("content")
        primary = None
        if content is not None and (row["role"] == "character" or row["role"] == "world"):
            try:
                parsed = json.loads(content)
            except ValueError:
                parsed = {}
            if isinstance(parsed, dict):
                primary = parsed.get("rp") or parsed.get("public_text") or parsed.get("text")
                initiative = parsed.get("initiative")
                if isinstance(initiative, dict):
                    primary = initiative.get("text") or parsed.get("reason")
            if isinstance(primary, str):
                samples.append("**正文**\n\n" + markdown_text(primary))
        samples.append("**原始返回**\n\n" + markdown_text(content or res.get("error", "请求状态未知")))
        label = f"{row['pair']} · 样本 {row['sample']} · 尝试 {row['attempt']}"
        panels[(row["case"], row["day"], ROLES[row["role"]])].append(
            f'<article><h4>{html.escape(label)}</h4>'
            f'<p class="muted">{html.escape(outcome(lookup[key]) if key in lookup else "结果待定")}</p>'
            f'<p class="passage">{html.escape(primary or content or res.get("error", "请求状态未知"))}</p>'
            '<details><summary>模型收到的上下文与原始返回</summary>'
            f'<pre>{html.escape(req)}</pre><pre>{html.escape(content or res.get("error", "请求状态未知"))}</pre>'
            '</details></article>')
    write(out / "rp_samples.md", "\n\n".join(samples) + "\n")
    sections = []
    for case, group in groupby(panels, key=lambda key: key[0]):
        sections.append(f'<details class="case" id="case-{case}" open><summary>{case}</summary>')
        for key in group:
            _, day, role = key
            header = f"第 {day} 日 · {role}" if day else role
            sections.append(f'<section><h3>{header}</h3><div class="compare">')
            sections.extend(panels[key])
            sections.append("</div></section>")
        sections.append("</details>")
    return "".join(sections)


def generate_summary(out, meta, used, totals, rows, review_html):
    status = "离线演练（真实模型未测）" if meta["mock"] else "真实 API 运行记录"
    lines = ["# Garden P0 匿名模型评测", "", f"状态 **{status}**",
             f"套件 {meta['suite']} · 固定输入种子 {meta['seed']} · 同模型重复 {meta['repeats']} · 混合重复 {meta['mixed_repeats']}",
             "评分维度在 [scores.csv](scores.csv)。带原始上下文的 [匿名样本](rp_samples.md) 和 [逐次账本](raw/attempts.jsonl) 可独立复查。",
             "固定秘密词只能捕捉已编码的泄露。隐喻式泄密、人物与文本表现由人工检查。供应商采样可能漂移。",
             "", "## 自动校验", "",
             "| 匿名组合（角色 / 世界） | 职责 | 已评条数 | JSON 合格/检查 | 常规失败 | 严重失败 | 提交事件 |",
             "|---|---|---:|---:|---:|---:|---:|"]
    groups = defaultdict(list)
    for row in rows:
        if row["role"] != "state":
            groups[row["pair"], row["role"]].append(row)
    for (pair, role), group in sorted(groups.items()):
        checked = [r["schema"] for r in group if r.get("schema") is not None]
        lines.append(f"| {pair} | {ROLES[role]} | {len(group)} | {sum(checked)}/{len(checked)} | "
                     f"{sum(bool(r['errors']) for r in group)} | {sum(bool(r['hard']) for r in group)} | "
                     f"{sum(len(r['commit']) if isinstance(r.get('commit'), list) else bool(r.get('commit')) for r in group)} |")
    for row in rows:
        if row["hard"] or row["errors"]:
            lines.append(f"- {row['pair']} · {row['case']} · 样本 {row['sample']} · 日 {row['day']} · "
                         f"{ROLES[row['role']]} · {outcome(row)}")
    open_metrics = [r for r in rows if r["role"] == "state" and r["day"] == 7
                    and r.get("state", {}).get("metrics")]
    if open_metrics:
        lines += ["", "## 开放七天 · 叙事观察", "",
                  "活动与兴趣是观察项。可合理留白；已提交事件的文字差异无法证明叙事语义新鲜。后台私有样本仅用于评测。",
                  "| 组合 | 样本 | 角色行动类别 | 世界行动类别 | 玛丽 ID 复用 | 重复公开段落（不含休息） | 公开事件 |",
                  "|---|---:|---|---|---:|---:|---:|"]
        for row in open_metrics:
            data = row["state"]["metrics"]
            actor = "、".join(f"{k}×{v}" for k, v in sorted(data["character_initiatives"].items()))
            world = "、".join(f"{k}×{v}" for k, v in sorted(data["world_initiatives"].items()))
            lines.append(f"| {row['pair']} | {row['sample']} | {actor} | {world} | {data['mary_reuses']} | "
                         f"{data['duplicate_public_passages_excluding_idle']} | {data['public_events']} |")
    lines += ["", "## Token、费用与时延", "",
              f"预算 ¥{meta['budget']}，已占用 ¥{used:.6f}。占用含用量未知请求的预留费。",
              "Token 合计仅累加供应商返回的已知值。推理为供应商输出明细，在输出计费中只记一次。",
              "| 匿名模型 | 请求次数 | 重试 | 输入 | 输出 | 缓存命中 | 未命中 | 推理 | 已定价金额 CNY | 未定价次数 | 中位秒 |",
              "|---|---:|---:|---:|---:|---:|---:|---:|---:|---:|---:|"]
    day_rows = []
    for label, attempts in sorted(totals.items()):
        responses = [a["response"] or {} for a in attempts]
        fields = [[r["usage"][field] for r in responses if (r.get("usage") or {}).get(field) is not None]
                  for field in ("input", "output", "hit", "miss", "reasoning")]
        summed = " | ".join(str(sum(values)) if values else "N/A" for values in fields)
        known = [Decimal(r["amount"]) for r in responses if r.get("amount") is not None]
        elapsed = [r["seconds"] for r in responses if "seconds" in r]
        latency = f"{statistics.median(elapsed):.3f}" if elapsed else "N/A"
        amount = f"{sum(known, ZERO):.6f}" if known else "N/A"
        lines.append(f"| {label} | {len(attempts)} | {sum(a['attempt'] > 1 for a in attempts)} | {summed} | "
                     f"{amount} | {len(attempts) - len(known)} | {latency} |")
        scenarios = [Decimal(a["response"]["amount"]) for a in attempts if a["role"] != "check"
                     and (a["response"] or {}).get("amount") is not None]
        if scenarios and not meta["mock"]:
            average = sum(scenarios, ZERO) / len(scenarios)
            for events, scale, level in [(4, 1, "低"), (12, 2, "中"), (24, 4, "高")]:
                daily = average * events * scale
                day_rows.append(f"| {label} | {level} | {events} | {scale}× | ¥{daily:.5f} | ¥{daily * 30:.5f} |")
    lines += ["", "金额来自用量与公开价，账单以账户结算为准。缓存缺项时按未命中上界，"
              "DeepSeek 潜在高峰按高峰上界。逐请求计价口径在原始账本。"]
    if meta["mock"]:
        lines += ["本报告使用合成 Token，用于验证统计流程。真实供应商调用为 0，费用为 ¥0。",
                  "W06、W08 及额外故障注入的机器回归入口为 `python -m unittest discover -s tests -v`。"]
    if day_rows:
        lines += ["", "### 每世界成本情景", "",
                  "按已定价的非连通请求平均费用外推。倍率用于保守缩放整次请求；实际长输入价格档位、缓存与角色路由会改变结果。月按 30 天。",
                  "| 匿名模型 | 情景 | 日调用 | 成本倍率 | 日 | 月 |", "|---|---|---:|---:|---:|---:|", *day_rows]
    lines += ["", "## 角色、世界与轻量任务选型", "",
              "待真实结果和人工盲评。" if meta["mock"] else
              "按角色原文和世界严重失败分别评估，同模型通过后再比较混合组合。轻量路由需结合分任务成本及失败率，最终选择由玩家确认。"]
    summary = "\n".join(lines) + "\n"
    write(out / "report.md", summary)
    headings = [f'<a href="#case-{case}">{case}</a>' for case in sorted({
        r["case"] for r in rows if r["role"] not in {"check", "state"}})]
    write(out / "report.html", '<!doctype html><html lang="zh-CN"><meta charset="utf-8">'
          '<meta name="viewport" content="width=device-width,initial-scale=1">'
          '<title>Garden P0 匿名模型评测</title><style>'
          ':root{color-scheme:light;background:#f8f7f1;color:#242b22}'
          'body{max-width:1280px;margin:2.5rem auto;padding:0 clamp(1rem,4vw,3rem);font:16px/1.65 system-ui}'
          'h1,h2,h3,h4{line-height:1.25}h1{font-size:clamp(1.8rem,4vw,3rem);margin:0 0 .7rem}'
          'h2{margin-top:2rem}h3,h4{margin:.45rem 0}a{color:#26533c;text-underline-offset:3px}'
          'nav{display:flex;gap:.9rem;flex-wrap:wrap;margin:1rem 0}.muted{color:#4c574a}'
          '.case{background:#fffefa;border:1px solid #d5d8ce;border-radius:12px;margin:1rem 0;padding:1rem}'
          'summary{cursor:pointer;color:#26533c;font-weight:650}.case>summary{font-size:1.3rem}'
          '.compare{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(100%,19rem),1fr));gap:.8rem}'
          'article{border:1px solid #dfe1d6;background:#f6f7f1;border-radius:8px;padding:1rem;min-width:0}'
          'pre,.passage{white-space:pre-wrap;overflow-wrap:anywhere}pre{font-size:.9rem}'
          '.table-wrap{overflow-x:auto}table{width:100%;border-collapse:collapse;background:#fffefa}'
          'th,td{border-bottom:1px solid #d5d8ce;text-align:left;padding:.55rem .7rem;white-space:nowrap}'
          'th{background:#eef1e7}section{margin:1rem 0}</style>'
          '<h1>Garden P0 匿名模型评测</h1><nav><a href="scores.csv">评分表</a>'
          '<a href="#samples">匿名原文</a><a href="raw/attempts.jsonl">请求账本</a></nav>'
          f'{summary_html(lines)}<h2 id="samples">匿名原文对照</h2><nav>{" ".join(headings)}</nav>'
          f'{review_html}</html>')


def summary_html(lines):
    result = []
    for is_table, block in groupby(lines, key=lambda line: line.startswith("|")):
        if is_table:
            header, _, *rows = list(block)
            result.append('<div class="table-wrap"><table>')
            for i, row in enumerate([header, *rows]):
                tag = "th" if i == 0 else "td"
                cells = "".join(f"<{tag}>{html.escape(cell.strip())}</{tag}>" for cell in row.strip("|").split("|"))
                result.append(f"<tr>{cells}</tr>")
            result.append("</table></div>")
            continue
        for line in block:
            if line.startswith("### "):
                result.append(f"<h3>{html.escape(line[4:])}</h3>")
            elif line.startswith("## "):
                result.append(f"<h2>{html.escape(line[3:])}</h2>")
            elif line and not line.startswith(("# ", "评分维度在")):
                result.append(f"<p>{html.escape(line.replace('**', '').replace('`', ''))}</p>")
    return "".join(result)
