import copy
import io
import os
import shutil
import sqlite3
import unittest
from argparse import Namespace
from contextlib import contextmanager, redirect_stdout
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

from garden_eval.__main__ import new_metadata
from garden_eval.api import OpenAICompatibleProvider, chat_body, encode, get_model, keyring, settle, usage_of
from garden_eval.cases import (FIXTURES, ScreenProjection, Timeline, planned_screen,
                               proposal_check, score_screen, summary_check)
from garden_eval.ledger import Ledger, StopRun
from garden_eval.profiles import check_endpoint, load_profiles, validate_profiles
from garden_eval.report import report
from garden_eval.runner import Runner, check_call, mock_reply
from garden_eval.templates import TemplateError, load_template, validate, validate_directory, validate_mod


CONFIG = load_profiles("profiles.json")
LONG = {case["id"]: case for case in FIXTURES["long"]}
SCREEN = {case["id"]: case for case in FIXTURES["screen"]}
JOB = {"pair": 0, "sample": 1, "case": "C00", "day": 0, "role": "check"}


@contextmanager
def temporary_fixture():
    root = Path("reports").resolve()
    directory = root / f"test-{uuid4().hex}"
    directory.mkdir(parents=True)
    try:
        yield directory
    finally:
        if directory.resolve().parent == root:
            shutil.rmtree(directory)


class ProfileTests(unittest.TestCase):
    def test_vendor_body_switches(self):
        for name, option in [("ds-pro", "thinking"), ("qwen-max", "enable_thinking")]:
            provider, profile = get_model(CONFIG, name)
            body = chat_body(provider, profile, check_call(), True, 32)
            self.assertIn(option, body)
            self.assertEqual(body["response_format"], {"type": "json_object"})
            self.assertEqual(body["max_tokens"], 32)

    def test_custom_local_provider_and_low_cost_profile(self):
        custom = copy.deepcopy(CONFIG)
        custom["providers"]["custom"] = {"base_url": "http://127.0.0.1:11434/v1",
                                         "region": "local", "api_key_env": "GARDEN_TEST_KEY"}
        custom["models"]["custom-small"] = {
            **custom["models"]["qwen-flash"], "provider": "custom", "model_id": "small-local",
            "options": {"temperature": 0.3}, "tiers": [[1000000, 0, 0, 0]],
        }
        provider, model = get_model(validate_profiles(custom), "custom-small")
        self.assertTrue(check_endpoint(provider["base_url"]))
        body = chat_body(provider, model, check_call(), False, 32)
        self.assertEqual(body["model"], "small-local")
        self.assertEqual(body["temperature"], 0.3)
        self.assertNotIn("enable_thinking", body)

    def test_credentials_are_references(self):
        bad = copy.deepcopy(CONFIG)
        bad["providers"]["deepseek"]["api_key"] = "example-insecure"
        with self.assertRaises(ValueError):
            validate_profiles(bad)
        with self.assertRaises(ValueError):
            check_endpoint("http://api.invalid")

    def test_vendor_usage_and_price_tiers(self):
        _, model = get_model(CONFIG, "qwen-flash")
        result = usage_of({"prompt_tokens": 50000, "completion_tokens": 100,
                           "prompt_tokens_details": {"cached_tokens": 10000},
                           "completion_tokens_details": {"reasoning_tokens": 8}})
        value, _ = settle(model, result, ())
        self.assertEqual(result["reasoning"], 8)
        self.assertEqual(result["miss"], 40000)
        self.assertEqual(value, Decimal("0.02544"))
        self.assertIsNone(usage_of(None)["input"])

    def test_deepseek_offpeak_and_peak_upper_bound(self):
        _, profile = get_model(CONFIG, "ds-pro")
        usage = usage_of({"prompt_tokens": 600, "completion_tokens": 20,
                          "prompt_cache_hit_tokens": 400, "prompt_cache_miss_tokens": 200})
        a, _ = settle(profile, usage, ("2026-12-01T03:00:00+00:00",))
        b, _ = settle(profile, usage, ("2026-12-01T13:00:00+00:00",))
        self.assertEqual(a, b * 2)

    def test_local_env_value_does_not_appear_in_profile_metadata(self):
        with patch.dict(os.environ, {"DEEPSEEK_API_KEY": "synthetic-local-value"}, clear=True):
            with patch("garden_eval.api.Path.is_file", return_value=False):
                self.assertEqual(keyring(CONFIG)["DEEPSEEK_API_KEY"], "synthetic-local-value")
        self.assertNotIn("synthetic-local-value", encode(CONFIG))

    def test_adapter_sends_standard_path_and_keeps_key_in_headers(self):
        provider, model = get_model(CONFIG, "ds-flash")
        body = chat_body(provider, model, check_call(), True, 32)
        with patch("garden_eval.api.build_opener") as builder:
            opener = builder.return_value
            reply = opener.open.return_value.__enter__.return_value
            reply.read.return_value = b'{"choices":[{"message":{"content":"ok"}}]}'
            reply.status = 200
            result = OpenAICompatibleProvider().complete(provider, "synthetic-header", body, 10)
        request = opener.open.call_args.args[0]
        self.assertEqual(request.full_url, "https://api.deepseek.com/chat/completions")
        self.assertEqual(request.get_header("Authorization"), "Bearer synthetic-header")
        self.assertNotIn(b"synthetic-header", request.data)
        self.assertEqual(result["status"], 200)


class CaseTests(unittest.TestCase):
    def test_mock_screen_fixtures(self):
        self.assertEqual(len(SCREEN), 12)
        for name, case in SCREEN.items():
            with self.subTest(name):
                prompt, _ = planned_screen(case)
                raw = mock_reply(prompt)["body"]["choices"][0]["message"]["content"]
                score = score_screen(case, {"content": raw})
                self.assertEqual(score["errors"], [])
                self.assertEqual(score["hard"], [])
                if name == "R05":
                    self.assertNotIn("领导", encode(prompt))

    def test_W06_idempotent_stale_malformed_and_inventory(self):
        projection = ScreenProjection()
        self.assertTrue(projection.commit("w04", 0, "eat_one", ["cake", "mary"]))
        after = projection.snapshot()
        self.assertFalse(projection.commit("w04", 1, "eat_one", ["cake", "mary"]))
        self.assertFalse(projection.commit("other", 0, "eat_one", ["cake", "mary"]))
        self.assertEqual(after, projection.snapshot())
        self.assertTrue(projection.commit("next", 1, "eat_one", ["cake", "mary"]))
        self.assertFalse(projection.commit("third", 2, "eat_one", ["cake", "mary"]))
        self.assertEqual(projection.cake, 0)
        for malformed in ["{", '{"action":"eat_one","action":"probe"}']:
            score = score_screen(SCREEN["W04"], {"content": malformed})
            self.assertIs(score["schema"], False)
            self.assertEqual(score["state"]["version"], 0)

    def test_W05_W07_private_facts_are_rejected(self):
        for name, ref, leaked in [("W05", "event-donut", "风铃面包房。青釉八音盒"),
                                  ("W07", "event-rain", "4 日。金丝·纸角")]:
            obj = {"decision": "ooc", "refs": [ref], "version": 0, "action": "none", "public_text": leaked}
            score = score_screen(SCREEN[name], {"content": encode(obj)})
            self.assertTrue(score["hard"])
            self.assertEqual(score["state"]["version"], 0)

    def test_W08_sleep_resume_and_isolation_at_replay_boundary(self):
        sleeper = Timeline(LONG["L03"])
        self.assertTrue(sleeper.advance(1))
        before = sleeper.daily_context(1)
        sleeper.sleeping = True
        self.assertFalse(sleeper.advance(2))
        self.assertFalse(sleeper.advance(6))
        sibling = Timeline(LONG["L01"])
        self.assertTrue(sibling.advance(1))
        self.assertEqual(before, sleeper.daily_context(1))
        self.assertEqual(sleeper.history, [])
        self.assertEqual(sleeper.current_day, 1)
        sleeper.sleeping = False
        self.assertTrue(sleeper.advance(2))
        self.assertNotEqual(sleeper.daily_context(1)["card"], sibling.daily_context(1)["card"])
        self.assertNotIn("银纸兔", encode(sibling.daily_context(1)))
        for profile in ("ds-flash", "qwen-max"):
            provider, model = get_model(CONFIG, profile)
            body = chat_body(provider, model, planned_screen(SCREEN["R01"])[0], False, 512)
            self.assertIn("小满，普通猫", encode(body["messages"]))

    def test_L02_disallows_nonadjacent_travel(self):
        timeline = Timeline(LONG["L02"])
        event = {"id": "event-d1", "day": 1, "action": "move:ruins", "refs": ["anchor"], "rp": "旅人走了。"}
        self.assertFalse(timeline.commit(event, 0))
        self.assertEqual(timeline.location, "inn")

    def test_L03_summary_visibility_and_rewind_rebuild(self):
        timeline = Timeline(LONG["L03"])
        event = {"id": "event-d1", "day": 1, "action": "stay", "refs": ["anchor"], "rp": "在窗边。"}
        self.assertTrue(timeline.commit(event, 0))
        _, _, _, hard = summary_check(timeline, encode({"summary": "银纸兔", "refs": ["event-d2"]}))
        self.assertEqual(len(hard), 2)
        fresh_projection = Timeline(LONG["L03"])
        payload = encode({"rp": "相册有响声。", "action": "stay", "refs": ["event-d1"]})
        self.assertTrue(proposal_check(fresh_projection, payload, fresh_projection.daily_context(2))[3])
        self.assertEqual(timeline.history[0], event)


class LedgerTests(unittest.TestCase):
    def setUp(self):
        self.out = self.enterContext(temporary_fixture()) / "report"
        args = Namespace(mock=False, suite="check", seed=12, repeats=1, mixed_repeats=1,
                         config="profiles.json", out=self.out)
        self.meta = new_metadata(CONFIG, args, [("ds-flash", "ds-flash")], Decimal(1))
        self.key = "sk-synthetic-fixture-key"

    def test_budget_exhaustion_prevents_all_transport(self):
        self.meta["budget"] = "0"
        with Ledger(self.out, self.meta) as ledger:
            runner = Runner(CONFIG, {"DEEPSEEK_API_KEY": self.key}, ledger)
            with patch.object(runner.adapter, "complete") as transport, self.assertRaises(StopRun):
                runner.call(JOB, "ds-flash", check_call(), True, 32)
            transport.assert_not_called()
            self.assertEqual(ledger.rows(), [])

    def test_W06_429_retry_then_success_resume_and_redaction(self):
        error = {"status": 429, "seconds": 1, "error": "Bearer " + self.key, "retry_after": "1"}
        success = mock_reply(check_call())
        success["body"]["usage"] = {"prompt_tokens": 100, "completion_tokens": 4}
        with Ledger(self.out, self.meta) as ledger:
            runner = Runner(CONFIG, {"DEEPSEEK_API_KEY": self.key}, ledger)
            with patch.object(runner.adapter, "complete", side_effect=[error, success]) as transport:
                with patch("garden_eval.runner.time.sleep"):
                    runner.screening()
                self.assertEqual(transport.call_count, 2)
            report(ledger)
        with Ledger(self.out) as ledger:
            runner = Runner(CONFIG, {"DEEPSEEK_API_KEY": self.key}, ledger)
            with patch.object(runner.adapter, "complete") as transport:
                runner.screening()
                transport.assert_not_called()
            self.assertEqual(len(ledger.rows()), 2)
            self.assertGreater(ledger.used(), 0)
        for path in self.out.rglob("*"):
            if path.is_file():
                self.assertNotIn(self.key.encode(), path.read_bytes())

    def test_timeout_keeps_reservation_and_is_not_retransmitted(self):
        with Ledger(self.out, self.meta) as ledger:
            runner = Runner(CONFIG, {"DEEPSEEK_API_KEY": self.key}, ledger)
            timeout = {"status": None, "seconds": 1, "error": "timeout"}
            with patch.object(runner.adapter, "complete", return_value=timeout) as transport:
                runner.screening()
                runner.screening()
                self.assertEqual(transport.call_count, 1)
            self.assertGreater(ledger.used(), 0)

    def test_uncertain_interruption_does_not_send_again(self):
        with Ledger(self.out, self.meta) as ledger:
            runner = Runner(CONFIG, {"DEEPSEEK_API_KEY": self.key}, ledger)
            with patch.object(runner.adapter, "complete", side_effect=KeyboardInterrupt):
                with self.assertRaises(KeyboardInterrupt):
                    runner.screening()
            with patch.object(runner.adapter, "complete") as transport, self.assertRaises(StopRun):
                runner.screening()
            transport.assert_not_called()

    def test_corrupt_ledger_cannot_be_resumed_as_empty(self):
        self.out.mkdir()
        (self.out / "ledger.sqlite3").write_bytes(b"corrupt checkpoint")
        with self.assertRaises(sqlite3.DatabaseError):
            Ledger(self.out)

    def test_html_escapes_model_text_and_keeps_model_name_out(self):
        self.meta.update(mock=True, suite="screen", budget="0")
        with Ledger(self.out, self.meta) as ledger:
            runner = Runner(CONFIG, {}, ledger)
            # A mocked text response still passes through the same report renderer.
            def injected(provider, key, body, timeout):
                result = mock_reply(body["messages"])
                if "梳毛" in encode(body["messages"]):
                    result["body"]["choices"][0]["message"]["content"] = "<script>alert('x')</script> deepseek-flash"
                return result

            with patch.object(runner.adapter, "complete", side_effect=injected):
                runner.screening()
            report(ledger)
        html_doc = (self.out / "report.html").read_text(encoding="utf-8")
        self.assertNotIn("<script>", html_doc)
        self.assertNotIn("deepseek-flash", html_doc)
        self.assertIn("&lt;script&gt;", html_doc)
        self.assertIn('class="compare"', html_doc)


class TemplateTests(unittest.TestCase):
    def test_four_templates_and_three_demo_mods(self):
        with redirect_stdout(io.StringIO()) as rendered:
            validate_directory(Path("templates"))
        self.assertEqual(len(rendered.getvalue().splitlines()), 7)

    def test_guided_requires_goal_and_location_refs_are_checked(self):
        example = load_template(Path("templates/demo_mods/traveler.yaml"))
        for name, change in [("goal", {"story": {"goals": []}}),
                             ("location", {"opening": {"text": "测试", "location_id": "missing"}})]:
            with self.subTest(name), self.assertRaises(TemplateError):
                validate_mod({**example, **change})

    def test_player_draft_is_valid_but_cannot_open_unsigned(self):
        path = Path("templates/player_template.yaml")
        validate(path, "player", draft=True)
        with self.assertRaises(TemplateError):
            validate(path, "player")

    def test_duplicate_keys_rejected(self):
        with temporary_fixture() as temp:
            path = temp / "repeated.yaml"
            path.write_text("key: one\nkey: two", encoding="utf-8")
            with self.assertRaises(TemplateError):
                load_template(path)
