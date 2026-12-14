"""Offline integration from signed strategy backtest to the independent USD paper journal."""
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
import json
from threading import Barrier
from unittest import TestCase
from unittest.mock import patch

from winter_agents import automation_book as book, automation_match as match, automation_signals as signals
from winter_agents import strategy_paper as paper
from winter_agents.department_workflow import DepartmentWorkflow

if __package__:
    from . import test_strategy_paper as fixtures
else:
    import test_strategy_paper as fixtures


class StrategyPaperMatching(TestCase):
    def setUp(self):
        # Use the real A3 replay, receipt, explicit paper grant, chart validation and SQLite registry.
        self.base = fixtures.LocalPaperHandoff()
        self.addCleanup(self.base.doCleanups)
        self.base.setUp()
        self.workflow = self.base.workflow
        self.enterContext(patch.object(book,"path",return_value=self.base.root/"automation.sqlite3"))
        self.enterContext(patch.object(book,"now",side_effect=lambda:self.base.now))
        self.opening = paper.calendar.opens("2026-06-08")
        self.account = "strategy:paper-01"

    def row(self):
        with book.connection() as db:
            return book.read(db,self.account)

    def replay(self):
        with book.connection() as db:
            return book.reconcile(db,book.read(db,self.account))

    def events(self, kind):
        with book.connection() as db:
            return [json.loads(r[0]) for r in db.execute(
                "SELECT body FROM journal WHERE account=? AND kind=? ORDER BY seq",(self.account,kind))]

    def prepare(self, custom=False):
        grant = self.base.approve(custom=custom)
        self.assertEqual(signals.collect_strategies(self.workflow),[])
        self.assertEqual(len(self.events("ready")),1)
        ticket, = self.row()["pending"].values()
        self.assertEqual((ticket["symbol"],ticket["target_pct"]),("XLE",20))
        self.assertEqual(ticket["grant_id"],grant["grant_id"])
        self.assertEqual(book.stamp(ticket["opening"]),self.opening)
        self.assertEqual(self.events("ready")[0]["scope"],paper.SCOPE)
        return grant

    @staticmethod
    def bar(at, *, volume=1000, price=100., close=101.):
        return dict(at=book.iso(at), open=price, high=max(price,close)+1, low=min(price,close)-1,
                    close=close, volume=volume)

    def advance(self, at, *, provider=None, **terms):
        self.base.now = at
        def quote(symbol, through, timestamp):
            self.assertEqual(symbol, "XLE")
            self.assertEqual(timestamp, at)
            return [self.bar(at-match.MINUTE,**terms)], {}
        return match.advance(self.workflow,self.account,market=provider or quote)

    def restart(self):
        self.workflow = DepartmentWorkflow(self.base.root)

    def queued_news(self, *symbols):
        self.account = book.NEWS
        self.enterContext(patch.object(signals.news_signal_auto,"status",return_value={"enabled":True,"started_at":"fixture"}))
        at = self.opening - match.MINUTE
        with book.connection(write=True) as db:
            row = book.create(db,self.account,signals.ledger.MANAGED_VERSION,20000.,at)
            for s in symbols:
                key = "order-" + s
                row["pending"][key] = dict(id=key,source="news",symbol=s,side="buy",entry_price=100.,
                    version=row["version"],generation="fixture",
                    stop_loss=95.,take_profit=105.,quantity=7,commission_bps=10.,created=book.iso(at),
                    expires_at=book.iso(at+timedelta(hours=1)))
                book.log(db,row,key,"queued",at,symbol=s)
            book.save(db,row)

    def test_news_same_minute_stop_precedes_profit_and_never_reuses_volume(self):
        self.queued_news("AAA","BBB","CCC")
        def whipsaw(symbol, *_):
            volume = {"AAA":7,"BBB":10,"CCC":14}[symbol]
            return [dict(self.bar(self.opening,volume=volume),low=94.,high=106.)],{}
        self.assertEqual(self.advance(self.opening+match.MINUTE,provider=whipsaw),[])
        fills = self.events("fill")
        for symbol,vol in (("AAA",7),("BBB",10),("CCC",14)):
            symbol_fills = [f for f in fills if f["symbol"] == symbol]
            self.assertEqual(sum(abs(f["quantity"]) for f in symbol_fills),vol)
            for f in symbol_fills[1:]:
                self.assertEqual((f["reason"],f["price"]),("stop_loss",95.))
        self.assertEqual(self.row()["positions"],{"AAA":7,"BBB":4})
        self.assertEqual([e["quantity"] for e in self.events("stop_pending")],[7,4])
        self.assertTrue(all(s["triggered"] for s in self.row()["stops"].values()))
        self.restart()
        # An unchanged quote cannot release the stop or replenish the minute's liquidity.
        self.advance(self.opening+match.MINUTE,provider=whipsaw)
        self.assertEqual(self.events("fill"),fills)
        def rebound(*_):
            return [self.bar(self.opening+match.MINUTE,price=106.)],{}
        self.assertEqual(self.advance(self.opening+2*match.MINUTE,provider=rebound),[])
        self.assertEqual(self.replay()["positions"],{})
        exits = self.events("fill")[len(fills):]
        self.assertEqual([(e["reason"],e["price"],e["quantity"]) for e in exits],
                         [("stop_loss",106.,-7),("stop_loss",106.,-4)])

    def test_missing_symbol_and_split_do_not_disable_other_positions_protection(self):
        self.queued_news("AAA","BBB","CCC")
        self.advance(self.opening+match.MINUTE,provider=lambda *_:([self.bar(self.opening)],{}))
        self.assertEqual(self.replay()["positions"],{"AAA":7,"BBB":7,"CCC":7})
        self.restart()
        tue = paper.calendar.opens("2026-06-09")
        def mixed(symbol,*_):
            if symbol == "BBB":
                raise TimeoutError("simulated outage")
            actions = {"2026-06-09":{"split_ratio":2}} if symbol == "AAA" else {}
            return [self.bar(tue,price=90.)],actions
        self.assertCountEqual(self.advance(tue+match.MINUTE,provider=mixed),["market_gap","split_review_required"])
        self.assertEqual(self.row()["split_symbols"],["AAA"])
        self.assertEqual(self.replay()["positions"],{"AAA":7,"BBB":7})
        self.assertEqual(self.events("fill")[-1]["price"],90.)
        self.restart()
        self.advance(tue+2*match.MINUTE,provider=lambda *_:([self.bar(tue+match.MINUTE,price=89.)],{}))
        self.assertEqual(self.replay()["positions"],{"AAA":7})
        self.assertEqual(self.events("fill")[-1]["reason"],"stop_loss")

    def test_held_gap_prevents_earlier_symbol_entry_without_blocking_protection(self):
        self.queued_news("AAA","ZZZ")
        def first(symbol,*_):
            return [self.bar(self.opening,volume=0 if symbol=="AAA" else 7)],{}
        self.advance(self.opening+match.MINUTE,provider=first)
        self.assertEqual(self.row()["positions"],{"ZZZ":7})
        def gap(symbol,*_):
            return [self.bar(self.opening+2*match.MINUTE,price=100. if symbol=="AAA" else 93.)],{}
        self.assertIn("market_gap",self.advance(self.opening+3*match.MINUTE,provider=gap))
        self.assertEqual(self.replay()["positions"],{})
        self.assertEqual(self.events("quote_gap")[0]["symbol"],"ZZZ")
        self.assertEqual(self.events("fill")[-1]["reason"],"stop_loss")
        self.assertEqual(list(self.row()["pending"]),["order-AAA"])
        self.restart()
        self.assertEqual(self.advance(self.opening+3*match.MINUTE,provider=gap),[])
        self.assertEqual(self.replay()["positions"],{})
        self.assertEqual([e["missing"] for e in self.events("entry_price_gap")],[["ZZZ"]])
        self.advance(self.opening+4*match.MINUTE,provider=lambda *_:([self.bar(self.opening+3*match.MINUTE)],{}))
        self.assertEqual(self.replay()["positions"],{"AAA":7})

    def test_ready_restart_integer_open_costs_single_fill_and_daily_close(self):
        self.prepare()
        self.restart()
        self.assertEqual(signals.collect_strategies(self.workflow),[])
        self.assertEqual(len(self.events("ready")),1)
        self.assertEqual(self.advance(self.opening),[])
        self.assertEqual(self.replay()["fills"],0)
        self.assertEqual(self.advance(self.opening+match.MINUTE,price=103.,close=115.),[])
        row = self.row()
        self.assertEqual(row["positions"],{"XLE":38})  # USD 4,000 at 103, never at the later close.
        self.assertFalse(row["pending"])
        fill, = self.events("fill")
        receipt, = self.events("ready")
        expected_price = 103 * (1 + receipt["slippage_bps"]/10000)
        self.assertAlmostEqual(fill["price"],expected_price)
        self.assertAlmostEqual(fill["fee"],38 * expected_price * receipt["commission_bps"]/10000)
        self.assertAlmostEqual(row["cash"],20000 - 38*expected_price - fill["fee"])
        self.assertAlmostEqual(row["nav"],row["cash"] + 38*115)
        self.restart()
        self.assertEqual(self.advance(self.opening+match.MINUTE,price=103.,close=115.),[])
        self.assertEqual(self.replay()["fills"],1)
        self.assertEqual(self.row()["head"],row["head"])
        # Real-time minute coverage, delivered in small batches within the freshness window.
        for minute in [*range(5,390,4),390]:
            at = self.opening + minute*match.MINUTE
            def recent(symbol, through, dt):
                return [self.bar(dt-i*match.MINUTE,price=114.,close=115.) for i in (4,3,2,1)], {}
            self.assertEqual(self.advance(at,provider=recent),[])
        close = self.opening + timedelta(minutes=405)
        self.assertEqual(self.advance(close),[])
        self.restart()
        self.advance(close+timedelta(hours=2))
        review, = self.events("reconciled")
        self.assertEqual((review["session"], review["fills"], review["stale"]),("2026-06-08",1,[]))
        self.assertEqual(review["cash"],self.replay()["cash"])
        self.assertEqual(self.workflow.snapshot()["paper_cycles"],[])
        self.assertEqual(self.workflow.snapshot()["executors"],[])

    def test_revocation_during_market_read_prevents_fill_and_survives_restart(self):
        grant = self.prepare()
        def revoke(symbol, through, at):
            paper.revoke(self.workflow,grant["grant_id"])
            return [self.bar(self.opening)], {}
        self.assertEqual(self.advance(self.opening+match.MINUTE,provider=revoke),[])
        self.restart()
        self.assertFalse(self.row()["pending"])
        self.assertEqual(self.replay()["fills"],0)
        self.assertEqual(len(self.events("authorization_invalid")),1)
        self.assertEqual(signals.collect_strategies(self.workflow),[])
        self.assertEqual(self.replay()["cash"],20000.)

    def test_timeout_backoff_then_expiry_never_backfills(self):
        self.prepare()
        def unavailable(*args):
            raise TimeoutError("fixture")
        self.assertIn("market_gap",self.advance(self.opening+match.MINUTE,provider=unavailable))
        self.assertEqual(len(self.row()["pending"]),1)
        self.restart()
        self.assertEqual(self.advance(self.opening+4*match.MINUTE),[])
        self.assertEqual(len(self.events("expired")),1)
        self.assertFalse(self.row()["pending"])
        self.assertEqual(signals.collect_strategies(self.workflow),[])
        self.assertEqual(self.replay()["fills"],0)
        self.assertEqual(len(self.events("ready")),1)

    def test_missing_open_price_never_substitutes_another_minute(self):
        self.prepare()
        with self.assertRaisesRegex(ValueError,"opening_quotes_incomplete"):
            self.advance(self.opening+2*match.MINUTE)
        self.assertEqual(self.replay()["fills"],0)
        self.assertEqual(len(self.row()["pending"]),1)
        self.advance(self.opening+4*match.MINUTE)
        self.assertFalse(self.row()["pending"])

    def test_zero_volume_never_creates_position(self):
        self.prepare()
        self.advance(self.opening+match.MINUTE,volume=0)
        self.assertEqual(self.replay()["fills"],0)
        self.assertEqual(len(self.events("no_capacity")),1)
        self.assertFalse(self.row()["pending"])
        self.assertEqual(self.row()["positions"],{})
        self.advance(self.opening+2*match.MINUTE)
        self.assertEqual(self.replay()["fills"],0)

    def test_partial_open_remainder_cancelled_then_custom_exit_uses_held_quantity(self):
        self.prepare(custom=True)
        self.advance(self.opening+match.MINUTE,volume=7)
        self.assertEqual(self.row()["positions"],{"XLE":7})
        self.assertFalse(self.row()["pending"])
        self.assertEqual(len(self.events("partial_remainder_cancelled")),1)
        self.advance(self.opening+timedelta(hours=7))
        self.assertEqual(len(self.events("missing_close")),1)
        self.assertEqual(signals.collect_strategies(self.workflow),[])
        ticket, = self.row()["pending"].values()
        self.assertEqual((ticket["target_pct"],ticket["commission_bps"],ticket["slippage_bps"]),(0,7,8))
        self.restart()
        tue = paper.calendar.opens("2026-06-09")
        self.advance(tue+match.MINUTE,price=105.)
        self.assertEqual(self.row()["positions"],{})
        self.assertEqual(self.replay()["fills"],2)
        buy,sell = self.events("fill")
        self.assertEqual((buy["quantity"],sell["quantity"]),(7,-7))
        self.assertAlmostEqual(sell["price"],105*(1-.0008))
        self.assertEqual(self.events("ready")[-1]["reason"],"custom_exit")
        self.assertFalse(self.row()["pending"])

    def test_restart_after_open_records_missed_signal_once(self):
        self.base.approve()
        self.base.now = self.opening+timedelta(hours=2)
        for _ in range(2):
            self.restart()
            self.assertEqual(signals.collect_strategies(self.workflow),[])
        self.assertEqual(len(self.events("missed_entry_open")),1)
        self.assertEqual(self.replay()["fills"],0)
        self.assertFalse(self.row()["pending"])
        self.base.download.assert_not_called()

    def test_overnight_recovery_seals_yesterday_before_todays_dividend_and_exit(self):
        self.prepare(custom=True)
        self.advance(self.opening+match.MINUTE,volume=7)
        before = self.row()
        self.base.now = self.opening+timedelta(hours=7)
        self.assertEqual(signals.collect_strategies(self.workflow),[])
        self.assertFalse(self.events("missing_close"))
        self.restart()
        tue = paper.calendar.opens("2026-06-09")
        def dividend(*_):
            return [self.bar(tue,price=105.)], {"2026-06-09":{"dividend":.5,"split_ratio":1}}
        self.advance(tue+match.MINUTE,provider=dividend)
        monday, = self.events("missing_close")
        self.assertEqual(monday["session"],"2026-06-08")
        self.assertEqual(monday["cash"],before["cash"])
        self.assertEqual(monday["positions"],{"XLE":7})
        self.assertIsNone(monday["nav"])
        self.assertEqual(monday["pending"],0)
        self.assertEqual(monday["fills"],1)
        self.assertFalse(self.row()["positions"])
        self.assertEqual(self.replay()["fills"],2)
        self.assertEqual(self.events("dividend")[0]["amount"],3.5)
        self.assertFalse(self.events("reconciled"))

    def test_split_halt_still_seals_stale_days_exactly_once(self):
        self.prepare()
        self.advance(self.opening+match.MINUTE,volume=7)
        tue = paper.calendar.opens("2026-06-09")
        def split(*_):
            return [self.bar(tue)], {"2026-06-09":{"split_ratio":2}}
        self.assertIn("split_review_required",self.advance(tue+match.MINUTE,provider=split))
        self.assertEqual(len(self.events("missing_close")),1)
        for _ in range(2):
            self.restart()
            self.assertIn("split_review_required",self.advance(tue+timedelta(hours=7)))
        old, current = self.events("missing_close")
        self.assertEqual((old["session"],current["session"]),("2026-06-08","2026-06-09"))
        self.assertIsNone(current["nav"])
        self.assertEqual(current["halt"],"split_review_required")
        self.assertEqual(self.replay()["positions"],{"XLE":7})

    def test_dividend_preceding_split_is_not_credited_twice_after_restart(self):
        self.prepare()
        self.advance(self.opening+match.MINUTE,volume=7)
        prior = self.row()["cash"]
        wed = paper.calendar.opens("2026-06-10")
        def catchup(*_):
            return [self.bar(wed)],{"2026-06-09":{"dividend":.5},"2026-06-10":{"split_ratio":2}}
        for _ in range(3):
            self.restart()
            self.assertIn("split_review_required",self.advance(wed+match.MINUTE,provider=catchup))
            self.assertEqual(self.replay()["cash"],round(prior+3.5,8))
            self.assertEqual(self.row()["actions"],{"XLE":"2026-06-09"})
        self.assertEqual(len(self.events("dividend")),1)
        self.assertEqual(len(self.events("split_review_required")),1)

    def test_yesterday_final_minute_is_never_marked_at_todays_price(self):
        self.prepare()
        self.advance(self.opening+match.MINUTE,volume=7)
        closing = match.macro_paper._closing("2026-06-08")
        self.advance(closing,price=102.,close=103.)
        old = self.row()
        self.restart()
        tue = paper.calendar.opens("2026-06-09")
        self.advance(tue+match.MINUTE,price=120.,close=123.)
        monday, = self.events("reconciled")
        self.assertEqual((monday["session"],monday["positions"]),("2026-06-08",{"XLE":7}))
        self.assertAlmostEqual(monday["nav"],old["cash"]+7*103.)
        self.assertAlmostEqual(self.replay()["nav"],old["cash"]+7*123.)
        self.assertFalse(self.events("missing_close"))

    def test_multiple_skipped_sessions_do_not_fabricate_valuations(self):
        self.prepare()
        self.advance(self.opening+match.MINUTE,volume=7)
        self.restart()
        self.advance(paper.calendar.opens("2026-06-10")+timedelta(hours=7))
        self.assertEqual(self.events("missed_review"),[{"session":"2026-06-08"},{"session":"2026-06-09"}])
        missing, = self.events("missing_close")
        self.assertEqual(missing["session"],"2026-06-10")
        self.assertIsNone(missing["nav"])

    def test_concurrent_workers_can_consume_an_order_only_once(self):
        self.prepare()
        self.base.now = self.opening+match.MINUTE
        barrier = Barrier(2)
        def simultaneous(*args):
            barrier.wait(timeout=5)
            return [self.bar(self.opening)], {}
        with ThreadPoolExecutor(max_workers=2) as pool:
            jobs = [pool.submit(match.advance,self.workflow,self.account,market=simultaneous) for _ in range(2)]
            outcomes = [r.result(timeout=20) for r in jobs]
        self.assertCountEqual(outcomes,[[],["concurrent_update"]])
        self.assertEqual(self.replay()["fills"],1)
        self.assertFalse(self.row()["pending"])

    def test_ledger_replay_detects_edited_history_and_account_data(self):
        self.prepare()
        self.advance(self.opening+match.MINUTE)
        with book.connection(write=True) as db:
            db.execute("UPDATE journal SET body='{}' WHERE kind='ready'")
        with self.assertRaisesRegex(ValueError,"paper_journal_changed"):
            self.replay()
        with book.connection(write=True) as db:
            db.execute("UPDATE books SET body='{}'")
        with self.assertRaisesRegex(ValueError,"paper_book_checksum"):
            self.row()
