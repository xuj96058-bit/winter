import json
import tempfile
import unittest
from datetime import datetime
from pathlib import Path

from winter_agents.equity_fundamentals import cached_fundamentals


class FundamentalsTests(unittest.TestCase):
    cutoff = datetime.fromisoformat("2026-11-17T16:00:00+08:00")

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.sources = Path(temp.name)

    def snapshot(self, key, time, **changes):
        source_id = f"FND-{key}"
        row = {
            "id": source_id, "scope": "company", "asset_type": "stock", "entities": ["NVDA"],
            "origin_id": "yahoo-finance:NVDA", "title": "NVDA fundamental snapshot",
            "url": "https://finance.yahoo.com/quote/NVDA/analysis/", "captured_at": time, "available_at": time,
            "observations": [{"source_id": source_id, "metric": "forward_pe", "subject": "NVDA", "value": 15.5,
                              "unit": "multiple", "as_of": time, "available_at": time}],
        }
        row.update(changes)
        (self.sources / f"{source_id}.json").write_text(json.dumps(row), encoding="utf-8")

    def test_latest_known_exact_stock_and_source(self):
        self.snapshot("old", "2026-11-15T07:00:00+00:00")
        self.snapshot("latest", "2026-11-17T07:00:00+00:00")
        self.snapshot("future", "2026-11-17T08:00:01+00:00")
        self.snapshot("holding", "2026-11-17T07:30:00+00:00", asset_type="etf", scope="fund")
        self.snapshot("other", "2026-11-17T07:40:00+00:00", entities=["AVGO"], origin_id="yahoo-finance:AVGO")
        self.snapshot("future-observation", "2026-11-17T07:50:00+00:00",
                      observations=[{"source_id": "FND-future-observation", "subject": "NVDA", "metric": "forward_pe",
                                     "unit": "multiple", "value": 23, "as_of": "2026-11-18T08:00:01+00:00",
                                     "available_at": "2026-11-18T08:00:01+00:00"}])
        source = cached_fundamentals("NVDA", self.cutoff, source_dir=self.sources)
        self.assertEqual(source["id"], "FND-latest")
        self.assertEqual(source["date"], "2026-11-17")
        self.assertIn("15.50", source["text"])
        self.assertIn("/NVDA/", source["url"])
        self.assertIsNone(cached_fundamentals("AVGO", self.cutoff, source_dir=self.sources))

    def test_invalid_sources_and_missing_directory(self):
        self.snapshot("undated", "2026-11-17")
        self.snapshot("empty", "2026-11-17T07:00:00+00:00", observations=[])
        (self.sources / "FND-invalid.json").write_text("[", encoding="utf-8")
        self.assertIsNone(cached_fundamentals("NVDA", self.cutoff, source_dir=self.sources))
        self.assertIsNone(cached_fundamentals("NVDA", self.cutoff, source_dir=self.sources / "missing"))
