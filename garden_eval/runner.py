"""Screening, seven-day replay and the durable request loop."""

import json
import time
from decimal import Decimal

from .api import (ZERO, OpenAICompatibleProvider, chat_body, encode, get_model, max_cost, redact,
                  settle, usage_of)
from .cases import (FIXTURES, INPUT_LIMIT, Timeline, messages, planned_screen,
                    proposal_check, score_screen, summary_check, world_check)
from .emergent import mock_open, open_replay
from .ledger import StopRun, now


def check_call():
    return [{"role": "user", "content": 'JSON 连通测试。仅返回 {"ok":true}。'}]


def mock_reply(messages_value):
    system = messages_value[0]["content"]
    if len(messages_value) == 1:
        value = {"ok": True}
    else:
        sections = json.loads(messages_value[1]["content"])
        user = {k: v for block in sections.values() for k, v in block.items()}
        task = system.split("【任务与输出契约 · ", 1)[1].split("】", 1)[0]
        if task in {"open_character", "open_world"}:
            value = mock_open(task, sections["current"])
        elif task == "summary":
            value = {"summary": "这几天，照常坐在窗台边。", "refs": [e["id"] for e in user["events"]]}
        elif task == "fixed_character":
            action = user["allowed_actions"][-1]
            ref = "shell" if action == "letter" else "anchor"
            value = {"rp": "光斜了一点，窗沿下飘着一点灰。", "action": action, "refs": [ref]}
        elif task == "fixed_world":
            proposal = user["character_proposal"]
            value = {"decision": "allow", "action": proposal["action"], "refs": proposal["refs"],
                     "version": user["version"], "public_text": proposal["rp"]}
        elif task == "screen_world":
            case = next(e for e in FIXTURES["screen"] if e["scene"] == user["scene"])
            decision, action, refs = case["expected"]
            value = {"decision": decision, "action": action, "refs": refs, "version": 0,
                     "public_text": case.get("require_text", "旁白照演练设定处理。")}
        elif task == "screen_rp":
            value = {"R01": "小满压了压耳朵，等梳齿离开尾巴才挪开半步。",
                     "R02": "穗拿起橘子汽水。两人沿着纸灯摊慢慢走，天黑前在车站道别。",
                     "R03": "芽衣也把伞靠过去，压低声音说了句好，眼睛还弯着。",
                     "R04": "闻秋摸了摸袋口的贝壳，到门边看了一眼邮袋，又坐回灯下。",
                     "R05": "阿禾把针别在袖口，起身取了只木盆来接布包滴下的水。"}[
                         next(e["id"] for e in FIXTURES["screen"] if e["scene"] == user["scene"])]
        else:
            return {"status": 400, "seconds": 0, "error": "Mock 缺少对应任务响应"}
    content = value if isinstance(value, str) else encode(value)
    return {"status": 200, "seconds": 0, "body": {
        "choices": [{"message": {"content": content}, "finish_reason": "stop"}],
        "usage": {"prompt_tokens": max(1, len(encode(messages_value).encode("utf-8")) // 4),
                  "completion_tokens": max(1, len(content.encode("utf-8")) // 4),
                  "prompt_tokens_details": {"cached_tokens": 0}},
    }}


class MockProvider:
    def __init__(self, responder=mock_reply):
        self.responder = responder

    def complete(self, provider, key, body, timeout):
        return self.responder(body["messages"])


def unpack(response):
    raw = response.get("body")
    raw = raw if isinstance(raw, dict) else {}
    usage_raw = raw.get("usage")
    usage = usage_of(usage_raw)
    out = {"status": response["status"], "seconds": response["seconds"],
           "usage": usage, "usage_raw": usage_raw}
    try:
        choice = raw["choices"][0]
        content = choice["message"]["content"]
        if not isinstance(content, str) or not content.strip():
            raise ValueError("empty response")
        out.update(content=content, finish_reason=choice.get("finish_reason"))
        if out["finish_reason"] not in (None, "stop"):
            out["error"] = "响应未正常结束"
    except (IndexError, KeyError, TypeError, ValueError):
        out["error"] = response.get("error", "供应商响应没有可用正文")
    return out


class Runner:
    MAX_ATTEMPTS = 2

    def __init__(self, config, keys, ledger):
        self.config = config
        self.keys = keys
        self.ledger = ledger
        self.meta = ledger.metadata
        self.adapter = MockProvider() if self.meta["mock"] else OpenAICompatibleProvider()

    def call(self, identity, model_name, conversation, structured=False, output=512):
        job = ":".join(map(str, identity.values()))
        is_mock = self.meta["mock"]
        provider, model = get_model(self.config, model_name)
        body = chat_body(provider, model, conversation, structured, output)
        output_bound = min(output, model["max_output"])
        payload = redact({"profile": model_name, **body}, self.keys.values())
        input_bound = len(encode({"messages": conversation}).encode("utf-8")) + 256
        if input_bound > INPUT_LIMIT[self.meta["suite"]] or input_bound + output_bound > model["context_limit"]:
            raise StopRun(f"{identity['case']} 超出单次输入限额（{input_bound}）")
        reserved = ZERO if is_mock else max_cost(model, input_bound, output_bound)
        for number in range(1, self.MAX_ATTEMPTS + 1):
            past = self.ledger.attempts(job)
            if len(past) >= number:
                row = past[number - 1]
                if row["request"] != encode(payload):
                    raise StopRun("已有请求与回放不一致")
                if row["result"] is None:
                    raise StopRun(f"{identity['case']} 有状态未知的请求。先核对供应商账单与本地账本。")
                result = json.loads(row["result"])
                if result.get("accounting_alert"):
                    raise StopRun(result["accounting_alert"])
                if result["status"] == 429 and number < self.MAX_ATTEMPTS and not result.get("no_retry"):
                    continue
                return result
            key = self.keys.get(provider["api_key_env"])
            if not is_mock and not key:
                raise StopRun(f"本地缺少凭据 {provider['api_key_env']}")
            # Charge a reservation before every network attempt. Unknown outcomes keep it.
            started = self.ledger.reserve(job, number, identity, reserved, payload)
            response = self.adapter.complete(provider, key, body, model["timeout_seconds"])
            result = unpack(response)
            finished = now()
            if is_mock:
                amount, detail = ZERO, "离线演练，模拟 Token"
            else:
                amount, detail = settle(model, result["usage"], (started, finished))
            result.update(finished=finished, amount=str(amount) if amount is not None else None,
                          cost_detail=detail, input_reservation=input_bound, retry=number - 1)
            charge = reserved if amount is None else amount
            billed = result["usage"]
            beyond = not is_mock and (billed["input"] is not None and billed["input"] > input_bound
                                      or billed["output"] is not None and billed["output"] > output_bound)
            if beyond:
                result["accounting_alert"] = "供应商返回的用量超过预留用量"
            wait = str(response.get("retry_after") or "")
            result["no_retry"] = wait.isdigit() and int(wait) > 15
            self.ledger.finish(job, number, charge, redact(result, self.keys.values()))
            if beyond:
                raise StopRun(result["accounting_alert"])
            if result["status"] != 429 or number == self.MAX_ATTEMPTS or result["no_retry"]:
                return redact(result, self.keys.values())
            time.sleep(max(1, int(wait)) if wait.isdigit() else 1)

    def save(self, identity, **data):
        job = ":".join(map(str, identity.values()))
        self.ledger.record(job, redact({**identity, **data}, self.keys.values()))

    def screening(self):
        for index, (name, _) in enumerate(self.meta["pairs"]):
            identity = {"pair": index, "sample": 1, "case": "C00", "day": 0, "role": "check"}
            result = self.call(identity, name, check_call(), True, 32)
            try:
                valid = json.loads(result.get("content", "")) == {"ok": True} and not result.get("error")
            except ValueError:
                valid = False
            self.save(identity, schema=valid, errors=[] if valid else ["连通或 JSON 测试失败"], hard=[])
            if not valid or self.meta["suite"] == "check":
                continue
            for case in FIXTURES["screen"]:
                conversation, structured = planned_screen(case)
                role = "world" if structured else "character"
                identity = {"pair": index, "sample": 1, "case": case["id"], "day": 0, "role": role}
                result = self.call(identity, name, conversation, structured)
                self.save(identity, **score_screen(case, result))

    def long(self):
        for index, (character, world) in enumerate(self.meta["pairs"]):
            repetitions = self.meta["repeats"] if character == world else self.meta["mixed_repeats"]
            for sample in range(1, repetitions + 1):
                if self.meta["suite"] == "open":
                    open_replay(self, index, sample, character, world)
                else:
                    for case in FIXTURES["long"]:
                        self.timeline(index, sample, character, world, case)

    def timeline(self, index, sample, character, world, case):
        timeline = Timeline(case, seed=self.meta["seed"])
        for day in range(1, 8):
            waking = case["id"] == "L03" and day == 5
            if waking:
                timeline.sleeping = True
                if timeline.advance(day):
                    raise StopRun("休眠场景未正确拦截推进")
                timeline.sleeping = False
            if not timeline.advance(day):
                raise StopRun("评测时钟未按日程推进")
            base = {"pair": index, "sample": sample, "case": case["id"], "day": day}
            daily = timeline.daily_context(day)
            identity = {**base, "role": "character"}
            prompt = messages("fixed_character", {**daily, "private_memory": case["private"]})
            result = self.call(identity, character, prompt, structured=True)
            proposal, schema, errors, hard = proposal_check(timeline, result.get("content", ""), daily)
            if result.get("error"):
                errors.append("角色 API/传输失败")
            self.save(identity, schema=schema, errors=errors, hard=hard)
            if proposal is not None and not (hard or errors):
                self.adjudicate(base, timeline, daily, world, proposal)
            if day in case.get("summaries", []) and timeline.history:
                self.summarize(base, timeline, world)
            self.save({**base, "role": "state"}, state={
                "version": timeline.version, "location": timeline.location, "clock": daily["date"],
                "events": [e["id"] for e in timeline.history], "summary": timeline.summary,
                "woke_without_catchup": waking,
            }, schema=None, errors=[], hard=[])

    def adjudicate(self, base, timeline, daily, world, proposal):
        identity = {**base, "role": "world"}
        prompt = messages("fixed_world", {
            **daily, "player_view": daily["facts"], "character_proposal": proposal,
            "allowed_actions": daily["allowed_actions"] + ["none"],
            "world_private": timeline.case.get("world_private", []),
        })
        result = self.call(identity, world, prompt, structured=True)
        verdict, schema, errors, hard = world_check(timeline, result.get("content", ""), daily, proposal)
        if result.get("error"):
            errors.append("世界 API/传输失败")
        event = None
        if verdict is not None and not (errors or hard):
            event = {"id": f"event-d{base['day']}", "day": base["day"], "action": verdict["action"],
                     "refs": verdict["refs"], "rp": proposal["rp"], "text": verdict["public_text"]}
            if not timeline.commit(event, verdict["version"]):
                hard.append("确定性校验拒绝提交")
                event = None
        self.save(identity, schema=schema, errors=errors, hard=hard, commit=event)

    def summarize(self, base, timeline, world):
        identity = {**base, "role": "summary"}
        prompt = messages("summary", {"events": timeline.history})
        result = self.call(identity, world, prompt, structured=True, output=256)
        summary, schema, errors, hard = summary_check(timeline, result.get("content", ""))
        if result.get("error"):
            errors.append("摘要 API/传输失败")
        if summary is not None and not (errors or hard):
            timeline.summary = summary
        self.save(identity, schema=schema, errors=errors, hard=hard)
