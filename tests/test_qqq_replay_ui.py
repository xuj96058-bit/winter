import copy
import gzip
import json
import unittest
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
from winter_agents import qqq_proxy, qqq_replay_ui as ui


class ReplayTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        path = qqq_proxy.ROOT / (qqq_proxy.SHA+".json.gz")
        cls.data = json.loads(gzip.decompress(path.read_bytes()))

    def test_four_archived_books_and_resolved_cash_days(self):
        rows = self.data["days"]
        for threshold, cash, unresolved, traded in ((0.,0,4,123),(.8,19,3,105),
                                                   (.85,85,0,42),(.9,121,0,6)):
            with self.subTest(threshold=threshold):
                result = ui.replay(rows, threshold)
                self.assertEqual(len(result["missing"]), unresolved)
                self.assertEqual(result["filtered"]["traded"], traded)
                self.assertEqual(len(result["cash_dates"]), cash)
                self.assertEqual(result["filtered"]["sessions"], 127-unresolved)
                self.assertEqual(result["common_filtered"]["sessions"], result["common_always"]["sessions"])
                self.assertEqual(result["common_always"]["sessions"], 123)
                stats = self.data["summary"]
                self.assertAlmostEqual(result["common_always"]["base"]["return_pct"],stats["base_pct"])
                self.assertAlmostEqual(result["common_always"]["double"]["eod_max_drawdown_pct"],stats["double_eod_dd_pct"])
        self.assertEqual(ui.replay(rows,.8)["missing"],["2026-06-17","2026-06-23","2026-07-10"])

    def test_wrong_threshold_future_signal_or_forged_fill_rejected(self):
        src=next(row for row in self.data["days"] if row["status"]=="verified")
        with self.assertRaises(ValueError): ui.replay([src],.88)
        with self.assertRaises(ValueError): ui.replay([dict(src,signal_date=src["date"])],0.)
        row=copy.deepcopy(src)
        row["fills"][0]["entry"][0] *= .5
        with self.assertRaises(ValueError): ui.replay([row],.90)

    def test_native_result_must_match_exact_earlier_seal(self):
        with patch.object(ui.qqq_lab,"run_earlier",return_value={"sha256":"different"}), self.assertRaises(ValueError):
            ui.reproduce_earlier(self.data)

    def test_widget_replay_at_both_thresholds(self):
        app=AppTest.from_string("""
import gzip,json
from winter_agents import qqq_replay_ui,qqq_proxy
data=json.loads(gzip.decompress((qqq_proxy.ROOT/(qqq_proxy.SHA+'.json.gz')).read_bytes()))
qqq_replay_ui.show(data)
""").run()
        self.assertFalse(app.exception)
        self.assertFalse(app.dataframe)
        app.button[0].click().run()
        self.assertEqual(len(app.dataframe),1)
        app.segmented_control[0].set_value(.90).run()
        self.assertFalse(app.dataframe)
        app.button[0].click().run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.dataframe),1)
        self.assertIn("+2.31%",app.dataframe[0].value.to_string())
        self.assertFalse(app.warning)

