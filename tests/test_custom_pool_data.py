"""Custom stock ingestion tests use synthetic responses and temporary storage only."""
from datetime import date,datetime,time
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
import json

from winter_agents import custom_pool_data as d


def stamp(day,hm):
    return int(datetime.combine(date.fromisoformat(day),time.fromisoformat(hm),d.NY).timestamp())


def fixture(s,k,dates,*,missing=(),zeros=(),price=100,events=None):
    times=[]
    for day in dates:
        grid=(list(range(570, int(dates[day][:2])*60, 5)) if k=="5m" else [570])
        for minute in grid:
            t=f"{minute//60:02}:{minute%60:02}"
            if (day,t) not in missing:times.append((day,t))
    q={field:[price]*len(times) for field in d.FIELDS[:-1]}
    q["volume"]=[0 if t in zeros else 1000 for t in times]
    return d._raw(dict(chart=dict(result=[dict(meta=dict(symbol=s,exchangeTimezoneName="America/New_York",
        exchangeName="NMS",instrumentType="EQUITY",currency="USD",dataGranularity=k),
        timestamp=[stamp(*t) for t in times],indicators=dict(quote=[q]),events=events or {})])))


def split(day,ratio):
    return {"splits":{"k":{"date":stamp(day,"09:30"),"numerator":ratio,"denominator":1}}}


class CustomPoolDataTests(TestCase):
    def setUp(self):
        self.root=Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(d,"ROOT",self.root))
        self.enterContext(patch.object(d,"_today",return_value=date(2026,12,3)))
        self.net=self.enterContext(patch.object(d,"_download",side_effect=AssertionError("offline")))
        self.days,self.closes=d._calendar()

    def save(self,s,key,data):
        folder,_=d._paths(self.days,self.closes)
        d._install(folder/f"{s}-{key}.json",data)

    def test_normalize_and_reject_unverifiable_assets(self):
        self.assertEqual(d.normalize_symbols('aapl，BRK.b msft、 aapl; BRK-B'),['AAPL','BRK-B','MSFT'])
        for bad in ([], "", "ABC/", "AAPL?x", "^DJI", "1010.HK", "GOOGL/..",["AAPL"]*151):
            with self.assertRaises(ValueError): d.normalize_symbols(bad)
        raw=json.loads(fixture("AAPL","1d",self.days))
        meta=raw["chart"]["result"][0]["meta"]
        for name,value in (("symbol","OTHER"),("instrumentType","CURRENCY"),("currency","JPY"),("exchangeName","OTC"),
                           ("dataGranularity","1h"),("exchangeTimezoneName","UTC")):
            old=meta[name]
            meta[name]=value
            with self.assertRaises(ValueError):d._chart(d._raw(raw),"AAPL","1d")
            meta[name]=old

    def test_cache_and_confirmation_lookups_do_not_use_network(self):
        self.net.side_effect=lambda s,k,dates:fixture(s,k,self.closes if k=="5m" else self.days)
        m=d.prepare("XYZ")
        self.assertEqual(self.net.call_count,2)
        self.net.side_effect=AssertionError("Unexpected fetch")
        self.assertEqual(d.prepare("XYZ")["id"],m["id"])
        daily,intra,checked=d.load_verified(m["id"])
        self.assertEqual(checked,m)
        self.assertEqual(len(daily["XYZ"]),367)
        self.assertEqual(sum(map(len,intra["XYZ"].values())),1560)
        path=d._blob("objects",m["files"]["XYZ"]["raw"]["1d"])
        path.write_bytes(path.read_bytes()+b" ")
        with self.assertRaisesRegex(ValueError,"digest mismatch"):d.load_verified(m["id"])
        with self.assertRaises(ValueError):d.load_verified("../package")

    def test_shared_calendar_for_recent_listing_and_split_and_common_entry(self):
        self.save("AAA","1d",fixture("AAA","1d",self.days[-64:]))
        self.save("AAA","5m",fixture("AAA","5m",self.closes,missing=[(d.START,"09:35")]))
        self.save("BBB","1d",fixture("BBB","1d",self.days,events=split(self.days[-62],4)))
        self.save("BBB","5m",fixture("BBB","5m",self.closes,zeros=[(d.END,"09:30")]))
        m=d.prepare(["BBB","AAA"])
        prices,_,_=d.load_verified(m["id"])
        self.assertEqual(list(prices["AAA"]),list(prices["BBB"]))
        self.assertEqual(m["warmup_sessions"],42)
        self.assertEqual(m["missing_intraday"],[["AAA",d.START,"09:35"]])
        self.assertEqual(m["zero_volume_bars"],1)
        self.assertEqual(m["blocked_entries"],{"09:30":[["BBB",d.END]],"09:35":[["AAA",d.START]],"10:00":[]})
        self.save("CCC","1d",fixture("CCC","1d",self.days))
        self.save("CCC","5m",fixture("CCC","5m",self.closes,zeros=[(d.END,"10:00")]))
        with self.assertRaisesRegex(ValueError,"common valid entry"):d.prepare(["AAA","BBB","CCC"])

    def test_refuse_gaps_at_exit_short_daily_history_during_window_split(self):
        symbol="XYZ"; a=fixture(symbol,"1d",self.days)
        b=fixture(symbol,"5m",self.closes)
        bad=[(a,fixture(symbol,"5m",self.closes,missing=[(d.END,"15:55")])),
             (a,fixture(symbol,"5m",self.closes,zeros=[(d.START,"15:55")])),
             (fixture(symbol,"1d",self.days[-40:]),b),
             (fixture(symbol,"1d",self.days,events=split(d.END,8)),b)]
        for rd,ri in bad:
            with self.assertRaises(ValueError):d._decode(symbol,rd,ri,self.days,self.closes)

    def test_post_window_split_requires_real_event_and_consistent_price_basis(self):
        s="XYZ";postdate="2026-11-20"
        args=[s,fixture(s,"1d",self.days,price=20),fixture(s,"5m",self.closes,price=160),self.days,self.closes]
        with self.assertRaises(d.MissingSplitEvidence):d._decode(*args)
        post=fixture(s,"1d",[postdate],price=999,events=split(postdate,8))
        daily,_,rec,_=d._decode(*args,post)
        self.assertEqual(daily[d.START]["close"],160)
        self.assertEqual(daily[d.START]["volume"],125)
        self.assertNotIn(postdate,daily)
        self.assertEqual(rec["post_splits"],[[postdate,8,1]])
        with self.assertRaisesRegex(ValueError,"Incompatible daily"):
            d._decode(*args,fixture(s,"1d",[postdate],events=split(postdate,7)))

    def test_aged_pool_changes_period_only_for_uncached_names_and_respects_early_close(self):
        self.save("AAA","1d",fixture("AAA","1d",self.days))
        self.save("AAA","5m",fixture("AAA","5m",self.closes))
        with patch.object(d,"_today",return_value=date(2026,12,21)),patch.object(d,"_rolling_calendar") as rolling:
            self.assertEqual(d._window(["AAA"]),(self.days,self.closes))
            rolling.assert_not_called()
            d._window(["AAA","XYZ"])
            rolling.assert_called_once_with("2026-12-20")
        closes=dict(self.closes);closes[d.END]="13:00"
        _,intra,_,_=d._decode("XYZ",fixture("XYZ","1d",self.days),fixture("XYZ","5m",closes),self.days,closes)
        self.assertEqual(max(intra[d.END]),"12:55")
        self.assertEqual(stamp("2026-11-02","09:35")-stamp("2026-10-30","09:35"),3*86400+3600)
