"""Finalized session publication, durable all-name snapshots and calendar cutoffs."""
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch

from winter_agents import news_signal_market as market, news_signal_risk as risk


class DailyEquityMarketTests(TestCase):
    at = datetime(2026, 12, 5, 10, tzinfo=timezone.utc)

    def setUp(self):
        self.target = Path(self.enterContext(TemporaryDirectory())) / "market.sqlite3"
        self.enterContext(patch.object(market, "DB_PATH", self.target))
        self.calendar = dict(name="XNYS", version="fixture", start="2026-10-01", through="2027-01-19",
                             reference=market.CALENDAR_REFERENCE, closes={})
        first, last = date(2026,10,1), date(2027,1,19)
        for i in range((last-first).days+1):
            d = first + timedelta(days=i)
            if d.weekday() < 5 and d.isoformat() not in {"2026-11-26","2026-12-25","2027-01-01","2027-01-18"}:
                hour = 13 if d.isoformat() in {"2026-11-27", "2026-12-24"} else 16
                close = datetime.combine(d,time(hour),market.NY)
                self.calendar["closes"][d.isoformat()] = close.astimezone(timezone.utc).isoformat()
        self.enterContext(patch.object(market, "_calendar", return_value=self.calendar))
        self.fetch = self.enterContext(patch.object(market.pool, "_download", side_effect=self.quote))

    def quote(self, symbol, interval, dates, split_day=None):
        days = sorted(d for d in self.calendar["closes"] if dates["daily_start"] <= d <= dates["end"])
        stamps = [int(datetime.combine(date.fromisoformat(d), time(9,30),market.NY).timestamp()) for d in days]
        meta = dict(symbol=symbol, currency="USD", dataGranularity=interval, exchangeName="NMS",
                    exchangeTimezoneName="America/New_York", instrumentType="ETF" if symbol in market.SECTOR_SYMBOLS else "EQUITY")
        q = {k:[v]*len(days) for k,v in dict(open=99,close=100,low=98,high=101,volume=10000).items()}
        events = {}
        if split_day:
            stamp = stamps[days.index(split_day)]
            events = {"splits": {str(stamp):dict(date=stamp,numerator=2,denominator=1)}}
        chart = dict(meta=meta,timestamp=stamps,events=events,indicators=dict(quote=[q]))
        return json.dumps(dict(chart=dict(result=[chart],error=None))).encode()

    def test_committed_weekend_snapshot_uses_real_calendar_and_does_not_redownload(self):
        state = market.refresh_market(now=self.at)
        self.assertEqual(self.fetch.call_count,3)
        self.assertEqual(state["latest_session"],"2026-12-04")
        self.assertEqual(state,market.refresh_market(now=self.at+timedelta(minutes=3)))
        self.assertEqual(self.fetch.call_count,3)
        for symbol in market.SYMBOLS:
            bars, source = risk.load_price_history(symbol,as_of=self.at,require_observed=True)
            self.assertEqual(source["end"],"2026-12-04")
            self.assertEqual(source["manifest_sha256"],state["snapshot_id"])
            self.assertEqual(risk.reference_close(symbol,bars,self.at),100)
            self.assertFalse(source["historical_reconstruction"])

    def test_early_close_holiday_and_data_vintage(self):
        market.refresh_market(now=self.at)
        early = "2026-11-27T18:14:59+00:00"
        released = "2026-11-27T18:15:00+00:00"
        before, original = market.prices_as_of("COST", early)
        after, current = market.prices_as_of("COST", released)
        self.assertEqual((max(before), max(after)), ("2026-11-25","2026-11-27"))
        self.assertNotIn("2026-11-26",before)
        self.assertTrue(current["historical_reconstruction"])
        with self.assertRaisesRegex(ValueError,"not_observed"):
            market.prices_as_of("COST",released,require_observed=True)
        self.assertEqual(risk.reference_close("COST", after,released),100)

    def test_both_quote_pools_keep_their_own_vintage_and_bind_the_etf_to_its_calendar(self):
        stock = market.refresh_market(now=self.at)
        sector = market.refresh_market(now=self.at, symbols=market.SECTOR_SYMBOLS)
        self.assertEqual(len(sector["symbols"]), 11)
        self.assertEqual(stock, market.market_status(now=self.at))
        self.assertNotEqual(stock["snapshot_id"], sector["snapshot_id"])
        for symbol in market.SECTOR_SYMBOLS:
            bars, ref = risk.load_price_history(symbol, as_of=self.at, require_observed=True)
            self.assertEqual((ref["asset_class"],ref["manifest_sha256"]),("etf",sector["snapshot_id"]))
            self.assertEqual(bars["2026-12-04"]["symbol"],symbol)
            hours = market.proposal_session(ref,self.at,self.at+timedelta(days=3))
            self.assertEqual(hours["next_open_at"],"2026-12-07T14:30:00+00:00")
        self.assertEqual(market.weekly_entry_open("2027-01-15T21:15:00+00:00").date(),date(2027,1,19))
        wrong = self.quote("XLK","1d",{"daily_start":"2026-12-04","end":"2026-12-04"}).replace(b'"ETF"',b'"EQUITY"')
        with self.assertRaisesRegex(ValueError,"unexpected_instrument"):
            market._bars(wrong,"XLK",["2026-12-04"])

    def test_daily_calendar_roll_on_holiday_preserves_quote_vintage(self):
        first = market.refresh_market(now=self.at)
        self.calendar["through"] = "2027-01-20"
        sunday = self.at + timedelta(days=1)
        second = market.refresh_market(now=sunday)
        self.assertEqual(second["status"],"ready")
        self.assertEqual(second["latest_session"],first["latest_session"])
        self.assertEqual(second["captured_at"],first["captured_at"])
        self.assertEqual(second["calendar_through"],"2027-01-20")
        self.assertNotEqual(second["snapshot_id"],first["snapshot_id"])
        self.assertEqual(self.fetch.call_count,3)
        _, vintage = market.prices_as_of("COST",self.at,require_observed=True)
        self.assertEqual(vintage["manifest_sha256"],first["snapshot_id"])

    def test_missing_symbol_blocks_new_session_and_preserves_old_snapshot(self):
        old = market.refresh_market(now=self.at)
        def fetch(symbol,interval,dates):
            if symbol == "NVDA":
                raise ValueError("price_source_down")
            return self.quote(symbol,interval,dates)
        self.fetch.side_effect = fetch
        after = datetime(2026,12,7,22,tzinfo=timezone.utc)
        with self.assertRaisesRegex(ValueError,"price_source_down"):
            market.refresh_market(now=after)
        state = market.market_status(now=after)
        self.assertEqual((state["status"],state["expected_session"],state["snapshot_id"]),
                         ("stale","2026-12-07",old["snapshot_id"]))
        with self.assertRaisesRegex(ValueError,"not_observed"):
            risk.load_price_history("AAPL",as_of=after,require_observed=True)
        with closing(sqlite3.connect(self.target)) as db:
            self.assertEqual(db.execute("select count(*) from market_responses").fetchone()[0], 3)

    def test_sha256_and_symbol_binding(self):
        market.refresh_market(now=self.at)
        with closing(sqlite3.connect(self.target)) as db, db:
            db.execute("UPDATE market_responses SET raw=? WHERE symbol='COST'", (b"{}",))
        with self.assertRaisesRegex(ValueError,"hash_mismatch"):
            risk.load_price_history("COST",as_of=self.at,require_observed=True)
        self.assertEqual(market.market_status(now=self.at)["status"], "invalid")
        self.assertEqual(market.refresh_market(now=self.at)["status"], "ready")
        self.assertEqual(risk.load_price_history("COST",as_of=self.at)[0]["2026-12-04"]["close"], 100)
        with self.assertRaisesRegex(ValueError,"Unexpected US market data"):
            market._bars(self.quote("AAPL","1d",{"daily_start":"2026-12-04","end":"2026-12-04"}),"NVDA",["2026-12-04"])

    def test_split_and_nonexistent_session(self):
        self.fetch.side_effect = lambda s,i,d: self.quote(s,i,d,"2026-12-02")
        market.refresh_market(now=self.at)
        bars, _ = market.prices_as_of("NVDA", self.at)
        self.assertEqual((bars["2026-12-01"]["close"],bars["2026-12-02"]["close"]),(200,100))
        self.assertTrue(bars["2026-12-02"]["split_on_session"])
        stamp=self.at.isoformat()
        event=dict(symbol="NVDA",event_type="quarterly_revenue_yoy",direction="buy",observed_pct=15,
                   evidence_id="source",published_at=stamp,available_at=stamp)
        result=risk.evaluate_event(event,as_of=self.at,bars=bars)
        self.assertEqual(result["risk"]["reason"],"split_in_atr_window")
        with self.assertRaisesRegex(ValueError,"missing_or_unexpected"):
            market._bars(self.quote("COST","1d",{"daily_start":"2026-12-03","end":"2026-12-03"}),
                         "COST",["2026-12-03","2026-12-04"])

    def test_proposal_weekend_and_no_valid_session_before_expiry(self):
        market.refresh_market(now=self.at)
        _, source = market.prices_as_of("COST", self.at, require_observed=True)
        result = market.proposal_session(source, self.at, self.at + timedelta(days=1))
        self.assertEqual(result, dict(state="closed", next_open_at="2026-12-07T14:30:00+00:00",
                                      in_regular_session=False, valid_before_expiry=False))
        self.assertTrue(market.proposal_session(source, self.at, "2026-12-07T14:30:01Z")["valid_before_expiry"])
        self.assertFalse(market.proposal_session(source,self.at,result["next_open_at"])["valid_before_expiry"])
        self.assertIsNone(market.proposal_session(dict(archive="custom_pool"), self.at, self.at))
        self.assertIsNone(market.proposal_session(source | dict(manifest_sha256="absent"), self.at, self.at))

    def test_proposal_weekday_and_half_day_use_locked_calendar(self):
        market.refresh_market(now=self.at)
        _, source = market.prices_as_of("COST", self.at)
        active = market.proposal_session(source, "2026-12-07T14:30:00Z", "2026-12-07T15:00:00Z")
        self.assertEqual(active, dict(state="open", next_open_at="2026-12-08T14:30:00+00:00",
                                      in_regular_session=True, valid_before_expiry=True))
        early = market.proposal_session(source,"2026-11-27T18:00:00Z","2026-11-28T16:00:00Z")
        self.assertEqual(early["state"],"closed")
        self.assertEqual(early["next_open_at"],"2026-11-30T14:30:00+00:00")
        self.assertTrue(market.proposal_session(source,"2026-10-27T13:30:00Z","2026-10-27T14:00:00Z")["in_regular_session"])
