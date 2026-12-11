"""Versioned local Research Lab runs and their historical closing-drawdown checks."""
from contextlib import closing
from datetime import datetime,timezone
from hashlib import sha256
import json
import math
import re
import sqlite3
import zlib

from . import a1,blend_backtest,blend_risk_review,vibe_strategy_hub as hub

LIMIT=10.


def _db():
    return a1.PRIVATE/"vibe_blend_validation_research.sqlite3"


def _record(row,kind):
    if row is None:raise ValueError("找不到已保存的研究。 / Research record missing.")
    key,stamp,data,receipt=row
    raw=zlib.decompress(data)
    if (key!=kind+"-"+sha256(raw).hexdigest()
            or sha256(stamp.encode()+b"\0"+raw).hexdigest()!=receipt):
        raise ValueError("研究紀錄指紋不符。 / Research evidence mismatch.")
    doc=json.loads(raw)
    if doc["research_only"] is not True or doc["trading_authorization"] is not False:
        raise ValueError("Unexpected research scope")
    return dict(doc,id=key,created_at=stamp)


def _save(doc,kind):
    raw=blend_backtest._raw(doc)
    key=kind+"-"+sha256(raw).hexdigest()
    stamp=datetime.now(timezone.utc).isoformat()
    receipt=sha256(stamp.encode()+b"\0"+raw).hexdigest()
    with closing(sqlite3.connect(_db(),timeout=30)) as conn,conn:
        conn.execute("CREATE TABLE IF NOT EXISTS records(id TEXT PRIMARY KEY,stamp TEXT NOT NULL,doc BLOB NOT NULL,receipt TEXT NOT NULL)")
        conn.execute("INSERT OR IGNORE INTO records VALUES(?,?,?,?)",(key,stamp,zlib.compress(raw),receipt))
        return _record(conn.execute("SELECT * FROM records WHERE id=?",(key,)).fetchone(),kind)


def load(key):
    if not isinstance(key,str) or not re.fullmatch(r"(?:VWF|VWR)-[0-9a-f]{64}",key) or not _db().is_file():
        raise ValueError("Unknown research identifier")
    with closing(sqlite3.connect(_db().as_uri()+"?mode=ro",uri=True)) as conn:
        return _record(conn.execute("SELECT * FROM records WHERE id=?",(key,)).fetchone(),key[:3])


def verified_records(kind):
    if kind not in ("VWF","VWR"):raise ValueError("Unknown record type")
    if not _db().is_file():return
    with closing(sqlite3.connect(_db().as_uri()+"?mode=ro",uri=True)) as conn:
        for row in conn.execute("SELECT * FROM records WHERE id LIKE ? ORDER BY rowid DESC",(kind+"-%",)):
            yield _record(row,kind)


def history(kind,related=None):
    return [{k:v for k,v in obj.items() if k in ("id","created_at","result_id","draft_id","status","period","run_id","budget_usd")}
            for obj in verified_records(kind) if related is None or obj["result_id"]==related]


def save(result_id,period,preview):
    current=hub.validation(result_id,period)
    if current!=preview:raise ValueError("研究內容已更改，請重跑驗證。 / Study changed. Rerun it before saving.")
    source=blend_risk_review._bind(result_id)
    return _save(dict(current,period_index=period,confirmation_id=source["confirmation_id"],
                      budget_usd=source["spec"]["capital"],source=source["source"],schema_version=1),"VWF")


def _dd(points):
    nav=peak=initial=100000.
    worst=0.
    dates=[]
    for series in points:
        prior=initial
        for day,value in series:
            if (dates and day<=dates[-1]) or not math.isfinite(value) or value<=0:
                raise ValueError("Out-of-order or invalid historical closing NAV")
            dates.append(day)
            nav*=value/prior
            prior=value
            peak=max(peak,nav)
            worst=max(worst,100*(1-nav/peak))
    if not dates:raise ValueError("No historical closing marks.")
    return worst,100*(nav/initial-1),len(dates)


def review(run_id):
    run=load(run_id)
    if not run_id.startswith("VWF-"):raise ValueError("Expected a research run")
    source=blend_risk_review._bind(run["result_id"])
    if (source["draft_id"]!=run["draft_id"] or source["confirmation_id"]!=run["confirmation_id"]
            or source["spec"]["capital"]!=run["budget_usd"] or source["source"]!=run["source"]):
        raise ValueError("Research identity or budget mismatch")
    current=hub.validation(run["result_id"],run["period_index"])
    if any(run[k]!=v for k,v in current.items()):
        raise ValueError("Research Lab evidence no longer reproduces")
    evidence=[]
    for cost in ("base","double"):
        pieces=[]
        for fold in run["folds"]:
            stats=fold["filtered"][cost]
            series=stats["closing_nav"]
            dd,ret,n=_dd([series])
            if (series[0][0]!=fold["start"] or series[-1][0]!=fold["end"]
                    or not math.isclose(dd,stats["eod_max_drawdown_pct"],abs_tol=1e-7)
                    or not math.isclose(ret,stats["return_pct"],abs_tol=1e-7)):
                raise ValueError("Historical closing marks differ from fold statistics")
            evidence.append(dict(case=cost,scope=fold["kind"],start=fold["start"],end=fold["end"],
                                 sessions=n,drawdown_pct=dd,return_pct=ret))
            pieces.append(series)
        dd,ret,n=_dd(pieces)
        evidence.append(dict(case=cost,scope="stitched",start=pieces[0][0][0],end=pieces[-1][-1][0],
                             sessions=n,drawdown_pct=dd,return_pct=ret))
    worst=max(r["drawdown_pct"] for r in evidence)
    return _save(dict(policy="vibe-blend-historical-close-v1",research_only=True,trading_authorization=False,
                 run_id=run_id,result_id=run["result_id"],draft_id=run["draft_id"],confirmation_id=run["confirmation_id"],
                 budget_usd=run["budget_usd"],period=run["period"],limit_pct=LIMIT,worst_close_drawdown_pct=worst,
                 status="exceeded" if worst>LIMIT else "within_observed_close_limit",evidence=evidence),"VWR")

