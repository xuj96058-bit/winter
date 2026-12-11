"""Semantic analysis controls use mock model work and real native interactions."""
import importlib.util
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from memory_training.knowledge_graph import KnowledgeGraph
from memory_training.knowledge_store import KnowledgeStore

HAS_UI = importlib.util.find_spec("streamlit") is not None
if HAS_UI:
    from streamlit.testing.v1 import AppTest

FAKE_KEY = "synthetic-semantic-ui-test-key-never-valid"


@unittest.skipUnless(HAS_UI, "Optional Streamlit dependency is not installed")
class SemanticGraphUITests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory(prefix="semantic-ui-", dir=ROOT / "tests")
        self.addCleanup(temporary.cleanup)
        self.db = Path(temporary.name) / "knowledge.db"
        self.store = KnowledgeStore(self.db)
        self.graph = KnowledgeGraph(self.store)
        self.a = self.source("風險管理", "若船隻超載，遇浪時可能無法回到平衡。")
        self.b = self.source("系統穩定", "預留緩衝容量，有助於吸收突發需求。")
        self.prefix = f"ew_semantic_{self.a['id']}"
        self.plan = self.mock("early_winter.workbench.knowledge_semantics.plan_semantic_links")
        self.plan.return_value = {"eligible_count": 2, "selected_count": 2, "estimated_calls": 1, "truncated": False}
        self.infer = self.mock("early_winter.workbench.knowledge_semantics.infer_semantic_links")
        self.infer.return_value = {"analysed_count": 2, "inferred_count": 1, "candidate_count": 1,
                                   "skipped_count": 0, "calls": 1}

    def mock(self, target, **kwargs):
        patcher = patch(target, **kwargs)
        self.addCleanup(patcher.stop)
        return patcher.start()

    def source(self, title, content):
        source = self.store.import_source(title + ".txt", content.encode(), title=title)
        return self.store.source_detail(source["id"])["memories"][0]

    def app(self, *, ready=True, opened=True):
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
show_memories(KnowledgeStore({str(self.db)!r}), Catalog(), navigate,
              provider_id="deepseek", model="deepseek-v4-pro", api_key={FAKE_KEY if ready else None!r}, ready={ready!r})
'''
        app = AppTest.from_string(script, default_timeout=20)
        app.session_state["ew_memory_id"] = self.a["id"]
        app.session_state[f"{self.prefix}_open"] = opened
        app.run()
        self.clean(app)
        return app

    def clean(self, app):
        self.assertFalse(app.exception, [item.message for item in app.exception])

    @staticmethod
    def text(app):
        return "\n".join(str(item.value) for group in (app.text, app.markdown, app.caption, app.info,
                                                     app.warning, app.error, app.success) for item in group)

    def test_closed_panel_and_ordinary_reruns_do_not_analyse(self):
        app = self.app(opened=False)
        self.plan.assert_not_called()
        self.infer.assert_not_called()
        app.session_state[f"{self.prefix}_open"] = True
        app.run()
        self.clean(app)
        self.assertEqual(app.multiselect(key=f"{self.prefix}_sources").value, self.a["source_ids"])
        app.run()
        self.infer.assert_not_called()
        self.assertIn("不以共同詞彙篩選", self.text(app))
        self.assertIn("不是正確率", self.text(app))

    def test_partial_batches_and_excerpts_are_visible(self):
        self.plan.return_value.update(eligible_count=50, truncated=True, excerpted_count=1)
        app = self.app()
        self.assertIn("本次只處理範圍內的一批", self.text(app))
        self.assertIn("語義判斷僅涵蓋這些片段", self.text(app))
        self.infer.assert_not_called()

    def test_keyless_or_empty_plan_disables_run(self):
        app = self.app(ready=False)
        self.assertTrue(app.button(key=f"{self.prefix}_run").disabled)
        self.assertIn("先在「設定 → AI 與研究」配置連線", self.text(app))
        self.plan.return_value = {"eligible_count": 0, "selected_count": 0, "estimated_calls": 0, "truncated": False}
        app = self.app()
        self.assertTrue(app.button(key=f"{self.prefix}_run").disabled)
        self.infer.assert_not_called()

    def test_explicit_run_uses_selected_scope_connection_and_batch_once(self):
        app = self.app()
        scope = [*self.a["source_ids"], *self.b["source_ids"]]
        app.multiselect(key=f"{self.prefix}_sources").set_value(scope).run()
        app.number_input(key=f"{self.prefix}_limit").set_value(3).run()
        app.number_input(key=f"{self.prefix}_offset").set_value(2).run()
        app.toggle(key=f"{self.prefix}_auto").set_value(False).run()
        self.infer.assert_not_called()
        app.button(key=f"{self.prefix}_run").click().run()
        self.clean(app)
        self.infer.assert_called_once()
        call = self.infer.call_args
        self.assertEqual(call.args[1:], (self.a["id"], scope, "deepseek", "deepseek-v4-pro", FAKE_KEY))
        self.assertEqual(call.kwargs, {"auto_link": False, "limit": 3, "offset": 2})
        self.assertIn("建立 1 條 Agent 推斷、1 條候選", self.text(app))
        app.run()
        self.infer.assert_called_once()

    def test_scope_must_include_all_anchor_sources(self):
        app = self.app()
        self.plan.reset_mock()
        app.multiselect(key=f"{self.prefix}_sources").set_value(self.b["source_ids"]).run()
        self.clean(app)
        self.assertIn("保留目前記憶的全部來源", self.text(app))
        self.plan.assert_not_called()
        self.infer.assert_not_called()
        self.assertFalse(any(item.key == f"{self.prefix}_run" for item in app.button))

    def test_provider_error_never_displays_or_persists_response_details(self):
        unsafe_detail = "synthetic-provider-response-with-private-content"
        self.infer.side_effect = RuntimeError(unsafe_detail)
        app = self.app()
        app.button(key=f"{self.prefix}_run").click().run()
        self.clean(app)
        self.assertIn("語義分析未完成", self.text(app))
        self.assertNotIn(unsafe_detail, self.text(app))
        self.assertNotIn(unsafe_detail, self.db.read_bytes().decode("utf-8", errors="ignore"))
        self.assertEqual(self.graph.list_relations(), [])

    def test_inferred_card_shows_evidence_and_can_be_confirmed(self):
        relation = self.graph.add_relation(self.a["id"], self.b["id"], "related", "緩衝空間保留了調整能力。")
        relation.update(origin="agent", status="inferred", inference={
            "provider": "deepseek", "model": "deepseek-v4-pro", "confidence": .91,
            "from_quote": "若船隻超載", "to_quote": "預留緩衝容量",
            "conditions": "這是跨領域類比，不能視為相同定量規律。", "prompt_version": "semantic-v1"})
        self.mock("early_winter.workbench.knowledge_graph_ui.KnowledgeGraph.list_relations", return_value=[relation])
        confirm = self.mock("early_winter.workbench.knowledge_graph_ui.KnowledgeGraph.confirm_relation",
                            side_effect=lambda _: relation.update(status="confirmed") or relation)
        app = self.app(opened=False)
        rendered = self.text(app)
        self.assertIn("Agent 推斷，可供召回", rendered)
        self.assertIn("Agent 語義分析", rendered)
        self.assertIn("模型自評：91%", rendered)
        self.assertIn("這是跨領域類比", rendered)
        self.assertIn("預留緩衝容量", rendered)
        app.button(key=f"ew_graph_{self.a['id']}_confirm_{relation['id']}").click().run()
        self.clean(app)
        confirm.assert_called_once_with(relation["id"])
        self.assertIn("使用者已確認 Agent 推斷", self.text(app))
        self.infer.assert_not_called()


if __name__ == "__main__":
    unittest.main()
