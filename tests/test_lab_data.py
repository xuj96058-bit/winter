"""Research-only market data contract. Network is forbidden in this suite."""
from datetime import date, datetime, time
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from winter_agents import lab_data as data, lab_data_sources as src

HEADER = "symbol,date,open,high,low,close,volume\n"
CSV = HEADER + "QQQ,2025-01-02,10,12,9,11,25\nQQQ,2025-01-03,11,13,10,12,26\n"


def fake_yahoo(s="QQQ", days=("2025-01-02", "2025-01-03"), volume=(25, 26)):
    _, currency, tz = src.market(s)
    result = dict(meta=dict(symbol=s, exchangeName="HKG" if currency == "HKD" else "NGM",
                            instrumentType="ETF", currency=currency, dataGranularity="1d", exchangeTimezoneName=tz.key),
                  timestamp=[int(datetime.combine(date.fromisoformat(d), time(9, 30), tz).timestamp()) for d in days],
                  indicators=dict(quote=[dict(open=[10,11], high=[12,13], low=[9,10], close=[11,12], volume=volume)],
                                  adjclose=[{"adjclose": [5.5,12]}]))
    return json.dumps({"chart": {"result": [result]}}).encode(), "https://query1.finance.yahoo.com/fixture"


class ResearchDataTests(unittest.TestCase):
    def setUp(self):
        box = tempfile.TemporaryDirectory()
        self.addCleanup(box.cleanup)
        self.temp = Path(box.name)
        self.enterContext(patch.object(src, "cache", return_value=self.temp))
        self.enterContext(patch("requests.Session.get", side_effect=AssertionError("unexpected network")))
        self.enterContext(patch("winter_agents.a1.PRIVATE", self.temp / "engine" / "memory_training" / "private"))

    def csv(self, text=CSV, **extra):
        return data.load(dict(symbols=["US.QQQ"], csv_text=text, **extra))

    def test_calendar_pins(self):
        for venue, year, expected in (
            ("XNYS", 2000, "4a1459ad8effa39e51c367ca98c0e946afc760481b00cea608d44efb21f0f27d"),
            ("XHKG", 2012, "40bca3ca7c5bf0ce3655b3f87e5de419af078abe6de8ca07b45a8f34c8efa2fc"),
        ):
            pairs = [f"{d} {src.close_hour(venue, d)}:00" for d in src.sessions(venue, date(year,1,1), date(2028,12,31))]
            self.assertEqual(sha256("\n".join(pairs).encode()).hexdigest(), expected)

    def test_names_and_control_inputs(self):
        self.assertEqual([src.symbol(s) for s in ["HK.00700", "700", "700.hk", "brk.b", "US.MSFT"]],
                         ["0700.HK", "0700.HK", "0700.HK", "BRK-B", "MSFT"])
        for bad in [dict(symbols=["AAPL", "0700.HK"]), dict(symbols=["aapl", "US.AAPL"]),
                    dict(symbols=["QQQ"], allow_download="false"), dict(symbols=["QQQ"], interval="1s"),
                    dict(symbols=["../etc/passwd"]), dict(symbols=["AAPL"], start_date="1994-01-01"),
                    dict(symbols=["QQQ"], end_date="2025-01-03", cutoff="2025-01-02"),
                    dict(dataset_id="../evil"), dict(dataset_id="a"*64,symbols=["AAPL"])]:
            with self.subTest(bad), self.assertRaises(ValueError):
                data.load(bad)

    def test_import_membership_borrow_and_warmup(self):
        text = ("ticker,date,open,high,low,close,volume,split,dividend,borrowable,borrow_bps\n"
                "QQQ,2025-01-02,10,12,9,11,25,,,,\nQQQ,2025-01-03,5,7,5,6,60,2,0.1,false,74\n")
        members = "symbol,start_date,end_date\nQQQ,2020-01-01,2025-01-03\n"
        panel, m = self.csv(text, membership_csv=members, start_date="2025-01-03", warmup=1)
        a, b = panel["QQQ"]
        self.assertTrue(a["eligible"] and a["warmup"])
        self.assertFalse(b["eligible"] or b["warmup"] or b["borrowable"])
        self.assertEqual((b["split"], b["dividend"], b["borrow_bps"]), (2, .1, 74))
        self.assertEqual(data.load({"dataset_id":m["dataset_id"]}), (panel, m))
        self.assertEqual(m["coverage"]["QQQ"]["warmup"], 1)

    def test_historical_pool_can_infer_symbols(self):
        text = CSV + "\n".join(CSV.replace("QQQ", "AAPL").splitlines()[1:])
        members = "symbol,start_date,end_date\nQQQ,2019-05-01,2025-01-03\nAAPL,2025-01-03,\n"
        panel, _ = data.load(dict(csv_text=text, membership_csv=members))
        self.assertEqual([r["eligible"] for r in panel["AAPL"]], [False, True])
        self.assertEqual([r["eligible"] for r in panel["QQQ"]], [True, False])
        with self.assertRaisesRegex(ValueError, "重疊"):
            data.load(dict(csv_text=text,membership_csv=members+"QQQ,2024-01-01,\n"))

    def test_explicit_period_cannot_clip_csv(self):
        for req in (dict(start_date="2024-12-31"), dict(end_date="2025-01-06")):
            with self.assertRaisesRegex(ValueError, "共同"):
                self.csv(**req)
        panel, m = self.csv(cutoff="2025-01-02")
        self.assertEqual(len(panel["QQQ"]), 1)
        self.assertEqual(m["end_date"], "2025-01-02")

    def test_bad_rows_fail_closed(self):
        for bad in [CSV.replace(",25", ",0"), CSV.replace(",25", ",NaN"), CSV.replace(",12,9", ",7,9"),
                    CSV.replace("2025-01-03", "2025-01-06"), CSV.replace("2025-01-03", "2025-01-02"),
                    CSV.replace("open,high", "open,open"), CSV.replace(",26", ",Infinity"),
                    CSV.replace("2025-01-02", "2025-01-01"), CSV.replace("2025-01-02", "2025-01-02T09:30")]:
            with self.subTest(bad), self.assertRaises(ValueError):
                self.csv(bad)

    def test_availability_rejects_early_and_late_publication(self):
        for t in ("2025-01-02T15:59", "2025-01-03T10:00"):
            text = CSV.replace("volume\n", "volume,available_at\n").replace(",25\n", f",25,{t}\n").replace(",26\n", ",26,\n")
            with self.assertRaises(ValueError):
                self.csv(text)
        late = CSV.replace("volume\n", "volume,available_at\n").replace(",25\n", ",25,\n").replace(
            ",26\n", ",26,2025-01-06T08:00\n")
        with self.assertRaisesRegex(ValueError, "截止日"):
            self.csv(late, cutoff="2025-01-03")

    def test_warmup_counts_trading_days_only(self):
        tz = src.market("QQQ")[2]
        # The Wednesday holiday, the preceding weekend and the US early close
        # must not be counted as complete regular sessions.
        self.assertEqual(data._warmup_start(date(2025,1,2), "1d", 3, "XNYS", tz), date(2024,12,27))
        self.assertEqual(data._warmup_start(date(2024,12,2), "5m", 43, "XNYS", tz), date(2024,11,27))
        prices = HEADER + "QQQ,2024-12-27,10,11,9,11,5\n" + CSV.removeprefix(HEADER)
        panel, _ = self.csv(prices, warmup=1, start_date="2025-01-03")
        self.assertEqual(len(panel["QQQ"]), 2)

    def test_intraday_break_and_partial_hour(self):
        _, _, tz = src.market("0700.HK")
        grid = list(data._grid("XHKG", tz, date(2025,1,2), "60m"))
        self.assertEqual([x[1].hour for x in grid], [9,10,11,13,14,15])
        self.assertEqual(grid[2][2].hour, 12)
        csv = HEADER+"".join(f"700,{stamp},1,1,1,1,1\n" for stamp, _, _ in grid)
        panel, m = data.load(dict(symbols=["HK.00700"], csv_text=csv, interval="60m"))
        self.assertEqual(panel["0700.HK"][2]["available_at"], "2025-01-02T12:00:00+08:00")
        self.assertEqual(m["currency"], "HKD")
        with self.assertRaises(ValueError):
            data.load(dict(symbols=["700"], csv_text=csv.replace("13:00", "12:00"), interval="60m"))

    def test_week_and_month_closed_bars(self):
        for interval in ("1wk", "1mo"):
            days = list(src.sessions("XNYS", date(2025,1,1), date(2025,1,31)))
            prices = HEADER + "".join(f"QQQ,{d},1,2,1,2,1\n" for d in days)
            bars, m = self.csv(prices, interval=interval)
            self.assertEqual(m["end_date"], "2025-01-31")
            self.assertEqual(len(bars["QQQ"]), 4 if interval=="1wk" else 1)
            self.assertEqual(bars["QQQ"][-1]["volume"], 5 if interval=="1wk" else 20)

    def test_verified_archive_and_early_close(self):
        daily, m = data.load(dict(symbols=["XLK"], start_date="2024-11-25", end_date="2024-11-30"))
        self.assertEqual(m["sources"]["XLK"]["provider"], "sector_history")
        self.assertTrue(daily["XLK"][-1]["available_at"].endswith("13:00:00-05:00"))
        intraday, m = data.load(dict(symbols=["XLK","XLB"], interval="5m", start_date="2026-11-11", end_date="2026-11-13"))
        self.assertEqual(len(intraday["XLK"]), 234)
        self.assertEqual(m["sources"]["XLB"]["provider"], "sector_intraday")

    def test_digest_mismatch_is_fatal(self):
        _, m = self.csv()
        p = self.temp / "datasets" / (m["dataset_id"] + ".parquet")
        p.write_bytes(p.read_bytes()+b"corrupt")
        with self.assertRaisesRegex(ValueError, "SHA-256"):
            data.load(dict(dataset_id=m["dataset_id"]))

    def test_offline_reuse_and_no_implicit_connection(self):
        req = dict(symbols=["QQQ"], start_date="2025-01-02", end_date="2025-01-03")
        with patch.object(src, "_fetch", return_value=fake_yahoo()) as get:
            with self.assertRaisesRegex(ValueError, "請允許"):
                data.load(req)
            get.assert_not_called()
            panel, m = data.load(dict(req, allow_download=True))
            self.assertEqual(panel["QQQ"][0]["close"], 5.5)
            self.assertEqual(panel["QQQ"][0]["dividend"], 0)
            self.assertEqual(data.load(req), (panel, m))
            get.assert_called_once()
            next((self.temp/"yahoo").glob("*.raw")).write_bytes(b"bad")
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                data.load(req)

    def test_identity_mismatch(self):
        with patch.object(src, "_fetch", return_value=fake_yahoo("MSFT")):
            with self.assertRaisesRegex(ValueError, "標的"):
                data.load(dict(symbols=["QQQ"], allow_download=True))

    def test_hk_half_day_whole_source_cross_check(self):
        yahoo = fake_yahoo("0700.HK", ("2025-01-27", "2025-01-28"), (25, 0))
        raw = dict(code=0, data={"hk00700": {"qt":{"hk00700":["100", "fixture", "00700", "HKD"]},
                   "day":[["2025-01-27",10,11,12,9,25],["2025-01-28",8,10,13,8,60]]}})
        req = dict(symbols=["0700.HK"], start_date="2025-01-27", end_date="2025-01-28")
        with patch.object(src, "_fetch", return_value=yahoo), patch.object(src, "_request", return_value=(json.dumps(raw).encode(), "fixture")):
            panel, m = data.load(dict(req,allow_download=True))
            self.assertEqual(m["sources"]["0700.HK"]["cross_checked_sessions"], 1)
            self.assertEqual([r["open"] for r in panel["0700.HK"]], [10,8])
            self.assertEqual(data.load(req), (panel,m))


if __name__ == "__main__":
    unittest.main()
