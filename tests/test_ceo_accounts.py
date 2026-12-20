"""Offline checks for the CEO portfolio. All ledgers are disposable."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from winter_agents import ceo_accounts as ceo, macro_paper

desk, book = ceo.desk, ceo.book
OPEN = ceo.cal.opens("2026-12-09")
FRI = ceo._close("2026-12-11")
MON = ceo.cal.opens("2026-12-14")
NOW = MON.astimezone(timezone.utc) + timedelta(minutes=1)


class ReadOnlyPortfolio(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.desk = self.root / "desks.sqlite3"
        self.auto = self.root / "books.sqlite3"
        self.enterContext(patch.object(desk, "_db", return_value=self.desk))
        self.enterContext(patch.object(book, "path", return_value=self.auto))

    def insert(self, r, *, claimed=False):
        with desk._conn(True) as db:
            db.execute("INSERT INTO desks VALUES(?,?,?,?)",(r["id"],None,*desk._pack(r)))
            if claimed:
                desk._bind_agent(r)
                desk._save_realtime_claim(db,r)

    @staticmethod
    def signed(key="forward"):
        fills = []
        cash = 20000.
        for s,side,qty,price in (("US.A","BUY",10,99.),("US.B","SELL",5,98.)):
            cash -= (qty if side == "BUY" else -qty) * price + 1
            fills.append(dict(code=s,side=side,quantity=qty,price=price,fee=1.,cash_after=cash,
                              filled_at=OPEN.isoformat(),observed_at=(OPEN+ceo._MIN).isoformat()))
        a = dict(currency="USD",strategy_id="PS-ndx",initial_cash=20000.,cash=cash,nav=cash+500,
                 marks={"US.A":100.,"US.B":100.},positions={"US.A":10,"US.B":-5},distributions=[],
                 opened_at=OPEN.isoformat(),marked_at=FRI.isoformat())
        return dict(id=key,strategy_kind="ndxbots",factor_id="ndx",mode="forward_paper",state="active",
                    account=a,candidate={"id":a["strategy_id"]},journal=fills)

    def test_empty_snapshot_uses_no_sqlite_writes_or_synthetic_money(self):
        with self.assertRaises(ValueError):
            ceo.snapshot(datetime.now())
        report = ceo.snapshot(NOW)
        self.assertEqual(list(self.root.iterdir()),[])
        self.assertEqual(report["accounts"],[])
        self.assertIn("no_accounts",report["issues"])
        self.assertEqual(report["curve"],[])
        for key in ("nav","cash","capital","pnl","exposure"):
            self.assertIsNone(report[key])

    def test_no_duplicates_reserved_demo_deleted_and_replay_do_not_count(self):
        self.insert(self.signed(),claimed=True)
        self.insert(self.signed("duplicate"))
        self.insert(dict(self.signed("replay"),mode="historical_replay"))
        self.insert(dict(self.signed("DEMO-test"),demo=True))
        self.insert(dict(self.signed("deleted"),deleted_at=OPEN.isoformat()))
        self.insert(dict(id="not-open",mode=None,account=None,candidate={"id":"PS-extra"}),claimed=True)
        before = self.desk.read_bytes()
        report = ceo.snapshot(MON)
        self.assertEqual(before,self.desk.read_bytes())
        row, = report["accounts"]
        self.assertEqual(row["id"],"forward")
        self.assertEqual(row["as_of"],FRI.isoformat())
        self.assertEqual(row["positions"],{"US.A":10,"US.B":-5})
        self.assertEqual(report["nav"],19998.)
        self.assertEqual(report["pnl"],-2.)
        self.assertEqual(report["pnl_period"],"since_inception")
        self.assertEqual(report["exposure"],1500.)
        self.assertEqual(report["issues"],["no_curve"])
        self.assertFalse(report["curve"])

    def test_stale_open_position_removes_total_not_cash_or_capital(self):
        self.insert(self.signed())
        with book.connection(write=True) as db:
            book.create(db,book.NEWS,"v1",1000.,OPEN)
        report = ceo.snapshot(NOW + timedelta(minutes=4))
        self.assertIn("stale_price",report["issues"])
        self.assertEqual(report["capital"],20000.)
        self.assertEqual(report["cash"],19498.)
        self.assertIsNone(report["pnl"])
        self.assertIsNone(report["nav"])
        self.assertIsNone(report["exposure"])
        self.assertEqual(len(report["accounts"]),1)
        self.assertEqual(report["experiments"]["nav"],1000.)
        self.assertNotIn("stale_price",report["experiments"]["issues"])

    def test_missing_mark_and_inconsistent_nav_are_not_inferred(self):
        row = self.signed()
        row["account"]["marks"].pop("US.A")
        self.insert(row)
        report = ceo.snapshot(NOW)
        self.assertIn("missing_price",report["issues"])
        self.assertIsNone(report["exposure"])
        row = self.signed()
        row["account"]["nav"] += 100
        with desk._conn(True) as db:
            db.execute("UPDATE desks SET body=?,digest=?",desk._pack(row))
        report = ceo.snapshot(NOW)
        self.assertIn("ledger_invalid",report["issues"])
        self.assertIsNone(report["nav"])

    def test_non_usd_is_not_added_to_us_dollars(self):
        row = self.signed()
        row["account"]["currency"] = "HKD"
        self.insert(row)
        with book.connection(write=True) as db:
            book.create(db,book.NEWS,"v1",1000.,OPEN)
        report = ceo.snapshot(NOW)
        self.assertIn("unsupported_currency",report["issues"])
        self.assertEqual(report["currency"],"USD")
        self.assertIsNone(report["capital"])
        self.assertIsNone(report["nav"])
        self.assertEqual(report["accounts"],[])
        self.assertEqual(report["experiments"]["nav"],1000.)
        self.assertEqual([r["kind"] for r in report["experiments"]["accounts"]],["news"])

    def test_macro_verified_journal_and_common_closes_only(self):
        with patch.object(desk,"_now",return_value=OPEN):
            created = macro_paper.create("Macro")
            macro = macro_paper.start(created["id"],created["revision"],confirmed=True)
        with desk._conn(True) as db:
            ceo.macro_review._schema(db)
            for day in ("2026-12-09","2026-12-10","2026-12-11"):
                t = (ceo._close(day)+timedelta(minutes=15)).isoformat()
                data = dict(account_id=macro["id"],session=day,outcome="held",closed_at=t,nav=20000.,
                            stale_marks=[],issues=[],reconciled=True)
                db.execute("INSERT INTO macro_daily VALUES(?,?,?,?,?,?)",(macro["id"],day,"held",t,*desk._pack(data)))
        with book.connection(write=True) as db:
            b = book.create(db,"strategy:od","v2",1000.,OPEN)
            for day in ("2026-12-10","2026-12-11"):
                t = ceo._close(day) + timedelta(minutes=15)
                book.log(db,b,"day:"+day,"reconciled",t,session=day,nav=1000.,stale=[])
            book.save(db,b)
        before = self.auto.read_bytes(),self.desk.read_bytes()
        report = ceo.snapshot(NOW)
        self.assertEqual(before,(self.auto.read_bytes(),self.desk.read_bytes()))
        self.assertEqual(report["issues"],[])
        self.assertEqual(report["curve"],[dict(day=d,nav=20000.) for d in ("2026-12-09","2026-12-10","2026-12-11")])
        self.assertEqual(report["experiments"]["curve"],[dict(day=d,nav=1000.) for d in ("2026-12-10","2026-12-11")])
        self.assertEqual(report["accounts"][0]["name"],"Macro")
        with desk._conn(True) as db:
            db.execute("UPDATE macro_daily SET digest='corrupt' WHERE session='2026-12-10'")
        report = ceo.snapshot(NOW)
        self.assertIn("history_invalid",report["issues"])
        self.assertEqual(report["curve"],[])
        self.assertEqual(report["nav"],20000.)

    def test_trader_totals_ignore_enabled_disabled_and_corrupt_news_ledgers(self):
        self.insert(self.signed(),claimed=True)
        self.insert(self.signed("duplicate"))
        with patch.object(desk,"_now",return_value=OPEN):
            macro = macro_paper.create("Macro")
            macro_paper.start(macro["id"],macro["revision"],confirmed=True)
        with book.connection(write=True) as db:
            book.create(db,book.NEWS,"v1",20000.,OPEN)
            book.create(db,"strategy:a","v2",7000.,OPEN)
        for expected in ("active","disabled","invalid"):
            if expected == "disabled":
                with patch.object(book,"now",return_value=FRI):
                    book.configure_news(False)
            if expected == "invalid":
                with closing(sqlite3.connect(self.auto)) as db, db:
                    db.execute("UPDATE books SET digest='invalid' WHERE account=?",(book.NEWS,))
            before = self.auto.read_bytes(), self.desk.read_bytes()
            summary = ceo.snapshot(MON)
            self.assertEqual((self.auto.read_bytes(),self.desk.read_bytes()),before)
            self.assertCountEqual([r["kind"] for r in summary["accounts"]],["macro","ndxbots"])
            self.assertEqual(summary["capital"],40000.)
            self.assertEqual(summary["nav"],39998.)
            self.assertEqual(summary["pnl"],-2.)
            self.assertEqual(summary["exposure"],1500.)
            self.assertNotIn("ledger_invalid",summary["issues"])
            experiments = summary["experiments"]
            strategy = experiments["accounts"][-1]
            self.assertEqual(strategy["nav"],7000.)
            if expected == "disabled":
                self.assertEqual(experiments["accounts"],[strategy])
                self.assertEqual(experiments["nav"],7000.)
                continue
            news = experiments["accounts"][0]
            if expected == "invalid":
                self.assertIn("ledger_invalid",experiments["issues"])
                self.assertIsNone(experiments["nav"])
            else:
                self.assertEqual(news["state"],expected)
                self.assertEqual(news["enabled"],expected=="active")
                self.assertEqual(experiments["nav"],27000.)

    def test_retired_news_is_history_only_unless_positions_or_pending_orders_remain(self):
        with book.connection(write=True) as db:
            book.create(db,book.NEWS,"v1",20000.,OPEN)
        with patch.object(book,"now",return_value=FRI):
            book.configure_news(False)
        before = self.auto.read_bytes()
        report = ceo.snapshot(NOW)
        self.assertEqual(report["accounts"],[])
        self.assertEqual(report["experiments"]["accounts"],[])
        self.assertIsNone(report["experiments"]["capital"])
        self.assertEqual(before,self.auto.read_bytes())
        with book.connection(write=True) as db:
            news = book.read(db,book.NEWS)
            self.assertEqual(news["capital"],20000.)
            self.assertFalse(news["enabled"])
            news["pending"] = {"order": {"symbol":"AAPL"}}
            book.save(db,news)
        remaining, = ceo.snapshot(NOW)["experiments"]["accounts"]
        self.assertEqual(remaining["pending_count"],1)
        with book.connection(write=True) as db:
            news = book.read(db,book.NEWS)
            news["pending"].clear()
            book.fill(db,news,"test","MSFT",1,100.,10.,NOW,reason="test",bar=book.iso(MON))
            news["last_bar"]["MSFT"] = book.iso(MON)
            book.save(db,news)
        remaining, = ceo.snapshot(NOW)["experiments"]["accounts"]
        self.assertEqual(remaining["positions"],{"MSFT":1})

    def test_factor_book_separates_receivable_from_gross_exposure(self):
        acct = desk.book.initial_forward(10000.,strategy_id="PS-f",previous_day="2026-12-08")
        journal = []
        for day in ("2026-12-09","2026-12-10","2026-12-11"):
            bars = {s:dict(open=100.,close=102.,dividend=1.) for s in desk.book.SYMBOLS}
            decision = None if journal else dict(trade_date=day,signal_date="2026-12-08",selected=["XLE"])
            acct,entry = desk.book.apply_bar(acct,day,bars,decision,previous_day=acct["last_day"],
                                             commission_bps=0,slippage_bps=0)
            journal.append(entry)
        self.insert(dict(id="factor",factor_id="XLE",mode="forward_paper",state="paused",account=acct,
                         candidate=dict(id="PS-f"),authorized_at=OPEN.isoformat(),journal=journal))
        report = ceo.snapshot(MON)
        self.assertEqual(report["issues"],[])
        self.assertEqual(report["nav"],10400.)
        self.assertEqual(report["pnl"],400.)
        self.assertEqual(report["exposure"],10200.)
        self.assertEqual(len(report["curve"]),3)

    def test_strategy_mark_recomputed_and_full_journal_hash_checked(self):
        with book.connection(write=True) as db:
            b = book.create(db,"strategy:abc","v2",5000.,OPEN)
            book.fill(db,b,"test","MSFT",10,100.,10.,NOW,reason="test",bar=book.iso(MON))
            b["marks"]["MSFT"] = 110.
            b["last_bar"]["MSFT"] = book.iso(MON)
            book.save(db,b)
        report = ceo.snapshot(NOW)["experiments"]
        self.assertEqual(report["exposure"],1100.)
        self.assertEqual(report["pnl"],99.)
        self.assertEqual(report["accounts"][0]["as_of"],NOW.isoformat())
        with closing(sqlite3.connect(self.auto)) as db, db:
            db.execute("UPDATE journal SET body='{}' WHERE event='open'")
        report = ceo.snapshot(NOW)["experiments"]
        self.assertIn("ledger_invalid",report["issues"])
        self.assertIsNone(report["nav"])
