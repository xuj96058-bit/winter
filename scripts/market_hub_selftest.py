"""Offline regression checks for the isolated market interpreter. No user data."""

from __future__ import annotations

import asyncio
import os
import socket
import sys
import unittest
from datetime import UTC, date, datetime
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
os.environ["WINTER_ISOLATED_TEST"] = "1"
for k in ("SEC_USER_AGENT", "APCA_API_KEY_ID", "APCA_API_SECRET_KEY", "EDGAR_IDENTITY"):
    os.environ.pop(k, None)
from winter_agents.market_hub import alpaca_feed as ap
from winter_agents.market_hub import archive, members, query, store, updates
from winter_agents.market_hub import edgar_feed as ed

ASC = "0000001234-25-000001"
ANCHOR = date(2025, 1, 3)
TEST_BAR = dict(
    symbol="AAPL",
    timestamp=datetime(2025, 1, 3, 14, 30, tzinfo=UTC),
    open=100.0,
    high=101.0,
    low=99.0,
    close=100.5,
    volume=1100.0,
    trade_count=12,
    vwap=100.2,
)
META = dict(cik="0000001234", filed_at=date(2025, 1, 6), available_on=date(2025, 1, 7), accession=ASC)


class Local(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        connect = socket.socket.connect

        def loopback(sock, address):
            if not isinstance(address, tuple) or address[0] not in ("127.0.0.1", "::1"):
                raise AssertionError("No external network in offline tests")
            return connect(sock, address)

        self.enterContext(patch.object(socket.socket, "connect", new=loopback))
        ed.setup(self.root)

    def table(self, n=1):
        with store.Store(self.root, "sample") as s:
            s.add(
                "quotes",
                f"select 'X' symbol,date '2025-01-01' as day,date '2025-01-03' available_on,{n} as close",
                provider="fixture",
                basis="synthetic",
            )
            return s.publish()

    def test_offline_default(self):
        with self.assertRaisesRegex(ValueError, "credentials"):
            ap.ingest(self.root, ["AAPL"])
        with self.assertRaisesRegex(ValueError, "contact"):
            ed.ingest(self.root, "1234", "form4")
        self.assertFalse((self.root / "catalog.json").exists())

    def test_cannot_submit_sql_or_path(self):
        self.table()
        for inp in [
            dict(sql="select 1"),
            dict(table="../../data"),
            dict(table="quotes", symbol="X' OR 1=1 --"),
            dict(table="quotes", limit=999999),
            dict(table="quotes", limit=True),
            dict(table="quotes", session="rth"),
            dict(table="quotes", known_at="2025-01-04"),
            dict(table="quotes", end="2099-01-01"),
        ]:
            with self.subTest(inp=inp), self.assertRaises(ValueError):
                query.run(self.root, inp)

    def test_cutoff_and_determinism(self):
        self.table()
        p = dict(table="quotes", end="2025-01-02")
        self.assertFalse(query.run(self.root, p)["rows"])
        p["cutoff"] = "2025-01-03"
        r = query.run(self.root, p)
        self.assertEqual(r["rows"][0]["close"], 1)
        self.assertFalse(r["execution_approved"])
        self.assertEqual(r, query.run(self.root, p))
        with self.assertRaises(ValueError):
            query.run(self.root, dict(p, known_at="2025-01-05T00:00:00Z"))

    def test_version_tampering_and_rollback(self):
        self.table()
        manifest = store.catalog(self.root)
        with self.assertRaises(ValueError), store.Store(self.root, "sample") as s:
            s.add(
                "quotes",
                "select null as symbol,current_date as day,current_date as available_on",
                provider="",
                basis="",
            )
        self.assertEqual(manifest, store.catalog(self.root))
        self.assertEqual(store.verify(self.root), {"quotes": 1})
        p = store.table_path(self.root, manifest["tables"]["quotes"])
        raw = bytearray(p.read_bytes())
        raw[8] ^= 1
        p.write_bytes(raw)
        with self.assertRaisesRegex(ValueError, "hash mismatch"):
            store.verify(self.root)

    def test_replay_prior_inventory(self):
        first = self.table()
        stamp = datetime.now(UTC).isoformat()
        self.table(2)
        r = query.run(self.root, dict(table="quotes", known_at=stamp))
        self.assertEqual(r["rows"][0]["close"], 1)
        self.assertEqual(r["inputs"]["quotes"]["version"], first)
        self.assertEqual(query.run(self.root, dict(table="quotes"))["rows"][0]["close"], 2)

    def test_bad_receipt(self):
        v = self.table()
        (self.root / "receipts" / (v + ".json")).write_text("{}")
        with self.assertRaisesRegex(ValueError, "(?i)receipt"):
            query.run(self.root, dict(table="quotes"))

    def test_concurrent_replacement(self):
        self.table()
        with store.Store(self.root, "copy") as s:
            s.add("derived", "select * from " + s.ref("quotes"), provider="test", basis="test")
            self.table(2)
            with self.assertRaisesRegex(ValueError, "changed"):
                s.publish()
        self.assertNotIn("derived", store.catalog(self.root)["tables"])

    def test_constituent_intervals(self):
        changes = {date(2020, 1, 1): [{"A"}, {"A", "B"}], date(2020, 2, 1): [{"C", "B"}]}
        spans = members.compress(changes, date(2020, 3, 1), "th", "SPX")
        self.assertEqual(next(k for k in spans if k[0] == "A")[4], date(2020, 1, 31))
        self.assertEqual(len(spans), 3)

    def test_complete_five_minutes_only(self):
        with store.connect(self.root) as c:
            c.execute(
                "create table sessions as select date '2025-01-03' as day,0 as start_ms,600000 as stop_ms"
            )
            c.execute("""create table bars as select date '2025-01-03' as day,'X' symbol,'rth' as session,
                  i*60000 as start_ms,10+i as open,11+i high,9+i low,10+i as close,true valid,
                  100 volume,10 trade_count,10+i vwap from range(9) t(i)""")
            result = c.execute(archive.five_sql("bars")).fetchall()
            self.assertEqual(len(result), 1)
            self.assertEqual(result[0][3:9], (300000, 10, 15, 9, 14, 500))
            c.execute("insert into bars select * from bars where start_ms=0")
            self.assertFalse(c.execute(archive.five_sql("bars")).fetchall())

    def test_historical_request_uses_sip(self):
        from alpaca.data.enums import Adjustment, DataFeed
        from alpaca.data.models import Bar

        bar = Bar(
            symbol="AAPL",
            raw_data=dict(t=TEST_BAR["timestamp"], o=100, h=101, l=99, c=100.5, v=1100, n=12, vw=100.2),
        )

        def get(req):
            self.assertEqual(req.feed, DataFeed.SIP)
            self.assertEqual(req.adjustment, Adjustment.RAW)
            return SimpleNamespace(data={"AAPL": [bar]})

        args = (SimpleNamespace(get_stock_bars=get), ["AAPL"], "1m", "2025-01-03", "2025-01-03")
        rows = ap._history(*args)
        self.assertEqual(rows[0]["day"], ANCHOR)
        ap.persist(self.root, ["AAPL"], "history", rows)
        ap.persist(self.root, ["AAPL"], "history", rows)
        self.assertEqual(store.verify(self.root), {"alpaca_bars": 1})
        with self.assertRaises(ValueError):
            ap._history(*args[:3], "2025-01-01", "2025-06-30")

    def test_latest_and_bounded_stream(self):
        from alpaca.data.enums import DataFeed
        from alpaca.data.models import Quote, Trade

        quote = Quote(
            symbol="AAPL", raw_data=dict(t=TEST_BAR["timestamp"], bp=99.0, ap=101.0, bs=100, **{"as": 101})
        )
        trade = Trade(symbol="AAPL", raw_data=dict(t=TEST_BAR["timestamp"], p=100.0, s=60, i=31))

        def response(req, item):
            self.assertEqual(req.feed, DataFeed.IEX)
            return {"AAPL": item}

        cli = SimpleNamespace(
            get_stock_latest_quote=lambda req: response(req, quote),
            get_stock_latest_trade=lambda req: response(req, trade),
        )
        events = ap._latest(cli, ["AAPL"])
        ap.persist(self.root, ["AAPL"], "latest", events)

        class Stream:
            stopped = False

            def subscribe_quotes(self, fn, *args):
                self.quote = fn

            def subscribe_trades(self, fn, *args):
                self.trade = fn

            def subscribe_bars(self, fn, *args):
                self.bar = fn

            def run(self):
                asyncio.run(self.quote(quote))
                asyncio.run(self.trade(trade))
                asyncio.run(self.bar(SimpleNamespace(**TEST_BAR)))

            def stop(self):
                self.stopped = True

        stream = Stream()
        data = ap._stream(stream, ["AAPL"], 2)
        self.assertTrue(stream.stopped)
        ap.persist(self.root, ["AAPL"], "stream", data)
        self.assertEqual(store.verify(self.root), {"alpaca_events": 3})
        self.assertEqual(len(query.run(self.root, dict(table="alpaca_events", kind="quote"))["rows"]), 1)

    def test_reject_wrong_symbol_crossed_and_bad_price(self):
        with self.assertRaises(ValueError):
            ap.normalize_bar(SimpleNamespace(**TEST_BAR), ["MSFT"], "1d")
        with self.assertRaises(ValueError):
            updates.ohlcv(dict(TEST_BAR, low=120))
        quote = SimpleNamespace(**TEST_BAR, bid_price=102, ask_price=101, bid_size=10, ask_size=10)
        self.assertFalse(ap._event("quote", quote, ["AAPL"])["valid"])
        for names in [["*"], ["AAPL/A"], ["AAPL"] * 31]:
            with self.assertRaises(ValueError):
                ap._symbols(names)

    def test_akshare_preserves_history_and_rejects_conflicts(self):
        x = dict(
            symbol="0700.HK",
            market="HK",
            currency="HKD",
            day="2025-01-03",
            open=100,
            close=101,
            high=102,
            low=98,
            volume=1000,
            provider="AKShare/sina",
            volume_unit="vendor",
        )
        p = dict(akshare="1.20.73", start="2025-01-01", end="2025-01-10", errors={}, data=[x])
        updates.ak_import(self.root, [p])
        with self.assertRaises(ValueError):
            updates.ak_import(self.root, [dict(p, data=[x, dict(x, close=102)])])
        updates.ak_import(self.root, [dict(p, data=[dict(x, day="2025-01-06")])])
        self.assertEqual(store.verify(self.root), {"ak_daily": 2})
        with self.assertRaises(ValueError):
            updates.ak_import(self.root, [dict(p, data=[dict(x, day="2025-01-05")])])

    def test_us_hk_only_and_resume_after_lag(self):
        from winter_agents.market_hub import bulk
        from winter_agents.market_hub.ak_reader import code_for
        from winter_agents.market_hub.us_sina import US_CODE

        self.assertEqual(code_for("0700.HK"), ("HK", "00700"))
        for invalid in ["600000.SH", "000001.SZ", "0000.HK", "AAPL", "../X"]:
            with self.assertRaises(ValueError):
                code_for(invalid)
        for invalid in ["HK.00700", "0700.HK", "600000.SH", "A/B"]:
            self.assertNotRegex(invalid, "^" + US_CODE + "$")
        with self.assertRaises(ValueError):
            bulk.plan(self.root, "CN")
        with store.Store(self.root, "local") as s:
            s.add(
                "us_current",
                """select 'AAPL' symbol, date '2025-01-03' as day,
                date '2025-01-03' as available_on, 103 raw_close, 700 volume""",
                provider="local",
                basis="USD",
            )
            s.publish()
        packet = dict(
            symbol="AAPL",
            vendor_code="AAPL",
            akshare="1.20.73",
            first_day="2025-01-03",
            end="2025-01-06",
            received_at="2025-01-08T02:00:00Z",
            bars=[["2025-01-03", 100, 105, 98, 103, 500]],
        )
        params = self.root, self.root / "incoming", self.root, "US", "2025-01-06"
        with patch.object(bulk, "_capture") as fetch:
            self.assertEqual(bulk.sync(*params, preview=True)["requested"], 1)
            fetch.assert_not_called()
            fetch.return_value = ([packet], {})
            self.assertEqual(bulk.sync(*params)["pending_at_end"], 1)
            first_folder = fetch.call_args.args[1]
            fetch.return_value = (
                [dict(packet, bars=packet["bars"] + [["2025-01-06", 103, 107, 99, 106, 700]])],
                {},
            )
            self.assertEqual(bulk.sync(*params)["pending_at_end"], 0)
            self.assertNotEqual(first_folder, fetch.call_args.args[1])
            self.assertEqual(bulk.sync(*params, preview=True)["requested"], 0)
            self.assertEqual(fetch.call_count, 2)
        self.assertEqual(store.verify(self.root)["us_sina"], 2)
        with self.assertRaisesRegex(ValueError, "completed"):
            bulk.plan(self.root, "US", "2025-01-05")

    def test_hk_prices_keep_revisions_and_recheck(self):
        from winter_agents.market_hub import hongkong

        data = {
            "code": 0,
            "data": {
                "hk00700": {
                    "day": [["2025-01-03", 100, 100, 103, 99, 1000]],
                    "qt": {"hk00700": ["100", "name", "00700", "HKD"]},
                }
            },
        }

        def sample():
            return hongkong._prices(store.json_text(data), "00700", ANCHOR, ANCHOR)

        with store.Store(self.root, "archive") as s:
            s.add(
                "hk_daily",
                """select '0700.HK' symbol,date '2025-01-03' as day,date '2025-01-03' as available_on,
                  100 as close,true as valid""",
                provider="archive",
                basis="HKD",
            )
            s.publish()
        x = dict(
            symbol="0700.HK",
            market="HK",
            currency="HKD",
            day=str(ANCHOR),
            open=100,
            close=100,
            high=103,
            low=99,
            volume=1000,
            provider="AKShare/sina",
            volume_unit="vendor",
        )
        p = dict(akshare="1.20.73", start="2025-01-01", end="2025-01-10", errors={}, data=[x])
        updates.ak_import(self.root, [p])
        with store.Store(self.root, "hk_review") as s:
            hongkong._publish(s, sample())
        self.assertEqual(query.run(self.root, {"table": "hk_review"})["rows"][0]["status"], "paired")
        old = store.catalog(self.root)["updated_at"]
        data["data"]["hk00700"]["day"][0][2] = 102
        with store.Store(self.root, "hk_review") as s:
            hongkong._publish(s, sample())
        self.assertEqual(query.run(self.root, dict(table="hk_review"))["rows"][0]["status"], "review")
        self.assertEqual(
            query.run(self.root, dict(table="hk_tencent", known_at=old))["rows"][0]["close"], 100
        )
        updates.ak_import(self.root, [dict(p, data=[dict(x, day="2025-01-06")])])
        self.assertIn("hk_review", store.changed_inputs(self.root, store.catalog(self.root)))
        hongkong.checks(self.root, self.root, None)
        self.assertEqual(store.changed_inputs(self.root, store.catalog(self.root)), {})
        self.assertEqual(query.run(self.root, dict(table="hk_tencent"))["rows"][0]["close"], 102)
        self.assertEqual(store.verify(self.root)["hk_tencent"], 1)
        from winter_agents.market_hub.report import profile

        latest = profile(self.root)["hk_latest"][0]
        self.assertEqual(
            (
                latest["last_day"],
                latest["paired"],
                latest["second_only"],
                latest["close_match"],
                latest["review"],
            ),
            (date(2025, 1, 6), 0, 1, 0, 0),
        )
        data["data"]["hk00700"]["qt"]["hk00700"][2] = "00001"
        with self.assertRaisesRegex(ValueError, "mismatch"):
            sample()
        with self.assertRaisesRegex(ValueError, "test mode"):
            hongkong.refresh(self.root, ["0700.HK"], str(ANCHOR), str(ANCHOR))

    def test_invalid_roster_ranges_and_13f_publication_lag(self):
        self.table()
        for name in ["roster", "roster_diff"]:
            with self.assertRaisesRegex(ValueError, "one roster date"):
                query.run(self.root, dict(table=name, start="2025-01-02", end="2025-01-03"))
        with store.Store(self.root, "institutional") as s:
            s.add(
                "checks13f",
                """select '0000000123' as cik,d as day,acc as accession,
                '13F-HR' as form,null::varchar amendment_type,'N' amendment,true agrees,'N' as confidential_omitted,
                '13F HOLDINGS REPORT' report_type,f as filed_at,f+1 as available_on,'ok' as scale_check
                from (values (date '2024-09-30',date '2024-11-12','one'),
                             (date '2024-12-31',date '2025-02-14','two'),
                             (date '2025-03-31',date '2025-05-11','three')) t(d,f,acc)""",
                key="cik",
                provider="mock",
                basis="USD",
            )
            s.add(
                "holdings13f",
                """select '0000000123' as cik, day,available_on,'000000008' cusip,
                  'A' as share_class,accession,'XYZ' issuer,
                  case accession when 'one' then 100 when 'two' then 110 else 250 end shares,
                  1000 as usd,'' as option_side,'SH' share_unit from """
                + s.ref("checks13f"),
                key="cik",
                provider="mock",
                basis="USD",
            )
            s.publish()
        req = dict(table="manager_changes", symbol="123", end="2024-12-31", cutoff="2025-05-25")
        r = query.run(self.root, req)
        self.assertEqual(r["cutoff"], "2025-05-25")
        self.assertEqual(r["rows"][0]["share_change"], 10)
        with self.assertRaisesRegex(ValueError, "Two adjacent"):
            query.run(self.root, dict(req, cutoff="2025-02-14"))
        with self.assertRaisesRegex(ValueError, "eligible quarter"):
            query.run(self.root, dict(req, start="2025-01-01", end="2025-03-04"))

    def test_changed_dependencies(self):
        self.table()
        with store.Store(self.root, "recipe") as s:
            s.add("review", "select * from " + s.ref("quotes"), provider="test", basis="mock")
            s.publish()
        self.table()
        self.assertEqual(store.changed_inputs(self.root, store.catalog(self.root)), {})
        self.table(5)
        self.assertEqual(store.changed_inputs(self.root, store.catalog(self.root)), {"recipe": ["sample"]})
        rev = query.run(self.root, dict(table="review"))
        self.assertTrue(any("Stale review" in msg for msg in rev["notices"]))
        self.assertEqual(rev["rows"][0]["close"], 1)

    def test_us_update_without_automatic_currency_or_price_merge(self):
        from winter_agents.market_hub import us_recent

        with store.Store(self.root, "local") as s:
            s.add(
                "us_current",
                """select 'BRK-B' symbol,date '2025-01-03' as day,date '2025-01-03' available_on,
                  100 as raw_close,90 as close,500 volume""",
                provider="local",
                basis="mock",
            )
            s.publish()
        packet = dict(
            symbol="BRK-B",
            vendor_code="BRK.B",
            akshare="1.20.73",
            received_at="2025-01-10T12:00:00Z",
            first_day="2025-01-03",
            end="2025-01-06",
            bars=[["2025-01-03", 100, 101, 90, 100, 123], ["2025-01-06", 100, 102, 98, 101, 890]],
        )
        us_recent.publish(self.root, [packet], {})
        us_recent.compare(self.root)
        q = query.run(self.root, dict(table="price_sources", symbol="BRK-B", end="2025-01-06"))
        self.assertEqual([r["calendar_days_old"] for r in q["rows"]], [0, 3])
        self.assertEqual([r["adjusted_close"] for r in q["rows"]], [None, 90])
        q = query.run(
            self.root, dict(table="price_sources", symbol="BRK.B", end="2025-01-06", cutoff="2025-01-08")
        )
        self.assertEqual([r["calendar_days_old"] for r in q["rows"]], [2, 5])
        result = query.run(self.root, dict(table="us_sina_checks"))
        self.assertEqual([r["status"] for r in result["rows"]], ["single_source", "matched"])
        prior = store.catalog(self.root)
        for p in (
            dict(packet, vendor_code="OTHER"),
            dict(packet, bars=packet["bars"] * 2),
            dict(packet, end="2025-01-10"),
            dict(packet, bars=[["2025-01-03", 100, 0, 99, 101, 100]]),
        ):
            with self.assertRaises(ValueError):
                us_recent.publish(self.root, [p], {})
            self.assertEqual(store.catalog(self.root), prior)

    def test_persistent_ratio_is_retrospective_and_never_adjusts(self):
        from winter_agents.market_hub import us_recent

        with store.Store(self.root, "sample") as s:
            feed = """select 'AAPL' symbol,dt as day,dt as available_on,100 as volume
                      from (values (date '2025-01-06'),(date '2025-01-07'),(date '2025-01-08'),
                      (date '2025-01-09')) x(dt)"""
            s.add("us_current", f"select *,50.0 as raw_close from ({feed})", provider="one", basis="test")
            s.add(
                "us_sina",
                f"select *,case when day=date '2025-01-09' then 50 else 100 end as close from ({feed})",
                provider="two",
                basis="test",
            )
            s.publish()
        us_recent.compare(self.root)
        rows = query.run(self.root, dict(table="us_sina_checks"))["rows"]
        self.assertEqual([r["persistent_ratio"] for r in rows], [False, True, False, False])
        self.assertEqual([r["status"] for r in rows], ["matched", "review", "review", "review"])
        self.assertEqual(rows[1]["close_ratio"], 2)
        self.assertEqual(rows[1]["sina_close"], 100)
        self.assertEqual(rows[1]["winter_close"], 50)
        self.assertFalse(
            query.run(self.root, dict(table="us_sina_checks", end="2025-01-07"))["rows"][0][
                "persistent_ratio"
            ]
        )

    def test_issuer_alias_requires_identification(self):
        from winter_agents.market_hub.ownership import lookup_issuer

        with store.connect(self.root) as c:
            c.execute("""create table form4 as select 'REUSE' as symbol,cik,date '2025-01-03' as day,
               date '2025-01-04' as available_on from (values ('0000000001'),('0000000002')) as t(cik)""")
            with self.assertRaisesRegex(ValueError, "issuer_cik"):
                lookup_issuer(c, str, {}, "REUSE", ANCHOR, ANCHOR, date(2025, 1, 5), None)
            c.execute("create table financial_coverage as select 'REUSE' as symbol,'0000000002' cik")
            self.assertEqual(
                lookup_issuer(c, str, {"financial_coverage": 1}, "REUSE", ANCHOR, ANCHOR, ANCHOR, None),
                "0000000002",
            )
            self.assertEqual(lookup_issuer(c, str, {}, "", ANCHOR, ANCHOR, ANCHOR, "1"), "0000000001")
            with self.assertRaises(ValueError):
                lookup_issuer(c, str, {}, "REUSE", ANCHOR, ANCHOR, ANCHOR, "1")

    def test_disputed_constituents_never_drop_out(self):
        from winter_agents.market_hub.historical_panel import observations

        with store.connect(self.root) as c:
            c.execute("""create table i as select 'auto' as provider,'NDX' index_id,x as symbol,
                      date '2025-01-02' as day,date '2025-01-07' valid_to
                      from (values ('X'),('Y'),('Z'),('W')) t(x)""")
            c.execute("""create table ids as select 'NDX' index_id,x index_ticker,id as symbol,date '2025-01-02' as day,
                      date '2025-01-07' through_day from (values ('X','X~202501'),('Y','Y'),('Y','Y~202501'),('W','W')) t(x,id)""")
            c.execute("create table trading as select date '2025-01-03' as day")
            c.execute("""create table pool as select v as symbol,date '2025-01-03' as day,true ndx100,false sp500,
                       v<>'W' as has_price from (values ('X~202501'),('W'),('Y')) t(v)""")
            c.execute(
                """create table prices as select symbol,day,'archive' as source,3.0 as aclose,true valid,100 volume from pool"""
            )
            records = c.execute(observations("i", "ids", "trading", "pool", "prices")).fetchall()
            self.assertEqual(
                {r[4]: r[7] for r in records},
                {"X": "matched", "Y": "ambiguous", "Z": "no_mapping", "W": "missing_price"},
            )
            self.assertTrue(all(r[8] is None for r in records if r[4] != "X"))

    def test_actual_fiscal_period_and_duration(self):
        from winter_agents.market_hub.exact_periods import durations

        with store.connect(self.root) as c:
            cur = c.execute(
                "select "
                + durations()
                + """ from (values (true,NULL,NULL),
              (false,date '2025-01-01',91),(false,date '2025-01-01',371),(false,date '2025-01-01',73))
              t(instant,period_start,duration_days)"""
            )
            self.assertEqual([v[0] for v in cur.fetchall()], [0, 1, 4, None])

    def test_exact_period_revisions_and_conflict(self):
        with store.Store(self.root, "xbrl") as s:
            s.add(
                "xbrl_checks",
                """select 'TEST' symbol,'0000000001' cik,'revenue' metric,date '2024-12-28' as day,
              date '2024-09-29' as period_start,91 as duration_days,1 as quarters,'USD' as unit,'Revenue' as tag,'10-Q' as form,
              date '2024-12-31' statement_day,null::varchar accepted_utc,published as filed_at,
              published+1 as available_on,accession,amount,status
              from (values (date '2025-01-03','a',1,'month_rounding'),(date '2025-01-07','b',2,'different_value'))
              as t(published,accession,amount,status)""",
                provider="fixture",
                basis="test",
            )
            s.publish()
        params = dict(table="fundamentals", symbol="TEST", metric="revenue", quarters=1)
        first = query.run(self.root, dict(params, end="2025-01-03"))
        self.assertEqual(first["rows"], [])
        a = query.run(self.root, dict(params, end="2025-01-07"))["rows"][0]
        b = query.run(self.root, dict(params, end="2025-01-08"))["rows"][0]
        self.assertEqual((a["day"], a["statement_day"], a["amount"]), ("2024-12-28", "2024-12-31", 1))
        self.assertIsNone(b["amount"])
        self.assertEqual(b["accession"], "b")

    def test_independent_prices_and_missing_bars(self):
        from winter_agents.market_hub.five_minute_review import pairing

        with store.connect(self.root) as c:
            c.execute("""create table bars as select 'ABC' as symbol,date '2025-01-03' as day,
                      date '2025-01-03' available_on,i*300000 end_ms,100 as open,101 as close,1000 as volume
                      from range(1,5) t(i)""")
            c.execute("""create table sip as select * replace(50::double as open,
                      case when end_ms=600000 then 49 else 50.5 end as close) from bars where end_ms<900000""")
            c.execute(
                """create table daily as select 'ABC' symbol,date '2025-01-03' as day,101 raw_close,50.5 aclose"""
            )
            c.execute(
                """create table trading as select date '2025-01-03' as day,0 start_ms,900000 stop_ms"""
            )
            pairs = c.execute(pairing("bars", "sip", "daily", "trading")).fetchall()
            self.assertEqual(
                [r[-1] for r in pairs], ["matched", "return_gap", "no_sip_bar", "outside_session"]
            )

    def test_edgartools_xml_ownership(self):
        xml = b"""<ownershipDocument><documentType>4</documentType><issuer>
          <issuerCik>1234</issuerCik><issuerName>Test</issuerName><issuerTradingSymbol>TEST</issuerTradingSymbol>
          </issuer><nonDerivativeTable><nonDerivativeTransaction>
          <securityTitle><value>Class A</value></securityTitle><transactionDate><value>2025-01-03</value></transactionDate>
          <transactionCoding><transactionFormType>4</transactionFormType><transactionCode>P</transactionCode>
          <equitySwapInvolved>0</equitySwapInvolved></transactionCoding><transactionAmounts>
          <transactionShares><value>32</value></transactionShares><transactionPricePerShare><value>11</value></transactionPricePerShare>
          <transactionAcquiredDisposedCode><value>A</value></transactionAcquiredDisposedCode></transactionAmounts>
          <postTransactionAmounts><sharesOwnedFollowingTransaction><value>46</value></sharesOwnedFollowingTransaction></postTransactionAmounts>
          <ownershipNature><directOrIndirectOwnership><value>D</value></directOrIndirectOwnership></ownershipNature>
          </nonDerivativeTransaction></nonDerivativeTable></ownershipDocument>"""
        r = ed.parse4(xml, META)[0]
        self.assertEqual(r["symbol"], "TEST")
        self.assertEqual(float(r["shares"]), 32)
        with self.assertRaises(ValueError):
            ed.parse4(xml, dict(META, cik="0000099999"))

    def test_edgartools_xml_13f(self):
        xml = b"""<informationTable xmlns="http://www.sec.gov/edgar/document/thirteenf/informationtable">
        <infoTable><nameOfIssuer>TEST INC</nameOfIssuer><titleOfClass>COM</titleOfClass><cusip>123456789</cusip>
        <value>20000</value><shrsOrPrnAmt><sshPrnamt>500</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
        <investmentDiscretion>SOLE</investmentDiscretion></infoTable></informationTable>"""
        r = ed.parse13(xml, dict(META, period_end=date(2024, 12, 31)))[0]
        self.assertEqual((r["cusip"], r["shares"], r["reported_value"]), ("123456789", 500, 20000))

    def test_companyfacts_on_next_day(self):
        item = dict(accn=ASC, end="2024-12-31", filed="2025-01-03", form="10-K", val=42)
        obj = dict(cik=1234, facts={"us-gaap": {"Assets": dict(units={"USD": [item]})}})
        r = ed.company_rows(obj, "0000001234", store.now())[0]
        self.assertEqual((r["amount"], r["available_on"]), ("42", date(2025, 1, 4)))


if __name__ == "__main__":
    unittest.main(verbosity=2)
