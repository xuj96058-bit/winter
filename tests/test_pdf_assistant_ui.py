"""Streamlit assistant through the real Coordinator and historical ledger, without an HTTP service."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import pyarrow as pa
import streamlit as st
from streamlit.elements.widgets.chat import ChatInputValue
from streamlit.proto.Common_pb2 import FileURLs
from streamlit.runtime.uploaded_file_manager import UploadedFile, UploadedFileRec
from streamlit.testing.v1 import AppTest

from early_winter import task_documents
from tests.strategy_prices import strategy_prices
from tests.test_strategy_document import RULE, pdf
from winter_agents import chat_ui
from winter_agents.coordinator import Coordinator
from winter_agents.department_sources import WorkbenchSources


class AssistantPdfUiTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.store = root / "knowledge.db"
        self.enterContext(strategy_prices())
        self.enterContext(patch("winter_agents.a1.list_editions", return_value=[]))
        self.enterContext(patch("winter_agents.research_budget.task_limit", return_value=0.0))
        self.enterContext(patch("winter_agents.coordinator._environment_connection", return_value=None))
        self.enterContext(patch("winter_agents.intent._post", side_effect=AssertionError("No model calls")))
        self.enterContext(patch.object(chat_ui, "BASE", "http://127.0.0.1:8766"))
        opener = self.enterContext(patch.object(chat_ui, "build_opener"))
        opener.return_value.open.side_effect = self.transport
        sources = WorkbenchSources(root / "articles.db", root / "research.db", self.store)
        self.worker = Coordinator(root, workbench_sources=sources, start_worker=False)
        self.addCleanup(self.worker.close)
        self.posts, self.jobs = [], []
        self.app = AppTest.from_string(
            "from pathlib import Path\nfrom winter_agents.chat_ui import show_commander\n"
            f"show_commander(autonomous=True, attachment_store=Path({str(self.store)!r}))",
            default_timeout=30,
        ).run()
        self.assertFalse(self.app.exception)
        self.assertTrue(any("PDF" in x.label for x in self.app.expander))

    def transport(self, request, *, timeout):
        """Keep the real request serialization and readback. Only replace localhost transport."""
        path = request.selector
        payload = json.loads(request.data) if request.data else None
        if path == "/api/v1/conversations":
            result = self.worker.create_conversation(**payload) if payload else self.worker.list_conversations()
        elif path == "/api/v1/jobs":
            self.assertIsNone(request.get_header("X-winter-research-key"))
            self.assertIsNone(request.get_header("X-winter-strategy-key"))
            self.posts.append(payload)
            result = self.worker.submit(**payload)
            self.assertTrue(self.worker.run_once())
            self.jobs.append(self.worker.get_job(result["id"]))
        else:
            _, _, _, kind, key, collection = path.split("/")
            result = {("conversations", "jobs"): self.worker.list_jobs,
                      ("conversations", "messages"): self.worker.list_messages,
                      ("jobs", "events"): self.worker.list_events}[(kind, collection)](key)
        return BytesIO(json.dumps(result).encode())

    def upload(self, prompt, *pages):
        # AppTest.chat_input.set_value accepts only text. Supply Streamlit's
        # upload object once, then let the real widget handle the rerun.
        original = pdf("交易規則.pdf", *pages).getvalue()
        digest = sha256(original).hexdigest()
        file = UploadedFile(UploadedFileRec("upload", "交易規則.pdf", "application/pdf", original), FileURLs())
        values = [ChatInputValue(text=prompt, files=[file], _include_files=True)]
        real_input = st.chat_input

        def with_file(*args, **kwargs):
            self.assertIn("pdf", kwargs["file_type"])
            submitted = real_input(*args, **kwargs)
            return values.pop() if values else submitted

        with patch.object(st, "chat_input", side_effect=with_file):
            self.app.run()
        self.assertFalse(self.app.exception)
        self.assertFalse(self.app.error, [e.value for e in self.app.error])
        self.assertEqual(len(self.posts), 1)
        cid = self.app.query_params["conversation"]
        self.assertEqual(task_documents.read_original(self.store, cid, digest), original)
        self.assertIn("交易規則.pdf", [item.label for item in self.app.get("download_button")])
        self.assertNotIn("5 日均線上穿", json.dumps(self.posts[0], ensure_ascii=False))
        return digest

    def assert_replay(self, benchmark="SPY"):
        self.assertFalse(self.app.exception)
        self.assertFalse(self.app.error, [e.value for e in self.app.error])
        self.assertEqual(len(self.jobs), 1)
        job = self.jobs[0]
        self.assertEqual(job["status"], "completed", job.get("error"))
        self.assertEqual(self.posts[0]["route"], "auto")
        self.assertTrue(self.posts[0]["options"]["autonomous_research"])
        self.assertFalse(self.posts[0]["options"]["allow_paid"])
        self.assertEqual(job["research_budget"]["charged_upper_usd"], 0)
        result = job["result"]
        self.assertEqual(result["strategy_draft"]["status"], "ready", result["strategy_draft"]["message"])
        self.assertEqual(result["risk"]["status"], "consistent")
        self.assertFalse(result["risk"]["execution_authorized"])
        self.assertIn("獨立重算", "\n".join(el.value for el in self.app.markdown))
        report = result["a3"]
        fills = report["full"]["fills"]
        self.assertGreater(len(fills), 1)
        self.assertTrue(any("逐筆成交" in x.label for x in self.app.expander))
        frame, = [df.value for df in self.app.dataframe if "模擬成交價" in df.value.columns]
        self.assertEqual(frame["模擬成交價"].tolist(), [fill["execution_price"] for fill in fills])
        self.assertIn("觸發原因", frame.columns)
        self.assertIn("觸發價格", frame.columns)
        charts = [el.proto for el in self.app if el.type in ("vega_lite_chart", "arrow_vega_lite_chart")]
        self.assertTrue(charts, "Missing holdout chart")
        chart = charts[-1]
        layers = json.loads(chart.spec)["layer"]
        encoding = next(layer["encoding"] for layer in layers if layer["mark"]["type"] == "line")
        table = pa.ipc.open_stream(chart.datasets[0].data.data).read_all().to_pandas()
        labels = table[encoding["color"]["field"]]
        self.assertEqual(set(labels), {"策略", benchmark})
        for label, field in (("策略", "strategy"), (benchmark, "benchmark")):
            actual = table.loc[labels == label, encoding["y"]["field"]].tolist()
            self.assertEqual(actual, [pt[field] for pt in report["holdout"]["nav"]])
        return result, frame

    def test_text_strategy_runs_without_attachment(self):
        prompt = "回測 XLE，5 日均線上穿 20 日均線買入，5 日均線下穿 20 日均線賣出，最多持有 3 天，基準 XLK。"
        self.app.chat_input(key="winter_a5_prompt").set_value(prompt).run()
        result, frame = self.assert_replay("XLK")
        self.assertNotIn("strategy_pdf", self.posts[0]["options"])
        self.assertEqual(result["a3"]["rule_spec"]["max_holding_days"], 3)
        self.assertIn("持有上限", frame["觸發原因"].tolist())

    def test_file_without_prompt_runs_and_retains_source_receipt(self):
        digest = self.upload("", RULE)
        result, _ = self.assert_replay()
        self.assertEqual(self.posts[0]["options"]["strategy_pdf"], digest)
        self.assertEqual(result["strategy_draft"]["document"]["doc_id"], digest)
        self.assertIn(digest[:12], "\n".join(el.value for el in self.app.markdown))
        self.assertEqual(result["a3"]["symbol"], "XLE")

    def test_page_selection_and_text_overrides_reach_fills_and_chart(self):
        prompt = "按第 2 頁回測，初始資金 5 萬美元，倉位 40%，止蝕 5%，止盈 1%，基準 XLK。"
        self.upload(prompt, RULE.replace("XLE", "XLB"), RULE + "\n止蝕 8%\n止盈 10%")
        result, frame = self.assert_replay("XLK")
        self.assertEqual(result["strategy_draft"]["document"]["pages"], [2])
        report = result["a3"]
        self.assertEqual(report["symbol"], "XLE")
        self.assertEqual(report["full"]["metrics"]["initial_cash"], 50000)
        self.assertEqual(report["rule_spec"]["stop_loss_pct"], 5)
        self.assertEqual(report["rule_spec"]["take_profit_pct"], 1)
        self.assertEqual(report["rule_spec"]["target_pct"], 40)
        self.assertIn("止盈", frame["觸發原因"].tolist())
        self.assertTrue(any("盤中" in cell for cell in frame["成交時間"].tolist()))

    def test_summary_request_cannot_authorize_a_backtest(self):
        self.assert_summary("請摘要這份 PDF")

    def test_reading_about_stops_does_not_request_a_strategy(self):
        self.assert_summary("請摘要這份 PDF 的止蝕條件")

    def test_short_summary_instruction_shown_in_ui(self):
        self.assert_summary("摘要")

    def test_summary_with_backtest_opt_out(self):
        self.assert_summary("只做摘要，不要回測")

    def assert_summary(self, prompt):
        self.upload(prompt, RULE + "\n止蝕 5%")
        self.assertEqual(self.jobs[0]["status"], "completed", self.jobs[0].get("error"))
        self.assertNotIn("strategy_pdf", self.posts[0]["options"])
        self.assertIn("a1", self.jobs[0]["result"])
        self.assertFalse({"strategy_draft", "a3", "risk"}.intersection(self.jobs[0]["result"]))
        self.assertIn("止蝕 5%", "\n".join(el.value for el in self.app.markdown))
        self.assertFalse(any("逐筆成交" in x.label for x in self.app.expander))

    def test_draft_only_instruction_shown_in_ui(self):
        digest = self.upload("只要草稿", RULE)
        self.assertEqual(self.jobs[0]["status"], "completed", self.jobs[0].get("error"))
        self.assertEqual(self.posts[0]["options"].get("strategy_pdf"), digest)
        self.assertEqual(set(self.jobs[0]["result"]), {"strategy_draft"})
        draft = self.jobs[0]["result"]["strategy_draft"]
        self.assertEqual(draft["status"], "ready", draft.get("message"))
        self.assertEqual(draft["spec"]["symbol"], "XLE")
        self.assertFalse(any("逐筆成交" in x.label for x in self.app.expander))

    def test_ambiguous_pdf_requests_pages_before_simulating(self):
        self.upload("", "策略一\n" + RULE, "策略二\n" + RULE.replace("XLE", "XLK"))
        self.assertEqual(self.jobs[0]["status"], "completed", self.jobs[0].get("error"))
        self.assertEqual(set(self.jobs[0]["result"]), {"strategy_draft"})
        draft = self.jobs[0]["result"]["strategy_draft"]
        self.assertEqual(draft["status"], "clarify")
        self.assertIn("頁", draft["message"])
        self.assertFalse(any("逐筆成交" in x.label for x in self.app.expander))
        self.app.chat_input(key="winter_a5_prompt").set_value("按第 2 頁回測").run()
        self.assertFalse(self.app.exception)
        self.assertEqual(len(self.jobs), 2)
        job = self.jobs[-1]
        self.assertEqual(job["status"], "completed", job.get("error"))
        self.assertEqual(job["result"]["strategy_draft"]["document"]["pages"], [2])
        self.assertEqual(job["result"]["a3"]["symbol"], "XLK")
        self.assertEqual(job["result"]["risk"]["status"], "consistent")
