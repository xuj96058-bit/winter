"""Historical, non-executable panels. Preserve IDs across delistings, validate session topology."""

from __future__ import annotations

import csv
import tempfile
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pyarrow as pa
import pyarrow.parquet as pq

from .acquire import bars_items
from .equities import VALID, check_inputs, duplicates
from .store import Store, sqlfile

SIP = "Alpaca SIP · public Liang archive"
ARCH = "Liang historical research · 2026-09 vintage"
NY = ZoneInfo("America/New_York")


def history(root, raw, install):
    with Store(root, "history") as s:
        c = s.conn
        files = check_inputs(
            s, [v for v in bars_items(raw, False) if v[1].parent.name not in ("1m", "30m")]
        )
        if len(files) != 15:
            raise ValueError("Historical data incomplete")
        p = raw / "r3_data/us"

        def data(name):
            return "read_parquet(" + sqlfile(p / name) + ")"

        merged = data("daily_merged.parquet")
        c.execute(f"""create temp view daily as select ticker as symbol,date::date as day,date::date available_on,
             source,open,high,low,close,volume,adj_close,adj_factor,aopen,ahigh,alow,aclose,
             coalesce(({VALID}) and adj_close>0 and isfinite(adj_close),false) as valid from {merged}""")
        duplicates(c, "daily")
        s.add(
            "us_history",
            "select * from daily order by symbol,day",
            provider="Yahoo + Alpaca · Liang",
            basis="Quoted and adjusted columns kept separate · source per row · historical IDs",
        )
        s.audit["additional_ids_and_rows"] = c.execute(
            "select count(distinct symbol),count(*) from daily where source='alpaca'"
        ).fetchall()[0]
        s.add(
            "us_sip_day",
            f"""select ticker symbol,date::date as day,date::date available_on,
            sym as vendor_code,seg as segment,raw_close,open,high,low,close,volume,adj_close,aopen,ahigh,alow,aclose
            from {data("build_alpaca/alpaca_daily.parquet")} order by symbol,day""",
            provider=SIP,
            basis="Daily SIP · vendor calibration may reference Yahoo · adjustments retained",
        )
        s.add(
            "us_actions",
            f"""select ticker as symbol,date::date as day,date::date available_on,dividend,split
            from {data("corp_actions.parquet")} order by symbol,day""",
            provider="Yahoo · Liang",
            basis="Ex-date observations, not announcements",
        )
        s.add(
            "us_segments",
            f"""select id as symbol,sym as vendor_code,seg as segment,
            "start"::date as day,"start"::date available_on,"end"::date through_day,
            "asof" as asof_original,nullif("asof",'-')::date query_asof,
            sp,ndx from read_csv({sqlfile(p.parent / "us_min/symbol_map.csv")},header=true,sample_size=-1)""",
            provider=ARCH,
            basis="Per-issue vendor request intervals · end is not proof of delisting or cash payout",
        )
        mem = data("membership.parquet")
        c.execute(f"""create temp view joined as select m.ticker as symbol,m.date::date as day,m.date::date available_on,
                  m.sp500,m.ndx100,d.source,coalesce(d.valid and d.volume>0,false) as has_price
              from {mem} m left join daily d on m.date=d.day and m.ticker=d.symbol where m.sp500 or m.ndx100""")
        s.add(
            "us_universe",
            "select * from joined order by day,symbol",
            provider=ARCH,
            basis="Reconstructed membership · missing observations retained · never an order universe",
        )
        s.add(
            "us_missing",
            f"""select symbol,min(day) as day,min(day) available_on,max(day) last_member,
              count(*) member_days,count(*) filter(where not has_price) missing_days,
              count(*) filter(where has_price and source='alpaca') sip_days,
              count(*) filter(where has_price and source='yahoo') yahoo_days
              from {s.ref("us_universe")} group by symbol""",
            provider=ARCH,
            basis="Retrospective diagnostics by historical ID",
        )
        s.audit["by_price_provider"] = c.execute(f"""select source, count(*),count(*) filter(where sp500),
                  count(*) filter(where ndx100) from {s.ref("us_universe")} group by 1""").fetchall()
        s.audit["period_2016"] = c.execute(f"""select count(*),count(*) filter(where not has_price),
                  count(*) filter(where has_price and source='alpaca') from {s.ref("us_universe")} where day>='2016-01-01'""").fetchall()[0]
        return s.publish()


def calendar(p):
    sessions = []

    def stamp(day, field):
        t = datetime.fromisoformat(str(day) + "T" + field).replace(tzinfo=NY)
        return int(t.timestamp() * 1000)

    for row in pq.read_table(p).to_pylist():
        d = row["date"].date()
        sessions.append(dict(day=d, start_ms=stamp(d, row["rth_open"]), stop_ms=stamp(d, row["rth_close"])))
    if len({r["day"] for r in sessions}) != len(sessions) or any(
        (r["stop_ms"] - r["start_ms"]) // 60000 not in (210, 390) for r in sessions
    ):
        raise ValueError("Invalid US calendar")
    return pa.Table.from_pylist(sessions)


def five_sql(dataset):
    """A bar exists only if exactly five distinct, valid, in-session minutes exist."""
    return f"""with slots as (
         select b.symbol,b.day,b.start_ms,((b.start_ms//300000)*300000) slot_ms,
                b.open,b.high,b.low,b.close,b.volume,b.vwap,b.trade_count,b.valid
         from {dataset} b join sessions s using(day) where b.session='rth'
           and b.start_ms>=s.start_ms and b.start_ms+60000<=s.stop_ms)
         select symbol,day,day available_on,slot_ms+300000 as end_ms,
              arg_min(open,start_ms) as open,max(high) as high,min(low) as low,
              arg_max(close,start_ms) as close,sum(volume)::bigint as volume,
              sum(trade_count)::bigint as trade_count,
              case when count(vwap)=5 then sum(vwap::double*volume)/nullif(sum(volume),0) end as vwap
         from slots group by symbol,day,slot_ms
         having count(*)=5 and count(distinct start_ms)=5 and bool_and(valid) and bool_and(start_ms%60000=0)"""


def intraday(root, raw, install):
    """Bounded memory · a complete failed build never changes the previous version."""
    with Store(root, "intraday") as s:
        c = s.conn
        base = raw / "r3_data/us_min"
        items = list(bars_items(raw, False))
        check_inputs(
            s,
            [
                x
                for x in items
                if x[1].name
                in (
                    "MANIFEST_1m.csv",
                    "MANIFEST_30m.csv",
                    "calendar.parquet",
                    "close_flags_1m.parquet",
                    "close_flags_30m.parquet",
                )
            ],
        )
        c.register("sessions", calendar(base / "calendar.parquet"))
        s.add(
            "us_sessions",
            """select 'US' symbol,day,day available_on,start_ms,stop_ms,
            ((stop_ms-start_ms)//60000) expected from sessions order by day""",
            provider=SIP,
            basis="Regular session · open inclusive, close exclusive, UTC ms",
        )
        for period in ("1m", "30m"):
            files = check_inputs(s, [x for x in items if x[1].parent.name == period])
            with (base / ("MANIFEST_" + period + ".csv")).open(encoding="utf-8-sig", newline="") as f:
                expected = {r["id"]: int(r["rows"]) for r in csv.DictReader(f)}
            actual = {p.stem: pq.ParquetFile(p).metadata.num_rows for p in files}
            if expected != actual:
                raise ValueError("Inventory mismatch " + period)
            s.audit[period + "_ids"] = len(files)
            # The supplied bars lie in 04:00–20:00 New York. UTC minus 4 hours
            # stays on the correct Eastern calendar DATE even in winter.
            with tempfile.TemporaryDirectory(dir=root / "scratch") as tmp:
                tmp = Path(tmp)
                for j in range(0, len(files), 10):
                    batch = files[j : j + 10]
                    sql = " union all ".join(
                        f"""select '{p.stem}' as symbol,
                       epoch_ms(ts) as start_ms,(epoch_ms(epoch_ms(ts)-14400000))::date as day,
                       session::varchar as session,open,high,low,close,volume,trade_count,vwap,
                       coalesce(({VALID}) and volume>0 and trade_count>0,false) as valid
                       from read_parquet({sqlfile(p)})"""
                        for p in batch
                    )
                    outfile = tmp / f"chunk{j}.parquet"
                    c.execute(f"""copy (select *,day available_on from ({sql})) to {sqlfile(outfile)}
                         (format parquet,compression zstd,row_group_size 65536)""")
                    if period == "1m":
                        q = five_sql(f"read_parquet({sqlfile(outfile)})")
                        c.execute(f"""copy ({q} order by symbol,end_ms) to {sqlfile(tmp / f"five{j}.parquet")}
                           (format parquet,compression zstd,row_group_size 65536)""")
                    if j % 100 == 0:
                        print("processed", period, j + len(batch), len(files), flush=True)
                s.add(
                    "us_sip_" + period,
                    f"select * from read_parquet({sqlfile(tmp / 'chunk*.parquet')})",
                    provider=SIP,
                    basis="Split/dividend adjusted · UTC start_ms · all available sessions, research only",
                )
                if s.pending["us_sip_" + period]["rows"] != sum(expected.values()):
                    raise ValueError("Dropped minutes")
                if period == "1m":
                    s.add(
                        "us_sip_5m",
                        f"select * from read_parquet({sqlfile(tmp / 'five*.parquet')})",
                        provider=SIP,
                        basis="Adjusted · end_ms UTC · five distinct valid regular minutes only",
                    )
        bar5 = s.ref("us_sip_5m")
        daily = s.ref("us_sip_day")
        flags = sqlfile(base / "qa/close_flags_1m.parquet")
        s.add(
            "us_intraday_checks",
            f"""with agg as (
               select symbol,day,count(*) n,min(end_ms) first_ms,max(end_ms) last_ms,
                      arg_max(close,end_ms) last_close from {bar5} group by symbol,day)
             select a.*,day available_on, (s.stop_ms-s.start_ms)//300000 expected5,
               a.n=expected5 and a.first_ms=s.start_ms+300000 and a.last_ms=s.stop_ms as complete,
               10000*(last_close/nullif(d.aclose,0)-1) as close_gap_bps,
               f.ticker is not null as upstream_flag
             from agg a join sessions s using(day) left join {daily} d using(symbol,day)
             left join read_parquet({flags}) f on a.symbol=f.ticker and a.day=f.date
             order by a.symbol,a.day""",
            provider=SIP,
            basis="Topology and same-source adjusted close only · not independent",
        )
        checks = s.ref("us_intraday_checks")
        s.audit["stock_days"] = c.execute(
            f"select count(*),sum(complete::int),sum(upstream_flag::int) from {checks}"
        ).fetchall()[0]
        if (install / "data/evidence_repair/per-session.csv").exists():
            s.add(
                "gap_recheck",
                f"""select g.symbol,g.day,g.available_on,g.status,g.basis_match,g.paired_match,
                    a.n,a.expected5,a.complete,a.close_gap_bps,a.upstream_flag
                    from {s.ref("us_gaps")} g left join {checks} a using(symbol,day)""",
                provider=SIP + " + Winter",
                basis="Compare only · includes missing sessions · same archive lineage, no override",
            )
        return s.publish()
