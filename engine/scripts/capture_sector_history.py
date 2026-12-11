"""Build a NEW dated sector-history snapshot. Run with Winter's Vibe Python (exchange_calendars).
Use --raw-dir to ingest 11 already downloaded Yahoo JSON responses or --fetch for public GETs.
Review and explicitly pin the printed manifest hash in sector_history_archive before activation.
"""
import argparse
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory
from urllib.request import Request, urlopen

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from winter_agents import sector_history_archive as arc


def capture(dest, raw_dir):
    import exchange_calendars as xc
    if dest.exists():
        raise ValueError("Refusing to overwrite an existing capture")
    cal = xc.get_calendar("XNYS", start="2018-12-01", end="2026-11-14")
    sessions = cal.sessions.strftime("%Y-%m-%d").tolist()
    if arc.hash_bytes("\n".join(sessions).encode("ascii")) != arc.XNYS_SHA256:
        raise ValueError("XNYS calendar differs from the manually reviewed trading dates")
    original = arc.ROOT/"engine"/"memory_training"/"private"/"sector_price_cache"
    basis = ("Yahoo daily quote.open/high/low/close and cash dividends on a constant final split-share basis. "
             "Dividend events are credited once on the ex-date. Adjusted close is only used to verify the "
             "dividend basis and is never used for fills or signals. Volume is the vendor field. "
             "Displayed share quantities before a split are in equivalent post-split units.")
    files, changes, dates_overlap, asofs = {}, [], {}, []
    dest.parent.mkdir(exist_ok=True,parents=True)
    with TemporaryDirectory(prefix=".sector-capture-",dir=dest.parent) as tmp:
        staging=Path(tmp)/"snapshot"
        staging.mkdir()
        for s in arc.SYMBOLS:
            url=(f"https://query1.finance.yahoo.com/v8/finance/chart/{s}?period1=1543622400"
                 "&period2=1794614400&interval=1d&events=div%2Csplits%2CcapitalGains")
            if raw_dir is None:
                with urlopen(Request(url,headers={"User-Agent":"Mozilla/5.0"}),timeout=25) as r:
                    raw=r.read(10_000_001)
                stamp=datetime.now(timezone.utc).timestamp()
            else:
                p=raw_dir/(s+".json")
                raw=p.read_bytes()
                stamp=p.stat().st_mtime
            if len(raw)>10_000_000:
                raise ValueError("Unexpected response length")
            bars,checks = arc.decode(raw,s)
            if list(bars) != sessions:
                raise ValueError("NYSE calendar differs for " + s)
            old_raw=(original/(s+".json")).read_bytes()
            old=json.loads(old_raw)["chart"]["result"][0]
            q=old["indicators"]["quote"][0]
            dist={arc._date(v["date"]):v["amount"] for v in old.get("events",{}).get("dividends",{}).values()}
            overlap=[arc._date(t) for t in old["timestamp"] if arc.START<=arc._date(t)<=arc.END]
            idx={arc._date(t):i for i,t in enumerate(old["timestamp"])}
            if s == arc.SYMBOLS[0]:
                dates_overlap = dict(start=overlap[0],end=overlap[-1],sessions_per_symbol=len(overlap))
            if (len(overlap),overlap[0],overlap[-1]) != (275,"2025-10-13","2026-11-13"):
                raise ValueError("Unexpected legacy archive dates")
            for d in overlap:
                comparable={k:q[k][idx[d]] for k in ("open","high","low","close","volume")}
                comparable["dividend"]=dist.get(d,0.)
                for k,v in comparable.items():
                    if v != bars[d][k]:
                        if k != "volume":
                            raise ValueError(f"{s} {d}: restated {k}; manually review before activating")
                        changes.append(dict(symbol=s,date=d,field=k,previous=v,new=bars[d][k]))
            (staging/(s+".json")).write_bytes(raw)
            stamp_s=datetime.fromtimestamp(stamp,timezone.utc).isoformat(timespec="seconds")
            asofs.append(stamp_s)
            files[s]=dict(url=url,sha256=arc.hash_bytes(raw),legacy_sha256=arc.hash_bytes(old_raw),
                          retrieved_utc=stamp_s,**checks)
        m=dict(schema=1,label="Yahoo Finance / NYSE Arca sector ETFs",start=arc.START,end=arc.END,sessions=len(sessions),
               retrieved_utc=max(asofs),calendar=f"XNYS · exchange_calendars {xc.__version__}",calendar_sha256=arc.XNYS_SHA256,
               basis=basis,split_notice=arc.SPLIT_NOTICE,files=files,
               legacy_overlap=dict(**dates_overlap,price_and_dividend_changes=0,volume_revisions=changes))
        out=(json.dumps(m,indent=2,ensure_ascii=False,sort_keys=True,allow_nan=False)+"\n").encode()
        (staging/"manifest.json").write_bytes(out)
        staging.rename(dest)
    print("Verified",dest,"manifest SHA256",arc.hash_bytes(out))


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    mode=cli.add_mutually_exclusive_group(required=True)
    mode.add_argument("--raw-dir",type=Path)
    mode.add_argument("--fetch",action="store_true")
    cli.add_argument("--output",type=Path,required=True)
    args=cli.parse_args()
    capture(args.output.resolve(), args.raw_dir)

