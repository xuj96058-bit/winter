import io,json,sqlite3,tempfile,unittest,zipfile
from datetime import datetime,UTC,timedelta
from pathlib import Path
from unittest.mock import patch,Mock,MagicMock
from winter_agents import evidence_market as m,evidence_quotes as quotes


def calendar(x="2.1"):
    row=dict(symbol="MSFT",epsForecast=x,eps="2.2",fiscalQuarterEnding="Jun/2025")
    return json.dumps(dict(status=dict(rCode=200),data=dict(asOf="Monday, Jul 28, 2025",rows=[row]))).encode()

def forecast(x):
    row=dict(fiscalEnd="Dec 2026",highEPSForecast="4",lowEPSForecast="1",consensusEPSForecast=x,noOfEstimates="3")
    return json.dumps(dict(status=dict(rCode=200),data=dict(symbol="MSFT",yearlyForecast=dict(rows=[row]),quarterlyForecast=None))).encode()

def ib(s):
    return ("symbol,source_market,source_provider,source_id,currency,presence,availability_kind,fee_rate_pct,last_changed_at,availability_shares,con_id\n"
         +s+",US,interactive-brokers,ibkr-us,USD,reported,gt,0.45,2025-07-25T19:15:45Z,200000,88\n").encode()

def exchange(venue="XNYS",month="202608",broken=False):
    out=io.BytesIO()
    header=[""]*55
    header[:7]="DsgntParticipant RprtEntityCd RptDate Symbol LotSizeFlag OrderSize OrderType".split()
    header[11:13]=["CvrdOrderExctdQty","CvrdOrderExctdAwayQty"]
    header[29:35]="AvgRealSprd5min AvgRealSprdPct5min ExctdOrderMidPtAvg ExctdOrderAvgQuotSprd AvgEffctvSprd AvgEffctvSprdPct".split()
    row=["0"]*55
    row[:8]=["N",venue,month,"MSFT","ROUND","1000","MXXNN","2"]
    row[9]=row[11]="100"
    row[13]="0" if broken else "100"
    row[29:35]=["-0.01","-0.0001","100","0.02","0.015","0.00015"]
    with zipfile.ZipFile(out,"w") as z:
        z.writestr("XNYS"+month+".txt","|".join(header)+"\n"+"|".join(row))
    return out.getvalue()

class PublicEvidence(unittest.TestCase):
    def setUp(self):
        tmp=tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.r=Path(tmp.name)
        self.now=datetime(2026,12,13,10,tzinfo=UTC)
        p=patch.object(m,"_now",side_effect=lambda:self.now)
        p.start()
        self.addCleanup(p.stop)

    def test_consecutive_only_and_pit(self):
        start=self.now
        for x in ["1","2","2","1"]:
            result=m.ingest(self.r,"fc","MSFT",forecast(x))
            self.now+=timedelta(minutes=1)
        self.assertEqual(1,result["inserted"])
        self.assertEqual(m.verify(self.r),3)
        self.assertEqual(m.history(self.r,"MSFT",as_of=start-timedelta(seconds=1)),[])
        self.assertEqual(m.history(self.r,"MSFT",as_of=start+timedelta(minutes=2))[0]["eps_usd"],2)
        self.assertEqual(m.history(self.r,"MSFT")[0]["eps_usd"],1)
        self.assertEqual(len(m.history(self.r,"US.MSFT",research_archive=True)),3)
        self.now=start
        with self.assertRaises(ValueError):m.ingest(self.r,"fc","MSFT",forecast("3"))

    def test_indicative_only_and_removed_symbols(self):
        day=self.now.date().isoformat()
        m.ingest(self.r,"ib",day,ib("MSFT"))
        self.assertEqual(m.history(self.r,"MSFT")[0]["bound"],"gt")
        c=m.cost_context(self.r,"MSFT")
        self.assertEqual(c["indicative_bps"],45)
        self.assertFalse(c["locate_confirmed"] or c["executable"])
        self.assertIsNone(c["nbbo"])
        self.now+=timedelta(minutes=1)
        m.ingest(self.r,"ib",day,ib("NVDA"))
        self.assertIsNone(m.cost_context(self.r,"MSFT")["indicative_bps"])
        self.now+=timedelta(days=2)
        self.assertIsNone(m.cost_context(self.r,"NVDA")["indicative_bps"])

    def test_post_release_never_prior(self):
        m.ingest(self.r,"nasdaq","2025-07-28",calendar())
        self.assertFalse(m.history(self.r,"MSFT"))
        self.assertEqual(m.history(self.r,"MSFT",research_archive=True)[0]["vintage"],"retrospective_only")
        self.assertEqual(m.ingest(self.r,"nasdaq","2025-07-28",calendar(""))["ignored"],1)
        for day,raw in [("2025-07-29",calendar()),("2025-07-28",calendar("bad")),("2027-01-01",calendar())]:
            with self.assertRaises(ValueError):m.ingest(self.r,"nasdaq",day,raw)
        self.assertEqual(m.verify(self.r),1)

    def test_schedule_only_cannot_supply_actual_or_live_signal(self):
        doc=json.loads(calendar())
        d=doc["data"]
        d["headers"]=dict(epsForecast="Consensus EPS* Forecast",lastYearRptDt="",lastYearEPS="",
                          fiscalQuarterEnding="",noOfEsts="")
        del d["rows"][0]["eps"]
        d["rows"][0]["lastYearEPS"]="$9.90"
        m.ingest(self.r,"nasdaq","2025-07-28",json.dumps(doc).encode())
        self.assertEqual([],m.history(self.r,"MSFT"))
        estimate,=m.history(self.r,"MSFT",research_archive=True)
        self.assertEqual(estimate["metric"],"calendar_estimate")
        self.assertNotIn("actual_eps_usd",estimate)
        self.assertNotIn("reported_date",estimate)
        self.assertEqual(estimate["eps_usd"],2.1)

    def test_retry_provider_pause_and_correction(self):
        refused=Mock(side_effect=ConnectionRefusedError)
        self.assertEqual(m.refresh(self.r,"fc",fetch=refused)["failed"],1)
        self.assertTrue(m.refresh(self.r,"fc",fetch=refused)["held"])
        self.assertEqual(refused.call_count,1)
        self.now+=timedelta(days=2)
        m.ingest(self.r,"fc","NVDA",forecast(2).replace(b"MSFT",b"NVDA"))
        self.assertFalse(m.summary(self.r)["errors"])
        with patch("winter_agents.evidence_forward.CAL",["2025-07-28"]):
            self.assertEqual(m.refresh(self.r,"nasdaq",fetch=lambda *a:calendar())["inserted"],1)
            self.assertTrue(m.refresh(self.r,"nasdaq",fetch=refused)["waiting"])
            self.now+=timedelta(hours=13)
            self.assertEqual(m.refresh(self.r,"nasdaq",fetch=lambda *a:calendar("1.5"))["inserted"],1)

    def test_finite_identity_and_uniqueness(self):
        for val in [float("nan"),False,"0","5",None]:
            with self.assertRaises(ValueError):m.ingest(self.r,"fc","MSFT",forecast(val))
        with self.assertRaises(ValueError):m.ingest(self.r,"fc","NVDA",forecast(3))
        m.ingest(self.r,"fc","MSFT",forecast("2"))
        with self.assertRaises(ValueError):m.history(self.r,"MSFT",as_of="2025-07-28")

    def test_finra_fractional_and_trailer(self):
        raw=b"Date|Symbol|ShortVolume|ShortExemptVolume|TotalVolume|Market\n20250728|MSFT|15.5|2|40.3|Q,N\n1\n"
        m.ingest(self.r,"finra","2025-07-28",raw)
        self.assertEqual(m.history(self.r,"MSFT")[0]["short_shares"],15.5)
        self.assertIsNone(m.cost_context(self.r,"MSFT")["indicative_bps"])
        for data in [raw[:-2],raw.replace(b"15.5",b"41"),raw.replace(b"20250728",b"20250729")]:
            with self.assertRaises(ValueError):m.ingest(self.r,"finra","2025-07-28",data)
        with self.assertRaises(sqlite3.IntegrityError),m._db(self.r,True) as db:db.execute("DELETE FROM batch")
        with m._db(self.r,True) as db:
            db.execute("DROP TRIGGER protect_observations_UPDATE")
            db.execute("UPDATE observations SET detail='{}'")
        with self.assertRaises(ValueError):m.verify(self.r)

    def test_exchange_units_and_separation(self):
        from winter_agents.evidence_liquidity import profile
        m.ingest(self.r,"nyse","202608",exchange())
        c=m.cost_context(self.r,"MSFT",venue="NYSE")
        self.assertEqual((c["effective_bps"],c["effective_usd"],c["covered_shares"]),(1.5,.015,100))
        with patch("winter_agents.evidence_liquidity.datetime") as clock:
            clock.now.return_value=self.now
            p=profile(self.r,"MSFT")
            self.assertFalse(p["executable"])
            self.assertEqual(p["months"][0]["half_spread_per_10000_usd"],.75)
            self.assertEqual(p["buckets"][0]["notional_bucket"],1000)
            self.assertFalse(profile(self.r,"MSFT",as_of=self.now-timedelta(seconds=1))["months"])
        self.assertIsNone(m.cost_context(self.r,"MSFT",venue="BZX")["month"])
        for raw in [exchange("XNAS"),exchange(month="202610"),exchange(broken=True)]:
            with self.assertRaises(ValueError):m.ingest(self.r,"nyse","202608",raw)
        with self.assertRaises(ValueError):m.ingest(self.r,"nyse","202612",exchange(month="202612"))
        with self.assertRaises(ValueError):m.cost_context(self.r,"MSFT",venue="ALL")

    def test_legacy_time_buckets_stop_at_30_minutes(self):
        line="Z|BATS|202410|MSFT|12|22|4|550|50|410|90|250|100|0|0|0|0.03|0.04|300|0.02|1.0|150|0.1|50|0.01|0.1"
        for x in (line,line.replace("|150|","|140|")):
            out=io.BytesIO()
            with zipfile.ZipFile(out,"w") as z:z.writestr("BATS202410.txt",x)
            if x==line:
                m.ingest(self.r,"605","202410",out.getvalue())
                self.assertEqual(m.history(self.r,"MSFT")[0]["outside_time_buckets"],150)
            else:
                with self.assertRaises(ValueError):m.ingest(self.r,"605","202410",out.getvalue())

    def test_secondary_is_distinct_only_for_index(self):
        bad=MagicMock()
        bad.__enter__.return_value.status_code=403
        good=MagicMock()
        good.__enter__.return_value.status_code=200
        good.__enter__.return_value.content=b"DATE,OPEN,HIGH,LOW,CLOSE\n07/28/2025,12,13,10,12\n"
        with patch("requests.get",side_effect=[bad,good]) as req:
            bars,source=quotes.routed("^VIX",{"2025-07-28"})
            self.assertEqual(source,"Cboe-VIX-daily")
            self.assertEqual(bars["2025-07-28"]["volume"],0)
            self.assertEqual(req.call_count,2)
        with patch("requests.get",return_value=bad) as req:
            with self.assertRaises(ConnectionRefusedError):quotes.routed("SPY",{"2025-07-28"})
            self.assertEqual(req.call_count,1)
