"""Read-only Investat research. Never treat a report as a filing or market quote."""
from __future__ import annotations

from datetime import datetime,timezone
from hashlib import sha256
import re

TICKER = re.compile(r"[A-Z][A-Z0-9.-]{0,12}")
TOPICS = ("NVDA","MRVL","INTC","MSFT","JPM","PLD","AMD","AVGO")
ENDPOINT = "https://investat.ai/api/mcp/feed"


def _clean(value, limit, secret=""):
    from early_winter_news.entities import safe_saved_text
    if not isinstance(value,str):
        return ""
    if secret and secret in value:
        raise ValueError("credential in response")
    clean = re.sub(r"[\x00-\x08\x0b-\x1f\x7f]", "", value).strip()
    clean = re.sub(r'https?://[^\s<>]+', '[link]',clean)
    return safe_saved_text(clean[:limit],max_length=limit)


def search(*,ticker="",keyword="",institution="",limit=5,details=0,token=None,client=None):
    from early_winter_news.investat import InvestatClient, MCP_URL
    from early_winter_news.investat_pipeline import _publication_time,_institution,_body
    ticker=ticker.strip().upper().removeprefix("US.")
    if MCP_URL!=ENDPOINT or (ticker and not TICKER.fullmatch(ticker)):
        raise ValueError("invalid ticker or endpoint")
    if (type(limit)!=int or not 1<=limit<=20 or type(details)!=int or not 0<=details<=min(3,limit)
            or any(len(x)>80 or re.search(r"(?i)://|bearer\b|@|[A-Za-z0-9_-]{32,}",x) for x in (keyword,institution))):
        raise ValueError("invalid search")
    keyword, institution = _clean(keyword,80,token), _clean(institution,80,token)
    if not any((ticker,keyword,institution)):
        raise ValueError("filter required")
    c=client or InvestatClient(token=token or None,timeout=12)
    secret = getattr(c,"_token",None)
    raw=c.list_articles(ticker=ticker,search=keyword,institution=institution,limit=limit)
    rows=[]; dropped=0
    for i,entry in enumerate(raw[:limit]):
        try:
            article_id=entry["id"]
            if type(article_id) not in (int,str) or not re.fullmatch("[a-zA-Z0-9_-]{1,96}",str(article_id)):
                raise ValueError("id")
            _clean(str(article_id),96,secret)
            stamp=datetime.fromisoformat(_publication_time(entry) or "")
            if stamp.tzinfo is None or stamp>datetime.now(timezone.utc):
                raise ValueError("time")
            if ticker and isinstance(entry.get("tickers"),list) and entry["tickers"]:
                codes={str(x).upper().removeprefix("US.") for x in entry["tickers"] if isinstance(x,str)}
                if codes and ticker not in codes: raise ValueError("mismatch")
            title=_clean(entry["title"],320,secret)
            if not title: raise ValueError("title")
            inst=_clean(_institution(entry),96,secret)
            txt=_clean(entry.get("summary"),3500,secret)
            level="summary" if txt else "title"
            if i<details:
                detail=c.get_article(article_id)
                if str(detail.get("id"))!=str(article_id): raise ValueError("mismatch")
                body=_clean(_body(detail),7000,secret)
                # Even a full provider response need not be the underlying published document.
                if body: txt,level=body,"excerpt"
            rows.append(dict(kind="announcement",source="investat",event_id="research-"+str(article_id),
                     title=((inst+" · ") if inst else "")+title,published_at=stamp.astimezone(timezone.utc).isoformat(),
                     level=level,**({"text":txt} if txt else {}),**({"security_id":"US."+ticker} if ticker else {})))
        except (ValueError,TypeError,KeyError,OverflowError):
            dropped+=1
    return dict(rows=rows,skipped=dropped,found=len(raw))


def sync(root, **options):
    from .evidence_data import ingest
    batch=search(**options)
    rows=batch.pop("rows")
    result=ingest(root,rows) if rows else {"inserted":0,"duplicates":0}
    return {**result,**batch,"retained":len(rows),"excerpts":sum(r["level"]=="excerpt" for r in rows),
            "receipt":sha256("\n".join(r["event_id"] for r in rows).encode()).hexdigest()}


def panel_snapshot(root, *, days=1):
    """Use the installed, hash-verified panel only as a later observation."""
    import json
    import pandas as pd
    if not 1<=days<=30: raise ValueError("window")
    directory=root/"data/ndxbots_market"
    current=json.loads((directory/"current.json").read_bytes())
    key=current.get("capture")
    if not isinstance(key,str) or not re.fullmatch(r"\d{8}T\d+Z-[a-f0-9]{8}",key):
        raise ValueError("snapshot")
    base=directory/key
    meta=json.loads((base/"metadata.json").read_bytes())
    path=base/"daily.parquet"
    if sha256(path.read_bytes()).hexdigest()!=meta["panel_sha256"]: raise ValueError("panel hash")
    df=pd.read_parquet(path)
    dates=sorted(df.date.unique())[-days:]
    if pd.Timestamp(dates[-1]).date().isoformat()!=meta["as_of"]:raise ValueError("panel end")
    stamp=meta["fetched_at"]
    if datetime.fromisoformat(stamp)>datetime.now(timezone.utc):raise ValueError("future receipt")
    selected=df[df.date.isin(dates)]
    return [dict(kind="price",source="winter_yahoo_panel",security_id=r.code,
                 symbol=r.code.removeprefix("US."),session=r.date.date().isoformat(),published_at=stamp,
                 open=r.open,close=r.close,high=r.high,low=r.low,volume=r.volume,currency="USD",
                 basis="adjusted",vintage="snapshot") for r in selected.itertuples()]


def sync_panel(root,days=1):
    from .evidence_data import ingest
    rows=panel_snapshot(root,days=days)
    return {**ingest(root,rows),"through":max(r["session"] for r in rows)}


def filing_snapshot(root,ticker,*,fetch=None):
    """Keep the intermediary and its publication provenance visible."""
    from early_winter import filing_mcp
    from . import evidence_data as data
    ticker=ticker.strip().upper().removeprefix("US.")
    if not TICKER.fullmatch(ticker) or filing_mcp.ENDPOINT!="https://api.ptdata.io/mcp":
        raise ValueError("invalid filing lookup")
    response=(fetch or filing_mcp.fetch_mcp_financials)(ticker,metrics=[
        "revenue","gross_profit","gross_margin","diluted_eps","operating_income","net_income","operating_cash_flow"])
    rows=[]
    for doc in response["documents"]:
        if doc["data"]["symbol"]!=ticker or doc["provider"]!=filing_mcp.PROVIDER:raise ValueError("issuer mismatch")
        for row in data.sec_financials(doc,"US."+ticker):
            if not row["url"].startswith("https://www.sec.gov/Archives/edgar/data/"):raise ValueError("missing SEC link")
            row["source"]="PtData_SEC"
            rows.append(row)
    info=data.ingest(root,rows) if rows else {"inserted":0,"duplicates":0}
    return {**info,"partial":response["status"]!="ok",
            "newer_notice":any("newer_8k" in d for d in response["diagnostics"])}
