"""Local materialization of small, explicitly requested market data updates."""

from __future__ import annotations

import hashlib
import json
import math
import os
import re
import subprocess
from datetime import date, datetime, timedelta
from pathlib import Path
from zoneinfo import ZoneInfo

import pyarrow as pa

from .ak_reader import code_for
from .store import Store, catalog, json_text


def number(x, *, positive=False):
    v = float(x)
    if isinstance(x, bool) or not math.isfinite(v) or v < 0 or (positive and not v):
        raise ValueError("Invalid numeric field")
    return v


def ohlcv(row):
    op, hi, lo, cl = (number(row[k], positive=True) for k in ("open", "high", "low", "close"))
    if lo > min(op, cl) or hi < max(op, cl):
        raise ValueError("Inconsistent OHLC")
    return dict(open=op, high=hi, low=lo, close=cl, volume=number(row["volume"]))


def merge(s, name, rows, keys, provider, basis, *, key="symbol"):
    """One publisher per table. Keep latest record per identity and retain prior versions."""
    if not rows:
        return False
    tmp = "new_" + name
    s.conn.register(tmp, pa.Table.from_pylist(rows))
    body = f"select *,1 as incoming from {tmp}"
    if name in catalog(s.root)["tables"]:
        body += f" union all by name select *,0 as incoming from {s.ref(name)}"
    s.add(
        name,
        f"""select * exclude(incoming) from ({body})
         qualify row_number() over (partition by {keys} order by incoming desc,received_at desc)=1
         order by "{key}",day""",
        provider=provider,
        basis=basis,
        key=key,
    )
    return True


def ak_import(root, packets):
    """Do not substitute a current price for an old session or sum mixed volume units."""
    bars = {}
    errors = {}
    now = datetime.now(ZoneInfo("Asia/Hong_Kong"))
    latest = now.date() - timedelta(days=int(now.hour < 17))
    with Store(root, "akshare") as s:
        for packet in packets:
            start, end = (date.fromisoformat(packet[k]) for k in ("start", "end"))
            if end > latest or start > end or len(packet["data"]) > 300000:
                raise ValueError("Invalid AKShare interval")
            if not re.fullmatch(r"\d+\.\d+\.\d+", packet["akshare"]):
                raise ValueError("Invalid AKShare version")
            errors.update(packet["errors"])
            payload = json_text(packet).encode()
            s.inputs.append(
                dict(
                    source="AKShare " + packet["akshare"],
                    file="snapshot.json",
                    bytes=len(payload),
                    sha256=hashlib.sha256(payload).hexdigest(),
                )
            )
            for r in packet["data"]:
                symbol = r["symbol"]
                market, code = code_for(symbol)
                day = date.fromisoformat(r["day"])
                if (
                    market != r["market"]
                    or not start <= day <= end
                    or day.weekday() >= 5
                    or r["provider"] not in ("AKShare/sina", "AKShare/em")
                    or r["volume_unit"] != "vendor"
                    or r["currency"] != "HKD"
                ):
                    raise ValueError("Invalid AKShare market or session")
                symbol = code.lstrip("0").zfill(4) + ".HK"
                k = (symbol, day, r["provider"])
                item = dict(
                    day=day,
                    available_on=day,
                    symbol=symbol,
                    market=market,
                    **ohlcv(r),
                    provider=r["provider"],
                    currency=r["currency"],
                    volume_unit=r["volume_unit"],
                    received_at=s.created,
                    valid=r["volume"] > 0,
                )
                if k in bars and bars[k] != item:
                    raise ValueError("Conflicting AKShare prices")
                bars[k] = item
        if not bars:
            raise ValueError("No AKShare prices returned")
        merge(
            s,
            "ak_daily",
            list(bars.values()),
            "symbol,day,provider",
            "AKShare · Sina / Eastmoney",
            "Quoted OHLC · provider volume unit · completed days · market currency",
        )
        tables = catalog(s.root)["tables"]
        if "hk_daily" in tables:
            s.add(
                "ak_compare",
                f"""with base as (
                select symbol,day,close,'Yahoo HK' as reference from {s.ref("hk_daily")} where valid)
                select a.day,a.available_on,a.symbol,a.market,a.provider,a.close as ak_close,b.reference,
                     b.close as reference_close,round((a.close/b.close-1)*10000,4) as gap_bps
                from {s.ref("ak_daily")} a join base b using(symbol,day) where a.valid and b.close>0
                order by symbol,day""",
                provider="AKShare / Yahoo HK",
                basis="Quoted price comparison · verify splits and vendor basis before use",
                require=False,
            )
            s.add(
                "ak_coverage",
                f"""with prices as (
                    select symbol,market,min(day) first_day,max(day) as day,count(*) bars
                    from {s.ref("ak_daily")} where valid group by 1,2),
                pairs as (select symbol,count(*) as overlap_days,countif(abs(gap_bps)>10) as flagged,
                     round(max(abs(gap_bps)),4) worst_gap_bps from {s.ref("ak_compare")} group by 1)
                select p.*,p.day as available_on,coalesce(t.overlap_days,0) overlap_days,
                     coalesce(t.flagged,0) flagged,t.worst_gap_bps,
                     case when t.flagged>0 then 'review' when t.overlap_days>=3 then 'matched'
                          else 'no_overlap' end as status from prices p left join pairs t using(symbol)
                     order by symbol""",
                provider="AKShare · Winter quality review",
                basis="At least 3 comparable days and no gap over 10 bp for a cross-provider join",
            )
        s.audit.update(errors=errors, imported=len(bars), prior=s.baseline)
        return dict(version=s.publish(), rows=len(bars), errors=errors)


def run_ak(root, install, symbols, start, end):
    if os.getenv("WINTER_ISOLATED_TEST") == "1":
        raise ValueError("Offline fixture mode")
    if not isinstance(symbols, list) or not 1 <= len(symbols) <= 32:
        raise ValueError("Select 1 to 32 securities")
    for code in symbols:
        code_for(code)
    if not 0 <= (date.fromisoformat(end) - date.fromisoformat(start)).days < 3660:
        raise ValueError("Select a window up to ten years")
    python = install / "engine/.venv-vibe/Scripts/python.exe"
    if not python.is_file():
        raise ValueError("AKShare interpreter unavailable")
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
            str(Path(__file__).with_name("ak_reader.py")),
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
    if p.returncode or len(p.stdout) > 100_000_000:
        raise ValueError("AKShare unavailable. Previous snapshot retained.")
    return ak_import(root, [json.loads(p.stdout)])


def seed(root, raw, install):
    files = sorted((raw / "ak_hk").glob("*.json"))
    if "ak_daily" in catalog(root)["tables"]:
        raise ValueError("Initial load requires an empty HK supplement. Use sync for newer sessions.")
    result = ak_import(root, [json.loads(p.read_bytes()) for p in files])
    newer = sorted((raw / "ak_hk_updates").glob("hk_*.json"))
    if newer:
        delta = ak_import(root, [json.loads(p.read_bytes()) for p in newer])
        result.update(latest=delta)
    return result
