import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from winter_agents import evidence_repair as bars
from winter_agents import evidence_repair_actions as events
from winter_agents import evidence_repair_ui as ui


def sample(day="2025-11-28", ticker="EA", length=210):
    start = pd.Timestamp(day + " 09:30", tz=bars.NY)
    minutes = pd.DataFrame(dict(ts=pd.date_range(start, periods=length, freq="min").tz_convert("UTC"),
                                open=100., high=101., low=99., close=100., volume=10., symbol=ticker))
    expected = pd.DataFrame([dict(code="US."+ticker, date=pd.Timestamp(day), close_minute=570+length,
                                  previous_review=False, ref_open=100., ref_high=101., ref_low=99.,
                                  ref_close=100., adj_open=100., adj_high=101., adj_low=99., adj_close=100.)])
    return minutes, expected


class RepairTests(unittest.TestCase):
    def test_short_session_cuts_post_close(self):
        m,d=sample()
        m.loc[len(m)] = [m.ts.max()+pd.Timedelta(minutes=1),900.,900.,900.,900.,500.,"EA"]
        result,b=bars.aggregate(m,d,"EA")
        self.assertTrue(result.pass_raw.item())
        self.assertEqual(len(b),42)
        self.assertEqual(b.high.max(),101)
        self.assertEqual(b.volume.sum(),2100.)
        self.assertEqual(b.iloc[-1].bar_end.strftime("%H:%M"),"13:00")

    def test_daylight_saving_slots(self):
        for day in ("2025-10-30","2025-11-03"):
            m,d=sample(day,length=390)
            result,b=bars.aggregate(m,d,"EA")
            self.assertEqual(len(b),78)
            self.assertTrue(result.complete.item())
            self.assertEqual(b.iloc[0].bar_end.strftime("%H:%M"),"09:35")
            self.assertEqual(b.iloc[-1].bar_end.strftime("%H:%M"),"16:00")

    def test_no_interpolation(self):
        m,d=sample()
        result,b=bars.aggregate(m.drop(index=[1]),d,"EA")
        self.assertTrue(result.sparse_review.item())
        self.assertFalse(result.pass_basis.item())
        self.assertEqual(b.iloc[0].observations,4)
        self.assertEqual(b.iloc[0].volume,40.)
        result,b=bars.aggregate(m.iloc[5:],d,"EA")
        self.assertFalse(result.all_slots.item())
        self.assertEqual(len(b),41)

    def test_duplicate_and_subminute_rejected(self):
        m,d=sample()
        with self.assertRaises(ValueError):
            bars.aggregate(pd.concat([m,m.iloc[:1]]),d,"EA")
        m.loc[0,"ts"]+=pd.Timedelta(seconds=1)
        with self.assertRaises(ValueError):
            bars.aggregate(m,d,"EA")

    def test_wrong_identity_and_zone(self):
        m,d=sample()
        with self.assertRaises(ValueError):
            bars.aggregate(m,d,"OTHER")
        with self.assertRaises(ValueError):
            bars.aggregate(m.assign(symbol="TEMP"),d,"EA")
        with self.assertRaises(ValueError):
            bars.aggregate(m.assign(ts=m.ts.dt.tz_localize(None)),d,"EA")

    def test_invalid_minute_blocks_full_session(self):
        for name,value in (("open",0.),("volume",0.),("low",102.),("high",np.inf),("close",np.nan)):
            m,d=sample()
            m.loc[0,name]=value
            result,_=bars.aggregate(m,d,"EA")
            self.assertFalse(result.pass_basis.item())
            self.assertFalse(result.sparse_review.item())

    def test_no_open_anchor(self):
        m,d=sample()
        m[bars.OHLC]*=2
        result,b=bars.aggregate(m,d,"EA")
        self.assertTrue(result.legacy_scaled.item())
        self.assertFalse(result.pass_basis.item())
        self.assertEqual(b.iloc[0].open,200.)

    def test_documented_split_reference_only(self):
        m,d=sample("2026-06-10","SNDK",390)
        m[bars.OHLC]*=8
        result,b=bars.aggregate(m,d,"SNDK")
        self.assertTrue(result.pass_basis.item())
        self.assertFalse(result.pass_raw.item())
        self.assertEqual(b.iloc[0].open,800.)
        self.assertEqual(b.iloc[0].volume,50.)
        m,d=sample("2026-11-20","SNDK",390)
        m[bars.OHLC]*=8
        self.assertFalse(bars.aggregate(m,d,"SNDK")[0].pass_basis.item())

    def test_intraday_disagreement_even_if_daily_matches(self):
        m,d=sample()
        first=bars.aggregate(m,d,"EA")[1].assign(vendor="a")
        m.loc[9,"close"]=100.5
        result,second=bars.aggregate(m,d,"EA")
        self.assertTrue(result.pass_raw.item())
        joined=bars._compare(pd.concat([first, second.assign(vendor="b")]))
        self.assertEqual(joined.paired_bars.item(),42)
        self.assertGreater(joined.max_bar_bps.item(),10)
        with self.assertRaises(ValueError):
            bars._compare(pd.concat([first,first]))

    def test_receipts_require_matching_url_and_digest(self):
        with tempfile.TemporaryDirectory() as temp:
            p=Path(temp)/"notice.html"
            p.write_bytes(b"data")
            p.with_suffix(".html.json").write_text(json.dumps(dict(
                url="https://example.org/", received="2026-01-02T16:30:00Z", bytes=4, sha256=bars.digest(p))))
            self.assertEqual(events._receipt(p,"https://example.org/")["sha256"],bars.digest(p))
            with self.assertRaises(ValueError):
                events._receipt(p,"https://example.org/other")
            p.write_bytes(b"test")
            with self.assertRaises(ValueError):
                events._receipt(p,"https://example.org/")

    def test_halt_search_same_start_date_only(self):
        data=b"""<rss xmlns:n="http://www.nasdaqtrader.com/"><channel>
        <description>NASDAQ Trade Halts</description><n:numItems>1</n:numItems>
        <item><n:IssueSymbol>EA</n:IssueSymbol><n:HaltDate>04/06/2026</n:HaltDate>
        <n:ReasonCode>LUDP</n:ReasonCode><n:HaltTime>10:13:40 .510</n:HaltTime></item></channel></rss>"""
        self.assertEqual(events.halt_rows(data,"2026-04-06","EA")["matching_starts"][0]["HaltTime"],"10:13:40.510")
        self.assertEqual(events.halt_rows(data,"2026-04-06","OTHER")["state"],"no_start_found")
        with self.assertRaises(ValueError):
            events.halt_rows(data,"2026-04-07","EA")
        with self.assertRaises(ValueError):
            events.halt_rows(data.replace(b">1<",b">3<"),"2026-04-06","EA")
        with self.assertRaises(ValueError):
            events.halt_rows(b"<!DOCTYPE rss>"+data,"2026-04-06","EA")

    def test_unknown_case_fails_closed(self):
        with tempfile.TemporaryDirectory() as temp:
            self.assertIsNone(ui.load(temp))
            p=Path(temp)/"data/evidence_repair"
            p.mkdir(parents=True)
            (p/"repair-summary.json").write_text("{}")
            with self.assertRaises(ValueError):
                ui.load(temp)

    def test_review_candidate_rejects_conflicts(self):
        frame=pd.DataFrame([dict(status=k,date=pd.Timestamp("2025-11-28"),code="US."+str(i),valid=True,
                                 observations=5,vendor="a",bar_end=1)
                            for i,k in enumerate(["both_agree","single_match","bar_conflict"])])
        with patch.object(ui,"load",return_value={"folder":Path(".")}), patch.object(pd,"read_parquet",return_value=frame):
            self.assertEqual(ui.review_bars(".").status.tolist(),["both_agree"])
            daily=ui.review_bars(".",include_single=True)
            self.assertEqual(len(daily),2)
            self.assertTrue(daily.research_only.all())
            self.assertFalse(daily.historical_availability_verified.any())
            frame.loc[0,"observations"]=4
            with self.assertRaises(ValueError):
                ui.review_bars(".")

    def test_missing_calendar_and_invalid_source_fail(self):
        with tempfile.TemporaryDirectory() as temp:
            p=Path(temp)/"calendar.parquet"
            p.write_text("wrong")
            with self.assertRaises(ValueError):
                bars.targets(None,None,p)
            a=Path(temp)/"EA.parquet.json"
            a.write_text(json.dumps(dict(url="wrong")))
            with self.assertRaises(ValueError):
                bars._source(Path(temp),"EA","syncster")

    def test_claims_confined_to_reference_calendar(self):
        m,d=sample()
        with self.assertRaises(ValueError):
            bars.aggregate(m,pd.concat([d,d]),"EA")
        with self.assertRaises(ValueError):
            bars.aggregate(m,d.assign(close_minute=900),"EA")
