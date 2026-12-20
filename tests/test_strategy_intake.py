"""End-to-end local routing, follow-up and constrained-generation checks."""
from pathlib import Path
import tempfile
from types import SimpleNamespace
from unittest import TestCase
from unittest.mock import patch

from early_winter import task_documents
from tests.strategy_prices import strategy_prices
from tests.test_strategy_document import RULE, pdf
from winter_agents.coordinator import Coordinator
from winter_agents import strategy_market
from winter_agents import strategy_rules


class StrategyIntakeTests(TestCase):
    def setUp(self):
        self.enterContext(strategy_prices())
        self.enterContext(patch("winter_agents.coordinator._environment_connection",
                                side_effect=AssertionError("no remote model")))
        root = self.enterContext(tempfile.TemporaryDirectory())
        self.store = Path(root) / "local.db"
        self.c = Coordinator(root, start_worker=False, workbench_sources=SimpleNamespace(knowledge_db=self.store))
        self.addCleanup(self.c.close)
        self.cid = self.c.create_conversation()["id"]

    def submit(self, prompt, cid=None, **kwargs):
        job = self.c.submit(cid or self.cid, prompt, options=dict(autonomous_research=True, **kwargs),
                            as_of="2026-11-13")
        self.assertTrue(self.c.run_once())
        job = self.c.get_job(job["id"])
        self.assertEqual(job["status"], "completed", job.get("error"))
        self.assertEqual(job["research_budget"]["charged_upper_usd"], 0)
        return job["result"]

    def attach(self, page):
        docs = task_documents.prepare([pdf("strategy.pdf", "Private notebook", page)])
        task_documents.save(self.store, self.cid, docs)
        return docs[0][1]

    def test_three_proposals_and_dated_costs(self):
        for idea, formula in [("趨勢", "cross_above"), ("均值回歸", "rsi"), ("突破", "highest")]:
            with self.subTest(idea=idea):
                result = self.submit(f"幫我設計 XLE {idea}策略，初始資金 5 萬美元，止蝕 5%，止盈 10%，"
                                     "2025-03-03 至 2026-10-30，佣金 0.04%，滑價 2 bps",
                                     cid=self.c.create_conversation()["id"])
                self.assertTrue(result["strategy_draft"]["proposal"])
                self.assertEqual(result["risk"]["status"], "consistent")
                self.assertFalse(result["risk"]["execution_authorized"])
                rule = result["a3"]["rule_spec"]
                self.assertIn(formula, rule["entry"]["expr"])
                self.assertEqual((rule["initial_cash"], rule["commission_bps"], rule["slippage_bps"]), (50000,4,2))
                self.assertEqual(result["a3"]["full"]["start"], "2025-03-03")

    def test_unparsed_filter_cannot_be_silently_replaced(self):
        result = self.submit("幫我設計 XLE 趨勢策略，止蝕 5%，但只在星期三入場")
        self.assertEqual(result["strategy_draft"]["status"], "clarify")
        self.assertNotIn("a3", result)
        self.assertNotIn("risk", result)

    def test_followup_reuses_same_pdf_even_when_new_files_were_added(self):
        digest = self.attach(RULE + "\n止蝕 8%\n止盈 12%")
        first = self.submit("按第 2 頁回測，止蝕 5%，初始資金 10 萬美元", strategy_pdf=digest)
        self.assertEqual(first["a3"]["document"]["pages"], [2])
        self.attach(RULE.replace("XLE", "XLK"))
        second = self.submit("倉位改為 30%，止蝕改為 3%")
        self.assertEqual(second["a3"]["document"]["doc_id"], digest)
        actual = second["a3"]["rule_spec"]
        self.assertEqual((actual["symbol"],actual["target_pct"],actual["stop_loss_pct"],actual["take_profit_pct"]),
                         ("XLE",30,3,12))
        self.assertEqual(second["strategy_draft"]["previous_draft_id"], first["strategy_draft"]["draft_job_id"])
        self.assertEqual(second["risk"]["status"], "consistent")

    def test_pdf_is_conversation_scoped_even_when_digest_is_known(self):
        digest = self.attach(RULE)
        result = self.submit("依照 PDF 回測", cid=self.c.create_conversation()["id"], strategy_pdf=digest)
        self.assertEqual(set(result), {"strategy_draft"})
        self.assertEqual(result["strategy_draft"]["status"], "clarify")

    def test_unsupported_dates_keep_rules_for_next_run(self):
        result = self.submit("回測 XLK，雙均線(5,20)，金叉買入，死叉賣出，2010-01-01 至 2025-12-31")
        self.assertEqual(result["a3"]["type"], "historical_data_gap")
        self.assertNotIn("risk", result)
        result = self.submit("回測區間 2025-04-01 至 2026-05-01")
        self.assertEqual(result["a3"]["full"]["start"], "2025-04-01")
        self.assertEqual(result["risk"]["status"], "consistent")

    def test_sector_dates_and_settings_use_frozen_formulas(self):
        factor = dict(id="qlib158_roc20", min_warmup_bars=21, source_sha256="a"*64)
        spec = dict(mode="rotation",frequency="weekly",top_k=3,factors=[dict(name="20 日動能",weight_pct=100,
                    id=factor["id"])],periods=[dict(start="2020-01-01",end="2026-11-13")])
        with patch("winter_agents.factor_idea_drafts._terms", return_value=dict(questions=[],spec=spec)), \
             patch("winter_agents.blend_backtest._check_spec"), \
             patch("winter_agents.department_backtest_runner._calendar", return_value=("2025-01-02","2025-01-03")), \
             patch("winter_agents.department_backtest_runner._warmup", return_value=0), \
             patch("winter_agents.department_backtest_runner._multi",return_value=(dict(
                start="2025-01-02",end="2025-01-03",metrics=dict(return_pct=1,trade_count=3,max_drawdown_pct=0),
                nav=[dict(date="2025-01-02",nav=50000),dict(date="2025-01-03",nav=50500)]),[])) as run:
            result = self.submit("美國板塊 ETF，20 日動能，每週選前 3 隻，2025-01-02 至 2025-01-03，初始資金 5 萬美元，佣金 3 bps")
        self.assertEqual(run.call_args.args[2]["commission_bps"], 3)
        self.assertEqual(result["a3"]["settings"]["initial_cash"], 50000)
        self.assertEqual(result["risk"]["status"], "consistent")

    def test_default_pdf_draft_never_guesses_missing_symbol(self):
        digest = self.attach(RULE.split("\n", 1)[1])
        first = self.submit("依 PDF 回測", strategy_pdf=digest)
        self.assertEqual(first["strategy_draft"]["status"], "clarify")
        self.assertNotIn("a3", first)
        second = self.submit("XLE")
        self.assertEqual(second["a3"]["symbol"], "XLE")

    def test_market_panel_checks_checksum_and_cutoff(self):
        from winter_agents import a1
        with tempfile.TemporaryDirectory() as d, patch.object(a1, "PRIVATE", Path(d)/"engine"/"memory_training"/"private"):
            from hashlib import sha256
            import json
            import pyarrow as pa
            import pyarrow.parquet as pq
            base = Path(d)/"data"/"ndxbots_market"
            folder = base/"20261215T090000Z-11223344"
            folder.mkdir(parents=True)
            (base/"current.json").write_text(json.dumps(dict(capture=folder.name)))
            path = folder/"daily.parquet"
            pq.write_table(pa.Table.from_pylist([dict(code="US.AAPL", open=9., high=11.,low=8.,close=10.,volume=10,
                date=day) for day in ("2025-02-03","2025-02-04")]), path)
            meta = dict(symbols=["AAPL"],benchmark="QQQ",price_basis="adjusted",fetched_at="2025-02-04",
                        as_of="2025-02-04",panel_sha256=sha256(path.read_bytes()).hexdigest())
            (folder/"metadata.json").write_text(json.dumps(meta))
            self.assertIn("AAPL", strategy_rules.available_symbols())
            rows, info = strategy_market.history("AAPL","2025-02-03",extra_fields=["high"])
            self.assertEqual(list(rows), ["2025-02-03"])
            self.assertTrue(info["adjusted"])
            self.assertEqual(rows["2025-02-03"]["high"],11.)
            path.write_bytes(b"invalid")
            with self.assertRaisesRegex(ValueError, "封存版本"):
                strategy_market.history("AAPL","2025-02-03")
