"""Local timestamps and synthetic receipts only. No production data or internet."""
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
import csv
from datetime import datetime,timedelta,timezone
from io import StringIO
import math
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from winter_agents import evidence_forward as f
from winter_agents import evidence_forward_cost as c
from winter_agents import evidence_quotes as quotes
from winter_agents import evidence_forward_tca as tca


def quote(**kwargs):
    return dict(dict(split=1.,open=100.,prev=100.,close=101.,dividend=0.,volume=1000000.,
                     halted=False,spread_bps=8.,open_volume=100000.,locate=1000.,borrow_bps=100.,
                     sigma=.02,adv=1000000.),**kwargs)


def encode(rows):
    out=StringIO(newline="")
    writer=csv.DictWriter(out,fieldnames=tuple(rows[0]))
    writer.writeheader()
    writer.writerows(rows)
    return out.getvalue().encode("utf-8-sig")


def receipt(root,key,stamp,**overrides):
    rows=list(csv.DictReader(StringIO(f.template(root,key).decode("utf-8-sig"))))
    for i,r in enumerate(rows):
        s=r["symbol"]
        op=20. if s=="^VIX" else 100.+math.cos(i/40.)+i*.001
        r.update(open=op,close=op+.03,volume=0 if s=="^VIX" else 1000000,
                 source="test",captured_utc=stamp.isoformat(),**overrides)
    return rows


class Cost(unittest.TestCase):
    def test_decomposition_audit_and_accounting(self):
        prior=c.initial(20000)
        update=c.advance(prior,{"X":.5},{"X":quote()},c.DEFAULT)
        self.assertEqual(update["legs"]["X"]["filled"],100.)
        self.assertAlmostEqual(update["pnl"],100.-sum(update["fees"].values()))
        self.assertEqual(update["fees"]["tax"],0.)
        self.assertAlmostEqual(update["fees"]["impact"],1.)
        self.assertEqual(update["book"]["qty"],{"X":100.})
        after=c.advance(update["book"],{},{"X":quote(split=2,prev=50.5,open=51.,close=52.,dividend=.1)},
                        dict(c.DEFAULT,sell_tax_bps=2))
        self.assertEqual(after["legs"]["X"]["filled"],-200.)
        self.assertAlmostEqual(after["pnl"],120-sum(after["fees"].values()))
        self.assertAlmostEqual(after["fees"]["tax"],2.04)
        self.assertLess(after["audit_error"],1e-8)
        self.assertFalse(after["book"]["qty"])
        with self.assertRaises(ValueError):
            c.advance(update["book"],{},{"X":quote()},c.DEFAULT)

    def test_halt_capacity_opportunity_and_no_lookahead(self):
        def buy(**kw):
            return c.advance(c.initial(20000),{"X":.5},{"X":quote(**kw)},c.DEFAULT)
        thin=buy(open_volume=200.)
        self.assertEqual(thin["legs"]["X"]["filled"],10.)
        self.assertEqual(thin["opportunity"],90.)
        self.assertAlmostEqual(thin["pnl"],10.-sum(thin["fees"].values()))
        self.assertEqual(thin["fees"],buy(open_volume=200.,close=5.,volume=500.)["fees"])
        self.assertEqual(buy(halted=True)["traded"],0.)
        self.assertEqual(buy(adv=500.)["traded"],500.)
        self.assertTrue(buy(spread_bps=None)["legs"]["X"]["estimated_spread"])
        self.assertLess(buy(adv=500.)["fees"]["commission"],buy()["fees"]["commission"])

    def test_locate_and_borrow(self):
        def short(**kw):
            return c.advance(c.initial(20000),{"X":-.5},{"X":quote(**kw)},c.DEFAULT)
        for data in (dict(borrow_bps=None),dict(locate=None),dict(locate=0)):
            self.assertEqual(short(**data)["legs"]["X"]["filled"],0.)
        initial=short(locate=10)
        self.assertEqual(initial["legs"]["X"]["filled"],-10.)
        hold=c.advance(initial["book"],None,{"X":quote(prev=101.,borrow_bps=None)},c.DEFAULT)
        self.assertTrue(hold["legs"]["X"]["fallback_borrow"])
        self.assertAlmostEqual(hold["fees"]["borrow"],1010*.05/252)

    def test_impact_and_stress(self):
        def run(scale=1.,scenario="base"):
            return c.advance(c.initial(scale*20000),{"X":.5},{"X":quote()},c.DEFAULT,scenario)
        self.assertAlmostEqual(run(4.)["fees"]["impact"],8*run()["fees"]["impact"])
        self.assertAlmostEqual(run(1,"double")["fees"]["impact"],2*run()["fees"]["impact"])
        self.assertGreater(run(1,"thin")["fees"]["impact"],run()["fees"]["impact"])
        self.assertRaises(ValueError,c.settings,{"impact_k":float("nan")})
        self.assertRaises(ValueError,c.settings,{"borrow_bps":1})
        self.assertRaises(ValueError,c.advance,c.initial(20000),{"X":1.5},{"X":quote()},c.DEFAULT)

    def test_metrics(self):
        series=[c.advance(c.initial(20000),{"X":.5},{"X":quote(close=100.+math.sin(i/2))},c.DEFAULT)
                for i in range(70)]
        bench=[c.advance(c.initial(20000),{"X":.4},{"X":quote(close=101.+math.cos(i/2))},c.DEFAULT)
               for i in range(70)]
        out=c.compare(series,bench)
        self.assertLess(out["excess_pp"],0.)
        self.assertLess(out["interval_95_pp"][0],out["interval_95_pp"][1])
        self.assertEqual(out["traded_days"],70)
        self.assertIsNone(out["best_two_share_positive_pct"])
        self.assertIsNone(c.compare(series[:30],bench[:30])["interval_95_pp"])


class Observation(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root=Path(temp.name)
        self.now=datetime(2026,11,25,22,tzinfo=timezone.utc)
        clk=patch.object(f,"_now",side_effect=lambda:self.now)
        clk.start()
        self.addCleanup(clk.stop)

    def first(self,kind="vrp",symbols=()):
        self.key=f.register(self.root,kind,symbols=symbols)
        self.plan=f.report(self.root,self.key)["plan"]
        self.days=self.plan["days"]
        self.now=f._at(self.days[0],18)
        return receipt(self.root,self.key,self.now)

    def send(self,rows):
        return f.submit(self.root,self.key,encode(rows))

    def next_rows(self,i):
        self.now=f._at(self.days[i],18)
        return receipt(self.root,self.key,self.now)

    def read(self):
        return f.report(self.root,self.key,include_events=True)

    def test_registration_freeze_and_real_calendar(self):
        self.assertEqual(f.plans(self.root),[])
        self.assertFalse(f.location(self.root).exists())
        rows=self.first()
        self.assertEqual(self.days[:2],["2026-11-27","2026-11-30"])
        self.assertEqual(len(self.days),64)
        self.assertEqual(len(rows),301*3)
        with self.assertRaisesRegex(ValueError,"重疊"):
            f.register(self.root,"vrp")
        with patch.object(f,"_version",return_value="changed"):
            with self.assertRaisesRegex(ValueError,"凍結"):
                self.send(rows)
        with self.assertRaises(ValueError):
            f.register(self.root,"external",symbols=["../x"])
        self.assertFalse(self.read()["execution_authorized"])

    def test_next_open_delayed_stress_and_book_reconciliation(self):
        first=self.send(self.first())
        self.assertEqual(first["status"],"sealed")
        self.assertEqual(self.read()["metrics"],{})
        rows=self.next_rows(1)
        self.send(rows)
        report=self.read()
        self.assertEqual(report["settled"],1)
        self.assertEqual(report["metrics"]["QQQ"]["base"]["traded_days"],1)
        self.assertEqual(report["metrics"]["QQQ"]["delay"]["traded_days"],0)
        self.assertEqual(report["events"][1]["settled"]["QQQ"]["base"]["decision_day"],self.days[0])
        self.assertEqual(report["events"][1]["previous_hash"],first["head"])
        with self.assertRaisesRegex(ValueError,"雜湊"):
            f.report(self.root,self.key,expected_head=first["head"])
        self.send(self.next_rows(2))
        report=self.read()
        self.assertEqual(report["metrics"]["QQQ"]["delay"]["traded_days"],1)
        self.assertLess(report["metrics"]["QQQ"]["base"]["max_audit_error"],1e-7)
        self.assertFalse(report["profitability_proven"])

    def test_missed_signal_no_backfill(self):
        self.send(self.first())
        rows=self.next_rows(1)
        self.now=f._at(self.days[2],9)
        self.assertEqual(self.read()["overdue"],1)
        missed=self.send(rows)
        self.assertEqual(missed["status"],"missed")
        self.assertFalse(self.read()["events"][-1]["targets"])
        self.assertEqual(self.read()["missed"],1)
        self.send(self.next_rows(2))
        r=self.read()
        self.assertEqual(r["metrics"]["strategy"]["base"]["missing_decisions"],1)
        self.assertEqual(r["events"][-1]["settled"]["strategy"]["base"]["traded"],0.)
        self.assertTrue(f.verify(self.root,self.key)["verified"])

    def test_verify_every_scenario_with_unordered_input(self):
        self.send(list(reversed(self.first("rotation"))))
        self.send(list(reversed(self.next_rows(1))))
        self.send(self.next_rows(2))
        digest=self.read()["head"]
        receipt=f.verify(self.root,self.key,expected_head=digest)
        self.assertEqual(receipt["events"],3)
        self.assertEqual(receipt["books"],36)
        with patch.object(f,"_settle",return_value={}):
            with self.assertRaisesRegex(ValueError,"成交或持倉"):
                f.verify(self.root,self.key)
        self.assertEqual(self.read()["head"],digest)

    def test_missing_first_day_preserves_preregistered_passive_control(self):
        rows=self.first()
        self.now=f._at(self.days[1],9)
        self.assertEqual(self.send(rows)["status"],"missed")
        self.send(self.next_rows(1))
        r=self.read()
        self.assertEqual(r["metrics"]["strategy"]["base"]["traded_days"],0)
        self.assertEqual(r["metrics"]["QQQ"]["base"]["traded_days"],1)
        self.assertEqual(r["metrics"]["QQQ"]["base"]["missing_decisions"],0)

    def test_full_synthetic_window_no_promotion_or_reopen(self):
        self.send(self.first())
        for i in range(1,64):
            self.send(self.next_rows(i))
        out=self.read()
        self.assertEqual(out["status"],"complete")
        self.assertEqual(out["settled"],63)
        self.assertEqual(out["events"][-1]["status"],"final_mark")
        self.assertFalse(out["events"][-1]["targets"])
        self.assertEqual(out["metrics"]["strategy"]["base"]["sessions"],63)
        self.assertFalse(out["promotion_authorized"])
        self.assertEqual(out["missed"],0)
        self.assertEqual(f.verify(self.root,self.key)["books"],63*3*6)
        with self.assertRaises(ValueError):
            f.template(self.root,self.key)
        self.assertFalse(f.ingest_inbox(self.root)["processed"])

    def test_reject_invalid_files_atomically(self):
        rows=self.first()
        for bad in (rows[:-1],rows+[rows[0]], [dict(rows[0],date=self.days[-1]),*rows[1:]],
                    [dict(rows[0],open="nan"),*rows[1:]], [dict(rows[0],halted="y"),*rows[1:]],
                    [dict(rows[0],captured_utc="2099-01-01T00:00:00Z"),*rows[1:]]):
            with self.assertRaises(ValueError):
                self.send(bad)
        self.assertFalse(self.read()["events"])
        self.now=f._at(self.days[0],17)-timedelta(seconds=1)
        with self.assertRaisesRegex(ValueError,"17:00"):
            self.send(rows)
        self.now=f._at(self.days[0],18)
        self.send(rows)
        with self.assertRaises(ValueError):
            self.send(rows)

    def test_external_control_aligned(self):
        rows=self.first("external",["AAPL"])
        rows[-1]["v04"]=.1
        with self.assertRaisesRegex(ValueError,"全留空"):
            self.send(rows)
        for r in rows[-3:]:
            r.update(native=.8 if r["symbol"]=="AAPL" else 0,v04=.2,news=0.)
        self.send(rows)
        self.assertEqual(self.read()["events"][0]["targets"]["half"]["AAPL"],.4)
        self.send(self.next_rows(1))
        results=self.read()["metrics"]
        self.assertEqual(results["full"]["base"]["missing_decisions"],1)
        self.assertEqual(results["news"]["base"]["missing_decisions"],0)
        self.assertAlmostEqual(results["native"]["base"]["turnover"],.8)
        self.assertAlmostEqual(results["half"]["base"]["turnover"],.4)
        self.assertIsNone(self.read()["contrasts"]["full"]["net_change_pp"])
        self.assertTrue(self.read()["contrasts"]["v04"]["complete"])
        self.assertEqual(f.verify(self.root,self.key)["books"],7*6)

    def test_inbox_idempotence(self):
        rows=self.first()
        folder=f.location(self.root)/"inbox"/self.key
        folder.mkdir(parents=True)
        path=folder/(self.days[0]+".csv")
        path.write_bytes(b"bad")
        result=f.ingest_inbox(self.root)
        self.assertTrue(result["errors"])
        path.write_bytes(encode(rows))
        self.assertEqual(f.ingest_inbox(self.root)["processed"],1)
        self.assertEqual(f.ingest_inbox(self.root)["processed"],0)
        self.assertEqual(self.read()["next_day"],self.days[1])

    def test_duplicate_race_and_journal_tamper(self):
        rows=self.first()
        def call():
            try:
                return bool(self.send(rows))
            except ValueError:
                return False
        with ThreadPoolExecutor(max_workers=2) as pool:
            self.assertEqual(sum(pool.map(lambda _:call(),range(2))),1)
        with closing(sqlite3.connect(f.location(self.root)/"ledger.sqlite3")) as db, db:
            db.execute("DELETE FROM events WHERE n=1")
        with self.assertRaises(ValueError):
            self.read()

    def test_all_builtin_signals(self):
        for kind in f.committee.RULES:
            self.now=datetime(2026,11,25,22,tzinfo=timezone.utc)
            with self.subTest(kind=kind):
                self.send(self.first(kind))
                weights=self.read()["events"][0]["targets"]["strategy"]
                self.assertNotIn("^VIX",weights)
                self.assertLessEqual(sum(map(abs,weights.values())),1.000001)
                self.send(self.next_rows(1))
                self.assertIn("strategy",self.read()["metrics"])

    def test_quote_template_to_daily_entries_without_network(self):
        self.first("rotation")
        def market(symbol,days):
            self.assertIn(symbol,quotes.SYMBOLS)
            return {d:dict(open=100.,close=101.,volume=1e6,split=1.,dividend=0.) for d in days}

        def simulated_collect():
            fill=quotes.fill
            with patch.object(quotes,"datetime") as clock,patch.object(
                    quotes,"fill",side_effect=lambda raw:fill(raw,fetch=market)):
                clock.now.return_value=self.now
                return quotes.collect_ready(self.root)
        self.assertEqual(simulated_collect()["processed"],1)
        self.assertEqual(simulated_collect()["processed"],0)
        self.now=f._at(self.days[1],18)
        self.assertEqual(simulated_collect()["processed"],1)
        out=self.read()
        self.assertEqual(out["settled"],1)
        self.assertEqual(out["metrics"]["QQQ"]["base"]["proxy_fills"],1)
        self.assertFalse(out["plan"]["source_verified"])

    def test_reported_cost_bias_vs_open_does_not_change_plan(self):
        self.send(self.first())
        self.send(self.next_rows(1))
        out=self.read()
        rows=list(csv.DictReader(StringIO(tca.template(out,"QQQ").decode("utf-8-sig"))))
        mark=out["events"][1]["settled"]["QQQ"]["base"]["legs"]["QQQ"]["opening_price"]
        self.assertEqual(len(rows),1)
        rows[0].update(shares=100,vwap=mark+.05,commission=1,tax=0)
        r=tca.reconcile(out,"QQQ",encode(rows))
        self.assertAlmostEqual(r["summary"]["observed_bps"],6*10000/(mark*100))
        self.assertEqual(r["matched"],1)
        self.assertIsNone(r["calibration"])
        for bad in (rows+rows,[dict(rows[0],side="sell")],[dict(rows[0],shares=1e10)]):
            with self.assertRaises(ValueError):
                tca.reconcile(out,"QQQ",encode(bad))
        self.assertEqual(out["head"],self.read()["head"])

    def test_reported_cost_offset_uses_earlier_sessions_only(self):
        self.send(self.first())
        self.send(self.next_rows(1))
        out=self.read()
        first=out["events"][1]
        out["events"]=out["events"][:1]+[dict(first,day=d) for d in self.days[1:31]]
        rows=list(csv.DictReader(StringIO(tca.template(out,"QQQ").decode("utf-8-sig"))))
        mark=first["settled"]["QQQ"]["base"]["legs"]["QQQ"]["opening_price"]
        for row in rows:
            row.update(shares=100,vwap=mark+.05,commission=1,tax=0)
        a=tca.reconcile(out,"QQQ",encode(rows))["calibration"]
        rows[-1]["vwap"]=mark+1.
        b=tca.reconcile(out,"QQQ",encode(rows))["calibration"]
        self.assertEqual(a["fitted_bias_bps"],b["fitted_bias_bps"])
        self.assertLess(a["offset_test"]["mae_bps"],b["offset_test"]["mae_bps"])
        self.assertLess(a["train_through"],a["test_from"])

    def test_chart_actions_open_close_and_volume_units(self):
        days=["2026-05-11","2026-05-12"]
        stamps=[int(f._at(d,10).timestamp()) for d in days]
        quote_data=dict(open=[50.,51.],high=[52.,53.],low=[48.,49.],close=[51.,50.],volume=[20000,30000])
        rec=dict(meta=dict(symbol="SPY",currency="USD",dataGranularity="1d"),
                 timestamp=stamps,indicators={"quote":[quote_data]},
                 events={"splits":{"two":{"date":stamps[1],"numerator":2,"denominator":1}},
                         "dividends":{"one":{"date":stamps[0],"amount":.3}}})
        response={"chart":{"result":[rec],"error":None}}
        data=quotes.parse_chart(response,"SPY",set(days))
        self.assertEqual(data[days[0]]["open"],100.)
        self.assertEqual(data[days[0]]["close"],102.)
        self.assertEqual(data[days[0]]["dividend"],.6)
        self.assertEqual(data[days[0]]["volume"],10000.)
        self.assertEqual(data[days[1]]["split"],2.)
        self.assertEqual(data[days[1]]["open"],51.)
        self.assertEqual(data[days[1]]["volume"],30000.)
        with self.assertRaises(ValueError):
            quotes.parse_chart(response,"QQQ",set(days))

    def test_streamlit_initial_and_settled_view(self):
        from streamlit.testing.v1 import AppTest
        source=("from winter_agents.evidence_forward_ui import render\n"
                "from pathlib import Path\nimport streamlit as st\n"
                f"render(st,Path({str(self.root)!r}))")
        app=AppTest.from_string(source,default_timeout=30).run()
        self.assertFalse(app.exception)
        self.assertFalse(app.error)
        self.assertFalse(f.plans(self.root))
        self.send(self.first())
        self.send(self.next_rows(1))
        app.run()
        self.assertFalse(app.exception)
        self.assertFalse(app.error)
        self.assertGreaterEqual(len(app.dataframe),2)
