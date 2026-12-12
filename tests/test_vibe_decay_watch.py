import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from winter_agents import vibe_decay_watch as watch,vibe_strategy_hub as hub
from tests.market_fixtures import factor_archive


class DecayWatchTest(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        ch=patch.object(watch,"DB",Path(self.directory.name)/"w.db");ch.start();self.addCleanup(ch.stop)

    def test_real_disjoint_windows(self):
        self.enterContext(factor_archive())
        sources=[key for key in hub.candidates(True) if key.startswith("FL-")]
        self.assertTrue(sources)
        key=watch.create(sources[0],1,"blend",.8)
        first=watch.findings(key)[0]
        self.assertEqual(first["note"],"baseline")
        self.assertLessEqual(first["last_end"],"2021-12-31")
        self.assertEqual(watch.create(sources[0],1,"blend",.8),key)
        checks=watch.scan(key)
        self.assertTrue(checks)
        self.assertEqual(checks[-1]["last_end"],"2026-11-13")
        self.assertEqual(checks[-1]["baseline_mean"],first["baseline_mean"])
        count=len(watch.findings(key))
        self.assertEqual(watch.scan(key),[])
        self.assertEqual(len(watch.findings(key)),count)
        watch.configure(key,False,True)
        self.assertFalse(watch.watches()[0]["active"])
        self.assertEqual(watch.scan(key),[])

    def test_insufficient_baseline(self):
        rows=[dict(end="2026-05-10",rolling_ic_mean=-.13,rating="warning")]*10
        self.assertEqual(watch._assessment(rows,.5,-.2)["status"],"insufficient")
        self.assertEqual(watch._assessment(rows,.5,None)["ratio"],None)
        self.assertEqual(watch._assessment(rows,.5,.2)["status"],"alert")

    def test_disposable_factor_and_control_files_are_not_shared(self):
        from winter_agents import long_factor_research as factors, strategy_comparison as controls
        previous = factors._db, controls._db
        with factor_archive() as first:
            files = factors._db(), controls._db()
            for path, name, outside in zip(files, ("factors.sqlite3", "controls.sqlite3"), previous):
                self.assertNotEqual(path.resolve(), outside().resolve())
                self.assertTrue(path.resolve().is_relative_to(Path(tempfile.gettempdir()).resolve()))
                self.assertEqual(path.name, name)
                self.assertTrue(path.is_file())
                path.write_bytes(b"damaged test copy")
        self.assertFalse(any(path.exists() for path in files))
        self.assertEqual((factors._db, controls._db), previous)
        with factor_archive() as second:
            self.assertEqual(first["id"], second["id"])
            self.assertEqual(first["periods"][0]["rankings"], second["periods"][0]["rankings"])

if __name__=="__main__":unittest.main()

