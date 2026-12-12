"""Integration tests execute pinned Vibe workers against local sources and isolated state."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch
from winter_agents import vibe_research_hub as hub


class ResearchHub(unittest.TestCase):
    def setUp(self):
        self.tmp=tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        saved=patch.object(hub,"DB",Path(self.tmp.name)/"research.db")
        self.addCleanup(saved.stop);saved.start()

    def test_hypothesis_workflow(self):
        from tests.market_fixtures import factor_archive
        result = self.enterContext(factor_archive())
        h=hub.change_hypothesis("create",title="Weekly factor",thesis="A factor improves net return",rule="Reject if net return trails benchmark.")
        code=h["hypothesis_id"]
        with self.assertRaises(ValueError):hub.change_hypothesis("update",key=code,status="rejected",evidence="")
        h=hub.change_hypothesis("update",key=code,status="rejected",evidence="Comparison shows lower return than equal weight.")
        self.assertEqual(h["status"],"rejected")
        rid=result["id"]
        self.assertIn(rid, {row["id"] for row in hub.backtests()})
        h=hub.change_hypothesis("link",key=code,backtest=rid)
        hub.change_hypothesis("link",key=code,backtest=rid)
        self.assertEqual(len(hub.hypotheses()[0]["run_cards"]),1)
        self.assertEqual(len(hub.records("hypothesis_revision")),3)
        with self.assertRaises(ValueError):hub.change_hypothesis("link",key=code,backtest="unverified")

    def test_extract_and_verdict(self):
        t="| Indicator | 2025 Q1 |\n|---|---|\n| Dividend yield | 4.3% |\n| Net margin | 21.0% |"
        p=hub.sample(t,"Example")
        self.assertEqual(len(p["sample"]),2)
        verify=lambda v:dict(value=v,date="2025-04-21",url="https://example.org/issuer")
        self.assertEqual(hub.audit(p,{})["status"],"incomplete")
        checks={x["id"]:verify(x["reported_value"]) for x in p["sample"]}
        self.assertEqual(hub.audit(p,checks)["status"],"PASS")
        checks[p["sample"][0]["id"]]=verify(28)
        self.assertEqual(hub.audit(p,checks)["status"],"FAIL")
        with self.assertRaises(ValueError):hub.audit(p,{81:verify(2)})

    def test_archive_checks(self):
        self.assertEqual(hub.public_example("13f")["filing_date"],"2026-11-16")
        self.assertEqual(hub.public_example("fred")["observations"][1]["value"],4.46)
        pack=hub.public_example("hkex")
        self.assertAlmostEqual(pack["southbound_net_buy_100m_HKD"]["total"],22.232)
        self.assertEqual(pack["northbound_turnover_million_CNY"]["SZSE Northbound"],201977.44)
        with self.assertRaises(ValueError):hub.capture("fred",series="DGS10",start="2027-01-02",end="2027-02-01")
        with self.assertRaises(ValueError):hub.capture("13f",manager="H&H",quarter="2999Q1")

    def test_event_timing(self):
        args=("8-K","https://www.sec.gov/Archives/edgar/data/773840/000077384026000084/0000773840-26-000084-index.htm")
        additional={"url":"https://www.nasdaqtrader.com/TraderNews.aspx?id=ECA2026-399",
                    "date":"2026-06-10","note":"Exchange corporate-action terms"}
        first=hub.study_event(*args,"2026-06-29T06:41:22-04:00","HON","XLI",cutoff="2026-07-15",corroboration=additional)
        self.assertEqual(first["corroboration"],additional)
        with self.assertRaises(ValueError):
            hub.study_event(*args,"2026-06-29T06:41:22-04:00","HON","XLI",cutoff="2026-07-15",
                            corroboration=dict(additional,date="2026-08-01"))
        self.assertEqual(first["first_session"],"2026-06-29")
        self.assertEqual(first["sessions"],["2026-06-29","2026-06-30","2026-07-01"])
        self.assertAlmostEqual(first["car_pct"],sum(first["abnormal_pct"]))
        late=hub.study_event(*args,"2026-06-29T16:01:00-04:00","HON","XLI",cutoff="2026-07-15")
        self.assertEqual(late["first_session"],"2026-06-30")
        with self.assertRaises(ValueError):hub.study_event(*args,"2026-06-29","HON","XLI",cutoff="2026-07-15")
        with self.assertRaises(ValueError):hub.study_event(*args,"2026-06-29T06:41:22-04:00","HON","XLI",cutoff="2026-06-30")

    def test_pages(self):
        import subprocess,sys
        try:
            subprocess.run([sys.executable,"-c","import socket; a,b=socket.socketpair(); a.close(); b.close()"],
                           timeout=5,capture_output=True,check=True)
        except (subprocess.TimeoutExpired,subprocess.CalledProcessError):
            self.skipTest("Streamlit AppTest requires a working local socket pair")
        from streamlit.testing.v1 import AppTest
        for method in ("show_hypotheses","show_audit","show_data","show_events"):
            with self.subTest(method=method):
                t=AppTest.from_string(f"from winter_agents.vibe_research_hub_ui import {method}\n{method}()")
                t.run(timeout=25)
                self.assertFalse(t.exception)

if __name__=="__main__":unittest.main()

