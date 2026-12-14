"""Offline IBKR FTP observations relayed by z66g/sma. Research history only.

This one fixed version ends before the live ChartExchange changes feed starts.
Store source-commit time separately from source day and local availability.
The rates cannot establish a locate, a fill price or today's inventory.
"""
from collections import Counter
from contextlib import closing
from datetime import date,datetime,UTC
from hashlib import sha256
import json
from pathlib import Path
import re
import sqlite3

SHA256="d9e98d488f2ff752811a6125e6a2b3c8ca19969cf0e72cb74c13fb7cce907116"
SOURCE="z66g_sma_IBKR_FTP"
COUNTS={"NVDA":5,"MRVL":12,"TSLA":12}


def _path(root):
    root=Path(root).resolve()
    p=root/"data/evidence_loan_archive/observations.sqlite3"
    if p.is_symlink() or not p.resolve().is_relative_to(root):
        raise ValueError("unsafe_archive_path")
    return p


def _parse(raw,receipt):
    if type(raw)!=bytes or sha256(raw).hexdigest()!=SHA256:
        raise ValueError("unverified_loan_archive")
    out=[]
    seen=set()
    for doc in json.loads(raw):
        sym,item,commit=doc["symbol"],doc["item"],doc["commit"]
        day=date.fromisoformat(item["date"])
        stamp=datetime.fromisoformat(doc["published_at"])
        if (sym not in COUNTS or item["source"]!="ibkr_ftp" or (sym,day) in seen
                or not "2026-11-13"<=day.isoformat()<"2026-12-02" or not day<=stamp.date()
                or not stamp.tzinfo or stamp>receipt or not re.fullmatch("[0-9a-f]{40}",commit)
                or not re.fullmatch("[0-9a-f]{64}",doc["sha256"])
                or type(item["fee"]) not in (int,float) or not 0<=item["fee"]<=100000
                or type(item["capped"])!=bool or not 0<=item["available"]==int(item["available"])):
            raise ValueError("invalid_loan_observation")
        seen.add((sym,day))
        out.append(dict(symbol=sym,period=day.isoformat(),metric="archived_loan",source=SOURCE,
                        published_at=stamp.isoformat(),received_at=receipt.isoformat(),
                        annual_bps=round(item["fee"]*100,6),shares=int(item["available"]),
                        bound="capped" if item["capped"] else "reported",source_sha256=doc["sha256"],
                        url=f"https://github.com/z66g/sma/blob/{commit}/state/borrow/{sym}.json",
                        locate_confirmed=False,executable=False,vintage="retrospective_only"))
    if Counter(v["symbol"] for v in out)!=COUNTS:
        raise ValueError("incomplete_archive")
    return out


def _seal(raw,at):
    return sha256(raw+b"\0"+at.encode()).hexdigest()


def ingest(root,raw):
    """Pass dated-borrow.json bytes. No supplied clock, external requests or market-feed dependency."""
    now=datetime.now(UTC)
    rows=_parse(raw,now)
    when=now.isoformat()
    p=_path(root)
    p.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(p,timeout=10)) as db,db:
        db.execute("CREATE TABLE IF NOT EXISTS snapshot(id INTEGER PRIMARY KEY CHECK(id=1),at TEXT,raw BLOB,seal TEXT)")
        db.execute("BEGIN IMMEDIATE")
        existing=db.execute("SELECT at,raw,seal FROM snapshot").fetchone()
        if existing:
            stamp,data,seal=existing
            if data!=raw or seal!=_seal(data,stamp) or datetime.fromisoformat(stamp)>now:
                raise ValueError("loan_receipt_changed")
        else:
            db.execute("INSERT INTO snapshot VALUES(1,?,?,?)",(when,raw,_seal(raw,when)))
    return dict(inserted=0 if existing else len(rows),duplicates=len(rows) if existing else 0,
                counts=COUNTS.copy(),first=min(r["period"] for r in rows),last=max(r["period"] for r in rows))


def history(root,symbol,*,as_of=None):
    p=_path(root)
    if not p.is_file():
        return []
    now=datetime.now(UTC)
    cutoff=now if as_of is None else datetime.fromisoformat(as_of) if isinstance(as_of,str) else as_of
    if cutoff.tzinfo is None:
        raise ValueError("timezone_required")
    with closing(sqlite3.connect(p.as_uri()+"?mode=ro",uri=True)) as db:
        stamp,raw,seal=db.execute("SELECT at,raw,seal FROM snapshot WHERE id=1").fetchone()
    receipt=datetime.fromisoformat(stamp)
    if seal!=_seal(raw,stamp) or receipt>now:
        raise ValueError("loan_receipt_changed")
    if receipt>cutoff:
        return []
    key=symbol.upper().strip().removeprefix("US.")
    return sorted((r for r in _parse(raw,receipt) if r["symbol"]==key),key=lambda r:r["period"])
