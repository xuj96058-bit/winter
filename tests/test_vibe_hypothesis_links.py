"""Real archive links with private test databases and a read-only historical parent."""
from contextlib import ExitStack, closing
from hashlib import sha256
import gzip
from pathlib import Path
import sqlite3
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from winter_agents import qqq_study
from winter_agents import vibe_enriched_factors as extended
from winter_agents import vibe_hypothesis_studies as studies
from winter_agents import vibe_research_hub as hub
from winter_agents import vibe_strategy_hub as validation
from winter_agents import vibe_strategy_hub_store as store


class HypothesisArchiveLinks(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        from tests.market_fixtures import qqq_archive, factor_archive
        cls.enterClassContext(qqq_archive())
        cls.enterClassContext(factor_archive())
        state = ExitStack()
        cls.addClassCleanup(state.close)
        cls.private = Path(state.enter_context(tempfile.TemporaryDirectory()))
        state.enter_context(patch.object(extended, "a1", SimpleNamespace(PRIVATE=cls.private)))
        state.enter_context(patch.object(store, "_db", return_value=cls.private/"wf.sqlite"))
        raw, _ = extended.bundled("us_vwap")
        table = extended.parse(raw)
        dates = sorted(table.date.unique())
        cls.factor_report = extended.study(table, [("alpha101_005", "high", 1.0)], dates[-6], dates[-1], 2, 10)
        cls.xf = extended.save_result(raw, cls.factor_report)
        cls.dataset = sha256(raw).hexdigest()
        cls.br = qqq_study.RESULT
        cls.fl = next(r["id"] for r in hub.backtests() if r["archive"] == "factor")
        cls.wf = store.save(cls.br, 0, validation.validation(cls.br, 0))

    def setUp(self):
        replace = patch.object(hub, "DB", self.private/(self._testMethodName+".sqlite"))
        replace.start()
        self.addCleanup(replace.stop)
        item = hub.change_hypothesis("create", title="Archive link", thesis="Historical ranks distinguish returns",
                                     rule="Retract if observed net returns are negative.")
        self.key = item["hypothesis_id"]

    def test_all_families_and_duplicate(self):
        available = {row["id"]: row for row in hub.backtests()}
        for key in (self.br, self.fl, self.xf, self.wf["id"]):
            self.assertIn(key, available)
            saved = hub.change_hypothesis("link", key=self.key, backtest=key)
            card = saved["run_cards"][-1]
            self.assertEqual(card["run_card_path"], "winter:"+key)
            metrics = card["metrics"]
            self.assertEqual(metrics["id"], key)
            self.assertGreater(metrics["sessions"], 0)
            self.assertLess(metrics["start"], metrics["end"])
            self.assertGreaterEqual(metrics["drawdown_pct"], 0)
        cards = {card["metrics"]["archive"]: card["metrics"] for card in saved["run_cards"]}
        self.assertEqual(cards["extended"]["dataset_sha256"], self.dataset)
        self.assertAlmostEqual(cards["extended"]["return_pct"], self.factor_report["return_pct"])
        self.assertEqual(cards["extended"]["start"], self.factor_report["days"][0]["date"])
        forward = cards["walk_forward"]
        self.assertEqual(forward["input_sha256"], self.wf["input_sha256"])
        self.assertEqual(forward["plan_sha256"], self.wf["plan_sha256"])
        self.assertEqual(forward["result_id"], self.br)
        self.assertEqual(forward["holdout_end"], self.wf["folds"][-1]["end"])
        self.assertAlmostEqual(forward["holdout_return_pct"], self.wf["folds"][-1]["filtered"]["base"]["return_pct"])
        self.assertEqual(forward["sessions"], sum(len(f["filtered"]["base"]["closing_nav"]) for f in self.wf["folds"]))
        count = len(hub.records("hypothesis_revision"))
        hub.change_hypothesis("link", key=self.key, backtest=self.xf)
        self.assertEqual(len(hub.records("hypothesis_revision")), count)

    def test_screen_links_both_new_archives(self):
        from streamlit.testing.v1 import AppTest
        app = AppTest.from_string("from winter_agents.vibe_research_hub_ui import show_hypotheses\nshow_hypotheses()")
        app.run(timeout=45)
        for key in (self.xf, self.wf["id"]):
            app.selectbox(key="hub_run_"+self.key).select(key).run(timeout=45)
            self.assertFalse(app.exception or app.error)
            self.assertTrue(any(key in c.value for c in app.caption))
            self.assertGreaterEqual(len(app.dataframe), 1)
            app.button(key="hub_link_"+self.key).click().run(timeout=60)
            self.assertFalse(app.exception or app.error)
            self.assertIn("winter:"+key, [c.value for c in app.code])
        self.assertEqual(len(hub.hypotheses()[0]["run_cards"]), 2)

    def test_rechecks_original_artifact_and_rejects_risk_record(self):
        with self.assertRaises(ValueError):
            hub.change_hypothesis("link", key=self.key, backtest="VWR-"+"0"*64)
        with closing(sqlite3.connect(self.private/"extended_factor_runs.sqlite3")) as db, db:
            original, = db.execute("SELECT body FROM inputs WHERE id=?", (self.dataset,)).fetchone()
            db.execute("UPDATE inputs SET body=? WHERE id=?", (gzip.compress(b"tampered"), self.dataset))
        try:
            with self.assertRaisesRegex(ValueError, "digest"):
                hub.change_hypothesis("link", key=self.key, backtest=self.xf)
        finally:
            with closing(sqlite3.connect(self.private/"extended_factor_runs.sqlite3")) as db, db:
                db.execute("UPDATE inputs SET body=? WHERE id=?", (original, self.dataset))
        with patch.object(validation, "validation", return_value={"input_sha256":"0"*64}):
            with self.assertRaisesRegex(ValueError, "inputs or plan"):
                hub.change_hypothesis("link", key=self.key, backtest=self.wf["id"])
        self.assertEqual(hub.hypotheses()[0]["run_cards"], [])
