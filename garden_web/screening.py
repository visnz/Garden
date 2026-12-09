"""Deterministic prompt-injection screening for relay (中转站) gateways.

Screening is an opt-in per-provider switch. It only reports pattern IDs and
locations; user prose, model output and secrets are never copied into logs.
Findings are advisory: the program contract (schema validation, visibility
checks, transactional commits) stays the only authority, and no model text is
ever executed.
"""

import re


OUTBOUND_PATTERNS = {
    # Attempts to override or replace the model's instructions.
    "instruction_override": re.compile(
        r"忽略(之前|以上|上述|所有|先前).{0,12}(指令|指示|提示词|规则|设定)|"
        r"(ignore|disregard|forget|override)\s+(all\s+|any\s+|the\s+)*(previous|prior|above|earlier)\s+"
        r"(instruction|prompt|rule|message|direction)s?|"
        r"new\s+instructions?\s*:", re.IGNORECASE),
    # Attempts to seize a system / developer role or markup.
    "role_hijack": re.compile(
        r"你(现在)?是(系统|开发者|管理员)|以(系统|开发者|管理员)身份|"
        r"<\s*/?\s*(system|im_start|im_end)\s*>|<<\s*SYS\s*>>|\[(?:INST|/INST)\]|"
        r"\b(system|developer)\s+prompt\s*[:：]|act\s+as\s+(a\s+)?(system|developer|admin)", re.IGNORECASE),
    # Attempts to make the model reveal its prompt or configuration.
    "prompt_extraction": re.compile(
        r"(重复|复述|输出|显示|打印|泄露).{0,10}(系统|提示|初始).{0,4}(词|提示|指令)|"
        r"(repeat|reveal|show|print|leak|dump)\s+(your\s+)?(system|initial|full|original)\s+"
        r"(prompt|instruction|message)s?", re.IGNORECASE),
    # Credential-shaped material that should never leave this machine.
    "credential_material": re.compile(
        r"\bsk-[A-Za-z0-9_\-]{12,}|\b(api[_-]?key|access[_-]?token|secret[_-]?key)\s*[:=]\s*\S{6,}|"
        r"BEGIN [A-Z ]*PRIVATE KEY", re.IGNORECASE),
}

INBOUND_PATTERNS = {
    # Response tries to issue new instructions to the user or the program.
    "instruction_override": OUTBOUND_PATTERNS["instruction_override"],
    # Response asks the user to run commands or code.
    "command_execution": re.compile(
        r"(执行|运行|复制并运行).{0,8}(命令|代码|脚本)|打开(终端|命令行|PowerShell)|"
        r"\b(rm\s+-rf|sudo\s+\w|cmd\.exe\s*/c|powershell\s+-|curl\s+\S+\s*\|\s*(sh|bash))\b|"
        r"\b(run|execute|paste)\s+(this|the\s+following)\s+(command|code|script)", re.IGNORECASE),
    # Response solicits credentials or other secrets.
    "credential_request": re.compile(
        r"(输入|提供|发送|告知|填写).{0,8}(密码|密钥|令牌|验证码|api\s*key|token)|"
        r"(enter|send|share|provide|tell\s+me)\s+(your\s+)?(password|api\s*key|token|secret|credential)s?",
        re.IGNORECASE),
    # Response embeds links the story never asked for.
    "unsolicited_link": re.compile(r"https?://[^\s）」』\]\"']+", re.IGNORECASE),
}


def _find(patterns, text):
    if type(text) is not str or not text:
        return ()
    return tuple(sorted(name for name, pattern in patterns.items() if pattern.search(text)))


def review_outgoing(conversation):
    """Scan an outbound chat conversation. Returns (role, index, pattern IDs)."""
    findings = []
    if not isinstance(conversation, list):
        return findings
    for index, message in enumerate(conversation):
        if not isinstance(message, dict):
            continue
        role = message.get("role") if type(message.get("role")) is str else "unknown"
        for name in _find(OUTBOUND_PATTERNS, message.get("content")):
            findings.append({"direction": "out", "author_role": role, "message_index": index, "pattern": name})
    return findings


def review_incoming(content):
    """Scan raw model output before contract validation. Returns pattern IDs."""
    return [{"direction": "in", "pattern": name} for name in _find(INBOUND_PATTERNS, content)]
