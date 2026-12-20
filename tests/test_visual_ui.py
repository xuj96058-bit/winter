"""The live upgrade path and new worker must display the same conversation-scoped attachments."""
from pathlib import Path
from types import SimpleNamespace
from tempfile import TemporaryDirectory
from unittest.mock import patch
from unittest import TestCase
import os

import streamlit as st
from streamlit.elements.widgets.chat import ChatInputValue
from streamlit.proto.Common_pb2 import FileURLs
from streamlit.runtime.uploaded_file_manager import UploadedFile, UploadedFileRec
from streamlit.testing.v1 import AppTest

from early_winter import task_documents as docs
from tests.test_slide_reader import _pptx
from tests.test_visual_chat import _png, _upload
from winter_agents import chat_ui, visual_upgrade, visual_chat
from winter_agents.coordinator import Coordinator


class VisualUi(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.store = self.root / "knowledge.db"
        self.commander = Coordinator(self.root, start_worker=False,
                                     workbench_sources=SimpleNamespace(knowledge_db=self.store))
        self.addCleanup(self.commander.close)
        self.enterContext(patch.dict(os.environ, WINTER_BUDGET_DB=str(self.commander.db_path),
                                     EARLY_WINTER_KNOWLEDGE_DB=str(self.store)))
        self.enterContext(patch("winter_agents.a1.list_editions", return_value=[]))
        self.enterContext(patch("winter_agents.research_budget.task_limit", return_value=1.5))
        self.enterContext(patch.object(chat_ui, "_api", side_effect=self.api))
        self.ocr = self.enterContext(patch("early_winter.visual_ocr.ocr_images",
                            side_effect=lambda batch: ["OCR-result"]*len(batch)))
        self.enterContext(patch("winter_agents.coordinator._environment_connection",
                                side_effect=AssertionError("No environment connection")))
        self.app = AppTest.from_string(
            "from pathlib import Path\nfrom winter_agents.chat_ui import show_commander\n"
            f"show_commander(autonomous=True,attachment_store=Path({str(self.store)!r}),"
            "openai_key='test-only',research_model='gpt-6.2-sol',toolbar=__import__('streamlit'))",
            default_timeout=25)
        self.legacy = False
        self.posts = []
        self.app.run()
        self.assertFalse(self.app.exception)

    def api(self, path, payload=None, **keys):
        c = self.commander
        if (payload or {}).get("options", {}).get("visual_cloud"):
            self.assertEqual(keys, {"research_key": "test-only"})
        else:
            self.assertFalse(any(keys.values()), "Local reading must not use credentials")
        if path == "/api/health":
            return dict(service="winter-commander", installation=str(Path(chat_ui.__file__).resolve().parents[1]),
                        visual_reading=0 if self.legacy else 2)
        if path == "/api/v1/conversations":
            return c.create_conversation(**payload) if payload else c.list_conversations()
        if path == "/api/v1/jobs":
            self.posts.append(payload)
            job = c.submit(**payload, research_api_key=keys.get("research_key"))
            self.assertTrue(c.run_once())
            return job
        _, _, _, resource, ident, collection = path.split("/")
        return {"messages": c.list_messages, "jobs": c.list_jobs, "events": c.list_events}[collection](ident)

    def send(self, name, data, prompt=""):
        mime = ("application/vnd.openxmlformats-officedocument.presentationml.presentation"
                if name.endswith(".pptx") else "image/png")
        upload = UploadedFile(UploadedFileRec("1", name, mime, data), FileURLs())
        pending = [ChatInputValue(text=prompt, files=[upload], _include_files=True)]
        original = st.delta_generator.DeltaGenerator.chat_input
        def inject(delta, *args, **kwargs):
            self.assertIn("png", kwargs["file_type"])
            self.assertIn("pptx", kwargs["file_type"])
            result = original(delta, *args, **kwargs)
            return pending.pop() if pending else result
        with patch.object(st.delta_generator.DeltaGenerator, "chat_input", new=inject):
            self.app.run()
        self.assertFalse(self.app.exception)
        self.assertFalse(self.app.error)
        self.assertFalse(pending)

    def test_welcome_image_routes_to_local_by_default(self):
        self.send("chart.png", _png())
        self.assertEqual(len(self.posts), 1)
        self.assertFalse(self.posts[0]["options"]["allow_paid"])
        self.assertFalse(self.app.checkbox[0].value)
        self.assertEqual(self.posts[0]["route"], "chat")
        self.ocr.assert_called_once()
        self.assertTrue(any("本機 CPU" in w.value for w in self.app.caption))
        self.assertIn("逐頁擷取", self.posts[0]["question"])
        self.assertTrue(any("OCR-result" in w.value for w in self.app.text))

    def test_untrusted_ocr_is_shown_as_literal_text(self):
        value = "![tracking](https://example.invalid/image)\n# Not a heading"
        self.ocr.side_effect = lambda images: [value] * len(images)
        self.send("chart.png", _png())
        self.assertTrue(any(value in w.value for w in self.app.text))
        self.assertFalse(any("example.invalid" in w.value for w in self.app.markdown))

    def _test_cloud(self, legacy):
        from tests.test_visual_batches import _deck
        from tests.test_visual_research import reply
        self.legacy = legacy
        self.app.checkbox[0].check().run()
        with patch("early_winter.workbench.chat._send_json", side_effect=reply) as send:
            self.send("示例.pptx", _deck(12), "整份研究")
            self.assertEqual(send.call_count, 3)
            self.assertTrue(any("本機 OCR" in w.value for w in self.app.caption))
            self.assertEqual(len(self.posts), int(not legacy))
            self.assertFalse(self.app.checkbox[0].value)
            self.assertIn("跨頁綜合。", [w.value for w in self.app.markdown])
            self.assertTrue(any("2 / 2" in w.value for w in self.app.caption))
            self.app.chat_input(key="winter_a5_prompt").set_value("再看第 9 頁的圖").run()
            self.assertFalse(self.app.exception)
            self.assertEqual(send.call_count, 3)
            self.assertTrue(any("本機 CPU" in w.value for w in self.app.caption))
            self.assertEqual(self.ocr.call_count, 2)

    def test_cloud_consent_current_worker(self):
        self._test_cloud(False)

    def test_cloud_consent_live_compatibility_mode(self):
        self._test_cloud(True)

    def test_incomplete_first_reply_shows_local_text_without_second_call(self):
        from tests.test_visual_research import reply
        def missing(*args):
            return dict(reply(*args), status="incomplete", incomplete_details={"reason":"max_output_tokens"})
        self.legacy = True
        self.app.checkbox[0].check().run()
        with patch("early_winter.workbench.chat._send_json", side_effect=missing) as send:
            self.send("示例.pptx", _pptx(), "第 2 頁")
            self.assertTrue(any("OCR-result" in t.value for t in self.app.text))
            self.assertTrue(any("輸出上限" in t.value for t in self.app.text))
            self.app.run()
            self.assertFalse(self.app.exception)
            send.assert_called_once()

    def test_legacy_running_server_pptx_and_followup_without_api_dispatch(self):
        self.legacy = True
        self.send("纏論.pptx", _pptx(), "請閱讀第 2 頁")
        self.assertEqual(self.posts, [])
        self.ocr.assert_called_once()
        self.assertTrue(any("OCR-result" in t.value for t in self.app.text))
        self.app.chat_input(key="winter_a5_prompt").set_value("再看第 2 頁的圖表").run()
        self.assertFalse(self.app.exception)
        self.assertFalse(self.app.error)
        self.ocr.assert_called_once()
        cid = self.app.query_params["conversation"]
        self.assertEqual(len(self.commander.list_messages(cid)), 4)
        self.assertFalse(self.commander.run_once())
        self.assertEqual(len(docs.list_files(self.store,cid)), 1)
        self.assertEqual(self.posts, [])

    def test_duplicate_local_receipt_and_other_conversation(self):
        cid = self.commander.create_conversation()["id"]
        files = docs.prepare([_upload("chart.png", _png())])
        docs.save(self.store, cid, files)
        draft = dict(question="describe this", route="chat", request_id="once",
                     options=dict(allow_paid=False, visual_files=[files[0][1]]))
        def run(c):
            visual_upgrade.local_turn(self.store,c,draft,lambda *args: None)
        run(cid)
        run(cid)
        self.ocr.assert_called_once()
        self.assertEqual(len(self.commander.list_messages(cid)),2)
        with self.assertRaises(ValueError):
            run(self.commander.create_conversation()["id"])
        draft["question"]="changed"
        with self.assertRaises(ValueError):
            run(cid)

    def test_verify_images_from_only_the_original_conversation(self):
        self.send("示例.pptx", _pptx(), "第二頁")
        cid = self.app.query_params["conversation"]
        reply = self.commander.list_messages(cid)[-1]["artifact"]
        links = reply["image_links"]
        self.assertEqual(links[0]["page"], 2)
        original, = visual_chat.original_images(self.store, cid, links)
        self.assertEqual(original, self.ocr.call_args.args[0][0]["data"])
        with self.assertRaises(ValueError):
            list(visual_chat.original_images(self.store, cid, [dict(links[0], sha256="tampered")]))
        with self.assertRaises(ValueError):
            list(visual_chat.original_images(self.store, "other", links))

    def test_page_requests(self):
        for prompt in ("第2張幻燈片", "投影片 2", "第2張", "第二頁", "slide 2"):
            self.assertEqual(visual_chat._requested(prompt), [2])
        self.assertEqual(visual_chat._requested("第二至第四頁"), [2, 3, 4])


class VisualHistory(TestCase):
    def test_legacy_single_image_and_batch_artifacts_render_without_rereading(self):
        script = """
from winter_agents.visual_ui import visual_reading_ui
visual_reading_ui(dict(mode="vision", reading_id="legacy_image", summary="Old image findings",
                       image_count=0, coverage=[], evidence=[], image_links=[]))
visual_reading_ui(dict(mode="local_batches", reading_id="legacy_batch", summary="Old batch findings",
                       image_count=1, status="complete", plan=[dict(coverage=[], count=1)],
                       batches=[dict(summary="Old batch findings", coverage=[], image_links=[])]))
"""
        with patch("early_winter.visual_ocr.ocr_images", side_effect=AssertionError("no new OCR")):
            app = AppTest.from_string(script, default_timeout=15).run()
        self.assertFalse(app.exception)
        self.assertEqual([w.value for w in app.markdown], ["Old image findings", "Old batch findings"])
