"""Offline A3 to local-only handoffs using real archived-rule and paper code."""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from winter_agents import a1, a3, custom_backtest, ndxbots_intraday_quotes, portfolio_draft, qlib_ranking
from winter_agents import strategy_paper as paper
from winter_agents.department_workflow import DepartmentWorkflow


def _at(day, hour=17):
    return datetime.combine(date.fromisoformat(day), time(hour), a3.NY)


def _series(ticker, first, last):
    d = date.fromisoformat(first)
    stamps, prices = [], []
    while d <= date.fromisoformat(last):
        if paper.calendar.session(d):
            stamps.append(int(datetime.combine(d, time(9, 30), a3.NY).timestamp()))
            slope = 0.24 if ticker == "XLE" else 0.03
            i = (d - date(2026, 1, 1)).days
            prices.append(100 + i * slope + (i % 17) * .15)
        d += timedelta(days=1)
    quote = dict(open=[x - .1 for x in prices], high=[x + 1 for x in prices],
                 low=[x - 1 for x in prices], close=prices, volume=[1000] * len(prices))
    return dict(meta=dict(symbol=ticker, dataGranularity="1d"), timestamp=stamps, indicators=dict(quote=[quote]))


class LocalPaperHandoff(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.cache = self.root / "sector_price_cache"
        self.cache.mkdir()
        self.enterContext(patch.object(a1, "PRIVATE", self.root))
        self.now = _at("2026-06-06", 13)
        self.enterContext(patch.object(paper, "_now", side_effect=lambda: self.now))
        self.download = self.enterContext(patch.object(ndxbots_intraday_quotes, "_chart", side_effect=self.quote))
        self.workflow = DepartmentWorkflow(self.root)
        for symbol in ("SPY", "XLE"):
            chart = _series(symbol, "2026-01-02", "2026-06-04")
            (self.cache / (symbol + ".json")).write_text(json.dumps(dict(chart=dict(result=[chart]))), encoding="utf-8")

    def quote(self, ticker, start, end, interval, *, allow_etfs):
        self.assertTrue(allow_etfs)
        self.assertEqual(interval, "1d")
        return _series(ticker, start.date().isoformat(), (end.date() - timedelta(days=1)).isoformat())

    def register(self, *, custom=False, select=True, first_pct=20):
        for pct in (first_pct, 25):
            if custom:
                spec = dict(symbol="XLE", target_pct=pct, commission_bps=7, slippage_bps=8, frequency="daily",
                            entry=dict(kind="expression", expr="weekday == 5"),
                            exit=dict(kind="expression", expr="weekday == 1"))
                artifact = custom_backtest.run_custom_backtest(spec, as_of="2026-06-04", draft_job_id="synthetic")
            else:
                question = "Backtest ten-day XLE momentum relative to SPY"
                artifact = a3.run_backtest(dict(question=question, as_of="2026-06-04", options={"target_pct": pct}),
                                           lambda text: None)
            item = self.workflow.record_backtest(f"{custom}-{pct}", artifact)
            if pct == first_pct:
                version = item["id"]
        if select:
            self.workflow.select_candidate(version)
        return version

    def approve(self, **kwargs):
        version = self.register(**kwargs)
        receipt = paper.review(self.workflow, version, "paper-01")
        self.assertEqual(receipt["decision"], "approved", receipt)
        self.assertGreater(receipt["replay"]["count"], 0)
        return paper.authorize(self.workflow, receipt["review_id"], confirmed=True)

    def tick(self, grant, positions=None):
        return paper.daily_signal(self.workflow, grant["grant_id"], now=self.now, positions=positions or {})

    def test_review_does_not_enable_broker_or_grant_without_confirmation(self):
        self.assertEqual(paper.snapshot(self.workflow), {"reviews": [], "grants": []})
        version = self.register(select=False)
        rejected = paper.review(self.workflow, version, "local-1")
        self.assertIn("candidate_required", rejected["reasons"])
        self.workflow.select_candidate(version)
        with self.assertRaises(ValueError):
            paper.authorize(self.workflow, rejected["review_id"], confirmed=True)
        cap = paper.review(self.workflow, version, "local-1", max_position_pct=10)
        self.assertIn("position_limit_exceeded", cap["reasons"])
        drawdown = paper.review(self.workflow, version, "local-1", max_drawdown_pct=.00001)
        self.assertIn("historical_drawdown_exceeded", drawdown["reasons"])
        approved = paper.review(self.workflow, version, "local-1")
        with self.assertRaises(ValueError):
            paper.authorize(self.workflow, approved["review_id"])
        self.assertEqual(paper.snapshot(self.workflow)["grants"], [])
        grant = paper.authorize(self.workflow, approved["review_id"], confirmed=True)
        self.assertEqual(grant["scope"], "local_paper_only")
        self.assertTrue(grant["active"])
        self.assertEqual(self.workflow.snapshot()["executors"], [])
        with self.assertRaises(ValueError):
            self.workflow.authorize(version, confirmed=True)

    def test_weekly_verified_preopen_signal_survives_restart_once(self):
        grant = self.approve()
        result = self.tick(grant)
        self.assertEqual(result["status"], "ready")
        self.assertEqual(result["targets"], {"XLE": 20})
        self.assertEqual((result["session"], result["trade_date"]), ("2026-06-05", "2026-06-08"))
        self.assertEqual(self.download.call_count, 2)
        self.workflow = DepartmentWorkflow(self.root)
        self.assertEqual(result["signal_id"], self.tick(grant)["signal_id"])
        self.now = _at("2026-06-08", 10)
        with self.assertRaisesRegex(ValueError, "missed_entry_open"):
            self.tick(grant)
        self.now = _at("2026-06-08", 17)
        self.assertEqual(self.tick(grant)["reason"], "not_rebalance_day")
        self.assertEqual(self.download.call_count, 4)

    def test_no_early_weekly_signal(self):
        self.now = _at("2026-06-05", 17)
        grant = self.approve()
        with self.assertRaisesRegex(ValueError, "weekly_decision_not_due"):
            self.tick(grant)
        self.download.assert_not_called()
        self.now = _at("2026-06-06", 12)
        self.assertEqual(self.tick(grant)["status"], "ready")

    def test_daily_custom_holds_then_exits_even_if_sector_outperforms(self):
        grant = self.approve(custom=True)
        enter = self.tick(grant)
        self.assertEqual(enter["targets"], {"XLE": 20})
        self.assertEqual(enter["commission_bps"], 7)
        self.assertEqual(enter["slippage_bps"], 8)
        self.assertEqual(self.tick(grant, {"XLE": 1})["targets"], {})
        self.now = _at("2026-06-08")
        result = self.tick(grant, {"XLE": 7})
        self.assertEqual(result["targets"], {"XLE": 0})
        self.assertEqual(result["reason"], "custom_exit")
        self.assertNotEqual(enter["signal_id"], result["signal_id"])

    def test_revocation_survives_restart_and_account_cannot_change_version(self):
        grant = self.approve()
        self.assertFalse(paper.revoke(self.workflow, grant["grant_id"])["active"])
        self.workflow = DepartmentWorkflow(self.root)
        with self.assertRaisesRegex(ValueError, "revoked"):
            self.tick(grant)
        with self.assertRaisesRegex(ValueError, "revoked"):
            paper.authorize(self.workflow, grant["review_id"], confirmed=True)
        alt = self.register(custom=True)
        rejected = paper.review(self.workflow, alt, grant["account_id"])
        self.assertIn("account_bound_to_another_version", rejected["reasons"])
        self.download.assert_not_called()

    def test_revoke_during_price_fetch_stops_decision(self):
        grant = self.approve()
        def delayed(ticker, *args, **kwargs):
            if ticker == "XLE":
                paper.revoke(self.workflow, grant["grant_id"])
            return self.quote(ticker, *args, **kwargs)
        self.download.side_effect = delayed
        with self.assertRaisesRegex(ValueError, "revoked"):
            self.tick(grant)

    def test_grant_race_supersession_and_idempotency(self):
        version = self.register()
        old = paper.review(self.workflow, version, "sim")
        current = paper.review(self.workflow, version, "sim", max_position_pct=25)
        with self.assertRaisesRegex(ValueError, "superseded"):
            paper.authorize(self.workflow, old["review_id"], confirmed=True)
        def activate(_):
            return paper.authorize(self.workflow, current["review_id"], confirmed=True)
        with ThreadPoolExecutor(max_workers=3) as pool:
            grants = list(pool.map(activate, range(3)))
        self.assertEqual(len({g["grant_id"] for g in grants}), 1)
        self.assertEqual(len(paper.snapshot(self.workflow)["grants"]), 1)

    def test_no_stale_approval_or_tampered_version(self):
        grant = self.approve()
        with patch.object(paper, "_code_version", return_value="changed"):
            with self.assertRaisesRegex(ValueError, "stale"):
                self.tick(grant)
        with self.workflow._db(write=True) as db:
            db.execute("UPDATE versions SET summary=json_set(summary,'$.target_pct',90) WHERE id=?",
                       (grant["version_id"],))
        with self.assertRaisesRegex(ValueError, "integrity"):
            self.tick(grant)
        self.download.assert_not_called()

    def test_tampered_history_or_receipt_fails_closed(self):
        grant = self.approve()
        path = self.cache / "XLE.json"
        path.write_bytes(path.read_bytes() + b" ")
        with self.assertRaisesRegex(ValueError, "archive_identity"):
            self.tick(grant)
        with self.workflow._db(write=True) as db:
            db.execute("UPDATE strategy_paper_reviews SET receipt=json_set(receipt,'$.max_position_pct',90)")
        with self.assertRaisesRegex(ValueError, "review_integrity"):
            self.tick(grant)
        self.download.assert_not_called()

    def test_split_missing_or_future_bar_and_unrelated_positions_fail_closed(self):
        grant = self.approve()
        def split(ticker, *args, **kwargs):
            chart = self.quote(ticker, *args, **kwargs)
            return dict(chart, events={"splits": {"x": {}}})
        self.download.side_effect = split
        with self.assertRaisesRegex(ValueError, "split"):
            self.tick(grant)
        self.download.side_effect = lambda ticker, *a, **k: _series(ticker, "2026-06-04", "2026-06-04")
        with self.assertRaisesRegex(ValueError, "latest_completed_session_missing"):
            self.tick(grant)
        self.download.side_effect = lambda ticker, *a, **k: _series(ticker, "2026-06-04", "2026-06-08")
        with self.assertRaisesRegex(ValueError, "future"):
            self.tick(grant)
        self.download.side_effect = self.quote
        with self.assertRaisesRegex(ValueError, "unexpected_paper_holdings"):
            self.tick(grant, {"QQQ": 1})

    def test_validation_rejects_bad_inputs_and_changed_backtest(self):
        version = self.register(custom=True)
        for account in ("", "_x", "a/b", "x"*65, 123):
            with self.assertRaisesRegex(ValueError, "invalid_local"):
                paper.review(self.workflow, version, account)
        for cap in (0, -1, 101, True, float("nan")):
            with self.assertRaises(ValueError):
                paper.review(self.workflow, version, "sandbox", max_position_pct=cap)
        with patch.object(paper, "_custom", return_value=([], {}, {})):
            rejected = paper.review(self.workflow, version, "test")
            self.assertIn("no_matching_historical_decisions", rejected["reasons"])

    def test_rotation_uses_exact_qlib_ties_and_sells_outgoing_holdings(self):
        start, last = date(2026, 4, 20), date(2026, 6, 5)
        days = [start + timedelta(days=i) for i in range(1 + (last-start).days)]
        days = [d.isoformat() for d in days if paper.calendar.session(d)]
        bars = {s: {d: {"close": 100} for d in days} for s in sorted(a1.SECTORS)}
        trade_date = "2026-06-08"
        version = dict(method=portfolio_draft.METHOD, symbol="US sector ETFs")
        targets, reason = paper._targets(version, bars, days, trade_date, {"XLY": 10})
        ranking = qlib_ranking.rank(bars, days + [trade_date], trade_date,
                                    qlib_ranking.DEFAULT, sorted(a1.SECTORS))[0]
        self.assertEqual(reason, "ranked_top3")
        self.assertEqual([s for s, pct in targets.items() if pct], ranking["selected"])
        self.assertEqual(targets["XLY"], 0)
        self.assertAlmostEqual(sum(targets.values()), 100)

    def _queue_order(self):
        from winter_agents import automation_book as book, automation_signals as signals
        self.enterContext(patch.object(book, "path", return_value=self.root / "automation.sqlite3"))
        self.enterContext(patch.object(book, "now", side_effect=lambda: self.now))
        grant = self.approve(custom=True)
        self.assertEqual(signals.collect_strategies(self.workflow), [])
        self.workflow = DepartmentWorkflow(self.root)
        self.assertEqual(signals.collect_strategies(self.workflow), [])
        [ledger] = book.snapshot()["books"]
        self.assertEqual(ledger["capital"], 20000)
        self.assertEqual(ledger["version"], grant["version_id"])
        [order] = ledger["pending"].values()
        self.assertEqual(order["target_pct"], 20)
        self.assertEqual(order["grant_id"], grant["grant_id"])
        self.assertEqual(self.download.call_count, 2)
        return ledger["account"], grant

    def _market(self, ticker, through, at):
        self.assertEqual(ticker, "XLE")
        opening = paper.calendar.opens(at.astimezone(a3.NY).date().isoformat())
        return [dict(at=opening.isoformat(), open=100., close=101., low=99., high=101., volume=500)], {}

    def test_custom_strategy_round_trip_through_durable_worker_ledger(self):
        from winter_agents import automation_book as book, automation_match as match, automation_signals as signals
        account, grant = self._queue_order()
        self.now = paper.calendar.opens("2026-06-08") + timedelta(seconds=75)
        for _ in range(2):
            self.assertEqual(match.advance(self.workflow, account, market=self._market), [])
        with book.connection() as db:
            first = book.reconcile(db, book.read(db, account))
        self.assertEqual(first["fills"], 1)
        self.assertEqual(first["positions"], {"XLE": 40})
        self.assertGreater(first["fees"], 0)
        self.now = _at("2026-06-08", 17)
        self.assertEqual(signals.collect_strategies(self.workflow), [])
        self.now = paper.calendar.opens("2026-06-09") + timedelta(seconds=75)
        self.assertEqual(match.advance(self.workflow, account, market=self._market), [])
        with book.connection() as db:
            final = book.reconcile(db, book.read(db, account))
        self.assertEqual(final["fills"], 2)
        self.assertEqual(final["positions"], {})
        self.assertLess(final["cash"], 20000)
        self.assertGreater(final["fees"], first["fees"])
        self.assertTrue(paper.validated_grant(self.workflow, grant["grant_id"])["active"])

    def test_revoke_between_minute_fetch_and_fill_cancels_pending_order(self):
        from winter_agents import automation_book as book, automation_match as match
        account, grant = self._queue_order()
        self.now = paper.calendar.opens("2026-06-08") + timedelta(seconds=75)

        def revoked(*args):
            paper.revoke(self.workflow, grant["grant_id"])
            return self._market(*args)
        match.advance(self.workflow, account, market=revoked)
        with book.connection() as db:
            ledger = book.read(db, account)
            self.assertEqual(book.reconcile(db, ledger)["fills"], 0)
        self.assertFalse(ledger["pending"])
        self.assertEqual(ledger["cash"], 20000)
        self.assertFalse(paper.snapshot(self.workflow)["grants"][0]["active"])

    def test_streamlit_candidate_review_rejection_confirmation_and_revoke(self):
        from streamlit.testing.v1 import AppTest
        version = self.register(select=False, custom=True)
        script = ("from winter_agents.strategy_paper_ui import show\n"
                  "from winter_agents.department_workflow import DepartmentWorkflow\n"
                  f"show(DepartmentWorkflow({str(self.root)!r}))")
        ui = AppTest.from_string(script, default_timeout=20).run()
        self.assertFalse(ui.exception)
        self.assertTrue(any("20,000" in x.value for x in ui.caption))
        ui.selectbox(key="sp-version").set_value(version).run()
        ui.button(key="sp-select-" + version).click().run()
        self.assertFalse(ui.exception)
        ui.text_input(key="sp-account-" + version).set_value("paper-test")
        ui.number_input(key="sp-cap-" + version).set_value(10.)
        ui.button(key="sp-review-submit").click().run()
        self.assertFalse(ui.exception)
        self.assertTrue(ui.warning)
        self.assertFalse(paper.snapshot(self.workflow)["grants"])
        ui.number_input(key="sp-cap-" + version).set_value(40.)
        ui.button(key="sp-review-submit").click().run()
        self.assertFalse(ui.exception)
        self.assertTrue(ui.success)
        record = paper.snapshot(self.workflow)["reviews"][0]
        ui.button(key="sp-grant-" + record["review_id"]).click().run()
        self.assertTrue(ui.error)
        self.assertFalse(paper.snapshot(self.workflow)["grants"])
        ui.checkbox(key="sp-confirm-" + record["review_id"]).check()
        ui.button(key="sp-grant-" + record["review_id"]).click().run()
        self.assertFalse(ui.exception)
        grant, = paper.snapshot(self.workflow)["grants"]
        self.assertTrue(grant["active"])
        self.assertEqual(grant["account_id"], "paper-test")
        ui.button(key="sp-revoke-" + grant["grant_id"]).click().run()
        self.assertFalse(ui.exception)
        self.assertFalse(paper.snapshot(self.workflow)["grants"][0]["active"])
        self.assertEqual(self.workflow.snapshot()["executors"], [])

    def test_streamlit_empty_english_state(self):
        from streamlit.testing.v1 import AppTest
        script = ("import streamlit as st\nst.session_state['lang']='English'\n"
                  "from winter_agents.strategy_paper_ui import show\n"
                  "from winter_agents.department_workflow import DepartmentWorkflow\n"
                  f"show(DepartmentWorkflow({str(self.root)!r}))")
        ui = AppTest.from_string(script, default_timeout=20).run()
        self.assertFalse(ui.exception)
        self.assertIn("local strategy backtest", ui.info[0].value)
        self.assertFalse(ui.button)
