"""NDx page navigation is local and does not launch work on rendering."""
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))


class BrokerUITests(unittest.TestCase):
    def test_page_renders_without_network_or_subprocess(self):
        from streamlit.testing.v1 import AppTest
        script = ("from pathlib import Path\n"
                  "from early_winter.workbench.broker import render_broker\n"
                  f"render_broker('行情與執行', Path({str(ROOT)!r}))\n")
        with patch("early_winter.workbench.broker.start_task", side_effect=AssertionError("Unexpected process")):
            app = AppTest.from_string(script, default_timeout=15).run()
            self.assertFalse(app.exception)
            self.assertEqual(app.segmented_control(key="ndx_view").value, "模擬盤")
            self.assertTrue(app.button(key="ndx_paper_query").disabled)
            app.segmented_control(key="ndx_view").set_value("連線設定").run()
            self.assertFalse(app.exception)
            app.text_input(key="ndx_host").set_value("localhost")
            app.button(key="FormSubmitter:ndx_connection_form-套用本次連線設定").click().run()
            self.assertTrue(app.session_state["ndx_connection_ready"])
            app.segmented_control(key="ndx_view").set_value("研究流程").run()
            self.assertEqual(app.session_state["ndx_host"], "localhost")
            self.assertFalse(app.button(key="ndx_run").disabled)
            app.segmented_control(key="ndx_view").set_value("訂單預覽").run()
            self.assertFalse(app.exception)
            app.button(key="FormSubmitter:ndx_order_form-建立離線預覽").click().run()
            self.assertFalse(app.exception)
            self.assertEqual(app.session_state["ndx_order_preview"]["code"], "US.AAPL")

    def test_paper_query_renders_selected_account_and_never_requeries_on_navigation(self):
        from streamlit.testing.v1 import AppTest
        script = ("from pathlib import Path\n"
                  "from early_winter.workbench.broker import render_broker\n"
                  f"render_broker('行情與執行', Path({str(ROOT)!r}))\n")
        snapshot = {"env": "SIMULATE", "acc_id": 19, "cash": 212.50, "nav": 1234.56,
                    "positions": {"US.X": 2}, "sellable": {"US.X": 2}, "orders": []}
        with patch("early_winter.workbench.broker.query_paper_account",
                   side_effect=[[{"acc_id": 19}], snapshot]) as query:
            app = AppTest.from_string(script, default_timeout=15).run()
            query.assert_not_called()
            next(button for button in app.button if button.label == "設定 OpenD").click().run()
            app.button(key="FormSubmitter:ndx_connection_form-套用本次連線設定").click().run()
            app.segmented_control(key="ndx_view").set_value("模擬盤").run()
            self.assertFalse(app.exception)
            query.assert_not_called()
            app.button(key="ndx_paper_query").click().run()
            self.assertFalse(app.exception)
            self.assertEqual([metric.value for metric in app.metric], ["1,234.56", "212.50", "1"])
            self.assertEqual(query.call_count, 2)
            self.assertEqual(query.call_args.kwargs, {"account_id": 19})
            app.run()
            self.assertEqual(query.call_count, 2)
            app.segmented_control(key="ndx_view").set_value("連線設定").run()
            app.button(key="ndx_clear").click().run()
            app.segmented_control(key="ndx_view").set_value("模擬盤").run()
            self.assertTrue(app.button(key="ndx_paper_query").disabled)
            self.assertEqual(len(app.metric), 0)


if __name__ == "__main__":
    unittest.main()
