"""Layered prompts shared by evaluation and deterministic world snapshots."""

import json
from pathlib import Path


BOOK_PATH = Path(__file__).with_name("prompt_book.json")
BOOK = json.loads(BOOK_PATH.read_text(encoding="utf-8"))
TASKS = {
    "screen_rp": "character", "fixed_character": "character", "open_character": "character",
    "screen_world": "world", "fixed_world": "world", "open_world": "world", "world_ooc": "world", "summary": "summary",
    "character_draft": "authoring",
}


def build_messages(task, *, mod=None, actor=None, memory=None, current=None, style=None):
    role = TASKS[task]
    system = [] if role == "authoring" else [f"【全局规则】\n{BOOK['global']}"]
    system.extend([f"【Agent 职责】\n{BOOK['roles'][role]}", f"【任务与输出契约 · {task}】\n{BOOK['contracts'][task]}"])
    time_mode = (mod or {}).get("time_mode")
    if time_mode in BOOK["time_modes"] and task in {"open_character", "open_world"}:
        system.append("【模组时间模式】\n" + BOOK["time_modes"][time_mode])
    if task in {"open_character", "open_world"} and role in BOOK["self_check"]:
        system.append("【输出前自检】\n" + BOOK["self_check"][role])
    if current and current.get("player"):
        system.append("【玩家角色资料】\n" + BOOK["player_profile"])
    if memory and memory.get("recalled_events"):
        system.append("【关联旧事】\n" + BOOK["recall"])
    if memory and memory.get("continuity"):
        system.append("【角色状态承接】\n" + BOOK["continuity"])
    if role == "character":
        prose_style = style or BOOK["style_default"]
        if not style and task in {"fixed_character", "open_character"}:
            prose_style += "\n" + BOOK["style_atmosphere"]
        system.append("【文风包】\n" + prose_style)
    elif task == "open_world":
        system.append("【场景氛围】\n只用于 initiative.text 的公开场景描写。\n" + BOOK["style_atmosphere"])
    sections = {"mod": mod or {}, "actor": actor or {}, "memory": memory or {}, "current": current or {}}
    return [{"role": "system", "content": "\n\n".join(system)},
            {"role": "user", "content": json.dumps(sections, ensure_ascii=False, sort_keys=True,
                                                   separators=(",", ":"), allow_nan=False)}]


def documentation():
    lines = [f"# Garden 完整 Agent Prompt · {BOOK['version']}", "", "## 全局规则", "", BOOK["global"]]
    for section, key in (("Agent 职责", "roles"), ("任务与输出契约", "contracts"), ("模组时间模式", "time_modes"),
                         ("输出前自检", "self_check")):
        lines.extend(["", f"## {section}"])
        for name, body in BOOK[key].items():
            lines.extend(["", f"### {name}", "", body])
    lines.extend(["", "## 玩家角色资料", "", BOOK["player_profile"],
                  "", "## 关联旧事（有检索结果时注入）", "", BOOK["recall"],
                  "", "## 角色状态承接（有保留行动时注入）", "", BOOK["continuity"],
                  "", "## 默认文风包", "", BOOK["style_default"], "", "### 场景氛围", "", BOOK["style_atmosphere"],
                  "", "## 每次调用注入的数据", "",
                  "| 字段 | 内容 |", "|---|---|",
                  "| `mod` | 模组快照的可用规则和叙事参数 |",
                  "| `actor` | 当前角色锁定卡与适用生命形态。后台任务通常为空 |",
                  "| `memory` | 近期事件、按权限关联的旧事与可重建状态，均保留原始来源 ID。角色另有亲历、听说和公开背景标记 |",
                  "| `current` | 当前时刻、动作、可见实体及有效状态版本 |",
                  "", "固定套件与开放套件使用同一构建器。精确的动态 JSON 与完整请求可在逐次账本中复核。",
                  "角色正文和公开世界场景可使用场景氛围引导。世界裁定和后台摘要使用结构化事实指令。", ""])
    return "\n".join(lines)
