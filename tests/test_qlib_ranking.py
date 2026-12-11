import unittest
from datetime import date, timedelta
from importlib.util import find_spec

from winter_agents import qlib_ranking


class SectorRankingTests(unittest.TestCase):
    def test_invalid_or_unsupported_parameters(self):
        for config in ({"top_k": True}, {"top_k": 0}, {"top_k": 12}, {"lookback_sessions": 251},
                       {"lookback_sessions": 7.5}, {"rebalance": "daily"}, {"rank_direction": "random"},
                       {"weight": "market cap"}, {"signal": "earnings"}):
            with self.subTest(config=config), self.assertRaises(ValueError):
                qlib_ranking.normalize_strategy(config)

    def test_month_end_delays_trade_to_next_market_session(self):
        calendar = ["2024-12-27", "2024-12-30", "2024-12-31", "2025-01-02", "2025-01-03",
                    "2025-01-31", "2025-02-03", "2025-02-04"]
        rule = qlib_ranking.normalize_strategy({"lookback_sessions": 2, "rebalance": "monthly"})
        self.assertEqual(list(qlib_ranking.decision_windows(calendar, rule)),
                         [("2024-12-27", "2024-12-31", "2025-01-02"), ("2025-01-02", "2025-01-31", "2025-02-03")])

    @unittest.skipUnless(find_spec("qlib"), "requires the isolated Qlib environment")
    def test_rank_direction_and_monthly_benchmark_on_real_exchange(self):
        from winter_agents.qlib_portfolio_worker import SECTORS, run
        dates = [date(2024, 12, 2) + timedelta(days=i) for i in range(67)]
        dates = [d.isoformat() for d in dates if d.weekday() < 5 and d != date(2025, 1, 1)]
        bars = {s:[{"date":d,"open":100+j*i,"close":100+j*i}
                   for i, d in enumerate(dates)] for j, s in enumerate(SECTORS)}
        request = {"bars": bars, "initial_cash":100000, "commission_bps":0, "slippage_bps":0}
        rule = {"lookback_sessions":10, "top_k":5, "rebalance":"monthly"}
        top = run(dict(request, strategy=rule))
        bottom = run(dict(request, strategy=dict(rule, rank_direction="weakest")))
        self.assertEqual([r["trade_date"] for r in top["rankings"]], ["2025-01-02", "2025-02-03"])
        self.assertEqual(top["rankings"][0]["selected"], list(reversed(SECTORS[-5:])))
        self.assertEqual(bottom["rankings"][0]["selected"], list(SECTORS[:5]))
        self.assertEqual(top["strategies"]["equal_rebalanced"]["metrics"]["rebalance_count"], 2)
        self.assertEqual(top["strategies"]["equal_rebalanced"], bottom["strategies"]["equal_rebalanced"])
        self.assertGreater(top["strategies"]["ranked"]["metrics"]["return_pct"], bottom["strategies"]["ranked"]["metrics"]["return_pct"])
