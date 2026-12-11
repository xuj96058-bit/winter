"""Read-only daily USD ETF quotes. No account data, brokerage SDK or order endpoint.
Exchange calendar: https://www.nyse.com/trade/hours-calendars (verified 2026-12-02).
Completed sessions are eligible 15 minutes after the regular/early close.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
import json
import math
from urllib.request import build_opener, HTTPRedirectHandler, Request
from zoneinfo import ZoneInfo
from . import vibe_compare, vibe_reports
from .vibe_paper_book import SYMBOLS

NY = ZoneInfo("America/New_York")
HOLIDAYS = set(("2026-01-01 2026-01-19 2026-02-16 2026-04-03 2026-05-25 2026-06-19 2026-07-03 2026-09-07 2026-11-26 2026-12-25 "
                "2027-01-01 2027-01-18 2027-02-15 2027-03-26 2027-05-31 2027-06-18 2027-07-05 2027-09-06 2027-11-25 2027-12-24 "
                "2028-01-17 2028-02-21 2028-04-14 2028-05-29 2028-06-19 2028-07-04 2028-09-04 2028-11-23 2028-12-25").split())
EARLY = set("2026-11-27 2026-12-24 2027-11-26 2028-07-03 2028-11-24".split())

def session(d):
    if not 2026 <= d.year <= 2028:
        raise ValueError("交易日曆未涵蓋此日期。 / Exchange calendar outside verified coverage.")
    return d.weekday() < 5 and d.isoformat() not in HOLIDAYS

def _next(d, step):
    d += timedelta(days=step)
    while not session(d):
        d += timedelta(days=step)
    return d

def following(day):
    return _next(date.fromisoformat(day), 1).isoformat()

def opens(day):
    d=date.fromisoformat(day)
    if not session(d):
        raise ValueError("No regular exchange opening on this date")
    return datetime.combine(d, time(9,30), NY)

def latest(at):
    if at.tzinfo is None:
        raise ValueError("Timezone missing")
    x = at.astimezone(NY)
    d = x.date()
    if session(d) and x.time() >= time(13 if d.isoformat() in EARLY else 16,15):
        return d.isoformat()
    return _next(d,-1).isoformat()

def rebalance(freq, last, nxt):
    a,b = date.fromisoformat(last),date.fromisoformat(nxt)
    if freq == "monthly":
        return (a.year,a.month)!=(b.year,b.month)
    if freq == "weekly":
        return a.isocalendar()[:2]!=b.isocalendar()[:2]
    raise ValueError("Unknown schedule")

class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args):
        return None

def _read(symbol,last,anchor):
    if symbol not in (*SYMBOLS,"SPY"):
        raise ValueError("Unknown ETF")
    end=date.fromisoformat(last)+timedelta(days=1)
    # The public query has a broad calendar-year boundary, independent of portfolio
    # state. A little extra history verifies split-adjustment continuity at the anchor.
    start=date(date.fromisoformat(anchor).year,1,1)-timedelta(days=10)
    if start>=end:
        raise ValueError("Invalid price history interval")
    epoch=lambda d:int(datetime.combine(d,time(),NY).timestamp())
    query=f"/v8/finance/chart/{symbol}?period1={epoch(start)}&period2={epoch(end)}&interval=1d&events=div%2Csplits%2CcapitalGains&includePrePost=false"
    exc=None
    for host in ("query1.finance.yahoo.com","query2.finance.yahoo.com"):
        try:
            req=Request("https://"+host+query,headers={"User-Agent":"Mozilla/5.0 (compatible; Winter local paper research)","Accept":"application/json"})
            with build_opener(_NoRedirect()).open(req,timeout=10) as response:
                raw=response.read(2_000_001)
            if len(raw)>2_000_000:
                raise ValueError("Oversized quote response")
            return _decode(json.loads(raw),symbol,last)
        except (OSError,ValueError,KeyError,TypeError,IndexError,AttributeError,OverflowError) as err:
            exc=err
    raise ValueError(f"{symbol} 行情無法驗證，沒有更新模擬帳戶。 / Quotes unavailable: {exc}") from exc

def _decode(blob,symbol,last):
    root=blob["chart"]
    if root.get("error") or len(root["result"])!=1:
        raise ValueError("Missing quote result")
    r=root["result"][0]; meta=r["meta"]
    if (meta.get("symbol")!=symbol or meta.get("currency")!="USD" or meta.get("instrumentType")!="ETF"
            or meta.get("exchangeTimezoneName")!="America/New_York" or meta.get("dataGranularity")!="1d"):
        raise ValueError("ETF identity, currency or interval mismatch")
    def dates(stamp):
        if type(stamp) not in (int,float) or not math.isfinite(stamp):
            raise ValueError("Invalid quote timestamp")
        return datetime.fromtimestamp(stamp,timezone.utc).astimezone(NY).date().isoformat()

    stamps=r["timestamp"]; quotes=r["indicators"]["quote"]
    if len(quotes)!=1:
        raise ValueError("Expected one quote series")
    q=quotes[0]
    fields=("open","high","low","close","volume")
    if any(len(q[f])!=len(stamps) for f in fields):
        raise ValueError("Incomplete daily quote arrays")
    bars={}; splits=set()
    for i,t in enumerate(stamps):
        d=dates(t)
        if d>last: continue
        b={f:q[f][i] for f in fields}
        if (d in bars or any(type(v) not in (int,float) or not math.isfinite(v) or v<=0 for v in b.values())
                or b["low"]>min(b["open"],b["close"]) or b["high"]<max(b["open"],b["close"])):
            raise ValueError(f"Invalid OHLCV for {symbol} on {d}")
        bars[d]=dict(b,dividend=0.)
    for typ,entries in r.get("events",{}).items():
        if typ not in ("dividends","splits") and entries:
            raise ValueError("Unmodelled fund distribution or corporate action")
        for e in entries.values():
            d=dates(e["date"])
            if d>last: continue
            if d not in bars: raise ValueError("Corporate action has no matching session")
            if typ=="splits":
                series=sorted(bars); i=series.index(d)
                num,den=e.get("numerator"),e.get("denominator")
                if (not i or d in splits
                        or any(type(v) not in (float,int) or not math.isfinite(v) or v<=0 for v in (num,den))
                        or num==den or abs(bars[d]["open"]/bars[series[i-1]]["close"]-1)>0.15):
                    raise ValueError("Unverified split price basis")
                if "splitRatio" in e:
                    try:
                        x,y=map(float,e["splitRatio"].split(":"))
                        if not all(math.isfinite(v) and v>0 for v in (x,y)) or not math.isclose(x/y,num/den):
                            raise ValueError("Split ratio mismatch")
                    except (AttributeError,ValueError) as error:
                        raise ValueError("Invalid splitRatio") from error
                splits.add(d)
            elif typ=="dividends":
                a=e["amount"]
                if type(a) not in (float,int) or not math.isfinite(a) or a<0: raise ValueError("Invalid dividend")
                bars[d]["dividend"]+=a
    if not bars or max(bars)!=last: raise ValueError("Quotes do not reach last completed session")
    return bars,splits

def fetch(spec,last):
    syms=(*SYMBOLS,"SPY")
    if list(spec["universe"])!=list(SYMBOLS): raise ValueError("Wrong quote universe")
    if not session(date.fromisoformat(last)): raise ValueError("Not a completed exchange session")
    archived=vibe_reports.load(spec["report_id"])
    anchor=archived["warmup_start"]
    if not date.fromisoformat(anchor)<=date.fromisoformat(archived["end"])<=date.fromisoformat(last):
        raise ValueError("Invalid archived signal history interval")
    with ThreadPoolExecutor(max_workers=4) as pool:
        quotes=dict(zip(syms,pool.map(lambda s:_read(s,last,anchor),syms),strict=True))
    days=sorted(quotes["SPY"][0])
    if any(sorted(v[0])!=days for v in quotes.values()): raise ValueError("ETF/SPY calendars differ")
    if not days or days[-1]!=last or anchor not in days:
        raise ValueError("Quotes must cover the archived signal origin through the completed session")
    # A missing date in *all* current series must not shift the published
    # formula's history, even in the pre-2026 warmup. Bind the overlap to the
    # original, locally hash-verified SPY archive.
    earlier=vibe_compare._closes("SPY",archived["end"],archived["source_sha256"]["SPY"])
    if [d for d in days if anchor<=d<=archived["end"]]!=sorted(d for d in earlier if anchor<=d<=archived["end"]):
        raise ValueError("Forward history overlaps a different archived calendar")
    d=max(date.fromisoformat(days[0]),date(2026,1,1)); end=date.fromisoformat(last)
    ds=set(days)
    while d<=end:
        if session(d)!=(d.isoformat() in ds): raise ValueError("Missing or unexpected exchange session")
        d+=timedelta(days=1)
    if len(days)<max(2,spec["warmup"]+1): raise ValueError("Insufficient history")
    return dict(days=days,warmup_start=anchor,bars={d:{s:quotes[s][0][d] for s in SYMBOLS} for d in days},
                splits={d:[s for s in SYMBOLS if d in quotes[s][1]] for d in days if any(d in quotes[s][1] for s in SYMBOLS)})

def window(spec,snap,last):
    # A rolling truncation changes exponential or cumulative factors. Use the
    # same first input row as the original research for every forward signal.
    days=[d for d in snap["days"] if d<=last]
    anchor=snap.get("warmup_start")
    if anchor:
        if anchor not in days:
            raise ValueError("Missing archived anchor session")
        idx=days.index(anchor)-("returns" in spec["fields"])
        if idx<0:
            raise ValueError("Missing previous close for anchored returns")
        days=days[idx:]
    if not days or days[-1]!=last or len(days)<spec["warmup"]+int("returns" in spec["fields"]):
        raise ValueError("Missing signal history")
    return days

def panel(spec,snap,last):
    import pandas as pd
    days=window(spec,snap,last); syms=spec["universe"]
    values={}
    for f in sorted(set(spec["fields"]) | {"close"}):
        if f=="returns": continue
        values[f]=pd.DataFrame([[snap["bars"][d][s][f] for s in syms] for d in days],index=pd.to_datetime(days),columns=syms)
    if "returns" in spec["fields"]:
        values["returns"]=values["close"].pct_change(fill_method=None)
        values={k:v.iloc[1:] for k,v in values.items()}
    return {f:values[f] for f in spec["fields"]}
