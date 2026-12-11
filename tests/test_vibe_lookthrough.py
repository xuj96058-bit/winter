"""Synthetic holdings data exercises dates, unknown allocation and visible results."""
from copy import deepcopy
from hashlib import sha256
import unittest

from winter_agents import vibe_lookthrough as calc


def scenario():
    def leg(*etfs):
        return dict(rankings=[dict(signal_date="2025-06-10", selected=list(etfs))])
    return dict(id="VF-test", original=leg("XLK", "XLE"), factor=leg("XLE", "XLP"))


# Fabricated (not historical) equity identifiers. Use public dates only as test values.
ROWS = (
    "XLK,TESTA,20,2025-05-30,2025-06-03,doc-K\n"
    "XLK,TESTB,60,2025-05-30,2025-06-03,doc-K\n"
    "XLE,TESTA,50,2025-06-06,2025-06-09,doc-E\n"
    "XLE,TESTC,100,2025-05-30,2025-06-09,old-E\n"
    "XLE,TESTZ,100,2025-06-09,2025-06-10,same-day-E\n"
    "XLP,TESTZ,100,2025-06-05,2025-06-11,future-P\n"
)
CSV = calc.HEADER + "\n" + ROWS


class HoldingsTests(unittest.TestCase):
    def analyze(self, csv=CSV):
        return calc.analyze(scenario(), "2025-06-10", csv)

    def test_known_partial_overlap_and_denominators(self):
        z = self.analyze()
        self.assertEqual(z["csv_sha256"], sha256(CSV.encode()).hexdigest())
        self.assertEqual((z["original"]["covered_pct"], z["original"]["unknown_pct"]), (65, 35))
        self.assertEqual((z["factor"]["covered_pct"], z["factor"]["unknown_pct"]), (25, 75))
        self.assertEqual([r["symbol"] for r in z["equities"]], ["TESTA", "TESTB"])
        self.assertEqual(z["original"]["equities"][0]["by_etf_pct"], {"XLK": 10, "XLE": 25})
        fund = z["factor"]["funds"][0]
        self.assertEqual((fund["as_of"], fund["age_days"], fund["source"]), ("2025-06-06", 4, "doc-E"))
        self.assertIsNone(z["factor"]["funds"][1]["as_of"])
        self.assertEqual(self.analyze(CSV.encode("utf-8-sig"))["equities"], z["equities"])

    def test_unknown_and_revision(self):
        z = self.analyze(calc.HEADER + "\nXLE,TESTA,12,2025-06-10,2025-06-10,doc\n")
        self.assertEqual(z["original"]["unknown_pct"], 100)
        self.assertEqual(z["equities"], [])
        revision = self.analyze(CSV + "XLK,TESTR,60,2025-05-30,2025-06-04,new-K\n")
        self.assertEqual(revision["original"]["unknown_pct"], 45)
        self.assertNotIn("TESTB", [r["symbol"] for r in revision["equities"]])

    def test_invalid_inputs_fail_without_partial_output(self):
        initial = calc.HEADER + "\nXLK,TESTA,50,2025-05-30,2025-06-03,k\n"
        bad = [
            "XLK,TESTA,1,2025-05-30,2025-06-03,k", "XLK,TESTB,51,2025-05-30,2025-06-03,k",
            "XLK,TESTC,10,2025-05-30,2025-06-03,q", "QQQ,TESTB,100,2025-05-30,2025-06-03,k",
            "XLK,CASH,5,2025-05-30,2025-06-03,k", "XLK,=x,20,2025-05-30,2025-06-03,k",
            "XLK,BB,3,2025-05-30,2025-05-29,k", "XLK,BB,NaN,2025-05-30,2025-06-03,k",
            "XLK,BB,0,2025-05-30,2025-06-03,k", "XLK,BB,-1,2025-05-30,2025-06-03,k",
            "XLK,BB,10,2025-05-30,2025-06-03,", "XLK,BB,10,2025-05-32,2025-06-03,k",
        ]
        for row in bad:
            with self.subTest(row=row), self.assertRaises(ValueError):
                self.analyze(initial + row)
        for csv in (b"\xff", calc.HEADER, "ETF,A,A,A,A,A", b"x"*(calc.MAX_BYTES+1)):
            with self.assertRaises(ValueError):
                self.analyze(csv)

    def test_bad_signal_or_duplicate_etfs(self):
        report = deepcopy(scenario())
        report["original"]["rankings"][0]["selected"].append("XLK")
        with self.assertRaises(ValueError):
            calc.analyze(report, "2025-06-10", CSV)
        with self.assertRaises(ValueError):
            calc.analyze(scenario(), "2025-06-12", CSV)

    def test_interaction(self):
        from streamlit.testing.v1 import AppTest
        app = AppTest.from_string(
            "from winter_agents.vibe_lookthrough_ui import show_lookthrough\n"
            f"show_lookthrough({scenario()!r})", default_timeout=15).run()
        self.assertFalse(app.exception)
        self.assertFalse(app.text_area)
        app.toggle[0].set_value(True).run()
        self.assertFalse(app.exception)
        app.text_area[0].set_value(CSV)
        app.button[0].click().run()
        self.assertFalse(app.exception)
        self.assertEqual([m.value for m in app.metric], ["65.00%", "25.00%"])
        self.assertEqual(len(app.dataframe), 2)
        app.text_area[0].set_value("bad")
        app.button[0].click().run()
        self.assertTrue(app.error)
        self.assertFalse(app.metric)
