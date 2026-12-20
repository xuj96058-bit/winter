"""Dashboard samples use their own temp directory and never write production accounts."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from copy import deepcopy
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from threading import Barrier
from unittest import TestCase
from unittest.mock import patch

from winter_agents import ceo_accounts as accounts, ceo_history as history, macro_paper


START = datetime(2026,12,14,15,59,tzinfo=timezone.utc)
MINUTE = timedelta(minutes=1)


class PortfolioObservations(TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(history,"storage_root",return_value=self.root))
        self.enterContext(patch.object(accounts.desk,"_db",return_value=self.root/"desks.sqlite3"))
        self.enterContext(patch.object(accounts.book,"path",return_value=self.root/"paper.sqlite3"))
        self.opened = START - timedelta(days=3)
        factor = accounts.desk.book.initial_forward(10000.,strategy_id="PS-test",previous_day="2026-12-10")
        record = dict(id="factor",factor_id="XLE",mode="forward_paper",state="active",account=factor,
                      candidate=dict(id="PS-test"),authorized_at=self.opened.isoformat(),journal=[])
        with accounts.desk._conn(True) as db:
            db.execute("INSERT INTO desks VALUES(?,?,?,?)",("factor",None,*accounts.desk._pack(record)))
        with patch.object(accounts.desk,"_now",return_value=self.opened):
            macro = macro_paper.create("Macro")
            macro_paper.start(macro["id"],macro["revision"],confirmed=True)
        with accounts.book.connection(write=True) as db:
            accounts.book.create(db,accounts.book.NEWS,"v",20000.,self.opened)
            accounts.book.create(db,"strategy:a","v",10000.,self.opened)
        self.source = accounts.book.path().read_bytes()

    def sample(self, at, pnl=0.):
        result = accounts.snapshot(at)
        row = result["accounts"][0]
        for obj in (row,result):
            for field in ("nav","pnl","cash"):
                obj[field] += pnl
        return result

    def test_midnight_and_latest_only_without_modifying_business_books(self):
        self.assertFalse(history._path().exists())
        first = history.observe(self.sample(START),START)
        self.assertEqual(first,[dict(day="2026-12-14",nav=30000.)])
        t = START+MINUTE
        second = history.observe(self.sample(t,30.),t)
        self.assertEqual(second, first+[dict(day="2026-12-15",nav=30030.)])
        recent = t+MINUTE
        self.assertEqual(history.observe(self.sample(recent,-5.),recent),
                         first+[dict(day="2026-12-15",nav=29995.)])
        # Delayed prior-day callbacks cannot overwrite a newer observation.
        history.observe(self.sample(START+timedelta(seconds=10),77.),START+timedelta(seconds=10))
        history.observe(self.sample(t,999.),t)
        self.assertEqual(history.observe(self.sample(recent,111.),recent),
                         first+[dict(day="2026-12-15",nav=29995.)])
        self.assertEqual(self.source,accounts.book.path().read_bytes())

    def test_membership_id_opening_and_capital_partition_history_but_order_does_not(self):
        history.observe(self.sample(START),START)
        tomorrow = START+MINUTE
        other = self.sample(tomorrow)
        other["accounts"].reverse()
        self.assertEqual(len(history.observe(other,tomorrow)),2)
        for key, value in (("id","new"),("opened_at",(self.opened-MINUTE).isoformat()),("capital",21000.)):
            data = self.sample(tomorrow)
            row = data["accounts"][0]
            if key == "capital":
                diff = value-row[key]
                data[key] += diff
                row["pnl"] -= diff
                data["pnl"] -= diff
            row[key] = value
            self.assertEqual(history.observe(data,tomorrow),[dict(day="2026-12-15",nav=30000.)])
        self.assertEqual(len(history.observe(other,tomorrow)),2)

    def test_invalid_or_stale_inputs_never_create_the_database(self):
        valid = self.sample(START)
        self.assertEqual(history.observe(valid["experiments"],START),[])
        for field,value in (("issues",["ledger_invalid"]),("issues",["unsupported_currency"]),
                            ("issues",["missing_price"]),("issues",["stale_price"]),
                            ("currency","HKD"),("accounts",[]),("nav",None),("nav",float("nan")),
                            ("capital",0.),("pnl",500.),("cash",0.),("exposure",30.)):
            data = dict(valid,**{field:value})
            self.assertEqual(history.observe(data,START),[])
        for key,value in (("id","factor"),("kind","news"),("currency","HKD"),("issues",["monitor_error"]),
                          ("as_of",None),("nav",float("inf")),("exposure",-1.)):
            data = deepcopy(valid)
            data["accounts"][0][key]=value
            self.assertEqual(history.observe(data,START),[])
        for now in (START-MINUTE,START+MINUTE,START+2*MINUTE,START.replace(tzinfo=None)):
            self.assertEqual(history.observe(valid,now),[])
        self.assertFalse(history._path().exists())

    def test_concurrent_dashboard_tabs_keep_latest_time_not_last_writer(self):
        barrier = Barrier(6)
        def tab(i):
            t = START + timedelta(seconds=i)
            data = self.sample(t,10.*i)
            barrier.wait(timeout=8)
            return history.observe(data,t)
        with ThreadPoolExecutor(max_workers=6) as pool:
            results = list(pool.map(tab,range(6)))
        self.assertEqual(results[-1],[dict(day="2026-12-14",nav=30050.)])
        with closing(sqlite3.connect(history._path())) as db:
            self.assertEqual(db.execute("SELECT day,nav FROM observations").fetchall(),[("2026-12-14",30050.)])

    def test_corrupt_files_or_unwritable_directory_do_not_pollute_history(self):
        valid = self.sample(START)
        with patch.object(history,"_path",return_value=self.root/"paper.sqlite3"/"blocked"):
            self.assertEqual(history.observe(valid,START),[])
        history.observe(valid,START)
        with closing(sqlite3.connect(history._path())) as db, db:
            db.execute("UPDATE observations SET nav=1.")
        later = START + MINUTE
        self.assertEqual(history.observe(self.sample(later),later),[])
        with closing(sqlite3.connect(history._path())) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM observations").fetchone()[0],1)
        self.assertEqual(self.source,accounts.book.path().read_bytes())
