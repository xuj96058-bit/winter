"""Exercise the actual task and daily ledgers with a fake transport only."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from io import BytesIO
import base64
import json
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from PIL import Image
from PIL.PngImagePlugin import PngInfo

from winter_agents import research_budget as ledger
from winter_agents.lab_cloud import Cloud, CloudError
from winter_agents.visual_cloud import VisualCloud, VisualReplyError


MODEL = "gpt-6.2-sol"
KEY = "synthetic-session-key"
QUESTION = "Synthetic question. Page 5, image 1. Page 6, image 2."


def _image(color="red", size=(90, 80)):
    meta = PngInfo()
    meta.add_text("note", "synthetic private metadata")
    buf = BytesIO()
    Image.new("RGB", size, color).save(buf, format="PNG", pnginfo=meta)
    return dict(filename="secret-filename.png", data=buf.getvalue())


def _response(text="Pages 5 and 6 have contrasting colors.", **changes):
    body = dict(status="completed", model=MODEL, service_tier="default",
                usage={"input_tokens": 1000, "output_tokens": 100},
                output=[dict(type="reasoning"), dict(type="message", role="assistant",
                        content=[dict(type="output_text", text=text)])])
    return dict(body, **changes)


def _job(**changes):
    opts = dict(allow_paid=True, visual_cloud=True, visual_files=["a"*64], research_provider="openai",
                research_model=MODEL, task_budget_usd=3., max_usd=3., output_language="en")
    return dict(id="job-1", routing={}, options=dict(opts, **changes))


class VisualCloudTests(unittest.TestCase):
    def setUp(self):
        self.path = Path(self.enterContext(tempfile.TemporaryDirectory())) / "budget.sqlite3"
        self.sql("CREATE TABLE jobs(id TEXT PRIMARY KEY, options TEXT NOT NULL)")
        self.sql(ledger.SETTINGS_SCHEMA)
        self.sql(ledger.STAGE_SCHEMA)
        self.save()
        self.send = self.enterContext(patch("early_winter.workbench.chat._send_json", return_value=_response()))

    def sql(self, query, *parameters):
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute(query, parameters).fetchall()

    def save(self, **opts):
        self.sql("INSERT INTO jobs VALUES (?,?) ON CONFLICT(id) DO UPDATE SET options=excluded.options",
                 "job-1", json.dumps(_job(**opts)["options"]))

    def cloud(self, *, day=5., key=KEY, **opts):
        return VisualCloud(_job(**opts), key, self.path, day)

    def test_permissions_do_not_transfer_between_workflows_or_files(self):
        for opts in (dict(allow_paid=1), dict(allow_paid=False), dict(visual_cloud=None), dict(visual_cloud=1),
                     dict(lab_cloud=True), dict(research_provider="local_qwen"), dict(research_model="unpriced"),
                     dict(max_usd=0), dict(visual_files=[]), dict(visual_files=["f"*64]*2),
                     dict(visual_files=["invalid"]), dict(key=None), dict(day=0)):
            with self.subTest(opts), self.assertRaises(CloudError):
                self.cloud(**opts)
        with self.assertRaises(CloudError):
            Cloud(_job(), KEY, self.path, 5.)
        c = self.cloud()
        for opts in (dict(visual_files=["b"*64]), dict(allow_paid=False), dict(visual_cloud=False),
                     dict(research_model="gpt-6.1-sol"), dict(max_usd=.5), dict(max_usd="3")):
            self.save(**opts)
            with self.subTest(opts), self.assertRaises(CloudError):
                c.review("batch_1", QUESTION, [_image()])
        self.send.assert_not_called()
        self.assertEqual(self.sql("SELECT * FROM research_stage_budget"), [])

    def test_batch_order_scrubbing_and_ledger_redaction(self):
        c = self.cloud()
        images = [_image("red"), _image("blue")]
        estimate = c.quote("batch_1", QUESTION, images)
        self.assertGreater(estimate, c.quote("batch_1", QUESTION, []))
        self.assertEqual(self.sql("SELECT * FROM research_stage_budget"), [])
        self.send.assert_not_called()
        self.assertIn("contrasting colors", c.review("batch_1", QUESTION, images))
        endpoint, payload, headers = self.send.call_args.args
        self.assertEqual(endpoint, "https://api.openai.com/v1/responses")
        self.assertEqual(headers["Authorization"], "Bearer "+KEY)
        self.assertFalse(payload["store"])
        self.assertNotIn("tools", payload)
        self.assertIn("English", payload["instructions"])
        self.assertNotIn("secret-filename.png", json.dumps(payload))
        self.assertNotIn(KEY, json.dumps(payload))
        blocks = payload["input"][0]["content"]
        self.assertEqual(blocks[0]["text"], QUESTION)
        for i, rgb in enumerate([(255, 0, 0), (0, 0, 255)], 1):
            self.assertIn(f"img-{i}", blocks[2*i-1]["text"])
            block = blocks[2*i]
            self.assertEqual(block["type"], "input_image")
            self.assertEqual(block["detail"], "high")
            self.assertTrue(block["image_url"].startswith("data:image/png;base64,"))
            raw = base64.b64decode(block["image_url"].split(",")[1])
            self.assertNotIn(b"synthetic private metadata", raw)
            with Image.open(BytesIO(raw)) as pic:
                self.assertEqual(pic.getpixel((0, 0)), rgb)
        self.assertEqual(self.sql("SELECT stage,ceiling,charged FROM research_stage_budget"),
                         [("visual_batch_1", estimate, .006)])
        self.assertEqual(c.receipt()["calls"][0]["reserved_usd"], estimate)
        self.assertEqual(self.sql("SELECT state,charged_usd FROM daily_budget_ledger"), [("settled", .006)])
        with self.assertRaises(CloudError):
            self.cloud().review("batch_1", QUESTION, images)
        self.send.assert_called_once()
        for private in (KEY, QUESTION, "secret-filename", "base64", "contrasting colors"):
            self.assertNotIn(private, str(self.sql("SELECT * FROM daily_budget_ledger")) + str(c.receipt()))

    def test_large_slide_batches_and_final_report_fit_default_cap(self):
        c = self.cloud()
        sample = _image()
        batches = [(f"batch_{i}", "投影片資料。" * 550, [sample] * n)
                   for i, n in enumerate((8, 8, 8, 8, 3), 1)]
        batches.append(("synthesis", "總結每頁重點。" * 1200, []))
        estimated = sum(c.quote(*stage) for stage in batches)
        self.assertLess(estimated, 3.)
        self.send.assert_not_called()
        for stage in batches:
            c.review(*stage)
        self.assertEqual(self.send.call_count, 6)
        self.assertAlmostEqual(sum(i["reserved_usd"] for i in c.receipt()["calls"]), estimated)
        self.assertNotIn("input_image", json.dumps(self.send.call_args.args[1]))
        self.assertEqual(c.receipt()["calls"][-1]["stage"], "synthesis")

    def test_bound_pixels_and_disallow_synthesis_images_invalid_inputs_and_secrets(self):
        c = self.cloud()
        for name, text, images in (("batch_0", "x", []), ("../a", "x", []), ("synthesis", "x", [_image()]),
                                   ("batch_1", "x", [_image()]*9), ("batch_1", "x", [dict(data=b"bad")]),
                                   ("batch_1", KEY, []), ("batch_1", "access_token=demo", []),
                                   ("batch_1", "data:image/jpeg;base64,test", []),
                                   ("batch_1", "長文" * 45000, [])):
            with self.assertRaises(CloudError):
                c.review(name, text, images)
        self.send.assert_not_called()
        c.review("batch_2", QUESTION, [_image(size=(2048, 1100))])
        block = self.send.call_args.args[1]["input"][0]["content"][-1]
        with Image.open(BytesIO(base64.b64decode(block["image_url"].split(",")[1]))) as img:
            self.assertLessEqual(max(img.size), 1536)
            self.assertLessEqual(img.width*img.height, 1280*1024)

    def test_shared_budget_rechecked_before_each_step(self):
        c = self.cloud()
        c.review("batch_1", QUESTION, [])
        with self.assertRaises(CloudError):
            self.cloud(day=.007).review("batch_2", QUESTION, [_image()])
        self.sql("INSERT INTO research_settings VALUES (1, 0.01)")
        with self.assertRaises(CloudError):
            c.review("synthesis", QUESTION, [])
        self.send.assert_called_once()

    def test_concurrent_calls_reserve_at_most_once(self):
        def attempt(_):
            try:
                self.cloud().review("batch_1", QUESTION, [_image()])
                return 1
            except CloudError:
                return 0
        with ThreadPoolExecutor(max_workers=4) as pool:
            self.assertEqual(sum(pool.map(attempt, range(4))), 1)
        self.send.assert_called_once()

    def test_transport_timeout_known_rejection_and_malformed_usage(self):
        c = self.cloud()
        failure = ValueError(KEY)
        failure.http_status = 401
        self.send.side_effect = [failure, TimeoutError(KEY), _response(usage=None)]
        for n in range(3):
            with self.assertRaises(CloudError) as raised:
                c.review(f"batch_{n+1}", QUESTION, [])
            self.assertNotIn(KEY, str(raised.exception))
        first, second, third = c.receipt()["calls"]
        self.assertEqual(first["status"], "released")
        self.assertEqual(first["cost_usd"], 0.)
        for call in (second, third):
            self.assertEqual(call["reserved_usd"], call["cost_usd"])
            self.assertTrue(call["conservative_estimate"])
        self.assertEqual(self.send.call_count, 3)

    def test_incomplete_sensitive_and_tool_answers_not_returned(self):
        for i, reply in enumerate((_response(status="incomplete"), _response(KEY), _response(""),
                                   _response("data:image/png;base64,image"), _response(model="other"),
                                   _response(output=[dict(type="function_call")]))):
            self.send.return_value = reply
            with self.assertRaises(CloudError):
                self.cloud().review(f"batch_{i+1}", QUESTION, [])
        self.assertEqual(self.send.call_count, 6)

    def test_multiple_assistant_messages_parts_and_final_phase(self):
        def msg(*texts, **extra):
            return dict(type="message", role="assistant", status="completed", **extra,
                        content=[dict(type="output_text", text=t) for t in texts])
        reasoning = dict(type="reasoning", summary=[{"text": "never show this"}])
        self.send.return_value = _response(output=[reasoning, msg("A", "B"), reasoning, msg("C")])
        c = self.cloud()
        self.assertEqual(c.review("batch_1", QUESTION, []), "A\nB\nC")
        self.assertEqual(self.send.call_args.args[1]["max_output_tokens"], 4096)
        self.send.return_value = _response(output=[reasoning, msg("ignore"), msg("hidden", phase="commentary"),
                                                   msg("First", "Second", phase="final_answer"),
                                                   msg("Third", phase="final_answer")])
        self.assertEqual(c.review("synthesis", QUESTION, []), "First\nSecond\nThird")
        self.assertEqual(self.send.call_args.args[1]["max_output_tokens"], 5120)

    def test_max_tokens_partial_is_labeled_settled_and_never_retried(self):
        c = self.cloud(output_language="zh-Hant")
        # Same settled cost can have several token combinations. Only a provider
        # status and incomplete_details authorize partial text.
        reply = _response("可核對的段落", status="incomplete", incomplete_details={"reason": "max_output_tokens"},
                          usage=dict(input_tokens=6924, output_tokens=1800,
                                     output_tokens_details={"reasoning_tokens": 1024, "unused": KEY}))
        reply["output"][-1]["status"] = "incomplete"
        self.send.return_value = reply
        with self.assertRaises(VisualReplyError) as err:
            c.review("batch_1", QUESTION, [_image()])
        failure = err.exception
        self.assertEqual(failure.stage, "batch_1")
        self.assertEqual(failure.reason, "max_output_tokens")
        self.assertEqual(failure.diagnostic, dict(reason="max_output_tokens", input_tokens=6924, output_tokens=1800,
                                                  reasoning_tokens=1024, output_limit=4096))
        self.assertTrue(failure.partial.startswith("部分回覆"))
        self.assertIn("可核對的段落", failure.partial)
        self.assertNotIn("可核對的段落", str(failure))
        self.assertNotIn(KEY, repr(vars(failure)))
        self.assertIn("1,800", str(failure))
        self.assertEqual(c.receipt()["cost_usd"], .05262)
        self.assertEqual(self.sql("SELECT stage, charged FROM research_stage_budget"), [("visual_batch_1", .05262)])
        self.assertEqual(self.sql("SELECT state, charged_usd FROM daily_budget_ledger"), [("settled", .05262)])
        with self.assertRaises(CloudError):
            c.review("batch_2", QUESTION, [])
        with self.assertRaises(CloudError):
            self.cloud().review("batch_1", QUESTION, [])
        self.send.assert_called_once()

    def test_refusals_unsupported_items_and_hidden_material_never_form_partials(self):
        def parts(*blocks):
            return [dict(type="message", role="assistant", content=list(blocks))]
        def visible(value):
            return dict(type="output_text", text=value)
        cut = dict(status="incomplete", incomplete_details=dict(reason="max_output_tokens"))
        cases = [
            (_response(output=[dict(type="reasoning", content=[KEY])]), "empty_output"),
            (_response(output=[], **cut), "max_output_tokens"),
            (_response(output=parts(visible("discard"), dict(type="refusal", refusal=KEY)), **cut), "refusal"),
            (_response(KEY, status="incomplete", incomplete_details={"reason": "content_filter"}), "content_filter"),
            (_response(KEY, status="incomplete", incomplete_details={"reason": KEY}), "incomplete"),
            (_response(KEY, status="failed", error={"message": KEY}), "provider_error"),
            (_response(KEY, **cut), "unsafe_output"),
            (_response(output=parts(visible(KEY[:5]), visible(KEY[5:])), **cut), "unsafe_output"),
            (_response(output=parts(visible("data:image/jpeg;base64,example")), **cut), "unsafe_output"),
            (_response(output=parts(visible("<think>hidden</think>"))), "unsafe_output"),
            (_response(output=parts(visible("x"*24001)), **cut), "oversized_output"),
            (_response(output=parts(visible("safe"), dict(type="function_call")), **cut), "invalid_output"),
            (_response(output=[None]), "invalid_output"),
            (_response(output=parts(dict(type="output_text", text=None))), "invalid_output"),
        ]
        for i, (reply, reason) in enumerate(cases, 1):
            self.send.return_value = reply
            with self.subTest(reason=reason), self.assertRaises(VisualReplyError) as raised:
                self.cloud().review(f"batch_{i}", QUESTION, [])
            failure = raised.exception
            self.assertEqual(failure.reason, reason)
            self.assertEqual(failure.partial, "")
            self.assertNotIn(KEY, str(failure) + repr(vars(failure)))
        self.assertEqual(self.send.call_count, len(cases))
        self.assertEqual(self.cloud().receipt()["cost_usd"], round(.006 * len(cases), 6))

    def test_token_overrun_never_releases_unverified_partial(self):
        self.send.return_value = _response("not safe", status="incomplete", incomplete_details=dict(reason="max_output_tokens"),
                                           usage=dict(input_tokens=50, output_tokens=4097))
        c = self.cloud()
        with self.assertRaises(CloudError) as raised:
            c.review("batch_1", QUESTION, [])
        self.assertNotIsInstance(raised.exception, VisualReplyError)
        self.assertNotIn("not safe", str(raised.exception))
        self.assertTrue(c.receipt()["calls"][0]["conservative_estimate"])
