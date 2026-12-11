"""The public quote reader transmits tickers/dates only and validates data before use."""
from contextlib import ExitStack
from copy import deepcopy
from datetime import date, datetime, timedelta, timezone
from io import BytesIO
import json
from threading import Lock
from unittest import TestCase
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

from winter_agents import vibe_paper_quotes as q

DAYS = ["2026-11-25", "2026-11-27", "2026-11-30", "2026-12-01"]
LAST = DAYS[-1]
ANCHOR = DAYS[0]
SYMBOL = q.SYMBOLS[0]


def stamp(day):
    return int(q.opens(day).timestamp())


def payload(s=SYMBOL, days=DAYS):
    row = dict(open=[100.]*len(days), high=[105.]*len(days), low=[90.]*len(days),
               close=[99.]*len(days), volume=[100000]*len(days))
    meta = dict(symbol=s, currency="USD", instrumentType="ETF", exchangeTimezoneName="America/New_York",
                dataGranularity="1d")
    return {"chart": {"error": None, "result": [dict(meta=meta, timestamp=[stamp(d) for d in days],
                                                     indicators={"quote":[row]}, events={})]}}


def snap(days, anchor):
    bars = {d:{s:dict(close=100. + i, open=100., high=110., low=90., volume=1000., dividend=0.)
               for s in q.SYMBOLS} for i,d in enumerate(days)}
    return dict(days=days,bars=bars,splits={},warmup_start=anchor)


class QuotesTests(TestCase):
    def test_completed_clock_ignores_premarket_extended_hours_and_observes_early_close(self):
        def now(text):
            return datetime.fromisoformat(text).replace(tzinfo=q.NY).astimezone(timezone.utc)
        self.assertEqual(q.latest(now("2026-11-26T16:55")), "2026-11-25")  # Thanksgiving
        self.assertEqual(q.latest(now("2026-11-27T13:14:59")), "2026-11-25")
        self.assertEqual(q.latest(now("2026-11-27T13:15")), "2026-11-27")
        self.assertEqual(q.latest(now("2026-11-29T23:45")), "2026-11-27")
        self.assertEqual(q.latest(now("2026-12-01T16:14:59")), "2026-11-30")
        self.assertEqual(q.latest(now("2026-12-01T16:15")), "2026-12-01")
        self.assertEqual(q.latest(now("2028-07-03T13:15")), "2028-07-03")
        self.assertEqual(q.following("2026-12-24"), "2026-12-28")
        self.assertEqual(q.following("2027-12-30"), "2027-12-31")  # New Year's on Saturday
        self.assertEqual(q.opens("2026-06-01").astimezone(timezone.utc).hour, 13)
        self.assertEqual(q.opens("2026-12-01").astimezone(timezone.utc).hour, 14)
        for invalid in ("2026-11-26", "2026-11-28", "2029-01-02"):
            with self.assertRaises(ValueError):
                q.opens(invalid)
        with self.assertRaises(ValueError):
            q.latest(datetime(2026,12,1,22))
        self.assertTrue(q.rebalance("monthly","2026-11-30",LAST))
        self.assertFalse(q.rebalance("weekly","2026-11-30",LAST))
        self.assertTrue(q.rebalance("weekly","2026-11-27","2026-11-30"))

    def test_mismatched_identity_invalid_ohlcv_duplicate_day_and_stale_rejected(self):
        for field in ("symbol", "currency", "instrumentType", "exchangeTimezoneName", "dataGranularity",
                      "arrays", "duplicate", "nan", "low", "high", "boolean", "zero_volume", "stale"):
            body=payload()
            r=body["chart"]["result"][0]
            prices=r["indicators"]["quote"][0]
            if field in r["meta"]:
                r["meta"][field]="wrong"
            elif field=="arrays": prices["high"].pop()
            elif field=="duplicate": r["timestamp"][1]=r["timestamp"][0]
            elif field=="nan": prices["open"][0]=float("nan")
            elif field=="low": prices["low"][0]=120
            elif field=="high": prices["high"][0]=80
            elif field=="boolean": prices["open"][0]=True
            elif field=="zero_volume": prices["volume"][0]=0
            elif field=="stale": body=payload(days=DAYS[:-1])
            with self.subTest(field=field), self.assertRaises(ValueError):
                q._decode(body,SYMBOL,LAST)

    def test_corporate_actions_split_adjustment_and_future_row(self):
        body=payload(days=[*DAYS,"2026-12-02"])
        r=body["chart"]["result"][0]
        div=dict(date=stamp(DAYS[2]),amount=.55)
        split=dict(date=stamp(DAYS[1]),numerator=2.,denominator=1.,splitRatio="2:1")
        r["events"]={"dividends":{"a":div},"splits":{"a":split}}
        prices,splits=q._decode(body,SYMBOL,LAST)
        self.assertEqual(list(prices),DAYS)
        self.assertEqual(prices[DAYS[2]]["dividend"],.55)
        self.assertEqual(splits,{DAYS[1]})
        for what in ("first","duplicate","raw_split","den_zero","bool","inf","nan","ratio","no_effect","unknown","negative","no_session"):
            b=deepcopy(body)
            rr=b["chart"]["result"][0]
            spl=rr["events"]["splits"]["a"]
            if what=="first": spl["date"]=stamp(DAYS[0])
            elif what=="duplicate": rr["events"]["splits"]["b"]=dict(spl)
            elif what=="raw_split":
                for k in ("open","high","low","close"): rr["indicators"]["quote"][0][k][1]/=2.
            elif what=="den_zero": spl["denominator"]=0.
            elif what=="bool": spl["numerator"]=True
            elif what=="inf": spl["denominator"]=float("inf")
            elif what=="nan": spl["numerator"]=float("nan")
            elif what=="ratio": spl["splitRatio"]="1:2"
            elif what=="no_effect": spl["numerator"]=1.
            elif what=="unknown": rr["events"]["capitalGains"]={"a":div}
            elif what=="negative": rr["events"]["dividends"]["a"]["amount"]=-.01
            elif what=="no_session": spl["date"]=stamp("2026-11-24")
            with self.subTest(what=what), self.assertRaises(ValueError):
                q._decode(b,SYMBOL,LAST)

    def test_fixed_get_sends_only_public_quote_fields_no_account_data_or_redirect(self):
        calls=[]
        lock=Lock()
        class Opener:
            def open(self, req, timeout):
                with lock: calls.append((req,timeout))
                name=urlparse(req.full_url).path.split("/")[-1]
                return BytesIO(json.dumps(payload(name)).encode())
        fake=dict(warmup_start=ANCHOR,end=DAYS[1],source_sha256={"SPY":"hash"})
        conf=dict(universe=list(q.SYMBOLS),warmup=1,report_id="private-report-identifier",capital=80000,
                  fields=["close"],holdings={"my-private-position":5},strategy_note="my-private-signal")
        with (patch.object(q,"build_opener",return_value=Opener()),
              patch.object(q.vibe_reports,"load",return_value=fake),
              patch.object(q.vibe_compare,"_closes",return_value=dict.fromkeys(DAYS[:2],99.))):
            result=q.fetch(conf,LAST)
        self.assertEqual(result["days"],DAYS)
        self.assertEqual(result["warmup_start"],ANCHOR)
        self.assertEqual(len(calls),12)
        names=set()
        for req,t in calls:
            u=urlparse(req.full_url)
            names.add(u.path.split("/")[-1])
            self.assertEqual(u.hostname,"query1.finance.yahoo.com")
            self.assertEqual(u.scheme,"https")
            self.assertEqual(u.path.rsplit("/",1)[0],"/v8/finance/chart")
            self.assertEqual(req.get_method(),"GET")
            self.assertIsNone(req.data)
            self.assertEqual(set(dict(req.header_items())),{"User-agent","Accept"})
            args=parse_qs(u.query)
            self.assertEqual(set(args),{"period1","period2","interval","events","includePrePost"})
            self.assertEqual(args["interval"],["1d"])
            self.assertEqual(args["includePrePost"],["false"])
            ustart=datetime.fromtimestamp(int(args["period1"][0]),q.NY).date()
            self.assertEqual(ustart,date(2025,12,22))
            self.assertLess(t,60)
            self.assertNotIn("private",req.full_url)
            self.assertNotIn(conf["report_id"],str(req.header_items()))
        self.assertEqual(names,set(q.SYMBOLS)|{"SPY"})
        self.assertIsNone(q._NoRedirect().redirect_request(None,None,None,None,None,None))
        with self.assertRaises(ValueError): q._read("SPY/anything",LAST,ANCHOR)

    def test_missing_calendar_anchor_all_quotes_or_one_etf_never_creates_partial_set(self):
        dummy=dict(universe=list(q.SYMBOLS),warmup=1,report_id="frozen")
        fake=dict(warmup_start=ANCHOR,end=DAYS[1],source_sha256={"SPY":"hash"})
        for problem in ("one_missing","all_missing","anchor_missing","stale","old_archive_gap","bad_universe"):
            def read(s,d,a):
                use=DAYS.copy()
                if problem=="one_missing" and s==SYMBOL: use.remove(DAYS[1])
                if problem=="all_missing": use.remove(DAYS[2])
                if problem=="anchor_missing": use.remove(DAYS[0])
                if problem=="stale": use.remove(LAST)
                return ({day:{} for day in use},set())
            earlier=DAYS[:1] if problem=="old_archive_gap" else DAYS[:2]
            conf=dict(dummy,universe=["SPY"]) if problem=="bad_universe" else dummy
            with (self.subTest(problem=problem), patch.object(q,"_read",side_effect=read),
                  patch.object(q.vibe_compare,"_closes",return_value=dict.fromkeys(earlier)),
                  patch.object(q.vibe_reports,"load",return_value=fake), self.assertRaises(ValueError)):
                q.fetch(conf,LAST)

    def test_anchored_window_cannot_drop_old_history_or_use_future_closes(self):
        days=[(date(2025,1,1)+timedelta(days=i)).isoformat() for i in range(450)]
        src=snap(days,days[12])
        spec=dict(fields=["close"],warmup=3,universe=list(q.SYMBOLS))
        p=q.panel(spec,src,days[-10])["close"]
        self.assertEqual(list(p.index.strftime("%Y-%m-%d")),days[12:-9])
        self.assertGreater(len(p),300)
        spec["fields"]=["returns"]
        ret=q.panel(spec,src,days[-10])["returns"]
        self.assertEqual(list(ret.index),list(p.index))
        self.assertAlmostEqual(ret.iloc[0,0],112/111-1)
        with self.assertRaises(ValueError): q.window(spec,dict(src,warmup_start=days[0]),days[-10])
        with self.assertRaises(ValueError): q.window(spec,src,days[12])
