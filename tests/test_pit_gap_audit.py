"""Offline checks for symbol identity, event timing and price-quality fail closed behavior."""
from hashlib import sha256
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

import pandas as pd

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "engine" / "scripts"))
import pit_gap_audit as audit


class GapAuditTests(unittest.TestCase):
    actions = json.loads(audit.ACTIONS.read_bytes())

    @staticmethod
    def bar(date="2026-01-02", **values):
        fields = dict(t=date, o=90, h=105, l=87, c=100, a=50, v=12)
        fields.update(values)
        return fields

    def test_adjusted_prices_use_one_basis_and_retain_quote(self):
        panel, invalid = audit.normalize("EA", [self.bar()], ["2026-01-02"], self.actions)
        self.assertEqual(invalid, 0)
        self.assertEqual(panel[audit.OHLC].values.tolist(), [[45, 52.5, 43.5, 50]])
        self.assertEqual(panel.raw_close.item(), 100)
        self.assertEqual(panel.turnover.item(), 1200)

    def test_no_inf_impossible_ohlc_or_zero_volume(self):
        for fields in [dict(h=95), dict(l=95), dict(v=0), dict(a=float("inf")),
                       dict(o=float("nan")), dict(a=None), dict(c=0)]:
            with self.subTest(**fields):
                panel, invalid = audit.normalize("EA", [self.bar(**fields)], ["2026-01-02"], self.actions)
                self.assertTrue(panel.empty)
                self.assertEqual(invalid, 1)

    def test_no_duplicate_price_keys(self):
        with self.assertRaises(ValueError):
            audit.normalize("EA", [self.bar()]*2, ["2026-01-02"], self.actions)

    def test_no_after_close_lookahead_no_filling(self):
        dates = ["2026-08-04", "2026-08-05", "2026-09-18", "2026-09-21"]
        panel, _ = audit.normalize("EA", [self.bar(d) for d in dates], dates, self.actions)
        self.assertEqual(panel.date.tolist(), ["2026-08-04"])
        panel, _ = audit.normalize("WBD", [self.bar(d) for d in dates[2:]], dates, self.actions)
        self.assertEqual(panel.date.tolist(), ["2026-09-18"])

    def test_when_issued_excluded(self):
        dates = ["2025-10-20", "2025-10-30"]
        panel, _ = audit.normalize("SOLS", [self.bar(d) for d in dates], dates, self.actions)
        self.assertEqual(panel.date.tolist(), ["2025-10-30"])

    def test_only_published_preopen_events_exclude_day(self):
        original = pd.DataFrame(dict(code=["US.INSM", "US.EA", "US.OTHER"],
                                     end=["2026-06-22", "2026-08-04", "2026-06-22"]))
        changed, notices = audit.apply_removals(original, ["2026-06-18", "2026-06-22"], self.actions)
        self.assertEqual(changed.end.tolist(), ["2026-06-18", "2026-08-04", "2026-06-22"])
        self.assertEqual(original.end.iloc[0], "2026-06-22")
        self.assertEqual(len(notices), 1)
        self.assertIn("nasdaq.com", notices[0]["source"])

    def test_conflicts_and_reused_tickers_cannot_pass(self):
        left = pd.DataFrame(dict(date=["2025-01-02"]*6,
                                 code=["US.ANSS","US.AZN","US.TEST","US.TRI","US.NONE","US.MATCH"],
                                 close=[10.]*6, raw_close=[10.]*6))
        right = left.iloc[[0,1,2,3,5]][audit.KEYS].assign(ref_raw=[10,10,1,9.8456,10],
                                                           ref_adj=[10,10,1,9.8456,10])
        out = audit.reconcile(left, right, self.actions)
        self.assertEqual(out.check.tolist(), ["identity_hold","identity_hold","conflict","exchange_ratio",
                                              "unpaired","both"])
        self.assertEqual(out.raw_close.tolist(), [10.]*6)

    def test_summary_separates_original_gaps_from_new_quarantine(self):
        df = pd.DataFrame(dict(date=["2024-01-01"]*3, code=["US.A","US.B","US.C"],
                               check=["missing","both","both"], accepted=[False,True,True],
                               has_price=[True,False,False]))
        result = audit.summary(df)
        self.assertEqual(result["newly_covered"], 2)
        self.assertEqual(result["previously_covered_now_held"], 1)
        self.assertEqual(result["candidate_missing"], 1)
        self.assertEqual(result["member_sessions"], 3)

    def test_receipts_ticker_and_hash_are_verified(self):
        with TemporaryDirectory() as directory:
            path = Path(directory) / "EA.sa.json"
            path.write_bytes(b"{}")
            link = audit.SA.format("EA")
            path.with_suffix(".receipt").write_text(json.dumps(
                dict(source=link, fetched_utc="2026-12-12T12:00:00+00:00", sha256=sha256(b"{}").hexdigest())))
            self.assertEqual(audit.load_receipt(path, link)[0], {})
            with self.assertRaises(ValueError):
                audit.load_receipt(path, audit.SA.format("WBD"))
            path.write_bytes(b"[]")
            with self.assertRaises(ValueError):
                audit.load_receipt(path, link)

    def test_refuse_existing_output_before_reading_inputs(self):
        with TemporaryDirectory() as directory:
            path = Path(directory)
            (path / "existing").write_bytes(b"proof")
            with self.assertRaisesRegex(ValueError, "fresh"):
                audit.audit(path, path, path, path, path)
            self.assertEqual((path/"existing").read_bytes(), b"proof")

    def test_ticker_cannot_escape_cache(self):
        for sym in ["..", "../OUT", "US/BAD", "123"]:
            with self.assertRaises(ValueError):
                audit.safe_symbol(sym)

    @patch("time.sleep")
    @patch("requests.get")
    def test_collection_stops_on_throttle(self, get, sleep):
        with TemporaryDirectory() as directory:
            response = Mock(status_code=429)
            get.return_value.__enter__.return_value = response
            audit.collect(["EA","WBD"], Path(directory))
            self.assertEqual(get.call_count, 1)
            self.assertFalse(get.call_args.kwargs["allow_redirects"])
            self.assertFalse(list(Path(directory).iterdir()))


if __name__ == "__main__":
    unittest.main()
