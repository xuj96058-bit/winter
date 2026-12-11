"""Public historical US shares/ETFs. No quotes, order gateways or account APIs.

prepare() may download missing charts. load_verified() is strictly offline.
Confirmation and replays use an immutable content-addressed snapshot, never
the provider's newest response or an unvalidated, mutable download cache.
"""
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, timedelta
from functools import lru_cache
from hashlib import sha256
import json
import math
import os
from pathlib import Path
import re
import subprocess
from tempfile import NamedTemporaryFile
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1] / "data" / "custom_pool"
DAILY_START, START, END = "2025-06-02", "2026-10-19", "2026-11-13"
NY = ZoneInfo("America/New_York")
LIMIT = 150
MAX_BYTES = 2_000_000
FIELDS = ("open","high","low","close","volume")
EXCHANGES = {"NMS","NGM","NCM","NYQ","ASE","PCX","BTS","BZX"}
# Extracted from the verified 1,998-session XNYS archive. The frozen test
# period has 20 full sessions, crosses DST, and contains no early closes.
HOLIDAYS = set(("2025-06-19 2025-07-04 2025-09-01 2025-11-27 2025-12-25 "
                "2026-01-01 2026-01-19 2026-02-16 2026-04-03 2026-05-25 "
                "2026-06-19 2026-07-03 2026-09-07").split())
CAL_SHA = "eadfd0483d747739ce1d1914bbbf7d9124af66965faaf492fc32a43b256ab70a"
VERSION = "winter-custom-us-v1"
ENTRIES = ("09:30","09:35","10:00")


def _need(condition, error):
    if not condition:
        raise ValueError(error)


def normalize_symbols(symbols):
    """Normalize US tickers (including class shares) before URL or path use."""
    if isinstance(symbols,str):
        _need(len(symbols)<=6000,"股票池內容過長。 / Symbol list too long.")
        symbols=[x for x in re.split(r"[\s,，、;；]+",symbols.strip()) if x]
    _need(isinstance(symbols,(list,tuple)) and 0<len(symbols)<=LIMIT,
          f"請輸入 1 至 {LIMIT} 個美股或 ETF 代碼。 / Invalid number of tickers.")
    names=set()
    for name in symbols:
        _need(isinstance(name,str) and len(name)<16 and re.fullmatch(r"[A-Za-z]{1,6}(?:[.-][A-Za-z])?",name.strip()),
              "請只填美國上市股票或 ETF 代碼，以逗號或空格分隔。 / Invalid ticker.")
        names.add(name.strip().upper().replace(".","-"))
    return sorted(names)


def _raw(obj):
    return json.dumps(obj,ensure_ascii=True,sort_keys=True,separators=(",",":"),allow_nan=False).encode("ascii")


def _digest(data):
    return sha256(data).hexdigest()


def _calendar():
    a,b=date.fromisoformat(DAILY_START),date.fromisoformat(END)
    sessions=[d.isoformat() for i in range((b-a).days+1)
              if (d:=a+timedelta(days=i)).weekday()<5 and d.isoformat() not in HOLIDAYS]
    _need(_digest("\n".join(sessions).encode())==CAL_SHA,"日曆核對失敗。 / XNYS calendar mismatch.")
    return sessions,{d:"16:00" for d in sessions if d>=START}


def _today():
    return datetime.now(NY).date()


@lru_cache(maxsize=8)
def _rolling_calendar(end):
    """Latest 20 completed sessions through this date, via Winter's XNYS calendar."""
    from .vibe_factors import PYTHON
    script = """
from datetime import date,timedelta
import exchange_calendars as xc,json,sys
end=date.fromisoformat(sys.argv[1])
start=end-timedelta(days=580)
cal=xc.get_calendar("XNYS",start=str(start),end=str(end))
dates=cal.sessions[-367:]
opens=[cal.session_open(d).tz_convert("America/New_York").strftime("%H:%M") for d in dates[-20:]]
if set(opens)!={"09:30"}:raise ValueError("Unexpected session opens")
print(json.dumps([[d.strftime("%Y-%m-%d") for d in dates],
    {d.strftime("%Y-%m-%d"):cal.session_close(d).tz_convert("America/New_York").strftime("%H:%M") for d in dates[-20:]}]))
"""
    env={k:v for k,v in os.environ.items() if k.upper() in {"SYSTEMROOT","WINDIR","TEMP","TMP"}}
    try:
        r=subprocess.run([str(PYTHON),"-I","-B","-X","utf8","-c",script,end],capture_output=True,check=True,
                         timeout=30,env=env,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        sessions,closes=json.loads(r.stdout)
    except (subprocess.SubprocessError,OSError,ValueError) as exc:
        raise ValueError("無法核對 XNYS 交易日曆。 / XNYS calendar unavailable.") from exc
    _need(len(sessions)==367 and len(closes)==20 and list(closes)==sessions[-20:] and
          sessions[-1]<=end and set(closes.values())<={"13:00","16:00"},"Unexpected XNYS calendar")
    return sessions,closes


def _url(symbol,interval,host="query1",*,daily_start=DAILY_START,start=START,end=END):
    first=daily_start if interval=="1d" else start
    begin=int(datetime.fromisoformat(first).replace(tzinfo=NY).timestamp())
    last=int((datetime.fromisoformat(end)+timedelta(days=1)).replace(tzinfo=NY).timestamp())
    return (f"https://{host}.finance.yahoo.com/v8/finance/chart/{symbol}?period1={begin}"
            f"&period2={last}&interval={interval}&events=div%2Csplits&includePrePost=false")


def _download(symbol,interval,dates):
    for host in ("query1","query2"):
        try:
            req=Request(_url(symbol,interval,host,**dates),headers={"User-Agent":"Mozilla/5.0"})
            with urlopen(req,timeout=25) as response:
                data=response.read(MAX_BYTES+1)
            _need(len(data)<=MAX_BYTES,"Oversize history")
            _chart(data,symbol,interval)
            return data
        except (ValueError,KeyError,TypeError,IndexError,OSError) as exc:
            error=exc
    raise ValueError(f"{symbol} 暫時無法取得 {interval} 行情。請核對代碼、網絡或來源的歷史保留期。"
                     f" / Historical data unavailable ({type(error).__name__}).") from error


def _install(path,data):
    """Publish a complete file without replacing another writer's snapshot."""
    path.parent.mkdir(parents=True,exist_ok=True)
    if not path.is_file():
        with NamedTemporaryFile(dir=path.parent,delete=False) as f:
            tmp=Path(f.name)
            f.write(data)
        try:
            if os.name=="nt":
                os.rename(tmp,path)  # Windows rename never replaces existing files.
            else:
                os.link(tmp,path)
        except FileExistsError:
            pass
        finally:
            tmp.unlink(missing_ok=True)
    _need(path.read_bytes()==data, "行情快取版本衝突，請重新核對。 / Chart cache conflict.")


def _chart(data,symbol,interval):
    _need(len(data)<=MAX_BYTES,"Oversize chart")
    c=json.loads(data)["chart"]
    _need(not c.get("error") and len(c["result"])==1,"Missing provider chart")
    r=c["result"][0]; m=r["meta"]
    _need(m["symbol"]==symbol and m["currency"]=="USD" and m["dataGranularity"]==interval and
          m["exchangeTimezoneName"]=="America/New_York" and m["instrumentType"] in ("EQUITY","ETF") and
          m["exchangeName"] in EXCHANGES,"代碼、交易所、幣別或行情頻率不符。 / Unexpected US market data.")
    stamps=r["timestamp"]; quotes=r["indicators"]["quote"]
    _need(len(quotes)==1 and all(len(quotes[0][k])==len(stamps) for k in FIELDS)
          and all(type(ts) is int for ts in stamps) and stamps==sorted(set(stamps)),
          "行情時間重複或欄位不完整。 / Invalid chart timestamps or lengths.")
    return r,dict(type=m["instrumentType"],exchange=m["exchangeName"],currency="USD")


def _positive(x):
    return type(x) in (float,int) and math.isfinite(x) and x>0


def _events(chart,dates):
    events=chart.get("events",{})
    _need(not (set(k for k,v in events.items() if v)-{"dividends","splits"}),"Unsupported corporate action")
    div,splits={},{}
    for key,out in (("dividends",div),("splits",splits)):
        for v in events.get(key,{}).values():
            d=datetime.fromtimestamp(v["date"],NY).date().isoformat()
            _need(d in dates and d not in out,"Unexpected corporate action date")
            value=[v["amount"]] if key=="dividends" else [v["numerator"],v["denominator"]]
            _need(all(_positive(x) for x in value),"Invalid corporate action")
            out[d]=value[0] if key=="dividends" else value
    return div,splits


def _rows(chart,start,end):
    q=chart["indicators"]["quote"][0]
    for i,ts in enumerate(chart["timestamp"]):
        t=datetime.fromtimestamp(ts,NY)
        d=t.date().isoformat()
        if not start<=d<=end:
            continue  # Yahoo often appends the current quote to expired requests.
        vals=[q[k][i] for k in FIELDS]
        if all(x is None for x in vals[:4]) and vals[-1] in (0,None):
            continue  # Apply gap policy later. Never interpolate executions.
        op,hi,lo,cl,vol=vals
        _need(all(_positive(x) for x in vals[:4]) and hi>=max(op,cl)
              and lo<=min(op,cl) and type(vol) is int and vol>=0,
              f"{d} {t:%H:%M} 價量無效。 / Invalid OHLCV.")
        yield d,t,dict(zip(FIELDS,vals))


class MissingSplitEvidence(ValueError):
    pass


def _restore_basis(symbol,daily,intraday,closes,post_raw):
    """Undo a verified POST-window split already applied to historical daily OHLCV.
    Only split terms, never subsequent returns/prices, enter this unit conversion.
    """
    ratios=[frame[max(frame)]["close"]/daily[d]["close"] for d,frame in intraday.items()]
    if all(abs(x-1)<=.02 for x in ratios):
        _need(post_raw is None,"Unnecessary split evidence")
        return []
    if post_raw is None:
        raise MissingSplitEvidence("日線與盤中價格單位不符。 / Need corroborating split event.")
    chart,_=_chart(post_raw,symbol,"1d")
    dates={datetime.fromtimestamp(ts,NY).date().isoformat() for ts in chart["timestamp"]}
    _,events=_events(chart,dates)
    actions=[[d,*events[d]] for d in sorted(events) if d>max(closes)]
    ratio=math.prod(a/b for _,a,b in actions)
    _need(actions and _positive(ratio) and all(abs(x/ratio-1)<=.02 for x in ratios),
          "拆股紀錄無法解釋報價差異。 / Incompatible daily/intraday price basis.")
    for v in daily.values():
        for k in ("open","high","low","close","dividend"):
            v[k]*=ratio
        v["volume"]/=ratio
    return actions


def _decode(symbol,day_raw,intra_raw,sessions,closes,post_raw=None):
    rd,info=_chart(day_raw,symbol,"1d"); ri,check=_chart(intra_raw,symbol,"5m")
    _need(info==check,"日線與分時的證券資料不同。 / Instrument mismatch.")
    days=set(sessions)
    first,last=min(closes),max(closes)
    dividends,splits=_events(rd,days)
    di,si=_events(ri,closes)
    _need(not si and all(d<first for d in splits),"回測期內有拆股。 / Split during the study.")
    _need(all(dividends.get(d)==amount for d,amount in di.items()),"Distribution records disagree")
    daily={}
    for d,t,bar in _rows(rd,sessions[0],last):
        _need(d in days and d not in daily and bar["volume"]>0,f"{d} 日線缺失或重複。 / Invalid daily session.")
        daily[d]=dict(date=d,dividend=dividends.get(d,0),**bar)
    # Require each day of the trailing common window. Avoid pre-split volume
    # units and avoid fabricating warm-up records for recent listings.
    lower=max(splits,default=sessions[0])
    count=0
    for d in reversed(sessions):
        if d<lower or d not in daily: break
        count+=1
    warmup=count-len(closes)
    _need(warmup>=21, "日線不足，須有完整回測期及至少 21 個連續預熱交易日。 / Insufficient daily history.")
    intraday={d:{} for d in closes}
    for d,t,bar in _rows(ri,first,last):
        hm=f"{t.hour:02}:{t.minute:02}"
        _need(d in closes and t.second==0 and t.minute%5==0 and "09:30"<=hm<closes[d]
              and hm not in intraday[d],f"{d} {hm} 不屬於正常交易時段。 / Unexpected session time.")
        intraday[d][hm]=bar
    gaps=[];zeros=0;basis=0.;blocked={hm:[] for hm in ENTRIES}
    for d,stop in closes.items():
        end_min=int(stop[:2])*60+int(stop[3:])
        expected=[f"{m//60:02}:{m%60:02}" for m in range(570,end_min,5)]
        frame=intraday[d]
        lastbar=expected[-1]
        _need(lastbar in frame and frame[lastbar]["volume"]>0,f"{d} {lastbar} 缺少平倉行情。 / Missing exit bar.")
        for hm in ENTRIES:
            if hm not in frame or frame[hm]["volume"]<=0:
                blocked[hm].append([symbol,d])
        missing=[hm for hm in expected if hm not in frame]
        _need(len(missing)<=3,f"{d} 盤中行情缺口過多。 / Excessive intraday gaps.")
        gaps.extend([symbol,d,hm] for hm in missing)
        zeros+=sum(x["volume"]==0 for x in frame.values())
    actions=_restore_basis(symbol,daily,intraday,closes,post_raw)
    for d,frame in intraday.items():
        opening=abs(frame["09:30"]["open"]/daily[d]["open"]-1) if "09:30" in frame else 0
        closing=abs(frame[max(frame)]["close"]/daily[d]["close"]-1)
        basis=max(basis,opening,closing)
        _need(opening<=.05 and closing<=.02,f"{d} 日線與盤中報價差距過大。 / Incompatible price basis.")
    info.update(available_warmup=warmup,distributions=len(dividends),
                splits=[[d,*splits[d]] for d in sorted(splits)],
                zero_volume_bars=zeros,missing_count=len(gaps),
                intraday_bars=sum(map(len,intraday.values())),max_basis_gap=basis,
                blocked_entries=blocked,post_splits=actions)
    return daily,intraday,info,gaps


def _paths(sessions,closes):
    dates=dict(daily_start=sessions[0],start=min(closes),end=max(closes))
    return ROOT/(dates["start"].replace("-","")+"-"+dates["end"].replace("-","")), dates


def _window(symbols):
    sessions,closes=_calendar()
    folder,_=_paths(sessions,closes)
    if (_today()-date.fromisoformat(START)).days>57 and any(
            not (folder/f"{s}-{k}.json").exists() for s in symbols for k in ("1d","5m")):
        # Select the period BEFORE requesting quotes. Never shrink or slide
        # the window to bypass a symbol's failed checks or poor performance.
        return _rolling_calendar((_today()-timedelta(days=1)).isoformat())
    return sessions,closes


def _blob(kind,digest):
    _need(isinstance(digest,str) and re.fullmatch(r"[0-9a-f]{64}",digest),
          "缺少行情指紋。 / Invalid snapshot digest.")
    return ROOT/kind/(digest+".json")


def _get(kind,digest):
    path=_blob(kind,digest)
    _need(path.is_file() and path.stat().st_size<=MAX_BYTES,"找不到完整的行情快照。 / Snapshot unavailable.")
    raw=path.read_bytes()
    _need(_digest(raw)==digest,"行情檔案已改變。 / Snapshot digest mismatch.")
    return raw


def _symbol(s,sessions,closes,expected=None,keep=False):
    folder,dates=_paths(sessions,closes)
    def get(key):
        if expected is not None:
            return _get("objects",expected["raw"][key])
        cached=folder/f"{s}-{key}.json"
        if cached.is_file():
            _need(cached.stat().st_size<=MAX_BYTES,"Oversize chart")
            return cached.read_bytes()
        if key=="post":
            return _download(s,"1d",dict(daily_start=dates["end"],end=_today().isoformat()))
        return _download(s,key,dates)
    try:
        parts={k:get(k) for k in ("1d","5m")}
        inputs=(s,parts["1d"],parts["5m"],sessions,closes)
        try:
            daily,intra,info,gaps=_decode(*inputs)
        except MissingSplitEvidence:
            parts["post"]=get("post")
            daily,intra,info,gaps=_decode(*inputs,parts["post"])
        info["raw"]={k:_digest(v) for k,v in parts.items()}
        if expected is None:
            for k,v in parts.items():
                _install(_blob("objects",info["raw"][k]),v)
                _install(folder/f"{s}-{k}.json",v)
        else:
            _need(expected==info,"核實結果與快照不符。 / Chart validation receipt mismatch.")
        return (daily if keep else None,intra if keep else None,info,gaps)
    except (OSError,ValueError,KeyError,TypeError,IndexError,OverflowError) as exc:
        raise ValueError(f"{s} · {exc}") from exc


def _assemble(symbols,sessions,closes,records):
    files={s:rec[2] for s,rec in records.items()}
    warm=min(f["available_warmup"] for f in files.values())
    missing=[gap for rec in records.values() for gap in rec[3]]
    blocked={hm:[pair for f in files.values() for pair in f["blocked_entries"][hm]] for hm in ENTRIES}
    _need(any(not bad for bad in blocked.values()),"股票池沒有全期可成交的共同入場時間。 / No common valid entry.")
    source=dict(version=VERSION,provider="Yahoo Finance v8 charts",currency="USD",
                calendar="XNYS",timezone="America/New_York",calendar_sha256=_digest(_raw([sessions,closes])),
                daily_start=sessions[0],start=min(closes),end=max(closes),
                sessions=len(closes),symbols=symbols,session_last=closes,files=files,
                warmup_sessions=warm,common_start=sessions[-warm-len(closes)],
                missing_intraday=missing,missing_count=len(missing),blocked_entries=blocked,
                zero_volume_bars=sum(f["zero_volume_bars"] for f in files.values()),
                intraday_bars=sum(f["intraday_bars"] for f in files.values()),
                daily_sha256=_digest(_raw({s:[f["raw"]["1d"],f["raw"].get("post")] for s,f in files.items()})),
                intraday_sha256=_digest(_raw({s:f["raw"]["5m"] for s,f in files.items()})),
                basis="USD quote OHLCV, not dividend-adjusted. Signals use shared contiguous post-split history. "
                      "Verified later split terms may restore daily quote units. No overnight distributions. "
                      "Only positive-volume entry/exit bars. Absent marks are listed and never interpolated.")
    return source


def prepare(symbols):
    """Fill gaps in the download cache on explicit draft generation, then seal."""
    names=normalize_symbols(symbols)
    sessions,closes=_window(names)
    with ThreadPoolExecutor(max_workers=3) as pool:
        records=dict(zip(names,pool.map(lambda s:_symbol(s,sessions,closes),names),strict=True))
    manifest=_assemble(names,sessions,closes,records)
    raw=_raw(manifest)
    key=_digest(raw)
    _install(_blob("manifests",key),raw)
    return dict(manifest,id=key,sha256=key)


def load_verified(snapshot_id):
    """Read and revalidate all pinned market inputs offline. Never refetch."""
    manifest=json.loads(_get("manifests",snapshot_id))
    names=normalize_symbols(manifest["symbols"])
    sessions,closes=(_calendar() if manifest["end"]==END else _rolling_calendar(manifest["end"]))
    records={s:_symbol(s,sessions,closes,manifest["files"][s],keep=True) for s in names}
    _need(manifest==_assemble(names,sessions,closes,records),
          "股票池或行情核實結果不符。 / Market data manifest mismatch.")
    days=sessions[-len(closes)-manifest["warmup_sessions"]:]
    daily={s:{d:r[0][d] for d in days} for s,r in records.items()}
    intraday={s:r[1] for s,r in records.items()}
    return daily,intraday,dict(manifest,id=snapshot_id,sha256=snapshot_id)
