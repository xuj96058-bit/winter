"""Validate the original Yahoo Finance 5m responses and atomically install a new archive.

Run under Winter's Vibe Python (exchange_calendars). The input directory contains the raw
11 SYMBOL.json responses and a sources.json {retrieved,urls}. Never replace an existing snapshot.
"""
import hashlib,json,sys,shutil
from pathlib import Path
from tempfile import TemporaryDirectory
from datetime import datetime
sys.path.insert(0,str(Path(__file__).resolve().parents[2]))
from winter_agents import blend_intraday_data as arc
from winter_agents import sector_history_archive as daily

def capture(folder,dest):
    import exchange_calendars as xc
    spec=json.loads((folder/"sources.json").read_bytes())
    assert datetime.fromisoformat(spec["retrieved"]).tzinfo is not None
    cal=xc.get_calendar("XNYS",start="2026-10-16",end="2026-11-16")
    days=cal.sessions_in_range(arc.START,arc.END)
    sched={d.strftime("%Y-%m-%d"):cal.session_close(d).tz_convert(arc.NY).strftime("%H:%M") for d in days}
    if sched!=arc.verified_calendar() or any(cal.session_open(d).tz_convert(arc.NY).strftime("%H:%M")!="09:30" for d in days):
        raise ValueError("Unexpected XNYS calendar")
    bars,old=daily.load_verified()
    manifest=dict(schema=1,label="Yahoo Finance / NYSE Arca sector ETFs / regular-session 5-minute bars",
           start=arc.START,end=arc.END,interval="5m",timezone="America/New_York",sessions=len(sched),
           session_last=sched,calendar="XNYS "+xc.__version__,daily_source_sha256=old["sha256"],retrieved_utc=spec["retrieved"],
           basis="Historical regular-session 5-minute OHLC, time label is the bar start. No quote or bar outside the research window is used. Opening and closing bar prints need not equal exchange auction prices. Zero-volume bars cannot be used to trade.",files={})
    if dest.exists():raise FileExistsError("Existing snapshot is immutable")
    dest.parent.mkdir(parents=True,exist_ok=True)
    p1=int(datetime.fromisoformat(arc.START+"T00:00:00+00:00").timestamp())
    p2=int(datetime.fromisoformat("2026-11-14T00:00:00+00:00").timestamp())
    with TemporaryDirectory(dir=dest.parent,prefix=".intraday-") as tmp:
        stage=Path(tmp)/"capture";stage.mkdir()
        for s in arc.SYMBOLS:
            url=spec['urls'][s]
            if url not in {f"https://{h}.finance.yahoo.com/v8/finance/chart/{s}?period1={p1}&period2={p2}&interval=5m&includePrePost=false&events=div%2Csplits" for h in ('query1','query2')}:raise ValueError(s+" URL")
            raw=(folder/(s+".json")).read_bytes(); data,receipt=arc.decode(raw,s,sched)
            # The two Yahoo products may use different print coverage. Detect incompatible units,
            # without overwriting one series with the other or assuming identical auctions.
            opening=max(abs(series["09:30"]["open"]/bars[s][d]["open"]-1) for d,series in data.items())
            closing=max(abs(series["15:55"]["close"]/bars[s][d]["close"]-1) for d,series in data.items())
            if max(opening,closing)>.02:raise ValueError(s+" daily/intraday basis")
            (stage/(s+".json")).write_bytes(raw)
            manifest["files"][s]=dict(url=url,sha256=hashlib.sha256(raw).hexdigest(),daily_open_max_relative_difference=opening,
                                      daily_close_max_relative_difference=closing,**receipt)
        out=(json.dumps(manifest,sort_keys=True,indent=2,ensure_ascii=False,allow_nan=False)+"\n").encode()
        (stage/"manifest.json").write_bytes(out);stage.rename(dest)
    print(hashlib.sha256(out).hexdigest())

if __name__=="__main__":capture(Path(sys.argv[1]).resolve(),arc.SNAPSHOT)
