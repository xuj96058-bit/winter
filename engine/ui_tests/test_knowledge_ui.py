"""Real Streamlit interactions with isolated, synthetic knowledge sources."""
import importlib.util
from io import BytesIO
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
sys.path.insert(0, str(ROOT / "src"))
from memory_training.knowledge_store import KnowledgeStore

HAS_UI = importlib.util.find_spec("streamlit") is not None
if HAS_UI:
    from streamlit.testing.v1 import AppTest

EXPERIMENT = "runs/synthetic/primary"
_CONNECT = socket.socket.connect


def _loopback_only(sock, address):
    # Streamlit's Windows event loop uses a local TCP pair even in headless tests.
    if isinstance(address, tuple) and address[0] in {"127.0.0.1", "::1", "localhost"}:
        return _CONNECT(sock, address)
    raise AssertionError("PDF workflows must not make external connections")


def _two_page_pdf():
    from pypdf import PdfWriter
    from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject

    writer = PdfWriter()
    writer.add_blank_page(width=240, height=240)
    page = writer.add_blank_page(width=240, height=240)
    font = DictionaryObject({NameObject("/Type"): NameObject("/Font"), NameObject("/Subtype"): NameObject("/Type1"),
                             NameObject("/BaseFont"): NameObject("/Helvetica")})
    page[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})})
    stream = DecodedStreamObject()
    stream.set_data(b"BT /F1 11 Tf 20 100 Td (Orchid revenue was 42 million.) Tj ET")
    page[NameObject("/Contents")] = stream
    buffer = BytesIO()
    writer.write(buffer)
    return buffer.getvalue()


@unittest.skipUnless(HAS_UI, "Optional Streamlit dependency is not installed")
class KnowledgeUITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="knowledge-ui-", dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "knowledge.sqlite3"
        self.store = KnowledgeStore(self.db)

    def app(self, **state):
        script = f'''
import sys
sys.path.insert(0, {str(ROOT)!r})
sys.path.insert(0, {str(ROOT / "src")!r})
import streamlit as st
from memory_training.knowledge_store import KnowledgeStore
from early_winter.workbench.knowledge import show_sources, show_memories
class Catalog:
    def list_experiments(self):
        return [{{"id": {EXPERIMENT!r}, "label": "合成測試實驗"}}]
def navigate(page, **state):
    st.session_state["workspace"] = page
    for key, value in state.items():
        st.session_state[key] = value
st.session_state.setdefault("workspace", "知識庫")
st.radio("工作區", ["知識庫", "記憶追溯", "回撤反查"], key="workspace")
store = KnowledgeStore({str(self.db)!r})
if st.session_state["workspace"] == "知識庫":
    show_sources(store, Catalog(), navigate)
elif st.session_state["workspace"] == "記憶追溯":
    show_memories(store, Catalog(), navigate, provider_id="deepseek", model="deepseek-v4-pro",
                  api_key=st.session_state.get("test_key"), ready=bool(st.session_state.get("test_key")))
else:
    st.text(st.session_state.get("ew_trace_id", ""))
'''
        app = AppTest.from_string(script, default_timeout=15)
        for key, value in state.items():
            app.session_state[key] = value
        app.run()
        self.clean(app)
        return app

    def clean(self, app):
        self.assertFalse(app.exception, [e.message for e in app.exception])

    @staticmethod
    def button(app, label):
        return next(button for button in app.button if button.label == label)

    def test_experience_add_then_source_memory_roundtrip(self):
        app = self.app(ew_show_import=True, ew_import_mode="個人經驗")
        app.text_input(key="ew_import_title").set_value("合成的確認經驗")
        app.text_area(key="ew_import_experience").set_value("突破後還需要檢查成交成本。")
        self.button(app, "加入知識庫").click().run()
        self.clean(app)
        sources = self.store.list_sources(False)
        self.assertEqual(len(sources), 1)
        source = sources[0]
        self.assertEqual(app.session_state["ew_source_id"], source["id"])
        memory = self.store.list_memories()[0]
        app.button(key=f"ew_section_memory_{memory['id']}").click().run()
        self.clean(app)
        self.assertEqual(app.session_state["workspace"], "記憶追溯")
        self.assertIn("突破後還需要檢查成交成本。", [item.value for item in app.text])
        app.button(key=f"ew_memory_source_{source['id']}").click().run()
        self.clean(app)
        self.assertEqual(app.session_state["workspace"], "知識庫")
        self.assertIn("已定位到所選記憶的原文", [item.value for item in app.caption])

    def test_delete_requires_confirmation_cancel_preserves_and_cascade_keeps_tombstone(self):
        source = self.store.import_source("fixture.txt", b"Synthetic book excerpt.", "合成來源")
        memory = self.store.list_memories()[0]
        derived = self.store.add_derived_memory("Synthetic derived hypothesis", parent_memory_ids=[memory["id"]])
        self.store.add_evidence(derived["id"], EXPERIMENT, "counter", "Synthetic feedback text")
        app = self.app(ew_source_id=source["id"])
        app.button(key=f"ew_delete_open_{source['id']}").click().run()
        self.clean(app)
        self.assertEqual(next(m.value for m in app.metric if m.label == "受影響記憶"), "2")
        self.button(app, "取消刪除").click().run()
        self.clean(app)
        self.assertEqual(len(self.store.list_memories()), 2)
        app.button(key=f"ew_delete_open_{source['id']}").click().run()
        self.button(app, "確認刪除").click().run()
        self.clean(app)
        self.assertTrue(app.error)
        self.assertEqual(len(self.store.list_memories()), 2)
        app.checkbox(key=f"ew_delete_confirm_{source['id']}").check()
        self.button(app, "確認刪除").click().run()
        self.clean(app)
        self.assertEqual(self.store.list_memories(), [])
        deleted = self.store.source_detail(source["id"])
        self.assertEqual(deleted["source"]["status"], "deleted")
        self.assertEqual(deleted["experiments"][0]["id"], EXPERIMENT)
        self.assertTrue(deleted["experiments"][0]["source_deleted"])
        evidence = self.store.experiment_evidence(EXPERIMENT)[0]
        self.assertEqual(evidence["summary"], "")
        self.assertEqual(evidence["memory"]["text"], "")
        self.assertTrue(any("來源已刪除" in warning.value for warning in app.warning))
        self.button(app, "查看實驗與回撤").click().run()
        self.clean(app)
        self.assertEqual(app.session_state["ew_trace_id"], EXPERIMENT)

    def test_memory_evidence_and_navigation_are_retrospective(self):
        source = self.store.import_source("fixture.txt", b"Synthetic memory.", "合成來源")
        memory = self.store.list_memories()[0]
        app = self.app(workspace="記憶追溯", ew_memory_id=memory["id"])
        app.selectbox(key=f"ew_evidence_verdict_{memory['id']}").set_value("counter")
        app.text_area(key=f"ew_evidence_summary_{memory['id']}").set_value("合成測試：成本使這項假設失效。")
        self.button(app, "儲存實驗回饋").click().run()
        self.clean(app)
        evidence = self.store.memory_detail(memory["id"])["evidence"][0]
        self.assertEqual(evidence["verdict"], "counter")
        self.assertEqual(evidence["relation"], "manual_evidence")
        self.assertEqual(self.store.source_detail(source["id"])["source"]["experiment_count"], 1)
        self.assertTrue(any("事後人工註記" in c.value for c in app.caption))
        self.button(app, "查看實驗結果").click().run()
        self.clean(app)
        self.assertEqual(app.session_state["workspace"], "回撤反查")
        self.assertEqual(app.session_state["ew_trace_id"], EXPERIMENT)

    def test_source_deep_link_pages_to_exact_excerpt(self):
        text = "\n\n".join(f"Synthetic paragraph {i}." for i in range(1, 31))
        source = self.store.import_source("fixture.txt", text.encode(), "Thirty paragraphs")
        section = self.store.source_detail(source["id"])["sections"][26]
        app = self.app(ew_source_id=source["id"], ew_memory_id=section["note_id"])
        self.assertEqual(app.number_input(key=f"ew_sections_page_{source['id']}").value, 3)
        self.assertIn("Synthetic paragraph 27.", [item.value for item in app.text])
        self.assertIn("已定位到所選記憶的原文", [item.value for item in app.caption])
        app.number_input(key=f"ew_sections_page_{source['id']}").set_value(1).run()
        self.clean(app)
        self.assertEqual(app.number_input(key=f"ew_sections_page_{source['id']}").value, 1)

    def test_empty_experience_does_not_create_source(self):
        app = self.app(ew_show_import=True, ew_import_mode="個人經驗")
        self.button(app, "加入知識庫").click().run()
        self.clean(app)
        self.assertTrue(app.error)
        self.assertEqual(self.store.list_sources(), [])

    def test_failed_book_keeps_title_and_file_then_success_opens_clean_form(self):
        app = self.app(ew_show_import=True, ew_import_mode="書籍檔案")
        app.text_input(key="ew_import_title").set_value("待修正的合成書籍")
        app.file_uploader[0].set_value(("fixture.txt", b"\xff\xfeinvalid", "text/plain"))
        self.button(app, "加入知識庫").click().run()
        self.clean(app)
        self.assertTrue(app.error)
        self.assertEqual(self.store.list_sources(), [])
        self.assertEqual(app.text_input(key="ew_import_title").value, "待修正的合成書籍")
        self.assertEqual(app.file_uploader[0].value.name, "fixture.txt")
        self.assertEqual(app.file_uploader[0].value.getvalue(), b"\xff\xfeinvalid")

        # Only replace the bad file; the title must survive and be used by retry.
        app.file_uploader[0].set_value(("fixture.txt", b"Valid synthetic book.", "text/plain"))
        self.button(app, "加入知識庫").click().run()
        self.clean(app)
        self.assertEqual(self.store.list_sources(False)[0]["title"], "待修正的合成書籍")
        app.button(key="ew_add_source").click().run()
        self.clean(app)
        self.assertEqual(app.text_input(key="ew_import_title").value, "")
        self.assertIsNone(app.file_uploader[0].value)
        self.assertEqual(len(self.store.list_sources(False)), 1)

    def test_pdf_uploaded_locally_can_find_and_download_the_right_page(self):
        from pypdf import PdfReader
        from early_winter.document_library import read_page_pdf, search_pages

        pdf = _two_page_pdf()
        with patch.object(socket.socket, "connect", _loopback_only):
            app = self.app(ew_show_import=True, ew_import_mode="書籍檔案")
            app.file_uploader[0].set_value(("orchid.pdf", pdf, "application/pdf"))
            self.button(app, "加入知識庫").click().run()
            self.clean(app)
            source = self.store.list_sources(False)[0]
            doc_id = self.store.shared_pdf(source["id"])
            self.assertTrue(doc_id)
            self.assertTrue(self.store.import_source("renamed.pdf", pdf)["duplicate"])
            self.assertEqual(source["id"], self.store.list_sources(False)[0]["id"])
            app.text_input(key=f"ew_pdf_query_{doc_id}").set_value("Orchid").run()
            self.clean(app)
            self.assertIn("orchid.pdf · 第 2 頁", [item.value for item in app.text])
            self.assertIn("下載原始第 2 頁", [button.label for button in app.get("download_button")])
            downloaded = PdfReader(BytesIO(read_page_pdf(doc_id, 2, store_path=self.db)))
            self.assertEqual(len(downloaded.pages), 1)
            self.assertIn("42 million", downloaded.pages[0].extract_text())
            self.button(app, "返回全部來源").click().run()
            app.text_input(key="ew_pdf_query_all").set_value("Orchid").run()
            self.clean(app)
            self.assertIn("orchid.pdf · 第 2 頁", [item.value for item in app.text])
            self.store.delete_source(source["id"])
            self.assertFalse(search_pages("Orchid", store_path=self.db))
            from early_winter.workbench.chat_uploads import import_chat_files
            attachment = BytesIO(pdf)
            attachment.name = "private.pdf"
            ids, errors = import_chat_files(self.store, [attachment])
            self.assertEqual(errors, [])
            self.assertIsNone(self.store.shared_pdf(ids[0]))
            self.assertFalse(search_pages("Orchid", store_path=self.db))
            app = self.app(ew_source_id=ids[0])
            app.button(key=f"ew_share_pdf_{ids[0]}").click().run()
            self.clean(app)
            self.assertEqual(search_pages("Orchid", store_path=self.db)[0]["page"], 2)

    def test_department_navigation_shares_one_pdf_index_without_credentials(self):
        sys.path.insert(0, str(ROOT.parent))
        self.addCleanup(sys.path.remove, str(ROOT.parent))
        source = self.store.import_source("orchid.pdf", _two_page_pdf())
        doc_id = self.store.shared_pdf(source["id"])
        with (patch.dict(os.environ, {"EARLY_WINTER_KNOWLEDGE_DB": str(self.db)}),
              patch("dotenv.load_dotenv", return_value=False),
              patch("early_winter.workbench.settings.connection_values", return_value=("openai", "", "", False, False)),
              patch("early_winter.workbench.news.render_news"),
              patch("winter_agents.department_ui.show_department"),
              patch.object(socket.socket, "connect", _loopback_only)):
            app = AppTest.from_file(str(ROOT / "winter_app.py"), default_timeout=45)
            app.session_state["workspace"] = "投資分析"
            app.run()
            for section, page in (("新聞收集部", "實時新聞"), ("策略開發部", "策略版本")):
                app.radio(key="ew_main_section").set_value(section).run()
                self.clean(app)
                self.assertEqual(app.session_state["workspace"], page)
                app.text_input(key=f"ew_pdf_query_{page}").set_value("Orchid").run()
                self.clean(app)
                self.assertIn("orchid.pdf · 第 2 頁", [item.value for item in app.text])
                self.assertIn(f"ew_pdf_hit_{page}_{doc_id}_2", [item.key for item in app.get("download_button")])

    def test_scanned_source_is_saved_without_invented_memories(self):
        from PIL import Image, ImageDraw
        from pypdf import PdfReader
        from early_winter.document_library import document_info, read_page_pdf, search_pages
        from early_winter.document_parser import parser_revision

        page_image = Image.new("RGB", (600, 240), "white")
        ImageDraw.Draw(page_image).text((35, 55), "Orchid gross profit 120 million", fill="black", font_size=30)
        buffer = BytesIO()
        page_image.save(buffer, format="PDF")
        pdf = buffer.getvalue()
        self.assertFalse(PdfReader(BytesIO(pdf)).pages[0].extract_text().strip())
        with patch.object(socket.socket, "connect", _loopback_only):
            source = self.store.import_source("scan.pdf", pdf)
        self.assertEqual(source["memory_count"], 0)
        self.assertTrue(source["warnings"])
        doc_id = self.store.shared_pdf(source["id"])
        info = document_info(doc_id, store_path=self.db)
        self.assertEqual(info["page_count"], 1)
        if parser_revision().endswith(":ocr"):
            self.assertEqual(info["parser"], ["pdfplumber+raganything/rapidocr"])
            rows = search_pages("Orchid", doc_id=doc_id, store_path=self.db)
            self.assertEqual([row["page"] for row in rows], [1])
            self.assertIn("120", rows[0]["text"])
        original_page = PdfReader(BytesIO(read_page_pdf(doc_id, 1, store_path=self.db))).pages[0]
        self.assertEqual(original_page.images[0].image.size, page_image.size)
        app = self.app(ew_source_id=source["id"])
        self.assertIn("下載原始第 1 頁", [button.label for button in app.get("download_button")])

    def test_transient_failure_keeps_experience_for_retry_and_clears_after_success(self):
        app = self.app(ew_show_import=True, ew_import_mode="個人經驗")
        app.text_input(key="ew_import_title").set_value("保留這份經驗")
        app.text_area(key="ew_import_experience").set_value("合成經驗原文，失敗後可以直接重試。")
        with patch.object(KnowledgeStore, "import_source", side_effect=ValueError("合成的暫時失敗")):
            self.button(app, "加入知識庫").click().run()
        self.clean(app)
        self.assertTrue(app.error)
        self.assertEqual(app.text_input(key="ew_import_title").value, "保留這份經驗")
        self.assertEqual(app.text_area(key="ew_import_experience").value, "合成經驗原文，失敗後可以直接重試。")
        self.assertEqual(self.store.list_sources(), [])

        # Resubmit without filling anything again, then start another experience.
        self.button(app, "加入知識庫").click().run()
        self.clean(app)
        self.assertEqual(self.store.list_sources(False)[0]["title"], "保留這份經驗")
        app.session_state["ew_import_mode"] = "個人經驗"
        app.button(key="ew_add_source").click().run()
        self.clean(app)
        self.assertEqual(app.text_input(key="ew_import_title").value, "")
        self.assertEqual(app.text_area(key="ew_import_experience").value, "")

    def test_memory_home_groups_books_and_opens_original_order(self):
        source = self.store.import_source("first.txt", b"First excerpt.\n\nSecond excerpt.", "First book")
        self.store.import_source("second.txt", b"Another book excerpt.", "Second book")
        app = self.app(workspace="記憶追溯")
        self.assertIn("First book", [item.value for item in app.subheader])
        self.assertIn("Second book", [item.value for item in app.subheader])
        self.assertFalse(any("First excerpt." in item.value for item in app.text))
        self.assertFalse(any(button.key.startswith("ew_open_memory_") and not button.key.startswith("ew_open_memory_book_")
                             for button in app.button if button.key))
        app.button(key=f"ew_open_memory_book_{source['id']}").click().run()
        self.clean(app)
        texts = [item.value for item in app.text]
        self.assertLess(texts.index("First excerpt."), texts.index("Second excerpt."))
        self.assertEqual(sum(item.value == "**Agent 從這段學到了什麼**" for item in app.markdown), 2)
        self.assertTrue(app.button(key=f"ew_learn_book_{source['id']}").disabled)
        app.button(key="ew_all_memory_books").click().run()
        self.clean(app)
        self.assertIsNone(app.session_state["ew_memory_book_id"])

    def test_add_and_edit_without_key_preserve_original_and_mark_pending(self):
        source = self.store.import_source("fixture.txt", b"Original book excerpt.", "Editable book")
        original = self.store.source_detail(source["id"])["memories"][0]
        app = self.app(workspace="記憶追溯", ew_memory_book_id=source["id"])
        app.button(key=f"ew_add_memory_{source['id']}").click().run()
        app.text_input(key="ew_new_memory_title_0").set_value("我的補充")
        app.text_area(key="ew_new_memory_text_0").set_value("使用者新增的測試觀察。")
        self.button(app, "新增並儲存記憶").click().run()
        self.clean(app)
        added = next(m for m in self.store.source_detail(source["id"])["memories"] if m["id"] != original["id"])
        self.assertEqual(added["kind"], "user_added")
        self.assertEqual(added["title"], "我的補充")
        self.assertEqual(added["learning"]["status"], "pending")
        self.assertTrue(any("等待更新" in notice.value for notice in app.success))

        app.button(key=f"ew_edit_memory_{original['id']}").click().run()
        app.text_input(key="ew_memory_edit_title").set_value("修訂後的理解依據")
        app.text_area(key="ew_memory_edit_text").set_value("使用者修訂內容，保留一項條件。")
        self.button(app, "儲存記憶").click().run()
        self.clean(app)
        updated = self.store.memory_detail(original["id"])["memory"]
        self.assertEqual(updated["text"], "使用者修訂內容，保留一項條件。")
        self.assertGreater(updated["revision"], original["revision"])
        self.assertTrue(updated["edited"])
        self.assertEqual(self.store.source_detail(source["id"])["sections"][0]["text"], "Original book excerpt.")

    def test_memory_delete_confirmation_keeps_book_and_other_memory(self):
        source = self.store.import_source("fixture.txt", b"First memory.\n\nRetained memory.", "Book")
        memories = self.store.source_detail(source["id"])["memories"]
        removed, retained = memories
        app = self.app(workspace="記憶追溯", ew_memory_book_id=source["id"])
        app.button(key=f"ew_delete_memory_{removed['id']}").click().run()
        self.button(app, "確認移除記憶").click().run()
        self.assertEqual(self.store.memory_detail(removed["id"])["memory"]["status"], "active")
        self.assertTrue(app.error)
        app.checkbox(key=f"ew_memory_delete_confirm_{removed['id']}").check()
        self.button(app, "確認移除記憶").click().run()
        self.clean(app)
        self.assertEqual(self.store.memory_detail(removed["id"])["memory"]["status"], "deleted")
        self.assertEqual(self.store.memory_detail(retained["id"])["memory"]["status"], "active")
        self.assertEqual(self.store.source_detail(source["id"])["source"]["status"], "ready")
        self.assertEqual(self.store.source_detail(source["id"])["sections"][0]["text"], "First memory.")
        self.assertNotIn("First memory.", [item.value for item in app.text])

    def test_save_with_key_calls_learning_once_and_preserves_failed_saved_edit(self):
        source = self.store.import_source("fixture.txt", b"Synthetic original.", "Book")
        memory = self.store.source_detail(source["id"])["memories"][0]
        with patch("early_winter.workbench.knowledge_learning.learn_memory", return_value={
                "memory_id": memory["id"], "summary_updated": False, "error": "合成模型失敗；記憶已保存。"}) as learn:
            app = self.app(workspace="記憶追溯", ew_memory_book_id=source["id"], test_key="fake-ui-key")
            learn.assert_not_called()
            app.button(key=f"ew_edit_memory_{memory['id']}").click().run()
            learn.assert_not_called()
            app.text_area(key="ew_memory_edit_text").set_value("Changed synthetic text.")
            self.button(app, "儲存記憶").click().run()
            self.clean(app)
            self.assertEqual(learn.call_count, 1)
            self.assertEqual(learn.call_args.args[1:], (memory["id"], "deepseek", "deepseek-v4-pro", "fake-ui-key"))
            self.assertEqual(self.store.memory_detail(memory["id"])["memory"]["text"], "Changed synthetic text.")
            self.assertTrue(any("合成模型失敗" in warning.value for warning in app.warning))
            app.run()
            self.clean(app)
            self.assertEqual(learn.call_count, 1)
            self.assertNotIn(b"fake-ui-key", self.db.read_bytes())

    def test_concurrent_edit_is_not_silently_overwritten(self):
        source = self.store.import_source("fixture.txt", b"Original revision.", "Book")
        memory = self.store.source_detail(source["id"])["memories"][0]
        app = self.app(workspace="記憶追溯", ew_memory_book_id=source["id"])
        app.button(key=f"ew_edit_memory_{memory['id']}").click().run()
        self.store.update_memory(memory["id"], "Other user's newer revision.", "Newer", expected_revision=memory["revision"])
        app.text_area(key="ew_memory_edit_text").set_value("My uncommitted draft.")
        self.button(app, "儲存記憶").click().run()
        self.clean(app)
        self.assertTrue(app.error)
        self.assertEqual(self.store.memory_detail(memory["id"])["memory"]["text"], "Other user's newer revision.")
        self.assertEqual(app.text_area(key="ew_memory_edit_text").value, "My uncommitted draft.")

    def test_batch_learning_is_bounded_and_explicit(self):
        source = self.store.import_source("fixture.txt", b"Synthetic memory.", "Book")
        with patch("early_winter.workbench.knowledge_learning.learn_pending", return_value={
                "completed": 1, "failed": 0, "remaining": 0, "summary_updated": True, "error": None}) as learn:
            app = self.app(workspace="記憶追溯", ew_memory_book_id=source["id"], test_key="fake-ui-key")
            learn.assert_not_called()
            app.button(key=f"ew_learn_book_{source['id']}").click().run()
            self.clean(app)
            self.assertEqual(learn.call_count, 1)
            self.assertEqual(learn.call_args.kwargs, {"limit": 5, "output_language": "zh-Hant"})
            self.assertTrue(any("本批完成 1 條" in notice.value for notice in app.success))
            app.run()
            self.assertEqual(learn.call_count, 1)

    def test_real_learning_flow_renders_understanding_summary_and_stale_revision(self):
        source = self.store.import_source("fixture.txt", b"Synthetic original.", "Learning book")
        memory = self.store.source_detail(source["id"])["memories"][0]
        understanding = {"summary": "理解目前條件。", "conditions": "僅用於合成測試情境。",
                         "limitations": "沒有回測證據。", "research_use": "下一步需要對照測試。",
                         "source_quote": "Updated synthetic evidence."}
        summary = {"summary": "這本書目前整理出一項待驗證觀點。",
                   "themes": [{"title": "合成條件", "text": "條件與限制都有保存。", "memory_ids": [memory["id"]]}],
                   "limitations": "不能據此宣稱策略有效。"}
        metadata = {"provider": "deepseek", "model": "deepseek-v4-pro", "usage": {"total_tokens": 12}}
        with patch("early_winter.workbench.knowledge_learning.request_json",
                   side_effect=[(understanding, metadata), (summary, metadata)]) as request:
            app = self.app(workspace="記憶追溯", ew_memory_book_id=source["id"], test_key="fake-ui-key")
            app.button(key=f"ew_edit_memory_{memory['id']}").click().run()
            app.text_area(key="ew_memory_edit_text").set_value("Updated synthetic evidence.")
            self.button(app, "儲存記憶").click().run()
            self.clean(app)
            self.assertEqual(request.call_count, 2)
            self.assertIn(understanding["summary"], [item.value for item in app.text])
            self.assertIn(summary["summary"], [item.value for item in app.text])
            learned = self.store.memory_detail(memory["id"])["memory"]
            self.assertEqual(learned["learning"]["status"], "ready")
            self.assertEqual(self.store.source_detail(source["id"])["source"]["learning"]["ready_count"], 1)
            app.button(key="ew_all_memory_books").click().run()
            self.assertIn(summary["summary"], [item.value for item in app.text])
            self.assertEqual(request.call_count, 2)

        self.store.update_memory(memory["id"], "A later edit without learning.", expected_revision=learned["revision"])
        app.button(key=f"ew_open_memory_book_{source['id']}").click().run()
        self.clean(app)
        self.assertTrue(any("舊版理解" in item.value for item in app.warning))
        self.assertTrue(any("摘要依據較早" in item.value for item in app.warning))
        self.assertIn(understanding["summary"], [item.value for item in app.text])
        self.assertNotIn(b"fake-ui-key", self.db.read_bytes())


if __name__ == "__main__":
    unittest.main()
