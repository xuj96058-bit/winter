"""Public ETF bars for the research-only forward desk. No account access."""
import csv
from datetime import UTC, datetime, timedelta, time, date
import io
import math
import re
import time as clock
from urllib.parse import quote
from zoneinfo import ZoneInfo

NY=ZoneInfo("America/New_York")
SYMBOLS=frozenset("XLK XLC XLE XLB XLI XLP XLRE XLU XLV XLY XLF SPY QQQ ^VIX".split())


def _day(ts):
    return datetime.fromtimestamp(ts,NY).date().isoformat()


def parse_chart(data,symbol,days):
    chart=data["chart"]
    if chart.get("error") or len(chart["result"])!=1: raise ValueError("行情未返回")
    r=chart["result"][0]
    if (r["meta"]["symbol"]!=symbol or r["meta"].get("currency")!="USD"
            or r["meta"].get("dataGranularity")!="1d"): raise ValueError("行情身份或單位不符")
    bars=r["indicators"]["quote"][0]
    events=r.get("events",{})
    # The provider reports historical prices and dividends on the latest split basis.
    # Restore pre-split dollars and share counts for each session before applying actions.
    if events.get("capitalGains"): raise ValueError("資本分派需要單獨核對")
    splits,divs={},{}
    for event in events.get("splits",{}).values():
        d=_day(event["date"])
        ratio=float(event["numerator"])/float(event["denominator"])
        if d in splits or not 0<ratio<1000: raise ValueError("拆股事件不明")
        splits[d]=ratio
    for event in events.get("dividends",{}).values():
        d=_day(event["date"])
        if d in divs or not 0<=event["amount"]<1e7: raise ValueError("分派事件不明")
        divs[d]=event["amount"]
    if any(min(days)<=d<=max(days) and d not in days for d in set(divs)|set(splits)):
        raise ValueError("公司行動日期未對上")
    results={}
    for i,ts in enumerate(r["timestamp"]):
        d=_day(ts)
        if d not in days: continue
        if d in results: raise ValueError("重複行情")
        k=math.prod(v for day,v in splits.items() if day>d)
        op,hi,lo,cl=(bars[f][i]*k for f in ("open","high","low","close"))
        if not 0<lo<=min(op,cl)<=max(op,cl)<=hi<1e8:raise ValueError("行情四價不符")
        vol=0 if symbol=="^VIX" else bars["volume"][i]/k
        if symbol!="^VIX" and not 0<vol<1e13: raise ValueError("缺少成交量")
        results[d]=dict(open=op,close=cl,volume=vol,split=splits.get(d,1),dividend=divs.get(d,0)*k)
    if set(days)!=results.keys():raise ValueError("缺少交易日行情")
    return results


def cboe_vix(raw,days):
    """Official index observations, never a tradable instrument."""
    out={}
    for row in csv.DictReader(io.StringIO(raw.decode("utf-8-sig"))):
        day=datetime.strptime(row["DATE"],"%m/%d/%Y").date().isoformat()
        if day not in days:continue
        op,hi,lo,cl=(float(row[k]) for k in ("OPEN","HIGH","LOW","CLOSE"))
        if day in out or not 0<lo<=min(op,cl)<=max(op,cl)<=hi<1000:
            raise ValueError("VIX identity or range")
        out[day]=dict(open=op,close=cl,volume=0,split=1,dividend=0)
    if set(days)!=out.keys():raise ValueError("incomplete VIX")
    return out


def routed(symbol,days):
    import requests
    if symbol not in SYMBOLS or not days or len(days)>310:raise ValueError("無法自動取價")
    start=datetime.combine(date.fromisoformat(min(days)),time.min,NY)-timedelta(days=1)
    if datetime.now(NY)<datetime.combine(date.fromisoformat(max(days)),time(17),NY):
        raise ValueError("當日未達截止時間")
    params={"period1":int(start.timestamp()),"period2":int(datetime.now(UTC).timestamp()),
            "interval":"1d","events":"div,splits,capitalGains"}
    headers={"User-Agent":"Winter local ETF research/1.0"}
    # A second Yahoo endpoint is transport redundancy, never a second publisher.
    for host in ("query1","query2"):
        try:
            url=f"https://{host}.finance.yahoo.com/v8/finance/chart/"+quote(symbol,safe="")
            with requests.get(url,params=params,headers=headers,timeout=(5,12),allow_redirects=False) as res:
                if res.status_code in (401,403,429):
                    if symbol=="^VIX":break
                    raise ConnectionRefusedError("行情來源暫停服務")
                if res.status_code!=200 or len(res.content)>4_000_000:continue
                return parse_chart(res.json(),symbol,days),"Yahoo-"+host+"-single-source"
        except (requests.RequestException,ValueError,TypeError,KeyError,IndexError):
            continue
    if symbol=="^VIX":
        with requests.get("https://cdn-api.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv",
                          headers=headers,timeout=(5,12),allow_redirects=False) as res:
            if res.status_code==200 and len(res.content)<=2000000:
                return cboe_vix(res.content,days),"Cboe-VIX-daily"
    raise ValueError("缺少可核對的報價")


def download(symbol,days):
    return routed(symbol,days)[0]


def fill(raw,fetch=download):
    src=csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    rows=list(src)
    days={r["date"] for r in rows}
    symbols={r["symbol"] for r in rows}
    if not rows or "native" in src.fieldnames or not symbols<=SYMBOLS:
        raise ValueError("外部決策檔不支援自動填寫")
    data={}; sources={}
    for symbol in sorted(symbols):
        if data and fetch is download:clock.sleep(.4)
        if fetch is download:
            data[symbol],sources[symbol]=routed(symbol,days)
        else:
            data[symbol]=fetch(symbol,days)
            sources[symbol]="local-replay"
    stamp=datetime.now(UTC).isoformat()
    output=io.StringIO(newline="")
    writer=csv.DictWriter(output,fieldnames=src.fieldnames)
    writer.writeheader()
    for r in rows:
        r.update(data[r["symbol"]][r["date"]],captured_utc=stamp,source=sources[r["symbol"]])
        writer.writerow(r)
    return output.getvalue().encode("utf-8-sig")


def collect_ready(root):
    from . import evidence_forward as desk
    done=[]; failed=0
    for p in desk.plans(root):
        if p["plan"]["kind"] in ("external","linked") or p["status"] not in ("ready","late","final_mark"): continue
        if not p["frozen_version_matches"]: failed+=1;continue
        try:
            raw=fill(desk.template(root,p["id"]))
            done.append(desk.submit(root,p["id"],raw)["status"])
        except ConnectionRefusedError:
            raise
        except Exception:
            failed+=1
            continue
    return dict(processed=len(done),missed=done.count("missed"),failed=failed)
