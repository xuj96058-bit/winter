import math
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from winter_agents import vibe_decay_watch as watch,vibe_strategy_hub as hub


class DecayWatchTest(unittest.TestCase):
    def setUp(self):
        self.directory=tempfile.TemporaryDirectory()
        self.addCleanup(self.directory.cleanup)
        ch=patch.object(watch,"DB",Path(self.directory.name)/"w.db");ch.start();self.addCleanup(ch.stop)

    def test_real_disjoint_windows(self):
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

if __name__=="__main__":unittest.main()

