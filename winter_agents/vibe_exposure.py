"""Dated holdings and disclosed equity exposures for a user-entered research portfolio."""
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
import hashlib
import json
import re
import sqlite3
from . import a1, qqq_holdings, vibe_finance, vibe_lookthrough

DB=a1.PRIVATE/"vibe_exposure_research.sqlite3"
HUNDRED=Decimal(100)


def _raw(x):
    return json.dumps(x,sort_keys=True,ensure_ascii=False,allow_nan=False,separators=(",",":")).encode()


def _stamp():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _pct(value,zero=False):
    try: n=Decimal(str(value))
    except InvalidOperation as exc: raise ValueError("Invalid percentage") from exc
    if not n.is_finite() or n>100 or (n<0 if zero else n<=0):
        raise ValueError("A percentage must be positive and at most 100")
    return n


def _symbol(value):
    s=value.strip().upper().replace(".","-")
    if not re.fullmatch(r"[A-Z][A-Z0-9-]{0,23}",s): raise ValueError("Invalid security symbol")
    return s


def _save(kind,body,db):
    return _save_batch(kind,[body],db)[0]


def _save_batch(kind,bodies,db):
    results=[]
    with closing(sqlite3.connect(db,timeout=20)) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS evidence(id TEXT PRIMARY KEY, kind TEXT, created TEXT, body BLOB)")
        for body in bodies:
            raw=_raw(body)
            key=kind+"-"+hashlib.sha256(raw).hexdigest()
            conn.execute("INSERT OR IGNORE INTO evidence VALUES (?,?,?,?)",(key,kind,_stamp(),raw))
            row=conn.execute("SELECT id,kind,created,body FROM evidence WHERE id=?",(key,)).fetchone()
            results.append(_decode(row))
    return results


def _decode(row):
    key,kind,created,raw=row
    if key!=kind+"-"+hashlib.sha256(raw).hexdigest():raise ValueError("Exposure evidence digest mismatch")
    return dict(json.loads(raw),id=key,recorded_at=created)


def history(kind,db=None):
    db=db or DB
    if not db.is_file():return []
    with closing(sqlite3.connect(db.as_uri()+"?mode=ro",uri=True)) as conn:
        return [_decode(row) for row in conn.execute(
            "SELECT id,kind,created,body FROM evidence WHERE kind=? ORDER BY created DESC",(kind,))]


def capture_qqq(*,refresh=False,db=None):
    db=db or DB
    source=qqq_holdings.refresh() if refresh else qqq_holdings.load_current()
    for earlier in history("ETF",db):
        if earlier["origin"]=="issuer_qqq" and earlier["source_sha256"]==source["sha256"]:return earlier
    raw=(qqq_holdings.ROOT/(source["sha256"]+".json")).read_bytes()
    if hashlib.sha256(raw).hexdigest()!=source["sha256"]:raise ValueError("Holdings bytes changed")
    weights={_symbol(row["ticker"]):str(_pct(row["percentageOfTotalNetAssets"]))
             for row in json.loads(raw,parse_float=Decimal)["holdings"] if row["securityTypeName"] in qqq_holdings.EQUITIES}
    if set(weights)!=set(source["symbols"]) or sum(map(Decimal,weights.values()))>100:raise ValueError("Invalid issuer equity weights")
    available=_stamp()[:10]
    return _save("ETF",dict(fund="QQQ",holdings_date=source["as_of"],available=available,origin="issuer_qqq",
        source=qqq_holdings.URL,source_sha256=source["sha256"],weights=weights),db)


def import_csv(text,db=None):
    """A dated source can cover multiple funds and releases. Validate every row before writing."""
    groups={}
    for row in vibe_finance.csv_rows(text):
        required={"etf","symbol","weight_pct","as_of","published_at","source"}
        if set(row)!=required:raise ValueError("Expected "+vibe_lookthrough.HEADER)
        fund,symbol=_symbol(row["etf"]),_symbol(row["symbol"])
        asof,available=(vibe_lookthrough.day(row[k]).isoformat() for k in ("as_of","published_at"))
        source=row["source"].strip()
        if asof>available or not source or len(source)>512 or fund==symbol or symbol in vibe_lookthrough.NOT_EQUITY:
            raise ValueError("Invalid source, dates or equity symbol. Omit unclassified assets.")
        weights=groups.setdefault((fund,asof,available,source),{})
        if symbol in weights:raise ValueError("Duplicate constituent")
        weights[symbol]=str(_pct(row["weight_pct"]))
    if not groups or any(sum(map(Decimal,weights.values()))>100 for weights in groups.values()):
        raise ValueError("At least one snapshot is required and total disclosed weight cannot exceed 100%")
    records=[]
    for (fund,asof,available,source),weights in groups.items():
        body=dict(fund=fund,holdings_date=asof,available=available,origin="manual_csv",source=source,weights=weights)
        records.append(dict(body,source_sha256=hashlib.sha256(_raw(body)).hexdigest()))
    return _save_batch("ETF",records,db or DB)


def analyze(positions,as_of,name_limit=20.,*,db=None,save=False):
    db=db or DB
    cutoff=vibe_lookthrough.day(as_of).isoformat()
    limit=_pct(name_limit)
    sources=history("ETF",db)
    positions=vibe_finance.csv_rows(positions)
    normalized=[]
    symbols=set()
    for row in positions:
        if set(row)!={"kind","symbol","weight_pct"}: raise ValueError("Expected kind,symbol,weight_pct")
        kind,symbol,weight=row["kind"].lower().strip(),_symbol(row["symbol"]),_pct(row["weight_pct"])
        if kind not in ("equity","fund","cash") or symbol in symbols:
            raise ValueError("Use equity, fund or cash and one consolidated row per symbol")
        symbols.add(symbol)
        normalized.append((kind,symbol,weight))
    if not normalized or sum(v for _,_,v in normalized)!=100:raise ValueError("Entered positions must sum to 100%")
    funds={"QQQ",*vibe_lookthrough.SECTORS,*(s["fund"] for s in sources),*(s for k,s,_ in normalized if k=="fund")}
    values=defaultdict(lambda:dict(direct=Decimal(0),by_fund={}))
    used=[]; unknown=Decimal(0);cash=Decimal(0)
    for kind,symbol,w in sorted(normalized):
        if kind=="cash":
            if symbol not in ("CASH","USD"):raise ValueError("Use CASH or USD for a separate cash balance")
            cash+=w
        elif kind=="equity":
            if symbol in funds or symbol in vibe_lookthrough.NOT_EQUITY:raise ValueError("Label a held fund as fund and cash as cash")
            values[symbol]["direct"]+=w
        else:
            candidates=[s for s in sources if s["fund"]==symbol and s["available"]<=cutoff and s["holdings_date"]<=cutoff]
            selected=None
            if candidates:
                best=max((s["holdings_date"],s["available"]) for s in candidates)
                peers=[s for s in candidates if (s["holdings_date"],s["available"])==best]
                portfolios={_raw(s["weights"]) for s in peers}
                if len(portfolios)>1:raise ValueError("Conflicting same-date disclosures for "+symbol)
                selected=min(peers,key=lambda s:s["id"])
            known=Decimal(0)
            if selected:
                for sym,fund_w in selected["weights"].items():
                    if sym in funds:continue
                    portion=w*Decimal(fund_w)/HUNDRED
                    values[sym]["by_fund"][symbol]=portion
                    known+=portion
            unknown+=w-known
            used.append(dict(fund=symbol,position_pct=float(w),known_pct=float(known),unknown_pct=float(w-known),
                snapshot_id=selected["id"] if selected else None,holdings_date=selected["holdings_date"] if selected else None,
                available=selected["available"] if selected else None,source=selected["source"] if selected else None))
    rows=[]
    for symbol,data in sorted(values.items()):
        indirect=sum(data["by_fund"].values(),Decimal(0))
        total=data["direct"]+indirect
        rows.append(dict(symbol=symbol,direct_pct=float(data["direct"]),via_fund_pct=float(indirect),
                         total_pct=float(total),by_fund={k:float(v) for k,v in sorted(data["by_fund"].items())},above_limit=total>limit))
    rows.sort(key=lambda r:(-r["total_pct"],r["symbol"]))
    max_name=max((Decimal(str(r["total_pct"])) for r in rows),default=Decimal(0))
    status="exceeded" if any(r["above_limit"] for r in rows) else "uncertain" if max_name+unknown>limit else "within"
    body=dict(as_of=cutoff,positions=[dict(kind=k,symbol=s,weight_pct=float(w)) for k,s,w in sorted(normalized)],
              rows=rows,funds=used,cash_pct=float(cash),unclassified_pct=float(unknown),
              known_equity_pct=float(HUNDRED-unknown-cash),name_limit_pct=float(limit),status=status,
              scope="single_security_weight",research_only=True)
    return _save("EXP",body,db) if save else body
