"""A1 daily evidence shape and adverse inputs. No credentials, account, file or network."""
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from hashlib import sha256
import json
import unittest

from early_winter import analyst_portfolio as tool


ASOF = datetime(2026, 12, 13, 2, 30, tzinfo=timezone.utc)
DAYS = list(tool._sessions(date(2026, 1, 1), date(2026, 12, 11)))


def receipt(eid, symbol, days, sign=1, at=ASOF):
    rows = []
    close = 100.
    for i, d in enumerate(days):
        if i:
            close *= 1 + sign * ((i % 9) - 4)/100
        rows.append({"date": datetime(d.year, d.month, d.day, tzinfo=tool._NY).isoformat(),
                     "Open": close, "Close": close, "Volume": 1000,
                     "High": close + 2, "Low": close - 2, "Stock Splits": 0, "Dividends": 0})
    data = dict(symbol=symbol, period="1y", interval="1d", start=None, end=None,
                count=len(rows), truncated=False, rows=rows)
    return {"id": eid, "tool": "get_history", "arguments": dict(symbol=symbol, period="1y", interval="1d"),
            "provider": "Yahoo Finance via benethos MCP", "content_scope": "current_provider_snapshot",
            "url": f"https://finance.yahoo.com/quote/{symbol}/history/", "available_at": at.isoformat(),
            "data": data}


def bind(record):
    raw = json.dumps(record["data"], ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":"))
    record["sha256"] = sha256(raw.encode()).hexdigest()


class PortfolioEvidenceTests(unittest.TestCase):
    def setUp(self):
        self.spec = json.JSONDecoder().raw_decode(tool.SCHEMA)[0]
        self.rows = {"E1": receipt("E1", "MSFT", DAYS[-121:]),
                     "E2": receipt("E2", "AAPL", DAYS[-121:], -1)}

    def run_tool(self, as_of=ASOF):
        return tool.calculate_portfolio(self.spec, self.rows, as_of)

    def test_calendar_matches_pinned_xnys_sessions_across_dst_and_special_closures(self):
        data = "\n".join(f"{d} {tool._close_hour(d)}00"
                         for d in tool._sessions(date(2015, 1, 1), date(2028, 12, 31)))
        self.assertEqual(sha256(data.encode()).hexdigest(),
                         "b43649b3961b055250bdb8b7586bb10ddfee8e70009a7b071a92049f6f4689d0")
        with self.assertRaisesRegex(ValueError, "calendar"):
            tool._close_hour(date(2029, 1, 2))

    def test_receipts_scenario_percent_units_and_pairwise_correlation(self):
        self.assertLessEqual(len(tool.SCHEMA), 460)
        for item in self.rows.values():
            bind(item)
        previous = deepcopy((self.rows, self.spec))
        result = self.run_tool()
        self.assertEqual(result["status"], "ok")
        self.assertEqual(result["window"]["returns"], 120)
        self.assertEqual(result["evidence_ids"], ["E1","E2"])
        self.assertEqual(result["sources"][1]["sha256"], self.rows["E2"]["sha256"])
        self.assertEqual(result["sources"][1]["url"], self.rows["E2"]["url"])
        self.assertEqual(result["correlations"], [{"ids":["E1", "E2"], "pearson":-1}])
        self.assertEqual(result["scenarios"][0]["portfolio_return_pct"], -12.)
        self.assertAlmostEqual(result["risk"]["worst_return_pct"], -1.2)
        self.assertAlmostEqual(result["risk"]["historical_99"]["es_pct"], 1.2)
        self.assertEqual((self.rows,self.spec), previous)
        json.dumps(result, allow_nan=False)

    def test_empirical_quantile_and_fractional_es_use_loss_sign(self):
        # 21 observations, upper 5% = 1.05 observations. Include 5% of second-worst loss.
        losses = [9., 3.] + [-1.]*19
        result = tool._tail(losses, 95)
        self.assertEqual(result["var_pct"], 3.)
        self.assertAlmostEqual(result["es_pct"], (9+.05*3)/1.05)
        self.assertEqual(result["tail_observations"], 1.05)
        self.assertEqual(tool._tail([-1.]*100, 99)["var_pct"], -1.)
        self.assertIsNone(tool._tail(losses, 99))

    def test_shared_missing_day_never_fabricates_a_one_day_return(self):
        for row in self.rows.values():
            row["data"]["rows"].pop(25)
            row["data"]["count"] -= 1
        result = self.run_tool()
        self.assertEqual(result["window"]["common_sessions"], 120)
        self.assertEqual(result["window"]["missing_sessions"], 1)
        self.assertEqual(result["window"]["excluded_pairs"], 2)
        self.assertEqual(result["window"]["returns"], 118)
        self.assertIn("gaps_excluded_no_imputation", result["limitations"])

    def test_misaligned_endpoints_and_single_symbol_gap(self):
        self.rows["E1"] = receipt("E1", "MSFT", DAYS[-55:-4])
        self.rows["E2"]["data"]["rows"][-12]["Close"] = None
        r = self.run_tool()
        self.assertEqual(r["window"]["end"], DAYS[-5].isoformat())
        self.assertEqual(r["window"]["returns"], 48)
        self.assertIn("different_endpoints_common_window_only", r["limitations"])
        self.assertIsNone(r["risk"]["historical_99"])
        self.assertIsNotNone(r["risk"]["historical_95"])

    def test_early_close_cutoff_uses_capture_time_not_analysis_time(self):
        for minute, expected in ((14, "2026-11-25"), (15, "2026-11-27")):
            observed = datetime(2026, 11, 27, 18, minute, tzinfo=timezone.utc)
            for key in self.rows:
                self.rows[key] = receipt(key, self.rows[key]["data"]["symbol"],
                                         [date(2026,11,25), date(2026,11,27)], at=observed)
            result = self.run_tool()
            self.assertEqual(result["window"]["end"], expected)
            self.assertEqual(result["window"]["returns"], int(minute == 15))
            self.assertIsNone(result["risk"])
            self.assertEqual(result["status"], "limited")
            self.assertEqual(result["correlations"], [])

    def test_cash_dilutes_single_asset_risk(self):
        self.spec = {"positions":[{"weight_pct":25, "evidence_id":"E1"}], "cash_pct":75, "scenarios":[]}
        r = self.run_tool()
        self.assertEqual(r["risk"]["worst_return_pct"], -1.)
        self.assertEqual(r["correlations"], [])
        self.assertEqual(r["evidence_ids"], ["E1"])

    def test_constant_series_stale_end_and_truncation_are_explicit(self):
        self.rows["E1"] = receipt("E1", "MSFT", DAYS[-145:-20], sign=0)
        self.rows["E1"]["data"]["truncated"] = True
        r = self.run_tool()
        self.assertIsNone(r["correlations"][0]["pearson"])
        self.assertIn("undefined_constant_series_correlation", r["limitations"])
        self.assertIn("provider_history_truncated", r["limitations"])
        self.assertIn("window_end_older_than_seven_days", r["limitations"])

    def test_no_injected_prices_unbound_ids_extra_keys_or_leverage(self):
        good = deepcopy(self.spec)
        for patch in [dict(cash_pct=0), dict(prices=[1, 2]), dict(cash_pct=True),
                      dict(cash_pct=-1), dict(cash_pct=float("nan")),
                      dict(positions=[dict(evidence_id="E1",weight_pct=90,price=200)]),
                      dict(positions=[dict(evidence_id="E1",weight_pct=45)]*2),
                      dict(positions=[dict(evidence_id="E1",weight_pct="90")]),
                      dict(positions=[dict(evidence_id="E1",weight_pct=10**400)]),
                      dict(positions=[dict(evidence_id="E9",weight_pct=90)]),
                      dict(positions=[dict(evidence_id="M1",weight_pct=90)])]:
            with self.subTest(patch=patch), self.assertRaises(ValueError):
                self.spec = {**good, **patch}
                self.run_tool()

    def test_scenarios_are_complete_finite_and_explicit(self):
        left = dict(evidence_id="E1", return_pct=-10)
        right = dict(evidence_id="E2", return_pct=-10)
        for shocks in [[left], [left,left], [left,dict(right,return_pct=-101)],
                       [left,dict(right,return_pct=float("inf"))], [left,dict(right,price=1)]]:
            self.spec["scenarios"] = [dict(name="adverse",shocks=shocks)]
            with self.assertRaises(ValueError):
                self.run_tool()

    def test_invalid_scope_hash_interval_asset_and_duplicate_symbols_rejected(self):
        first = self.rows["E1"]
        bind(first)
        for delta in [dict(id="E2"), dict(tool="get_quote"), dict(provider="narrative"),
                      dict(sha256="a"*64), dict(arguments={"symbol":"GOOG"}),
                      dict(available_at="2026-12-13T02:45:00Z"),
                      dict(available_at="2026-12-10T23:00:00Z"),
                      dict(available_at="2026-12-13T00:00:00")]:
            with self.subTest(delta=delta), self.assertRaises(ValueError):
                self.rows["E1"] = dict(first,**delta)
                self.run_tool()
        for sym in ["AAPL", "0700.HK", "USDJPY=X", "^TNX", "BTC-USD", "CL=F"]:
            with self.subTest(sym=sym), self.assertRaises(ValueError):
                self.rows["E1"] = receipt("E1", sym, DAYS[-121:])
                self.run_tool()
        for update in [dict(currency="EUR"), dict(interval="1wk"), dict(auto_adjust=False),
                       dict(quoteType="FX"), dict(count=120)]:
            with self.subTest(update=update), self.assertRaises(ValueError):
                self.rows["E1"] = receipt("E1", "MSFT", DAYS[-121:])
                self.rows["E1"]["data"].update(update)
                self.run_tool()

    def test_bad_series_or_cutoffs_rejected(self):
        with self.assertRaises(ValueError):
            self.run_tool(ASOF.replace(tzinfo=None))
        for bad in [dict(Close=-1), dict(Close=True), dict(Close=float("nan")),
                    dict(Close="3.0"), dict(Volume=-1), dict(date="2026-11-26"),
                    dict(date="2026-12-14"), dict(date="2026-12-11"),
                    dict(date="2026-12-10T00:00:00+08:00")]:
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.rows["E1"] = receipt("E1", "MSFT", DAYS[-121:])
                self.rows["E1"]["data"]["rows"][0].update(bad)
                self.run_tool()
        self.rows["E1"] = receipt("E1","MSFT",DAYS[:35])
        with self.assertRaisesRegex(ValueError,"no_common_session"):
            self.run_tool()


if __name__ == "__main__":
    unittest.main()
