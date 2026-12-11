import unittest

from winter_agents import portfolio_draft, scenario_chat_rules as chat


META = {"history_start":"2025-12-05","first_trade_date":"2026-01-12","last_date":"2026-11-13",
        "split_first_end":"2026-06-12","split_second_start":"2026-06-15",
        "rebalance_dates":["2026-01-12"]*21+["2026-03-16"]+["2026-06-15"]*21+["2026-11-09"]}


class ScenarioChatRulesTests(unittest.TestCase):
    def prep(self, text, previous=None):
        d = chat.prepare(text, previous, META)
        self.assertEqual(d["status"], "ready", d["message"])
        return d["spec"]

    def test_dialogue_dispatch(self):
        self.assertIsNone(chat.classify(portfolio_draft.PRESET[0]))
        self.assertIsNone(chat.classify(portfolio_draft.PRESET[1]))
        for q in ["我之前在策略開發部做的分段回測，後 22 週和雙倍成本那兩組的扣成本回報是多少？",
                  "Show the saved Qlib comparison QC-" + "a"*64 + " and its net returns."]:
            self.assertEqual(chat.classify(q),"lookup")
        for q in ["回測 2026-03-01 至 2026-05-31，佣金 5 基點，滑價 10 基點",
                  "比較 Qlib 全期、前後22週和雙倍成本"]:
            self.assertEqual(chat.classify(q),"draft")
        for q in ["回測 AMD 過去 60 日，佣金 5 基點","回測 XLE 相對 SPY 的十日動能","幫我回測 NVDA 均線交叉"]:
            self.assertIsNone(chat.classify(q,in_context=True))

    def test_explicit_dates_and_followup(self):
        original = self.prep("每週從 11 隻美國板塊 ETF 選最強 3 隻，回測 2026-03-01 到 2026-05-31，佣金 5 基點、滑價 10 基點，與全部等權持有比較")
        tiny = self.prep("改成零佣金，滑價 0.075%", original)["scenarios"][0]
        self.assertEqual((tiny["start_date"],tiny["end_date"],tiny["commission_bps"],tiny["slippage_bps"]),
                         ("2026-03-01","2026-05-31",0,7.5))
        months = self.prep("回測 3 月至 5 月，佣金 5 基點、滑價 10 基點")["scenarios"][0]
        self.assertEqual(months["start_date"], "2026-03-01")

    def test_strategies_and_split(self):
        for q,expected in [("換成每月按過去 20 日跌幅選最弱 2 隻",("monthly",20,2,"weakest")),
                           ("換成每週按過去 60 日升幅選最強 5 隻",("weekly",60,5,"strongest")),
                           ("Backtest the 11 US sector ETFs monthly, pick the bottom 2 by 20-day momentum",("monthly",20,2,"weakest"))]:
            r = self.prep(q)["scenarios"][0]["strategy"]
            self.assertEqual(tuple(r[k] for k in ("rebalance","lookback_sessions","top_k","rank_direction")),expected)
        cases = self.prep("Qlib 比較全期、前後 22 週和雙倍成本")["scenarios"]
        self.assertEqual(len(cases),4)
        self.assertEqual({r["name"] for r in cases},{"全期","前 22 週","後 22 週","雙倍成本"})
        self.assertEqual(next(r["commission_bps"] for r in cases if r["name"]=="雙倍成本"),10)

    def test_clarification_never_runs_partial(self):
        for q in ["換一個策略","改成用 RSI 超賣選股","每週選最強2隻，但只買突破均線的","佣金 5",
                  "佣金 -3 基點","回測 2026-05-01 至 2026-03-01","買入並持有最強 3 隻"]:
            self.assertEqual(chat.prepare(q,None,META)["status"],"clarify",q)

    def test_old_and_new_share_window_and_costs(self):
        original = self.prep("回測 2026-03-01 到 2026-05-31，佣金 5 基點，滑價 10 基點")
        rows = self.prep("換成每週按過去 60 個交易日升幅選最強 5 隻，和原策略一起比較，其餘設定不變。",original)["scenarios"]
        self.assertEqual(len(rows),2)
        self.assertEqual(rows[0],original["scenarios"][0])
        self.assertEqual(rows[1]["strategy"]["lookback_sessions"],60)
        self.assertEqual(rows[1]["strategy"]["top_k"],5)
        for k in ("start_date","end_date","commission_bps","slippage_bps"):
            self.assertEqual(rows[0][k],rows[1][k])

    def test_read_only_named_periods_from_archive(self):
        rows = self.prep("Qlib 比較全期、前後 22 週和雙倍成本")["scenarios"]
        metrics = {"return_pct":10,"max_drawdown_pct":4,"total_cost":100,"trade_count":2}
        books = {k:{"metrics":metrics} for k in ("ranked_top3","equal_hold","equal_weekly")}
        result = {"scenarios":[dict(r, start=r["start_date"], end=r["end_date"], decisions=22, strategies=books) for r in rows]}
        summary = chat.summarize(result,"我之前在策略開發部做的分段回測，後 22 週和雙倍成本那兩組的扣成本回報是多少？")
        self.assertIn("**後 22 週**",summary)
        self.assertIn("**雙倍成本**",summary)
        self.assertNotIn("**前 22 週**",summary)
        self.assertNotIn("**全期**",summary)
        self.assertNotIn("後 22 週",chat.summarize(result,"後 23 週的回報？"))
