"""Immutable public five-minute ETF research snapshot; no network and no execution API."""
from datetime import date,datetime,timedelta
from zoneinfo import ZoneInfo
from pathlib import Path
from hashlib import sha256
import json,math
from . import sector_history_archive as daily

START,END="2026-10-19","2026-11-13"
SYMBOLS=daily.SYMBOLS
NY=ZoneInfo("America/New_York")
SNAPSHOT=Path(__file__).resolve().parents[1]/"data"/"sector_intraday"/"20261019-20261113-5m-v1"
MANIFEST_SHA256="aac533f316dd1726b5440d38861c419eb316b034eadb20ec99a1ff0d0727aa4e"

def _require(ok,msg):
    if not ok: raise ValueError("盤中行情未能核實 / Intraday archive: "+msg)

def verified_calendar():
    # This frozen interval has 20 regular NYSE sessions and no holiday or early close.
    # The capture script cross-checks every open/close with the installed XNYS calendar.
    first=date.fromisoformat(START)
    return {(first+timedelta(days=n)).isoformat():"16:00" for n in range((date.fromisoformat(END)-first).days+1)
            if (first+timedelta(days=n)).weekday()<5}

def decode(raw,s,calendar):
    _require(s in SYMBOLS and calendar==verified_calendar(),"identity or session list")
    chart=json.loads(raw)["chart"]
    _require(not chart.get("error") and len(chart["result"])==1,"provider response")
    result=chart["result"][0]; m=result["meta"]
    _require(tuple(m[k] for k in ("symbol","currency","instrumentType","dataGranularity","exchangeTimezoneName","exchangeName"))==
             (s,"USD","ETF","5m","America/New_York","PCX"),"provider identity/interval")
    _require(not any(result.get("events",{}).values()),"unexpected corporate action")
    q=result["indicators"]["quote"]
    _require(len(q)==1,"quotes");q=q[0]
    fields=("open","high","low","close","volume")
    stamps=result["timestamp"]
    _require(stamps==sorted(set(stamps)) and all(len(q[k])==len(stamps) for k in fields),"bar lengths/order")
    series={d:{} for d in calendar};excluded=0;zeros=0
    for i,stamp in enumerate(stamps):
        _require(type(stamp) is int,"timestamp")
        t=datetime.fromtimestamp(stamp,NY); d=t.date().isoformat(); hm=t.strftime("%H:%M")
        if d<START or d>END:
            excluded+=1;continue
        _require(d in calendar and t.second==0 and t.minute%5==0 and "09:30"<=hm<calendar[d] and hm not in series[d],"regular session")
        row={k:q[k][i] for k in fields}
        _require(all(type(row[k]) in (float,int) and math.isfinite(row[k]) and row[k]>0 for k in fields[:4])
                 and row['low']<=min(row['open'],row['close'])<=max(row['open'],row['close'])<=row['high']
                 and type(row['volume']) is int and row['volume']>=0,f"{s} {d} {hm} OHLCV")
        zeros+=int(row["volume"]==0);series[d][hm]=row
    for d,close in calendar.items():
        minutes=int(close[:2])*60+int(close[-2:])
        expected=[f"{m//60:02d}:{m%60:02d}" for m in range(570,minutes,5)]
        _require(list(series[d])==expected,f"{s} {d} five-minute grid")
        _require(series[d]["09:35"]["volume"]>0 and series[d][expected[-1]]["volume"]>0,f"{s} {d} default execution bar volume")
    return series,dict(bars=sum(map(len,series.values())),excluded_outside_window=excluded,zero_volume_bars=zeros)

def load_verified():
    raw=(SNAPSHOT/"manifest.json").read_bytes();digest=sha256(raw).hexdigest()
    _require(digest==MANIFEST_SHA256,"manifest digest")
    m=json.loads(raw); cal=verified_calendar()
    _require(m["session_last"]==cal and m["start"]==START and m["end"]==END and set(m["files"])==set(SYMBOLS)
             and m["daily_source_sha256"]==daily.MANIFEST_SHA256,"source/coverage")
    bars={}
    for s in SYMBOLS:
        data=(SNAPSHOT/(s+".json")).read_bytes(); record=m["files"][s]
        _require(sha256(data).hexdigest()==record["sha256"],s+" digest")
        bars[s],checks=decode(data,s,cal)
        _require(all(checks[k]==record[k] for k in checks),s+" validation receipt")
    return bars,dict(m,sha256=digest)
