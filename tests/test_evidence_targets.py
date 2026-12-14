"""No network, real accounts, paid providers or model inference in this suite."""
from __future__ import annotations

from contextlib import nullcontext
from datetime import datetime,timezone,timedelta
from dataclasses import replace
import json
import socket
from pathlib import Path
import tempfile
from hashlib import sha256
import unittest
from unittest.mock import patch,Mock
import numpy as np
import pandas as pd
import runtime
runtime.configure(preserve_test_env=True)
from winter_agents import evidence_targets as linked, evidence_forward as f
from winter_agents import news_model_context as context, vibe_local_model as model
from winter_agents import news_signal_channels
from early_winter_news.feeds import Source,parse_feed


def daily(symbol,days):
    return {d:dict(open=100.,close=100.,low=99.,high=101.,split=1.,volume=2000000.,dividend=0.)
            for d in days}


def signal(root,day,refresh):
    return dict(day=day,selection={"AAPL":1},prices={"AAPL":100.},blocked=[],gross=.8,
                market=dict(benchmark_close=100.,benchmark_ma60=99.,benchmark_vol20=.1,benchmark_drawdown63=0.),
                review=[1,4],capture="fixture",panel_sha256="0"*64)


def choose(request,instruction,fields):
    tools={"News":"refresh_public_news","A1":"analyze_asof_evidence","A3":"run_news_strategy",
           "Risk":"size_news_and_set_stop","Execution":"save_proposal_only"}
    return dict(status="completed",choices={"tool":tools[request[0]["department"]]})


def route(evidence):
    return dict(status="completed",labels=[dict(evidence_id=e["id"],route="verify_increase") for e in evidence])


class Controls(unittest.TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.now=datetime(2026,11,2,21,tzinfo=timezone.utc)
        self.enterContext(patch.object(f,"_now",side_effect=lambda:self.now))
        # Windows' asyncio socketpair for Streamlit testing needs its own loopback.
        original=socket.socket.connect
        def loopback_only(sock,addr):
            if addr[0] not in ("127.0.0.1","::1"):
                raise AssertionError("external action")
            return original(sock,addr)
        self.enterContext(patch.object(socket.socket,"connect",loopback_only))
        for target in ("requests.sessions.Session.request","winter_agents.paid_calls.attempt_hooks",
                       "winter_agents.department_paper.PaperExecution.submit","winter_agents.vibe_local_model._complete_prompt"):
            forbidden=Mock(side_effect=AssertionError("external action"))
            self.addCleanup(forbidden.assert_not_called)
            self.enterContext(patch(target,forbidden))
        self.mock_scan=self.enterContext(patch.object(linked.quant,"scan",side_effect=signal))
        self.mock_quote=self.enterContext(patch.object(linked,"_chart",side_effect=daily))
        self.enterContext(patch.object(context,"inference_slot",side_effect=lambda x:nullcontext(True)))
        self.enterContext(patch.object(model,"status",return_value={"available":True}))
        self.enterContext(patch.object(model,"choose_fields",side_effect=choose))
        self.enterContext(patch.object(model,"route",side_effect=route))
        self.enterContext(patch.object(model,"_constrained",return_value=dict(
            capacity_pct="25",stop_atr_multiple="1.0",main_reason="direct_evidence")))
        self.key=linked.register(self.root)
        self.days=f.plans(self.root)[0]["plan"]["days"]

    def _feed(self):
        source=Source("apple","Apple Newsroom","https://www.apple.com/newsroom/rss-feed.rss","company","us")
        stamp=(self.now-timedelta(minutes=25)).isoformat()
        title="Apple Reports Fourth Quarter Results"
        body=("Apple today announced financial results for its fiscal 2026 fourth quarter ended September 26. "
              "The Company posted quarterly revenue of $114 billion, up 12 percent from the year-ago quarter.")
        xml=f"""<feed xmlns="http://www.w3.org/2005/Atom"><title>Apple Newsroom</title>
          <entry><title>{title}</title><link href="https://www.apple.com/newsroom/2026/11/apple-reports-fourth-quarter-results/"/>
          <published>{stamp}</published><updated>{stamp}</updated><summary>{body}</summary></entry></feed>"""
        path=self.root/"engine/modules/news/data/news.sqlite3"
        with patch("early_winter_news.news_store._now",return_value=self.now.isoformat()):
            result=news_signal_channels.refresh(path=path,now=self.now,sources=[source],
                        fetch=lambda *a:([x.to_dict() for x in parse_feed(source,xml.encode())],{}))
        self.assertEqual(result["added"],1,result)

    def read(self):
        return linked.report(self.root,self.key,include_events=True)

    def run_first(self):
        self.now=f._at(self.days[0],18)
        self._feed()
        batch=linked.news.read_events(self.root,self.days[0],self.now)
        self.assertEqual(len(batch[0]),1)
        return linked.collect_ready(self.root,refresh=True)

    def test_daily_raw_evidence_to_model_and_all_book_groups(self):
        res=self.run_first()
        self.assertEqual(res["processed"],1,res)
        e=self.read()["events"][0]
        self.assertEqual(e["targets"]["native"],{"AAPL":.8})
        self.assertEqual(e["targets"]["half"],{"AAPL":.4})
        self.assertEqual(e["targets"]["v04"],{"AAPL":.4})
        self.assertGreater(e["targets"]["news"]["AAPL"],0)
        self.assertGreater(e["targets"]["full"]["AAPL"],0)
        self.assertEqual(set(e["sources"]["full"]["routes"]),{"News","A1","A3","Risk","Execution"})
        self.assertFalse((self.root/"data/commander").exists())
        self.assertEqual(linked.collect_ready(self.root,refresh=True)["processed"],0)
        self.now=f._at(self.days[2],8)+timedelta(minutes=45)
        res=linked.collect_ready(self.root,refresh=True)
        self.assertEqual(res["processed"],1,res)
        out=self.read()
        self.assertEqual(out["events"][-1]["reasons"]["news"],"missing_external")
        for group in linked.GROUPS:
            self.assertGreater(out["metrics"][group]["base"]["traded_days"],0)
        self.assertEqual(linked.verify(self.root,self.key,expected_head=out["head"])["books"],42)
        self.assertEqual(set(out["contrasts"]),{"half","v04","full"})

    def test_stale_panel_and_absent_news_are_never_zero_weight(self):
        self.now=f._at(self.days[0],18)
        self.mock_scan.side_effect=ValueError("stale_universe_or_prices")
        res=linked.collect_ready(self.root,refresh=True)
        self.assertEqual(res["waiting"],1,res)
        self.assertFalse(self.read()["events"])
        self.now=f._at(self.days[1],9)
        self.assertEqual(linked.collect_ready(self.root,refresh=True)["missed"],1)
        self.assertEqual(self.read()["events"][0]["targets"],{})
        self.mock_scan.assert_called_once()

    def test_partial_local_unavailable_never_becomes_full(self):
        with patch.object(model,"choose_fields",return_value={"status":"failed"}):
            result=self.run_first()
            self.assertTrue(result["waiting"],result)
            self.now=f._at(self.days[1],8)+timedelta(minutes=35)
            result=linked.collect_ready(self.root,refresh=True)
            self.assertEqual(result["processed"],1,result)
        e=self.read()["events"][-1]
        self.assertIsNone(e["targets"]["full"])
        self.assertEqual(e["reasons"]["full"],"missing_external")
        self.assertTrue(e["targets"]["news"])
        self.mock_scan.assert_called_once()

    def test_weekend_signal_cannot_cross_expiry(self):
        friday=next(d for d in self.days if datetime.fromisoformat(d).weekday()==4)
        self.now=f._at(friday,18)
        self._feed()
        with self.assertRaisesRegex(ValueError,"news_wait_for_valid_open"):
            linked.news.read_events(self.root,friday,self.now)
        monday_open=f._at(f.CAL[f.CAL.index(friday)+1],9)+timedelta(minutes=30)
        at=monday_open-timedelta(hours=1)
        events,receipt=linked.news.read_events(self.root,friday,at)
        self.assertGreater(datetime.fromisoformat(events[0]["intent_expiry"]),monday_open)
        self.assertEqual(receipt["opening"],monday_open.isoformat())

    def test_share_hold_is_not_an_overnight_rebalance(self):
        item=signal(self.root,self.days[1],False)
        books={g:f.costs.initial(20000) for g in linked.GROUPS}
        books["native"]["qty"]={"AAPL":10.}
        item["gross"]=1.
        result,record=linked.quant.targets({},[],item,books,{"AAPL":dict(close=100.,split=1.)})
        self.assertIsNone(result["native"])
        self.assertTrue(record["states"]["native"]["hold_shares"])

    def test_streamlit_linked_registration_default_and_settled_report(self):
        from streamlit.testing.v1 import AppTest
        def app(path):
            code=("from pathlib import Path\nimport streamlit as st\n"
                  "from winter_agents.evidence_forward_ui import render\n"
                  f"render(st,Path({str(path)!r}))")
            return AppTest.from_string(code,default_timeout=24).run()
        other=self.root/"ui"
        from winter_agents import evidence_ops as ops
        with patch.object(ops,"enable",wraps=ops.enable) as enable:
            at=app(other)
            self.assertFalse(at.exception)
            self.assertTrue(at.checkbox(key="evf_linked_enable").value)
            next(b for b in at.button if "鎖定並登記" in b.label).click().run()
            self.assertFalse(at.exception)
            enable.assert_called_once_with(other,["targets","public_news"])
            self.assertEqual({x["name"] for x in ops.snapshot(other)["jobs"] if x["enabled"]},
                             {"targets","public_news"})
            self.assertEqual(f.plans(other)[0]["plan"]["kind"],"linked")
        self.assertTrue(self.run_first()["processed"])
        self.now=f._at(self.days[2],8)+timedelta(minutes=45)
        self.assertTrue(linked.collect_ready(self.root,refresh=True)["processed"])
        at=app(self.root)
        self.assertFalse(at.exception)
        self.assertFalse(at.error)
        at.button(key="evf_verify").click().run()
        self.assertFalse(at.exception)
        self.assertFalse(at.error)
        self.assertTrue(any("42" in x.value for x in at.success))

    def test_frozen_by_registration_and_separate_from_manual_receipts(self):
        self.assertEqual(linked.ingest_inbox(self.root)["waiting"],0)
        with self.assertRaises(ValueError):
            linked.register(self.root)
        self.assertFalse(linked.collect_ready(self.root)["processed"])
        self.now=f._at(self.days[0],18)
        self.assertEqual(linked.collect_ready(self.root,refresh=False)["failed"],1)
        self.mock_quote.assert_not_called()
        with patch.object(linked,"_version",return_value="different"):
            self.assertIn("frozen_version_changed",linked.collect_ready(self.root,refresh=True)["reasons"])
        self.assertFalse(self.read()["events"])

    def test_h006_emergency_and_holdings(self):
        item=signal(self.root,self.days[0],False)
        item["market"]["benchmark_drawdown63"]=-.15
        books={g:f.costs.initial(20000) for g in linked.GROUPS}
        result,record=linked.quant.targets({},[],item,books,{})
        self.assertEqual(result["v04"],{})
        self.assertEqual(result["native"],{"AAPL":.8})
        self.assertEqual(record["policy"]["multiplier"],0.)


class NativeScan(unittest.TestCase):
    def test_real_ndxbots_scorer_and_h006_with_disposable_parquet(self):
        root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch("requests.sessions.Session.request",side_effect=AssertionError("network")))
        self.enterContext(patch("socket.socket.connect",side_effect=AssertionError("network")))
        day="2026-11-03"
        now=f._at(day,18)
        self.enterContext(patch.object(f,"_now",return_value=now))
        k=f.CAL.index(day)
        days=pd.to_datetime(f.CAL[k-351:k+1])
        names=["AAPL",*["T"+str(i) for i in range(499)]]
        member=names[:100]
        codes=["US."+s for s in [*names,"QQQ"]]
        rng=np.random.default_rng(147)
        shape=(len(days),len(codes))
        changes=rng.normal(.0003,.024,shape)
        changes[:,-1]=rng.normal(.0001,.01,len(days))
        price=(100*np.exp(np.cumsum(changes,axis=0))).ravel()
        volume=rng.integers(50000,2000000,price.shape)
        panel=pd.DataFrame(dict(date=np.repeat(days,len(codes)),code=np.tile(codes,len(days)),
                                open=price,high=price*1.01,low=price*.99,close=price,raw_close=price,
                                volume=volume,turnover=price*volume))
        base=root/"data/ndxbots_market"
        capture="20261103T230000000000Z-a0b1c2d3"
        dest=base/capture
        dest.mkdir(parents=True)
        panel.to_parquet(dest/"daily.parquet",index=False)
        manifest=dict(as_of=day,fetched_at=now.isoformat(),membership_observed_at=now.isoformat(),
            benchmark="QQQ",missing_symbols=[],members=[dict(symbol=s,indices=["sp500","nasdaq100"] if
            s in member else ["sp500"]) for s in names],symbols=names,sources=["offline-fixture"],
            capture=capture,panel_sha256=sha256((dest/"daily.parquet").read_bytes()).hexdigest())
        (dest/"metadata.json").write_text(json.dumps(manifest))
        (base/"current.json").write_text(json.dumps({"capture":capture}))
        (root/"meta").mkdir()
        pd.DataFrame(dict(code=["US."+s for s in member],start="2020-01-01",end="")).to_csv(
            root/"meta/ndx_membership.csv",index=False)
        folder=base/"regime_inputs/meta"
        folder.mkdir(parents=True)
        months=pd.date_range("2022-01-01","2026-09-01",freq="MS")
        pd.DataFrame(dict(month=months.strftime("%Y-%m"),margin_debt=rng.uniform(100.,200.,len(months)))).to_csv(
            folder/"finra_margin_debt.csv",index=False)
        cfg=replace(linked.quant.settings(),data_root=root)
        self.enterContext(patch.object(linked.quant,"settings",return_value=cfg))
        sig=linked.quant.scan(root,day,False)
        self.assertEqual(sig["roster_count"],500)
        self.assertEqual(sig["regime"]["coverage"],1.)
        self.assertTrue(0<=sig["gross"]<=1.5)
        books={g:f.costs.initial(20000) for g in linked.GROUPS}
        weights,receipt=linked.quant.targets({},[],sig,books,{})
        self.assertEqual(set(weights),{"native","half","v04"})
        self.assertEqual(receipt["states"]["native"]["multiplier"],1.)
        stale=dict(manifest,as_of="2026-11-02")
        with self.assertRaises(ValueError):
            linked.quant._bound(stale,panel,day,now)
