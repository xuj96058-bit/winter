"""Paper risk decisions must bind the rule, causal factor scores, and archived ledger."""
from copy import deepcopy
from unittest import TestCase, skipUnless
from unittest.mock import patch

import pandas as pd

from winter_agents import a1, qlib_ranking, vibe_factors, vibe_paper_risk as risk, vibe_reports


class PaperRiskUnitTests(TestCase):
    def test_limits_refuse_nan_bool_and_unknown_keys(self):
        for limits in ({"max_capital_usd": True}, {"max_drawdown_pct": float("nan")},
                       {"max_position_pct": 101}, {"min_rebalances": 1},
                       {"min_rebalances": 2.5}, {"live": False}, []):
            with self.subTest(limits=limits), patch.object(risk, "prepare") as prepare:
                result = risk.assess({}, limits)
                self.assertEqual(result["status"], "blocked")
                self.assertFalse(result["checks"][-1]["ok"])
                self.assertEqual(len(result["evidence_sha256"]), 64)
                prepare.assert_not_called()
        self.assertEqual(risk._limits(None), risk.DEFAULT_LIMITS)
        self.assertEqual(risk._limits({"max_position_pct": 30})["max_position_pct"], 30)

    def test_lookahead_rows_missing_universe_and_unaligned_fields_never_rank(self):
        names = sorted(a1.SECTORS)
        days = pd.date_range("2026-09-08", periods=3)
        frame = pd.DataFrame(2., columns=names, index=days)
        spec = dict(fields=["close"], universe=names)
        with (patch.object(risk, "_bound", return_value={}),
              patch.object(risk, "_meta", return_value={"min_warmup_bars": 2}),
              patch.object(risk, "_rank_scores") as rank):
            for panel in ({"close": frame}, {"close": frame.iloc[:1]}, {"close": frame.iloc[:2, :-1]},
                          {"close": frame.iloc[:2], "open": frame},
                          {"close": frame.iloc[:2, ::-1]}, {"close": frame.iloc[[1, 1]]}):
                with self.subTest(panel=panel.keys()), self.assertRaises(ValueError):
                    risk.rank_forward(spec, panel, "2026-09-09")
            rank.assert_not_called()

    def test_rank_direction_and_alphabetical_ties(self):
        symbols = sorted(a1.SECTORS)
        day = "2026-09-14"
        # Give all but one ticker the same score to exercise the tie-break.
        scores = pd.DataFrame([[0.] * 10 + [1.]], columns=symbols, index=pd.to_datetime([day]))
        spec = dict(universe=symbols, factor_id="test", top_k=3)
        with patch.object(vibe_factors, "compute", return_value=scores) as compute:
            high, = risk._rank_scores(dict(spec, direction="strongest"), {"close": None}, [day])
            low, = risk._rank_scores(dict(spec, direction="weakest"), {"close": None}, [day])
            self.assertEqual(high["selected"], [symbols[-1], *symbols[:2]])
            self.assertEqual(low["selected"], symbols[:3])
            self.assertEqual(compute.call_args.kwargs, {"signal_dates": [day]})
            scores.iloc[0, 0] = float("inf")
            with self.assertRaisesRegex(ValueError, "Non-finite"):
                risk._rank_scores(dict(spec, direction="strongest"), {"close": None}, [day])

    def test_review_of_two_rebalances_is_labeled_and_stricter_limits_block(self):
        spec = dict(id="PS-test", report_id="VF-test", capital=100000., top_k=3)
        plan = dict(days=list(range(6)), decisions=[1, 2], signal_sha256="b"*64)
        metrics = dict(drawdown=8., max_close_weight=39., rebalances=2)
        with (patch.object(risk, "_report", return_value={"factor": {}}),
              patch.object(risk, "prepare", return_value=plan), patch.object(risk, "_ledger", return_value=metrics)):
            good = risk.assess(spec)
            self.assertEqual(good["status"], "passed")
            self.assertTrue(any("12" in w for w in good["warnings"]))
            self.assertIn("In-sample", good["warnings"][0])
            bad = risk.assess(spec, dict(max_capital_usd=99999, max_position_pct=38,
                                         max_drawdown_pct=7, min_rebalances=3))
            self.assertEqual(bad["status"], "blocked")
            self.assertEqual({c["code"] for c in bad["checks"] if not c["ok"]},
                             {"capital", "concentration", "drawdown", "sample"})
            self.assertNotEqual(bad["evidence_sha256"], good["evidence_sha256"])


@skipUnless(vibe_factors.PYTHON.is_file(), "Vibe environment not installed")
class SavedPaperRiskTests(TestCase):
    """Optional integration with immutable local evidence and the real pinned formula worker."""
    @classmethod
    def setUpClass(cls):
        cls.report_id = next((x["id"] for x in vibe_reports.history() if x["factor_id"] == "qlib158_roc20"), None)
        if cls.report_id is None:
            from unittest import SkipTest
            raise SkipTest("No archived qlib158_roc20 research on this installation")
        cls.report = vibe_reports.load(cls.report_id)
        cls.spec = risk.candidate(cls.report_id)
        cls.prepared = risk.prepare(cls.spec)

    def test_branches_revalidate_candidate_even_with_rehashed_fields(self):
        self.assertEqual(self.spec, risk.candidate(self.report_id))
        self.assertEqual(self.spec["universe"], sorted(a1.SECTORS))
        for key, changed in (("direction", "weakest" if self.spec["direction"] == "strongest" else "strongest"),
                             ("slippage_bps", 8.), ("allow_short", True), ("allow_leverage", True),
                             ("source_sha256", {}), ("warmup", 0), ("universe", ["SPY"])):
            modified = dict(self.spec, **{key: changed})
            modified["id"] = "PS-" + a1._digest({k: v for k, v in modified.items() if k != "id"})
            with self.subTest(key=key):
                result = risk.assess(modified)
                self.assertEqual(result["status"], "blocked")
                self.assertEqual([c["code"] for c in result["checks"]], ["verification"])
        changed_terms = deepcopy(self.report)
        changed_terms["protocol"]["trade"] = "same close"
        with self.assertRaises(ValueError):
            risk._definition(changed_terms)

    def test_source_digest_mismatch_blocks_before_factor_worker(self):
        archive = risk.vibe_review.qlib_portfolio_data
        bars, sources = archive.load_portfolio_data(self.spec["as_of"])
        sources[0]["sha256"] = "0"*64
        with (patch.object(archive, "load_portfolio_data", return_value=(bars, sources)),
              patch.object(risk, "_rank_scores") as scorer):
            self.assertEqual(risk.assess(self.spec)["status"], "blocked")
            scorer.assert_not_called()

    def test_saved_ranking_score_and_dates_must_match_independent_recomputation(self):
        for field in ("score", "date", "selected"):
            copied = deepcopy(self.report)
            row = copied["factor"]["rankings"][0]
            if field == "score":
                row["ranking"][0]["score"] += 1
            elif field == "date":
                row["signal_date"] = row["trade_date"]
            else:
                row["selected"].reverse()
            with (self.subTest(field=field), patch.object(risk, "_report", return_value=copied),
                  patch.object(risk, "_rank_scores", return_value=deepcopy(self.prepared["decisions"]))):
                with self.assertRaisesRegex(ValueError, "Recomputed ranks"):
                    risk.prepare(self.spec)

    def test_forward_exact_close_prefix_matches_first_recomputed_archived_rank(self):
        record = self.prepared["decisions"][0]
        day = record["signal_date"]
        panel = {"close": pd.DataFrame({s: {d: bar["close"] for d, bar in self.prepared["data"][s].items()
                                           if d <= day} for s in self.spec["universe"]}).sort_index()}
        panel["close"].index = pd.to_datetime(panel["close"].index)
        got = risk.rank_forward(self.spec, panel, day)
        self.assertEqual(got, {k: v for k, v in record.items() if k != "trade_date"})
        self.assertEqual(self.prepared["previous_day"], day)

    def test_independent_ledger_rejects_fill_dividend_weight_and_partial_trade_date(self):
        original = self.report["factor"]
        numbers = risk._ledger(self.spec, self.prepared, original)
        self.assertAlmostEqual(numbers["drawdown"], original["metrics"]["max_drawdown_pct"])
        self.assertEqual(numbers["rebalances"], len(original["rebalances"]))
        for key in ("price", "fee", "shares", "dividend", "holdings", "cash", "date"):
            book = deepcopy(original)
            if key == "price":
                book["fills"][0]["price"] += .5
            elif key == "fee":
                book["fills"][0]["commission"] += 1
            elif key == "shares":
                book["fills"][0]["shares"] *= .9
            elif key == "dividend":
                book["dividends"].append({"date":"2026-01-01","symbol":"XLE","amount":100000.})
            elif key == "holdings":
                book["rebalances"][0]["opening_holdings"].clear()
            elif key == "cash":
                book["nav"][0]["cash"] = -1000
            else:
                book["rebalances"][0]["signal_date"] = book["rebalances"][0]["date"]
            with self.subTest(key=key), self.assertRaises(ValueError):
                risk._ledger(self.spec, self.prepared, book)
