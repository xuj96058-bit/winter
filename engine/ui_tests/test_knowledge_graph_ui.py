"""Knowledge connections through real Streamlit interactions and synthetic data."""
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from memory_training.knowledge_store import KnowledgeStore
from memory_training.knowledge_graph import KnowledgeGraph

HAS_UI = importlib.util.find_spec("streamlit") is not None
if HAS_UI:
    from streamlit.testing.v1 import AppTest


@unittest.skipUnless(HAS_UI, "Optional Streamlit dependency is not installed")
class KnowledgeGraphUITests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix="graph-ui-", dir=ROOT / "tests")
        self.addCleanup(self.temp.cleanup)
        self.db = Path(self.temp.name) / "knowledge.db"
        self.store = KnowledgeStore(self.db)
        self.graph = KnowledgeGraph(self.store)
        self.a = self.source("來源甲", "liquidity credit funding stress 原始概念")
        self.b = self.source("來源乙", "liquidity credit funding stress 適用條件")
        self.c = self.source("來源丙", "separate unrelated evidence")

    def source(self, title, text):
        source = self.store.import_source(title + ".txt", text.encode("utf-8"), title=title)
        return self.store.source_detail(source["id"])["memories"][0]

    def app(self, memory_id=None, overview=False):
        script = f'''
import sys
sys.path[:0] = [{str(ROOT)!r}, {str(ROOT / "src")!r}]
import streamlit as st
from memory_training.knowledge_store import KnowledgeStore
from early_winter.workbench.knowledge import show_memories
class Catalog:
    def list_experiments(self):
        return []
def navigate(page, **values):
    st.session_state["workspace"] = page
    for key, value in values.items():
        st.session_state[key] = value
show_memories(KnowledgeStore({str(self.db)!r}), Catalog(), navigate)
'''
        app = AppTest.from_string(script, default_timeout=15)
        app.session_state["ew_memory_id"] = None if overview else (memory_id or self.a["id"])
        app.run()
        self.clean(app)
        return app

    def clean(self, app):
        self.assertFalse(app.exception, [item.message for item in app.exception])

    @staticmethod
    def button(app, label):
        return next(item for item in app.button if item.label == label)

    @staticmethod
    def text(app):
        return "\n".join(str(item.value) for kind in (app.text, app.caption, app.info, app.warning)
                         for item in kind)

    def open_form(self, app, to_id=None):
        app.toggle(key=f"ew_graph_add_open_{self.a['id']}").set_value(True).run()
        self.clean(app)
        app.selectbox(key=f"ew_graph_target_{self.a['id']}_0").set_value(to_id or self.b["id"])
        return app

    def test_manual_cross_source_relation_navigate_and_remove(self):
        app = self.open_form(self.app())
        app.selectbox(key=f"ew_graph_kind_{self.a['id']}_0").set_value("qualifies")
        app.text_area(key=f"ew_graph_reason_{self.a['id']}_0").set_value("甲的機制補充乙的適用條件")
        self.button(app, "儲存知識關係").click().run()
        self.clean(app)
        edge = self.graph.list_relations()[0]
        self.assertEqual((edge["from_id"], edge["to_id"], edge["kind"]), (self.a["id"], self.b["id"], "qualifies"))
        self.assertIn("甲的機制補充乙的適用條件", self.text(app))
        self.assertIn("來源甲", self.text(app))
        self.assertIn("來源乙", self.text(app))
        app.button(key=f"ew_graph_{self.a['id']}_open_{edge['id']}_{self.b['id']}").click().run()
        self.clean(app)
        self.assertEqual(app.session_state["ew_memory_id"], self.b["id"])
        app.button(key=f"ew_graph_{self.b['id']}_remove_{edge['id']}").click().run()
        self.clean(app)
        self.assertEqual(self.graph.list_relations(), [])
        self.assertEqual(len(self.store.list_memories()), 3)

    def test_suggestion_candidate_confirm_and_source_delete_scrub(self):
        app = self.app()
        app.button(key=f"ew_graph_find_{self.a['id']}").click().run()
        self.clean(app)
        self.button(app, "存為候選").click().run()
        self.clean(app)
        edge = self.graph.list_relations()[0]
        self.assertEqual((edge["kind"], edge["origin"], edge["status"]), ("related", "keyword", "candidate"))
        app.button(key=f"ew_graph_{self.a['id']}_confirm_{edge['id']}").click().run()
        self.clean(app)
        self.assertEqual(self.graph.list_relations()[0]["status"], "confirmed")
        reason = edge["reason"]
        self.store.delete_source(self.b["source_ids"][0])
        app.checkbox(key=f"ew_graph_inactive_{self.a['id']}").set_value(True).run()
        self.clean(app)
        self.assertNotIn(reason, self.text(app))
        self.assertNotIn("適用條件", self.text(app))
        self.assertEqual(self.graph.list_relations(), [])

    def test_suggestion_direct_accept_records_confirmation(self):
        app = self.app()
        app.button(key=f"ew_graph_find_{self.a['id']}").click().run()
        self.button(app, "確認為主題相關").click().run()
        self.clean(app)
        edge = self.graph.list_relations()[0]
        self.assertEqual((edge["status"], edge["origin"]), ("confirmed", "keyword"))
        self.assertIsNotNone(edge["confirmed_at"])

    def test_manual_form_rejects_target_edited_after_form_open(self):
        app = self.open_form(self.app())
        self.store.update_memory(self.b["id"], "已修訂的其他內容", expected_revision=self.b["revision"])
        app.text_area(key=f"ew_graph_reason_{self.a['id']}_0").set_value("基於舊版本的判斷")
        self.button(app, "儲存知識關係").click().run()
        self.clean(app)
        self.assertTrue(app.error)
        self.assertEqual(self.graph.list_relations(), [])
        self.button(app, "重新載入關係表單").click().run()
        self.button(app, "儲存知識關係").click().run()
        self.clean(app)
        self.assertEqual(len(self.graph.list_relations()), 1)

    def test_overview_filter_and_open_connected_memory(self):
        edge = self.graph.add_relation(self.a["id"], self.b["id"], "contradicts", "條件矛盾值得保留")
        self.graph.add_relation(self.a["id"], self.c["id"], "related", "人工指定的相關研究")
        app = self.app(overview=True)
        app.toggle(key="ew_graph_overview_open").set_value(True).run()
        app.selectbox(key="ew_graph_overview_kind").set_value("contradicts").run()
        self.clean(app)
        self.assertIn("條件矛盾值得保留", self.text(app))
        self.assertNotIn("人工指定的相關研究", self.text(app))
        app.button(key=f"ew_graph_overview_open_{edge['id']}_{self.b['id']}").click().run()
        self.clean(app)
        self.assertEqual(app.session_state["ew_memory_id"], self.b["id"])

    def test_parent_provenance_is_readonly_and_invalidated_edge_is_not_active(self):
        derived = self.store.add_derived_memory("依據父記憶形成的假設", parent_memory_ids=[self.a["id"]])
        app = self.app(memory_id=derived["id"])
        self.assertIn("來源依賴，自動追溯", self.text(app))
        self.assertFalse(any(button.label == "移除關係" for button in app.button))
        self.graph.add_relation(self.b["id"], self.c["id"], "supports", "舊版本推論")
        self.store.update_memory(self.c["id"], "新的內容")
        app = self.app(memory_id=self.b["id"])
        self.assertNotIn("舊版本推論", self.text(app))
        app.checkbox(key=f"ew_graph_inactive_{self.b['id']}").set_value(True).run()
        self.clean(app)
        self.assertIn("來源已變更，關係待重建", self.text(app))
        self.assertFalse(any(button.label == "確認此關係" for button in app.button))

    def test_empty_search_and_empty_reason_do_not_write(self):
        app = self.open_form(self.app())
        self.button(app, "儲存知識關係").click().run()
        self.clean(app)
        self.assertTrue(app.error)
        self.assertEqual(self.graph.list_relations(), [])
        app.text_input(key=f"ew_graph_target_search_{self.a['id']}").set_value("does-not-exist").run()
        self.clean(app)
        self.assertIn("沒有符合條件的其他記憶", self.text(app))
        self.assertFalse(any(button.label == "儲存知識關係" for button in app.button))


if __name__ == "__main__":
    unittest.main()
