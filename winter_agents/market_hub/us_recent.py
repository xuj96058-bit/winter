"""A second US end-of-day feed, for research. No blend of split bases."""

from __future__ import annotations

import hashlib
import json
import os
import re
import subprocess
from datetime import UTC, date, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from .store import Store, catalog, json_text
from .updates import merge, ohlcv
from .us_sina import US_CODE

SOURCE = "AKShare · Sina US"
BASIS = "USD · vendor unadjusted OHLC · reported volume · only prior New York dates"
KEYS = ("open", "high", "low", "close", "volume")


def records(packet):
    symbol = packet["symbol"]
    if (
        not re.fullmatch(US_CODE, symbol)
        or symbol.replace("-", ".") != packet["vendor_code"]
        or not re.fullmatch(r"[0-9]+\.[0-9]+\.[0-9]+", packet["akshare"])
    ):
        raise ValueError("Invalid US ticker mapping")
    captured = datetime.fromisoformat(packet["received_at"])
    start = date.fromisoformat(packet["first_day"])
    stop = date.fromisoformat(packet["end"])
    if (
        captured.tzinfo is None
        or captured > datetime.now(UTC)
        or stop >= captured.astimezone(ZoneInfo("America/New_York")).date()
        or start > stop
    ):
        raise ValueError("Invalid US snapshot dates")
    days = set()
    for row in packet["bars"]:
        d = date.fromisoformat(row[0])
        if not start <= d <= stop or d.weekday() >= 5 or d in days:
            raise ValueError("Invalid US session date")
        days.add(d)
        b = ohlcv(dict(zip(KEYS, row[1:], strict=True)))
        if not b["volume"]:
            raise ValueError("US volume is zero")
        yield dict(
            symbol=symbol,
            vendor_code=packet["vendor_code"],
            day=d,
            available_on=d,
            **b,
            received_at=packet["received_at"],
            provider=SOURCE,
        )
    if not days:
        raise ValueError("No US prices")


def publish(root, packets, errors):
    with Store(root, "sina_us") as s:
        rows = []
        skipped = {}
        ids = set()
        for packet in packets:
            symbol = packet["symbol"]
            if symbol in ids:
                raise ValueError("Repeated US packet")
            ids.add(symbol)
            rows.extend(records(packet))
            raw = json_text(packet).encode()
            s.inputs.append(
                dict(
                    source=SOURCE + " " + packet["akshare"],
                    file="US_" + symbol + ".json",
                    sha256=hashlib.sha256(raw).hexdigest(),
                    bytes=len(raw),
                )
            )
            if packet.get("rejected"):
                skipped[symbol] = packet["rejected"]
        if not rows:
            raise ValueError("No complete history received. Prior version retained.")
        merge(s, "us_sina", rows, "symbol,day", SOURCE, BASIS)
        s.audit.update(skipped=skipped, errors=errors, received=len(rows), tickers=len(ids))
        return dict(version=s.publish(), rows=len(rows), errors=errors)


def compare(root, raw=None, install=None):
    with Store(root, "sina_us_checks") as s:
        sina = s.ref("us_sina")
        winter = s.ref("us_current")
        s.add(
            "us_sina_checks",
            f"""with pairs as (
              select x.symbol,x.day,x.available_on,x.close as sina_close,y.raw_close as winter_close,
                     x.volume as sina_volume,y.volume as winter_volume,
                     case when y.raw_close>0 and y.volume>0 then x.close/y.raw_close end as close_ratio,
                     round((close_ratio-1)*10000,4) as gap_bps,
                     case when close_ratio is null then 'single_source'
                          when abs(gap_bps)>10 then 'review' else 'matched' end as status
              from {sina} x left join {winter} y using(symbol,day))
            select *,coalesce(status='review' and count(close_ratio) over w=3
                    and day-min(day) over w<=7 and min(abs(gap_bps)) over w>=100
                    and max(close_ratio) over w/min(close_ratio) over w<=1.001,false) as persistent_ratio
            from pairs window w as (partition by symbol order by day rows between 2 preceding and current row)
            order by symbol,day""",
            provider="Sina US / Yahoo Winter",
            basis="Close vs Winter raw_close (split basis). Gaps over 10 bp prompt review. A stable ratio is a clue, not an adjustment. No substitutions.",
        )
        checks = s.ref("us_sina_checks")
        s.add(
            "us_sina_coverage",
            f"""with periods as (
               select symbol,day,gap_bps,persistent_ratio,row_number() over(partition by symbol order by day desc) recency
               from {checks} where gap_bps is not null),
            qa as (select symbol,count(*) overlap_days,countif(abs(gap_bps)>10) flags,
                        countif(recency<=20 and abs(gap_bps)>10) recent_flags,max(day) last_overlap,
                        max(day) filter(where abs(gap_bps)>10) last_flagged,countif(persistent_ratio) flagged_ratio_days
                   from periods group by 1),
            independent as (select symbol,max(day) last_sina,arg_max(close,day) sina_close,count(*) bars
                             from {sina} group by 1),
            original as (select symbol,max(day) last_winter,arg_max(raw_close,day) winter_close
                         from {winter} group by 1)
            select coalesce(o.symbol,i.symbol) symbol,greatest(o.last_winter,i.last_sina) as day,
                    day as available_on,i.last_sina,o.last_winter,i.sina_close,o.winter_close,coalesce(i.bars,0) bars,
                    q.last_overlap,coalesce(q.overlap_days,0) overlap_days,q.flags,q.recent_flags,q.last_flagged,q.flagged_ratio_days,
                    case when i.last_sina is null then 'unavailable'
                         when q.recent_flags>0 then 'review'
                         when coalesce(q.overlap_days,0)<20 then 'short_overlap'
                         when q.last_overlap<least(o.last_winter,i.last_sina) then 'stale_overlap'
                         else 'matched' end as status
            from original o full join independent i using(symbol) left join qa q using(symbol) order by 1""",
            provider="Sina US / Winter",
            basis="US last observations can refer to different dates. Last 20 common closes checked at 10 bp.",
        )
        return s.publish()


def seed(root, raw, install):
    if "us_sina" in catalog(root)["tables"]:
        raise ValueError("Initial load requires an empty US supplement. Use sync for newer sessions.")
    files = sorted((raw / "us_sina").glob("US_*.json"))
    out = publish(root, (json.loads(p.read_bytes()) for p in files), {})
    out["review_version"] = compare(root)
    return out


def refresh(root, install, symbols, start, end):
    if (
        not isinstance(symbols, list)
        or not 1 <= len(symbols) <= 32
        or any(not isinstance(k, str) or not re.fullmatch(US_CODE, k) for k in symbols)
        or len(set(symbols)) != len(symbols)
    ):
        raise ValueError("Choose 1–32 distinct US tickers")
    if not 0 <= (date.fromisoformat(end) - date.fromisoformat(start)).days < 3660:
        raise ValueError("Select a window up to ten years")
    if date.fromisoformat(end) >= datetime.now(ZoneInfo("America/New_York")).date():
        raise ValueError("Choose a prior New York date")
    python = install / "engine/.venv-vibe/Scripts/python.exe"
    if not python.is_file() or os.getenv("WINTER_ISOLATED_TEST") == "1":
        raise ValueError("AKShare worker unavailable")
    env = {
        k: v
        for k, v in os.environ.items()
        if k.upper()
        in {
            "SYSTEMROOT",
            "WINDIR",
            "TEMP",
            "TMP",
            "USERPROFILE",
            "LOCALAPPDATA",
            "APPDATA",
            "PATH",
            "PROGRAMDATA",
        }
    }
    p = subprocess.run(
        [
            str(python),
            "-I",
            "-B",
            "-X",
            "utf8",
            str(Path(__file__).with_name("us_sina.py")),
            start,
            end,
            *symbols,
        ],
        cwd=str(root),
        stdin=subprocess.DEVNULL,
        env=env,
        capture_output=True,
        timeout=60 + len(symbols) * 35,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    if p.returncode or len(p.stdout) > 50_000_000:
        raise ValueError("AKShare US prices unavailable. Previous snapshot retained.")
    data = json.loads(p.stdout)
    if {r["symbol"] for r in data["data"]} | set(data["errors"]) != set(symbols):
        raise ValueError("US result does not match the requested symbols")
    out = publish(root, data["data"], data["errors"])
    out["review_version"] = compare(root)
    return out
