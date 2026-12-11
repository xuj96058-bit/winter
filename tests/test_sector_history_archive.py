"""No network; exercise failures that would invalidate the sector strategy backtests."""
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from winter_agents import sector_history_archive as arc


class HistoricalSectorSnapshotTests(unittest.TestCase):
    def test_load_and_evidence(self):
        b,m=arc.load_verified()
        self.assertEqual(set(b),set(arc.SYMBOLS))
        self.assertTrue(all(len(q)==1998 for q in b.values()))
        self.assertEqual(sum(r["distributions"] for r in m["files"].values()),354)
        self.assertEqual(set(m["legacy_overlap"]["volume_revisions"][i]["symbol"] for i in range(3)),{"XLE","XLF","XLP"})
        self.assertEqual(m["legacy_overlap"]["price_and_dividend_changes"],0)
        self.assertNotIn("2018-12-05",b["XLB"])  # Bush national day of mourning
        self.assertNotIn("2025-01-09",b["XLB"])  # Carter national day of mourning
        self.assertIn("2025-12-05",b["XLB"])  # tradable on split date
        self.assertNotIn("2026-11-16",b["XLB"])
        self.assertGreater(b["XLE"]["2020-03-23"]["dividend"],0)

    def changed(self,mutator,s="XLK"):
        obj=json.loads((arc.SNAPSHOT/(s+".json")).read_bytes())
        mutator(obj["chart"]["result"][0])
        return json.dumps(obj).encode()

    def test_rejects_changed_calendar(self):
        raw=self.changed(lambda x:x["timestamp"].pop(50))
        with self.assertRaisesRegex(ValueError,"Calendar"):
            arc.decode(raw,"XLK")

    def test_rejects_unverified_split(self):
        raw=self.changed(lambda x:x["events"].pop("splits"))
        with self.assertRaisesRegex(ValueError,"Split"):
            arc.decode(raw,"XLK")

    def test_rejects_unadjusted_dividend_on_presplit_date(self):
        def change(r):
            d=min(r["events"]["dividends"].values(),key=lambda x:x["date"])
            d["amount"]*=2
        with self.assertRaisesRegex(ValueError,"distribution basis"):
            arc.decode(self.changed(change),"XLK")

    def test_rejects_other_cash_distributions(self):
        raw=self.changed(lambda x:x["events"].update(capitalGains={"test":1}))
        with self.assertRaisesRegex(ValueError,"Unsupported"):
            arc.decode(raw,"XLK")

    def test_rejects_changed_manifest(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            (path/"manifest.json").write_text("{}",encoding="utf-8")
            with patch.object(arc,"SNAPSHOT",path):
                with self.assertRaisesRegex(ValueError,"digest"):
                    arc.load_verified()

    def test_rejects_changed_response(self):
        with tempfile.TemporaryDirectory() as tmp:
            path=Path(tmp)
            (path/"manifest.json").write_bytes((arc.SNAPSHOT/"manifest.json").read_bytes())
            (path/"XLB.json").write_text("{}",encoding="utf-8")
            with patch.object(arc,"SNAPSHOT",path):
                with self.assertRaisesRegex(ValueError,"digest for XLB"):
                    arc.load_verified()


if __name__ == "__main__":
    unittest.main()

