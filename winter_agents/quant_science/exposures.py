"""Bridge other departments' *inputs* to the sample registry, never their outcomes."""
from __future__ import annotations

import csv
from datetime import date
from functools import lru_cache
from hashlib import sha256
import gzip
import json
from pathlib import Path
import re

PANELS=("us","us_vwap","us_vwap_broad")


@lru_cache(maxsize=16)
def _calendar(folder,name,signature,checksum):
    path=folder/(name+".csv.gz")
    if (path.stat().st_size>100_000_000 or sha256(path.read_bytes()).hexdigest()!=checksum):
        raise ValueError("因子資料檔與已評估版本不同，不能假定樣本未用。")
    ranges={}
    with gzip.open(path,"rt",encoding="utf-8-sig",newline="") as stream:
        rows=csv.reader(stream)
        header=next(rows)
        sym,dt=header.index("symbol"),header.index("date")
        for i,row in enumerate(rows):
            if i>1_000_000:
                raise ValueError("因子使用紀錄超出研究檢查上限。")
            key=row[sym]
            if not re.fullmatch(r"[A-Z]{1,6}([.-][A-Z])?",key):
                continue
            day=date.fromisoformat(row[dt]).isoformat()
            lo,hi=ranges.get(key,(day,day))
            ranges[key]=(min(lo,day),max(hi,day))
    return tuple((key,*span) for key,span in sorted(ranges.items()))


def factor_windows(root):
    folder=Path(root)/"data"/"extended_factors"
    evidence=folder/"registry-check.json"
    if not evidence.is_file():
        return ()
    # Only parse the checksum map preceding the registry results. Do not bring IC or returns into A3.
    with evidence.open("rb") as src:
        start=src.read(2048).decode("utf-8",errors="ignore")
    names=re.match(r'\s*\{\s*"datasets"\s*:\s*(\{[^{}]+\})',start)
    if not names:
        raise ValueError("無法核對現有因子測試資料版本。")
    mapping=json.loads(names.group(1))
    records=[]
    for name in PANELS:
        file=folder/(name+".csv.gz")
        if not mapping.get(name) or not file.is_file():
            continue
        st=file.stat()
        for s,a,b in _calendar(folder,name,(st.st_mtime_ns,st.st_size),mapping[name]):
            records.append(("factor-"+name+"-"+mapping[name][:16],s,a,b,"factor_lab"))
    return tuple(records)


_SOURCES={
    "quant_research_v1":("journal","seq","body"," WHERE action='family'"),
    "long_factor_research":("studies","id","evidence",""),
    "sector_strategy_comparisons":("comparisons","id","evidence",""),
    "vibe_research":("reports","id","evidence",""),
    "confirmed_factor_backtests":("results","id","evidence",""),
}


def archived(root):
    """Legacy sleeves, archived factors and confirmed backtests. Only public symbol/date keys survive."""
    import itertools
    files=Path(root)/"engine/memory_training/private"
    def stamp(path):
        s=path.stat()
        return s.st_size,s.st_mtime_ns
    groups=[]
    for key in _SOURCES:
        path=files/(key+".sqlite3")
        if path.is_file():
            wal=Path(str(path)+"-wal")
            groups.append(_owned(path,key,stamp(path),stamp(wal) if wal.is_file() else (0,0)))
    return tuple(itertools.chain.from_iterable(groups))


def _earliest(first,n):
    from datetime import timedelta
    from ..lab_data_sources import sessions
    a=date.fromisoformat(first)
    before=a-timedelta(days=3*n+25)
    # When an archived calendar cannot represent the whole warm-up, over-reserve instead of skipping.
    try:
        earlier=list(sessions("XNYS",before,a-timedelta(days=1)))
        return str(earlier[-n]) if len(earlier)>=n else str(before)
    except (KeyError,ValueError,OverflowError):
        return str(before)


def _bounded(raw):
    import zlib
    if len(raw)>16_000_000:
        raise ValueError("舊研究用途紀錄過大。")
    if isinstance(raw,bytes) and not raw.lstrip().startswith(b"{"):
        dec=zlib.decompressobj()
        raw=dec.decompress(raw,32_000_000)
        if not dec.eof:
            raise ValueError("歷史研究期資料未能核對。")
    return json.loads(raw)


@lru_cache(maxsize=20)
def _owned(path,key,signature,wal):
    from ..sector_history_archive import SYMBOLS
    import sqlite3
    from contextlib import closing
    entries=[]
    table,identifier,column,condition=_SOURCES[key]
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True,timeout=5)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(table,)).fetchone():
            return ()
        for seq,raw in db.execute(f"SELECT {identifier},{column} FROM {table}"+condition):
            obj=_bounded(raw)
            if key=="quant_research_v1":
                dates=obj.get("dates",[])
                if not dates:
                    continue
                lo=_earliest(min(dates),294)
                hi=max(dates)
                symbols=tuple(SYMBOLS)+(("SPY",) if "vrp" in obj.get("strategies",{}) else ())
            elif key in ("long_factor_research","sector_strategy_comparisons"):
                windows=obj.get("periods") or [obj]
                lo=min(w.get("warmup_start") or w["start"] for w in windows)
                hi=max(w["end"] for w in windows)
                symbols=obj["protocol"].get("universe") or SYMBOLS
            elif key=="confirmed_factor_backtests":
                spec=obj["spec"]
                symbols=spec["pool_info"]["names"]
                warm=int(spec["market_info"]["warmup_sessions"])
                if not 0<=warm<=2000:
                    raise ValueError("歷史因子暖機日數無法核對。")
                first=min(w["start"] for w in obj["periods"])
                lo=_earliest(first,warm) if warm else first
                hi=max(w["end"] for w in obj["periods"])
            else:
                lo=obj.get("warmup_start") or obj["start"]
                hi=obj["end"]
                symbols=[x["symbol"] for x in obj.get("source_details",[]) if x.get("symbol")]
            run=key+"-"+sha256(str(seq).encode()).hexdigest()[:18]
            entries.extend((run,s,lo,hi,"quant_lab") for s in sorted(set(symbols)))
    return tuple(entries)
