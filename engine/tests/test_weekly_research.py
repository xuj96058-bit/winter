"""The weekly publication must keep its dates, comparisons, and claims reproducible."""
from datetime import date, timedelta
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
from early_winter.weekly_research import build_weekly_report


END = "2025-09-12"


def observation(symbol, prior, value, *, asset="equity", unit="點", metric="close", end=END, **extra):
    start = date.fromisoformat(end) - timedelta(days=7)
    change = (value - prior) * 100 if metric in {"yield", "spread"} else (value / prior - 1) * 100
    return {"id": "M-" + symbol, "symbol": symbol, "label": symbol, "asset_class": asset,
            "metric": metric, "unit": unit, "change_unit": "bp" if metric in {"yield", "spread"} else "%",
            "previous": prior, "value": value, "change": round(change, 7),
            "start_date": start.isoformat(), "end_date": end, "source": "示例市場",
            "source_url": "https://example.test/prices", **extra}


def report(*rows, end=END, previous=None, news=()):
    return build_weekly_report({"week_end": end, "observations": list(rows)}, previous, sources=news)


class WeeklyReportTests(unittest.TestCase):
    def test_material_relative_move_yields_a_bounded_candidate_and_chart_receipts(self):
        week = report(observation("SPY", 100, 103, unit="USD"), observation("XLK", 20, 22, unit="USD"))
        self.assertIn("7 個百分點", week["title"])
        idea = week["opportunities"][0]
        self.assertEqual((idea["symbol"], idea["benchmark"], idea["status"]), ("XLK", "SPY", "research_lead"))
        self.assertEqual(set(idea["evidence_ids"]), {"M-XLK", "M-SPY"})
        self.assertTrue(week["charts"][0]["series"][0]["points"])
        self.assertIn("價格反映", week["markdown"])

    def test_curve_uses_basis_points_and_aligned_dates(self):
        row1 = observation("DGS2", 3, 3.2, asset="rates", unit="%", metric="yield")
        row2 = observation("DGS10", 4.2, 4.1, asset="rates", unit="%", metric="yield")
        theme = next(t for t in report(row1, row2)["themes"] if t["kind"] == "yield_curve")
        self.assertIn("收窄 30 個基點", theme["title"])
        self.assertIn("+90 個基點", theme["judgment"])
        row2["end_date"] = "2025-09-11"
        self.assertFalse(any(t["kind"] == "yield_curve" for t in report(row1, row2)["themes"]))

    def test_regional_comparison_explains_local_currency_and_usd_quotes(self):
        week = report(observation("^HSI", 100, 90), observation("^N225", 100, 110),
                      observation("EURUSD=X", 1.1, 1.09, asset="fx", unit="USD/EUR"),
                      observation("JPY=X", 140, 145, asset="fx", unit="JPY/USD"))
        self.assertIn("本幣", week["title"])
        fx = next(t for t in week["themes"] if t["kind"] == "currency_breadth")
        self.assertIn("美元同時兌歐元及日圓升值", fx["title"])
        self.assertIn("20 個百分點", week["title"])

    def test_as_of_cutoff_and_bad_data_do_not_destroy_valid_story(self):
        source = {"id": "N1", "url": "https://example.test/filing", "title": "公司調高訂單預測",
                  "published_at": "2025-09-12T18:00:00Z", "summary": "公司披露新增訂單。", "publisher": "公司公告"}
        early = {**source, "id": "old", "published_at": "2025-08-03", "url": "https://example.test/old"}
        future = {**source, "id": "future", "published_at": "2025-09-13T00:00:00Z", "url": "https://example.test/late"}
        delayed = {**source, "id": "delayed", "available_at": "2025-09-15T00:00:00Z", "url": "https://example.test/delay"}
        week = report(observation("DGS2", 3, 4, end="2025-09-19"), news=[future, source, early, delayed, source])
        self.assertEqual([e["id"] for e in week["evidence"]], ["N1"])
        self.assertEqual(len(week["coverage"]["gaps"]), 1)
        self.assertIn("公司調高訂單預測", week["title"])
        self.assertFalse(week["opportunities"])
        with self.assertRaises(ValueError):
            report(news=[future, delayed])

    def test_prior_comparison_rejects_stale_or_revised_basis(self):
        prev = report(observation("SPY", 100, 95, end="2025-09-05"), end="2025-09-05")
        valid = report(observation("SPY", 95, 100), previous=prev)
        self.assertIn("方向逆轉", valid["comparisons"][0]["text"])
        self.assertFalse(report(observation("SPY", 93, 100), previous=prev)["comparisons"])
        self.assertFalse(report(observation("SPY", 95, 100), previous={**prev, "week_end": "2025-08-29"})["comparisons"])

    def test_unknown_valuation_never_becomes_buy_and_history_is_date_filtered(self):
        history = [{"date": (date.fromisoformat(END) - timedelta(days=7*i)).isoformat(), "value": 92 + i}
                   for i in range(1, 8)] + [{"date": "2027-01-01", "value": 2e5}]
        week = report(observation("CL=F", 95, 120, asset="commodity", unit="USD/桶", history=history))
        self.assertEqual(week["opportunities"][0]["status"], "research_lead")
        self.assertEqual(week["evidence"][0]["history"][-1]["date"], END)
        self.assertIn("中位數", week["summary"])
        self.assertNotIn("2027-01-01", str(week))


if __name__ == "__main__":
    unittest.main()
