"""Resolve specific missing Hong Kong sessions using an independently stored Tencent quote sample."""

import csv
import hashlib
import json
import os
import re
import time
from datetime import date, datetime, timedelta
from zoneinfo import ZoneInfo

import pyarrow as pa

from .ak_reader import code_for
from .store import Store
from .updates import ohlcv

SAMPLE = ("00388", "00659", "00917", "02888", "00853", "02252", "02555", "02525", "00700")
NOTICES = (
    ("0853.HK", "2026-09-01", "2026-12-15", "suspension", "2026/1215/2026121501566_c.pdf"),
    ("2252.HK", "2026-09-01", "2026-12-15", "suspension", "2026/1215/2026121501473.pdf"),
    ("2555.HK", "2026-10-13", "2026-10-14", "suspension", "2026/1014/2026101401317.pdf"),
    ("2525.HK", "2026-07-10", "2026-07-10", "share_subdivision", "2026/0710/2026071000019.pdf"),
)
BASE = "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get"


def universe(raw):
    from .acquire import digest
    from .equities import HASHES

    path = raw / "hk.csv"
    if digest(path) != HASHES["hk.csv"]:
        raise ValueError("Unrecognized HK list")
    with path.open(encoding="utf-8-sig", newline="") as f:
        codes = {
            r["ticker"].split(".")[0].zfill(5)
            for r in csv.DictReader(f)
            if r["market"] == "HK"
            and r["date"] >= "2026-07-01"
            and re.fullmatch(r"[0-9]{4}[.]HK", r["ticker"])
        }
    if len(codes) != 326:
        raise ValueError("Invalid Hong Kong list")
    return sorted(codes)


def download(raw):
    import time

    from ..lab_data_sources import _request

    folder = raw / "hk_final"
    folder.mkdir(exist_ok=True, parents=True)
    for code in universe(raw):
        key = "hk" + code
        path = folder / (key + ".json")
        if path.is_file():
            continue
        time.sleep(3)
        payload, _ = _request(
            code, "Tencent Finance", BASE, {"param": f"{key},day,2026-07-01,2026-12-17,640,"}
        )
        if not json.loads(payload)["data"][key]["day"]:
            raise ValueError("Empty HK quote history")
        with path.open("xb") as f:
            f.write(payload)


def _prices(payload, code, start, stop):
    key = "hk" + code
    r = json.loads(payload)
    if r.get("code") != 0 or key not in r.get("data", {}):
        raise ValueError("HK instrument unavailable")
    issue = r["data"][key]
    qt = issue["qt"][key]
    if qt[2] != code or "HKD" not in qt:
        raise ValueError("HK instrument mismatch")
    seen = set()
    bars = []
    symbol = code.lstrip("0").zfill(4) + ".HK"
    for row in issue.get("day", []):
        d = date.fromisoformat(row[0])
        if d in seen or not start <= d <= stop or d.weekday() >= 5:
            raise ValueError("HK date mismatch")
        seen.add(d)
        bar = ohlcv(dict(zip(("open", "close", "high", "low", "volume"), row[1:6], strict=True)))
        if bar["volume"] > 0:
            bars.append(dict(symbol=symbol, day=d, available_on=d, **bar))
    return bars


def _original(s, raw):
    bars = []
    codes = [
        r[0].split(".")[0].zfill(5)
        for r in s.conn.execute(f"""select distinct symbol from {s.ref("hk_daily")}
            where day>='2026-07-01' order by symbol""").fetchall()
    ]
    if len(codes) != 326:
        raise ValueError("Incomplete HK symbol set")
    missing = []
    for code in codes:
        key = "hk" + code
        path = raw / "hk_final" / (key + ".json")
        stop = date(2026, 12, 17)
        if not path.is_file() and code in SAMPLE:
            path = raw / "hk_review" / (key + ".json")
            stop = date(2026, 12, 16)
        if not path.is_file():
            missing.append(code)
            continue
        s.source(path, BASE + "?param=" + key + ",day,2026-07-01," + str(stop) + ",640,")
        bars.extend(_prices(path.read_bytes(), code, date(2026, 7, 1), stop))
    if len(missing) > 20:
        raise ValueError("Incomplete Tencent snapshot")
    s.audit.update(no_response=missing)
    return bars


def refresh(root, symbols, start, end):
    """Manual, bounded update of the independent HK quote series."""
    if os.getenv("WINTER_ISOLATED_TEST") == "1":
        raise ValueError("No network in test mode")
    if not isinstance(symbols, list) or not 1 <= len(symbols) <= 32:
        raise ValueError("Use 1–32 HK symbols")
    codes = [code_for(s)[1] for s in symbols]
    if len(set(codes)) != len(codes):
        raise ValueError("Duplicate HK symbol")
    now = datetime.now(ZoneInfo("Asia/Hong_Kong"))
    latest = now.date() - timedelta(days=int(now.hour < 17))
    first, stop = date.fromisoformat(start), date.fromisoformat(end)
    if not 0 <= (stop - first).days <= 365 or first < date(2000, 1, 1) or stop > latest:
        raise ValueError("Use a completed HK interval of up to one year")
    from ..lab_data_sources import _request

    with Store(root, "hk_review") as s:
        if not {"hk_tencent", "hk_daily", "ak_daily", "ak_coverage"} <= s.snapshot["tables"].keys():
            raise ValueError("Initial HK sources required")
        symbols_installed = {
            r[0] for r in s.conn.execute("select symbol from " + s.ref("ak_coverage")).fetchall()
        }
        if any(code.lstrip("0").zfill(4) + ".HK" not in symbols_installed for code in codes):
            raise ValueError("Choose HK tickers from the comparison universe")
        bars = []
        missing = []
        lag = []
        for i, code in enumerate(codes):
            if i:
                time.sleep(3)
            key = "hk" + code
            payload, url = _request(
                code, "Tencent Finance", BASE, {"param": f"{key},day,{first},{stop},640,"}
            )
            rows = _prices(payload, code, first, stop)
            s.inputs.append(
                dict(
                    file=key + ".json",
                    source=url,
                    bytes=len(payload),
                    sha256=hashlib.sha256(payload).hexdigest(),
                )
            )
            if not rows:
                missing.append(code)
                continue
            if max(r["day"] for r in rows) < stop:
                lag.append(rows[0]["symbol"])
            bars.extend(rows)
        if not bars:
            raise ValueError("No valid HK sessions returned. Prior data retained.")
        s.audit.update(no_response=missing, earlier_end=lag, requested_end=str(stop))
        version = _publish(s, bars)
        return dict(version=version, rows=len(bars), missing=missing, earlier_end=lag)


def checks(root, raw, install):
    with Store(root, "hk_review") as s:
        bars = None if "hk_tencent" in s.snapshot["tables"] else _original(s, raw)
        return _publish(s, bars)


def _publish(s, bars):
    old = s.snapshot["tables"].get("hk_tencent")
    if bars is None:
        # Recompute the comparison after an AKShare update without replacing newer quotes.
        s.ref("hk_tencent")
        s.pending["hk_tencent"] = {k: v for k, v in old.items() if k != "version"}
    else:
        s.conn.register("review_prices", pa.Table.from_pylist(bars))
        prices = "select * from review_prices"
        if old:
            prices += f" union all by name select * from {s.ref('hk_tencent')} anti join review_prices using(symbol,day)"
        s.add(
            "hk_tencent",
            prices + " order by symbol,day",
            provider="Tencent Finance · Winter",
            basis="HKD · quoted prices · volume in vendor units · targeted coverage",
        )
    s.add(
        "hk_review",
        f"""with ak as (
              select symbol,day,close from {s.ref("ak_daily")} where valid and market='HK'
              qualify row_number() over(partition by symbol,day order by received_at desc,provider desc)=1),
          paired as (
               select t.symbol,t.day,t.available_on,t.close as tencent_close,a.close as ak_close,
                 y.close as yahoo_close,10000*(t.close/nullif(a.close,0)-1) as ak_gap_bps,
                 10000*(t.close/nullif(y.close,0)-1) as yahoo_gap_bps
               from {s.ref("hk_tencent")} t left join ak a using(symbol,day)
                   left join {s.ref("hk_daily")} y using(symbol,day)),
          checks as (
             select *,count(ak_close) over prior as overlap_days,
                countif(abs(ak_gap_bps)>10 or abs(yahoo_gap_bps)>10) over prior conflicts
                from paired window prior as
                  (partition by symbol order by day rows between unbounded preceding and current row))
          select *,case when conflicts>0 then 'review'
                when ak_close is null and yahoo_close is null and overlap_days>=5 then 'supplement'
                when ak_close is not null then 'paired' else 'no_overlap' end as status
          from checks order by symbol,day""",
        provider="Tencent / Sina / Yahoo HK",
        basis="Supplement only after 5 comparable days with no earlier closes over 10 bp apart",
    )
    actions = []
    for sym, day, published, kind, link in NOTICES:
        pub = date.fromisoformat(published)
        actions.append(
            dict(
                symbol=sym,
                day=date.fromisoformat(day),
                document_day=pub,
                available_on=pub + timedelta(days=1),
                event=kind,
                reference="https://www1.hkexnews.hk/listedco/listconews/sehk/" + link,
            )
        )
    s.conn.register("manual_actions", pa.Table.from_pylist(actions))
    s.add(
        "hk_notices",
        "select * from manual_actions order by symbol",
        provider="HKEXnews · issuer filings",
        basis="Selected explanatory notices only · event date and publication separated · verify resumption independently",
    )
    s.add(
        "hk_coverage",
        f"""with summary as (select symbol,min(day) first_tencent,max(day) last_tencent,
              count(*) n_tencent,countif(status='supplement') supplements,
              countif(abs(ak_gap_bps)>10 or abs(yahoo_gap_bps)>10) as discrepancies
              from {s.ref("hk_review")} group by 1)
          select a.symbol,greatest(a.day,t.last_tencent) as day,
             greatest(a.day,t.last_tencent,n.available_on) as available_on,
             a.bars as n_ak,a.day as last_ak,t.* exclude(symbol),a.status as ak_status,
             n.event,n.day as event_date,n.reference
          from {s.ref("ak_coverage")} a left join summary t using(symbol)
               left join {s.ref("hk_notices")} n using(symbol)
          where a.market='HK' order by a.symbol""",
        provider="Winter · HK source audit",
        basis="Last observed price by provider · discrepancies and selected HKEX notices only",
    )
    return s.publish()
