from pathlib import Path
from datetime import date
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest

from winter_agents import a1, backtest_collections as filing, chat_ui


class BacktestCollectionTests(unittest.TestCase):
    def setUp(self):
        temp = self.enterContext(TemporaryDirectory())
        self.enterContext(patch.object(a1, "PRIVATE", Path(temp)))
        self.header = dict(id="old", kind="舊研究", title="原來的回測", as_of="2025-05-05", department="策略開發部")
        self.headers = [self.header]
        self.sources = [self.header["kind"]]

    def test_category_deletion_preserves_legacy_and_moved_records(self):
        native = filing.source_category("舊研究")
        other = filing.add_category("測試分組", self.sources)
        for invalid in ("", "未分類", "舊研究", "測試分組"):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                filing.add_category(invalid, self.sources)
        self.headers.append(dict(self.header, id="new"))
        filing.file_record("new", other, self.sources)
        filing.set_deleted("new", True)
        filing.delete_category(native, self.sources)
        self.assertEqual(filing.index(self.headers), ({other: "測試分組"}, {"old": filing.UNCATEGORIZED, "new": other}, {"new"}))
        filing.delete_category(other, self.sources)
        filing.set_deleted("new", False)
        restored_name = filing.add_category("舊研究", self.sources)
        self.assertEqual(filing.index(self.headers),
                         ({restored_name: "舊研究"}, {"old": filing.UNCATEGORIZED, "new": filing.UNCATEGORIZED}, set()))
        with self.assertRaises(ValueError):
            filing.file_record("old", other, self.sources)
        filing.file_record("new", other, self.sources, new_run=True)
        self.assertEqual(filing.index(self.headers)[1]["new"], filing.UNCATEGORIZED)

    def _app(self):
        def archive(path):
            if path.endswith("/archives"):
                return self.headers
            return dict(next(row for row in self.headers if path.endswith("/" + row["id"])), detail={})
        self.enterContext(patch.object(chat_ui, "_api", side_effect=archive))
        return AppTest.from_string("""
import streamlit as st
from winter_agents.strategy_department_page import show_strategy_department
st.session_state.setdefault('department-strategy-section', 'backtests')
show_strategy_department()
""", default_timeout=15).run()

    def test_add_move_delete_and_restore_using_department_controls(self):
        app = self._app()
        app.button(key="dept-add-category").click().run()
        app.text_input[0].set_value("研究組")
        next(b for b in app.button if b.label == "儲存類別").click().run()
        group = app.selectbox(key="dept-backtest-kind").value
        self.assertEqual(app.selectbox(key="dept-backtest-id").options, [])
        self.assertFalse(app.button(key="dept-add-record").disabled)
        app.selectbox(key="dept-backtest-kind").set_value("").run()
        next(b for b in app.button if b.label == "變更類別").click().run()
        next(s for s in app.selectbox if s.label == "目標類別").set_value(group).run()
        next(b for b in app.button if b.label == "儲存分類").click().run()
        self.assertEqual(app.selectbox(key="dept-backtest-kind").value, group)
        app.button(key="dept-delete-category").click().run()
        app.button(key="dept-confirm-delete-category-" + group).click().run()
        self.assertEqual(app.selectbox(key="dept-backtest-kind").value, filing.UNCATEGORIZED)
        self.assertEqual(app.selectbox(key="dept-backtest-id").value, "old")
        app.button(key="dept-delete-record").click().run()
        app.button(key="dept-confirm-delete-record-old").click().run()
        self.assertEqual(app.selectbox(key="dept-backtest-id").options, [])
        app.selectbox(key="dept-backtest-kind").set_value("trash").run()
        next(b for b in app.button if b.label == "還原紀錄").click().run()
        self.assertEqual(app.selectbox(key="dept-backtest-id").value, "old")
        self.assertFalse(app.exception)

    def test_new_run_passes_selected_settings_and_opens_the_saved_record(self):
        from winter_agents import department_backtest_runner as runner, strategy_department_page as page
        collection = filing.add_category("季度驗證", self.sources)
        rule = dict(id="rule", method="sector_relative_strength_v1", symbol="XLE", target_pct=25.0)
        self.enterContext(patch.object(page, "_strategy_items", return_value={
            "draft": ("助手草稿", "待補條件", {"assistant_draft": True}), "rule": ("回測版本", "XLE 動能", rule)}))
        data = dict(id="daily", label="日線", label_en="Daily", start="2025-01-01", end="2025-05-01")
        self.enterContext(patch.object(runner, "datasets", return_value=[data]))
        def save(*args, **kwargs):
            self.headers.insert(0, dict(self.header, id="saved", kind="自訂條件回測"))
            return "saved"
        launch = self.enterContext(patch.object(runner, "run", side_effect=save))
        app = self._app()
        app.selectbox(key="dept-backtest-kind").set_value(collection).run()
        app.button(key="dept-add-record").click().run()
        self.assertEqual(app.selectbox(key="dept-backtest-strategy").value, "rule")
        self.assertEqual(len(app.selectbox(key="dept-backtest-strategy").options), 1)
        self.assertEqual(next(s for s in app.selectbox if s.label == "儲存至類別").value, collection)
        app.date_input[0].set_value(date(2025, 3, 3))
        app.date_input[1].set_value(date(2025, 2, 3))
        next(b for b in app.button if b.label == "執行並儲存回測").click().run()
        self.assertTrue(app.error)
        launch.assert_not_called()
        app.date_input[1].set_value(date(2025, 4, 1))
        for entry, value in zip(app.number_input, [25000., 13., 3.], strict=True):
            entry.set_value(value)
        next(b for b in app.button if b.label == "執行並儲存回測").click().run()
        launch.assert_called_once_with("rule", rule, dataset_id="daily", start="2025-03-03", end="2025-04-01",
                                       initial_cash=25000., commission_bps=13., slippage_bps=3., title="XLE 動能")
        self.assertFalse(app.exception)
        self.assertEqual(app.selectbox(key="dept-backtest-id").value, "saved")
        self.assertEqual(filing.index(self.headers)[1]["saved"], collection)
