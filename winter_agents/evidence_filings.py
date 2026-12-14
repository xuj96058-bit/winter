"""Ten fixed US issuers. Retry independently. Never promote a relay or an excerpt to primary.

Only the public ticker, report cutoff and field names go to the existing readers.
SEC contact handling belongs to the upstream EDGAR client. No fabricated contact.
"""
from collections import Counter
from contextlib import closing,contextmanager
from datetime import date,datetime,timedelta,timezone
from decimal import Decimal
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import sqlite3
import uuid

from early_winter import filing_financials as primary, filing_mcp as relay
from . import evidence_data as data

# IDs verified against Winter's bundled SEC company ticker mapping.
CIKS = dict(NVDA=1045810, MSFT=789019, INTC=50863, MRVL=1835632, JPM=19617, PLD=1045609,
            COST=909832, XOM=2115436, PFE=78003, PGR=80661)
SYMBOLS = tuple(CIKS)
METRICS = ("revenue","gross_profit","gross_margin","diluted_eps","operating_income","net_income",
           "operating_cash_flow")
_UTC=timezone.utc


def _now():
    return datetime.now(_UTC)


def _safe_url(symbol,accession,url):
    if not re.fullmatch(r"\d{10}-\d{2}-\d{6}",accession):
        return False
    prefix=f"https://www.sec.gov/Archives/edgar/data/{CIKS[symbol]}/{accession.replace('-','')}/"
    return bool(url.startswith(prefix) and re.fullmatch(r"[A-Za-z0-9_-][\w.-]{0,220}\.html?",url[len(prefix):],re.I))


def rows_for(symbol,response,as_of):
    """Recheck identity, provider, period, acceptance and units before the atomic append."""
    if symbol not in CIKS:
        raise ValueError("unsupported_issuer")
    rows={}
    cutoff=data._stamp(as_of)
    for doc in response["documents"]:
        provider={primary.SOURCE:"SEC",relay.PROVIDER:"PtData_SEC"}.get(doc["provider"])
        d=doc["data"]
        metric=d["metric"]
        unit={"gross_margin":"%","diluted_eps":"USD/shares"}.get(metric,"USD")
        if (not provider or d["symbol"]!=symbol or metric not in METRICS or d["unit"]!=unit
                or data._stamp(doc["available_at"])>cutoff or not d["periods"]):
            raise ValueError("invalid_metric_or_issuer")
        for key,p in d["periods"].items():
            # 2026 Q3 10-Q Note 1. Successor became the registrant on July 1.
            # A stale issuer map cannot be used for historic filings before the merger.
            if symbol=="XOM" and p["end"]<"2026-07-01":
                continue
            days=(date.fromisoformat(p["end"])-date.fromisoformat(p["start"])).days+1
            lo,hi=(70,110) if key.endswith("quarter") else (70,380)
            if (key not in ("quarter","prior_year_quarter","fiscal_ytd","prior_year_ytd")
                    or not lo<=days<=hi or not p["sources"] or p["end"]>d["report_end"]
                    or not key.startswith("prior_") and p["end"]!=d["report_end"]
                    or type(p["value"]) not in (int,float) or not math.isfinite(p["value"])):
                raise ValueError("invalid_period")
            for s in p["sources"]:
                if (not _safe_url(symbol,s["accession"],s["url"])
                        or s["form"] not in ("10-K","10-Q","10-K/A","10-Q/A")
                        or data._stamp(s["accepted_at"])>data._stamp(doc["available_at"])
                        or s["end"]>data._stamp(s["accepted_at"])[:10]
                        or s["tag"].startswith("PtData.")!=(provider=="PtData_SEC")):
                    raise ValueError("invalid_accession_or_source")
            if not any(s["end"]==p["end"] for s in p["sources"]):
                raise ValueError("invalid_operand_end")
            if p.get("basis")=="filed" and (len(p["sources"])!=1 or
                   p["sources"][0]["value"]!=p["value"] or p["sources"][0]["start"]!=p["start"]):
                raise ValueError("unreconciled_filed_amount")
        for row in data.sec_financials(doc,"US."+symbol):
            if symbol=="XOM" and row["period_end"]<"2026-07-01":
                continue
            row["source"]=provider
            key=tuple(row[k] for k in ("source","metric","period_start","period_end","accession","published_at"))
            if key in rows and rows[key]["value"]!=row["value"]:
                raise ValueError("conflicting_version")
            rows[key]=row
    return list(rows.values())


def archived_revenue(root,symbol):
    """Recover an exact, hash-matched Winter SEC quarterly excerpt. No inferred start date.

    Historical summaries lack the complete XBRL operands and cannot settle forecasts.
    """
    if symbol not in CIKS:
        raise ValueError("unsupported_issuer")
    db=Path(root)/"engine/modules/news/data/news.sqlite3"
    if not db.is_file() or not db.resolve().is_relative_to(Path(root).resolve()):
        return []
    query="""SELECT d.source_sha256, v.public_json, d.url, d.published_at
        FROM daily_news_versions d JOIN winter_vibe_public_news_versions v
        ON v.rowid=d.raw_row AND v.version_sha256=d.source_sha256
        WHERE d.source_id=? AND d.content_scope='sec_filing_financials'
        ORDER BY d.published_at DESC LIMIT 40"""
    sid="sec_"+symbol.lower()
    with closing(sqlite3.connect(db.resolve().as_uri()+"?mode=ro",uri=True,timeout=3)) as con:
        rows=con.execute(query,(sid,)).fetchall()
    results=[]
    for h,raw,url,published in rows:
        if sha256(raw.encode()).hexdigest()!=h:
            continue
        doc=json.loads(raw)
        title=re.fullmatch(symbol+r" FY\d{4} Q[1-4] results · SEC 10-[KQ](?:/A)? · (\d{10}-\d{2}-\d{6})",doc["title"])
        summary=re.fullmatch(r"Quarterly revenue was \$([\d.]+) billion, (up|down) ([\d.]+)% year over year, "
            r"versus \$([\d.]+) billion a year earlier\. The quarters ended ([\d-]+) and ([\d-]+)\.",doc["summary"])
        if (not title or not summary or doc["url"]!=url or doc["source_id"]!=sid
                or not _safe_url(symbol,title[1],url) or data._stamp(published)!=data._stamp(doc["published_at"])):
            continue
        amount,prior=Decimal(summary[1]),Decimal(summary[4])
        if (min(amount,prior)<=0 or not 355<=(date.fromisoformat(summary[5])-date.fromisoformat(summary[6])).days<=375
                or abs(100*(amount/prior-1)-Decimal(summary[3])*(1 if summary[2]=="up" else -1))>Decimal("0.00000001")):
            continue
        results.append(dict(kind="financial",source="SEC_Winter_excerpt",security_id="US."+symbol,
            metric="revenue",unit="USD",value=float(amount*10**9),period_end=summary[5],accession=title[1],
            url=url,published_at=published,vintage="archive"))
    return results


def _file(root):
    path=Path(root)/"data/evidence_filings/checkpoints.sqlite3"
    if not path.resolve().is_relative_to(Path(root).resolve()) or path.is_symlink():
        raise ValueError("unsafe_checkpoint")
    return path


@contextmanager
def _writer(root):
    path=_file(root)
    path.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(path,timeout=10)) as conn,conn:
        conn.execute("""CREATE TABLE IF NOT EXISTS issuers (
            symbol TEXT PRIMARY KEY, attempts INTEGER DEFAULT 0, failures INTEGER DEFAULT 0,
            due REAL DEFAULT 0, owner TEXT, summary TEXT)""")
        conn.execute("BEGIN IMMEDIATE")
        conn.executemany("INSERT OR IGNORE INTO issuers(symbol) VALUES(?)",[(s,) for s in SYMBOLS])
        yield conn


def status(root):
    rows={}
    path=_file(root)
    if path.is_file():
        with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
            for symbol,n,due,owner,summary in db.execute("SELECT symbol,attempts,due,owner,summary FROM issuers"):
                rows[symbol]=dict(json.loads(summary) if summary else {},attempts=n,
                                  next_retry=datetime.fromtimestamp(due,_UTC).isoformat() if due else None,
                                  running=bool(owner and due>_now().timestamp()))
    return [dict(symbol=s,state="pending",latest_period=None,counts={},missing=list(METRICS),
                 reason="",attempts=0,next_retry=None,running=False)|rows.get(s,{}) for s in SYMBOLS]


def _query(symbol,when):
    if relay.ENDPOINT!="https://api.ptdata.io/mcp":
        raise ValueError("unexpected_ptdata_endpoint")
    return primary.fetch_filing_financials(symbol,when.isoformat(),metrics=METRICS)


def _attempt(root,symbol,n):
    now=_now()
    try:
        primary.sec_user_agent()
        configured=True
    except ValueError:
        configured=False
    rows=[]
    flags=[]
    if not configured:
        flags.append("no_sec_contact")
    try:
        result=_query(symbol,now)
        rows=rows_for(symbol,result,now)
        if result.get("check_newer_release"):
            flags.append("newer_notice")
        if result.get("status")!="ok":
            flags.append("provider_incomplete")
        # Restrict historical fallback to a single earlier cutoff on each retry.
        if not rows and n>1 and not any(str(v).startswith("mcp_financials_unavailable") for v in result.get("diagnostics",[])):
            cutoff=now-timedelta(days=95*(1+(n-2)%4))
            rows=rows_for(symbol,_query(symbol,cutoff),cutoff)
            if rows:
                flags.append("historical_only")
    except (ValueError,OSError,KeyError,TypeError,ArithmeticError,RuntimeError):
        flags.append("filing_validation_or_fetch_failed")
    if not rows:
        flags.append("no_filing")
    if any(r["source"]=="PtData_SEC" for r in rows):
        flags.append("secondary_source")
    latest=max((r["period_end"] for r in rows),default=None)
    missing=sorted(set(METRICS)-{r["metric"] for r in rows if r["period_end"]==latest})
    if latest and (now.date()-date.fromisoformat(latest)).days>170:
        flags.append("old_period")
    try:
        rows.extend(archived_revenue(root,symbol))
    except (OSError,ValueError,KeyError,TypeError,ArithmeticError,sqlite3.Error):
        flags.append("archive_unavailable")
    counts=Counter(r["source"] for r in rows)
    saved=data.ingest(root,rows) if rows else {"inserted":0,"duplicates":0}
    state="unavailable" if not latest else "partial" if missing or flags else "ok"
    return dict(symbol=symbol,state=state,checked=now.isoformat(),latest_period=latest,
                counts=dict(counts),missing=missing,reason=",".join(flags),
                inserted=saved["inserted"],duplicates=saved["duplicates"])


def refresh(root,limit=1):
    """Lease one issuer per slot. Failed symbols rotate to the back and remain retryable."""
    if type(limit)!=int or not 1<=limit<=len(SYMBOLS):
        raise ValueError("limit must be 1 to 10")
    summaries=[]
    for _ in range(limit):
        now=_now().timestamp()
        with _writer(root) as db:
            row=db.execute("""SELECT symbol,attempts,failures FROM issuers WHERE due<=?
                ORDER BY due,rowid LIMIT 1""",(now,)).fetchone()
            if not row:
                break
            symbol,attempts,failures=row
            lease=uuid.uuid4().hex
            db.execute("UPDATE issuers SET attempts=attempts+1,due=?,owner=? WHERE symbol=?",
                       (now+600,lease,symbol))
        try:
            result=_attempt(root,symbol,attempts+1)
        except (sqlite3.Error,OSError,ValueError,KeyError,TypeError,ArithmeticError):
            result=dict(symbol=symbol,state="unavailable",checked=_now().isoformat(),reason="storage_or_data_error",
                        counts={},inserted=0,duplicates=0,latest_period=None,missing=list(METRICS))
        fails=failures+1 if result["state"]=="unavailable" else 0
        wait=min(86400,1800*2**min(fails-1,6)) if fails else 43200 if result["state"]=="partial" else 86400
        with _writer(root) as db:
            cursor=db.execute("""UPDATE issuers SET summary=?,due=?,owner=NULL,failures=?
                    WHERE symbol=? AND owner=?""",(json.dumps(result,allow_nan=False),_now().timestamp()+wait,
                                                  fails,symbol,lease))
            if cursor.rowcount!=1:
                raise ValueError("lost_filing_lease")
        summaries.append(result)
    return dict(attempted=len(summaries),items=summaries,
                inserted=sum(r["inserted"] for r in summaries),duplicates=sum(r["duplicates"] for r in summaries),
                unavailable=sum(r["state"]=="unavailable" for r in summaries),
                partial=sum(r["state"]=="partial" for r in summaries),
                sec=sum(r["counts"].get("SEC",0) for r in summaries),
                ptdata=sum(r["counts"].get("PtData_SEC",0) for r in summaries))
