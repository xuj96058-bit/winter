"""Exercise the A5 consent boundary with only synthetic uploads and a fake HTTP transport."""
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import streamlit as st
from streamlit.elements.widgets.chat import ChatInputValue
from streamlit.proto.Common_pb2 import FileURLs
from streamlit.runtime.uploaded_file_manager import UploadedFile, UploadedFileRec
from streamlit.testing.v1 import AppTest

from tests.test_strategy_document import pdf
from winter_agents import chat_ui, lab_ui


IDEA = "自主研究 AAPL MSFT NVDA，研究想法「20 日動能除以波動率」，最多 3 輪"
FORMULA = "回測 QQQ，因子公式=close/sma(close,20)-1"
MODEL = "gpt-6.2-sol"
CONNECTION = "synthetic-test-session"


class CloudConsentUiTests(unittest.TestCase):
    def setUp(self):
        self.store = Path(self.enterContext(TemporaryDirectory())) / "synthetic.db"
        self.enterContext(patch("winter_agents.a1.list_editions", return_value=[]))
        self.budget = self.enterContext(patch("winter_agents.research_budget.task_limit", return_value=1.25))
        self.enterContext(patch.object(chat_ui, "BASE", "http://127.0.0.1:8766"))
        opener = self.enterContext(patch.object(chat_ui, "build_opener"))
        opener.return_value.open.side_effect = self.transport
        self.posts, self.chats = [], []
        self.app = AppTest.from_string(
            "from pathlib import Path\nfrom winter_agents.chat_ui import show_commander\n"
            f"show_commander(openai_key={CONNECTION!r}, research_model={MODEL!r}, "
            f"autonomous=True, attachment_store=Path({str(self.store)!r}))", default_timeout=20)
        # Both settings are deliberate traps. Macro authorization is independent,
        # and lab work must never attach the strategy key in addition to research.
        self.app.session_state["macro_paid_allowed"] = True
        self.app.session_state["ai_provider"] = "openai"
        self.app.session_state["ai_api_key"] = "unused-test-only"
        self.app.run()
        self.assertFalse(self.app.exception)

    def transport(self, request, *, timeout):
        self.assertEqual(request.host, "127.0.0.1:8766")
        payload = json.loads(request.data) if request.data else None
        if request.selector == "/api/v1/conversations":
            if payload:
                self.chats.append(dict(id="test-thread", title="Synthetic conversation"))
                result = self.chats[-1]
            else:
                result = self.chats
        elif request.selector == "/api/v1/jobs":
            self.posts.append((payload, request))
            result = dict(id="fake-job")
        elif request.selector in ("/api/v1/conversations/test-thread/jobs", "/api/v1/conversations/test-thread/messages"):
            result = []
        else:
            self.fail("Unexpected request " + request.selector)
        if request.selector != "/api/v1/jobs":
            self.assertIsNone(request.get_header("X-winter-research-key"))
            self.assertIsNone(request.get_header("X-winter-strategy-key"))
        self.assertNotIn(CONNECTION.encode(), request.data or b"")
        self.assertNotIn(b"unused-test-only", request.data or b"")
        return BytesIO(json.dumps(result).encode())

    def consent(self):
        self.assertEqual(len(self.app.checkbox), 1)
        return self.app.checkbox[0]

    def send(self, prompt, uploads=()):
        if uploads:
            files = [UploadedFile(UploadedFileRec(str(i), name, mime, raw), FileURLs())
                     for i, (name, mime, raw) in enumerate(uploads)]
            one_shot = [ChatInputValue(text=prompt, files=files, _include_files=True)]
            chat_input = st.chat_input

            def deliver(*args, **kwargs):
                original = chat_input(*args, **kwargs)
                return one_shot.pop() if one_shot else original

            with patch.object(st, "chat_input", side_effect=deliver):
                self.app.run()
        else:
            self.app.chat_input(key="winter_a5_prompt").set_value(prompt).run()
        self.assertFalse(self.app.exception)

    def check_local(self):
        payload, request = self.posts[-1]
        self.assertFalse(payload["options"]["allow_paid"])
        self.assertNotIn("lab_cloud", payload["options"])
        self.assertIsNone(request.get_header("X-winter-research-key"))
        self.assertIsNone(request.get_header("X-winter-strategy-key"))

    def check_cloud(self):
        payload, request = self.posts[-1]
        opts = payload["options"]
        self.assertTrue(opts["lab_cloud"] and opts["allow_paid"] and opts["autonomous_research"])
        self.assertEqual((opts["research_model"], opts["research_provider"], opts["max_usd"]), (MODEL, "openai", 1.25))
        self.assertEqual(request.get_header("X-winter-research-key"), CONNECTION)
        self.assertIsNone(request.get_header("X-winter-strategy-key"))
        self.assertFalse(self.consent().value)

    def test_permission_resets_for_each_question(self):
        consent = self.consent()
        self.assertFalse(consent.value)
        for term in (MODEL, "1.25", "選定頁面", "最終盲測", "CSV"):
            self.assertIn(term, consent.label)
        self.send(FORMULA)
        self.check_local()
        self.consent().check().run()
        self.send(IDEA)
        self.check_cloud()
        self.send("自主研究 AAPL MSFT NVDA，動能，每週，最多 3 輪")
        self.check_local()

    def test_no_automatic_qwen_fallback_or_macro_consent(self):
        self.send(IDEA)
        self.assertFalse(self.posts)
        self.assertTrue(any("授權" in e.value for e in self.app.error))
        self.assertFalse(any((w.key or "").startswith("winter_research_provider_") for w in self.app.selectbox))
        self.assertFalse(self.consent().value)
        self.send(FORMULA)
        self.check_local()

    def test_pdf_needs_explicit_research_instruction_even_with_consent(self):
        body = pdf("synthetic.pdf", "PRIVATE_TEXT_ONLY_IN_ATTACHMENT\nscore = roc(close,20)").getvalue()
        upload = [("synthetic.pdf", "application/pdf", body)]
        for prompt in ("按第 1 頁回測", "按第 1 頁回測，公式=roc(close,20)"):
            self.consent().check().run()
            self.send(prompt, upload)
            self.check_local()
        self.consent().check().run()
        self.send("自主研究，按第 1 頁回測", upload)
        self.check_cloud()
        payload, request = self.posts[-1]
        self.assertEqual(payload["options"]["strategy_pdf"], sha256(body).hexdigest())
        self.assertNotIn(b"PRIVATE_TEXT_ONLY_IN_ATTACHMENT", request.data)
        self.assertNotIn(b"%PDF", request.data)

    def test_plain_csv_and_draft_are_never_paid(self):
        self.consent().check().run()
        self.send("請摘要這份檔案", [("journal.csv", "text/csv", b"date,symbol,close\n2025-01-01,XYZ,300")])
        self.check_local()
        self.consent().check().run()
        self.send("自主研究 QQQ，因子公式=roc(close,20)，只要草稿")
        self.check_local()

    def test_explicit_strategy_route_uses_only_research_header(self):
        self.app.selectbox(key="winter_agent_route").set_value("a3").run()
        self.consent().check().run()
        self.send(FORMULA)
        self.check_cloud()

    def test_budget_zero_blocks_high_level_tasks(self):
        self.budget.return_value = 0
        self.app.run()
        self.assertFalse(self.app.checkbox)
        self.send(IDEA)
        self.assertFalse(self.posts)
        self.assertTrue(any("正數預算" in e.value for e in self.app.error))

    def test_cloud_review_can_be_approved_after_missing_consent(self):
        question = "雲端覆核，" + FORMULA
        self.send(question)
        self.assertFalse(self.posts)
        self.assertTrue(self.app.error)
        self.consent().check().run()
        self.assertTrue(self.consent().value)
        self.send(question)
        self.check_cloud()

    def test_resending_cloud_job_requires_new_consent_and_unchanged_model(self):
        self.app.session_state["winter_pending"] = dict(
            route="auto", question=IDEA, request_id="test-id",
            options=dict(lab_cloud=True, allow_paid=True, autonomous_research=True,
                         research_provider="openai", research_model=MODEL, max_usd=1.25))
        self.app.run()
        self.assertFalse(any("重送" in b.label for b in self.app.button))
        self.consent().check().run()
        self.budget.return_value = 0.5
        self.app.run()
        self.assertFalse(self.consent().value)
        self.consent().check().run()
        self.assertFalse(any("重送" in b.label for b in self.app.button))
        self.budget.return_value = 1.25
        self.app.run()
        self.consent().check().run()
        self.app.session_state["winter_pending"]["options"]["research_model"] = "gpt-6.1-sol"
        self.app.run()
        self.assertFalse(any("重送" in b.label for b in self.app.button))
        self.app.session_state["winter_pending"]["options"]["research_model"] = MODEL
        self.app.run()
        next(b for b in self.app.button if "重送" in b.label).click().run()
        self.check_cloud()

    def test_missing_connection_does_not_silently_replace_selected_model(self):
        for connected, model in ((False, MODEL), (True, None)):
            with self.assertRaisesRegex(ValueError, "OpenAI"):
                lab_ui.research_options(IDEA, lambda zh, en: zh, route="auto", has_pdf=False, has_csv=False,
                                        report_id="", paid_turn=True, local_research=False, model=model,
                                        connected=connected, cap=1)
