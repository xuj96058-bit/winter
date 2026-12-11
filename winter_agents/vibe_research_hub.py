"""Versioned local research notes, public source captures and attributable numerical audits."""
from contextlib import closing, contextmanager
from datetime import date, datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import subprocess
import tempfile
from urllib.parse import urlsplit

from . import a1, vibe_bridge

DB = a1.PRIVATE / "vibe_research_hub.sqlite3"
WORKER = Path(__file__).with_name("vibe_research_hub_worker.py")
STATUSES = ("exploring", "testing", "validated", "rejected", "monitoring")
FEEDS = {"fred":"https://fred.stlouisfed.org", "13f":"https://www.sec.gov/edgar/search/",
         "hkex":"https://www.hkex.com.hk/Mutual-Market/Stock-Connect",
         "north":"https://www.hkex.com.hk/Mutual-Market/Stock-Connect", "south":"https://www.hkex.com.hk/Mutual-Market/Stock-Connect",
         "stockflow":"https://data.eastmoney.com/zjlx/"}


def _json(value):
    return json.dumps(value, ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False)


def _worker(op, **payload):
    env = vibe_bridge.environment()
    with tempfile.TemporaryDirectory(dir=env["TEMP"]) as directory:
        env.update(HOME=directory,USERPROFILE=directory,VIBE_TRADING_HOME=directory,APPDATA=directory,LOCALAPPDATA=directory)
        try:
            proc = subprocess.run([str(vibe_bridge.PY),"-I","-B","-X","utf8",str(WORKER)],
                input=_json(dict(op=op,**payload)),encoding="utf8",capture_output=True,cwd=directory,
                env=env,creationflags=vibe_bridge.FLAGS,timeout=65)
        except subprocess.TimeoutExpired as exc:
            raise ValueError("資料來源逾時 / Source timed out") from exc
    if proc.returncode:
        raise ValueError("Vibe 研究工具未能完成 / Research adapter did not finish")
    # Some providers emit informational logging before their envelope.
    reply = json.loads(proc.stdout.strip().splitlines()[-1])
    if "error" in reply:
        raise ValueError(reply["error"])
    return reply["result"]


def _text(value, limit=2000):
    if not isinstance(value,str) or not value.strip() or len(value)>limit:
        raise ValueError("請填寫內容並符合長度限制 / A nonempty value within the length limit is required")
    return value.strip()


def _url(value):
    parts=urlsplit(_text(value,1800))
    if parts.scheme!="https" or not parts.hostname or parts.username or parts.password:
        raise ValueError("來源須為 HTTPS 網址 / Expected an HTTPS source")
    return value.strip()


def _date(value):
    d=date.fromisoformat(value)
    if d>datetime.now(timezone.utc).date(): raise ValueError("日期晚於現在 / Future date")
    return d.isoformat()


@contextmanager
def _write():
    DB.parent.mkdir(parents=True,exist_ok=True)
    with closing(sqlite3.connect(DB,timeout=50)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS records(kind TEXT, id TEXT PRIMARY KEY, created TEXT, payload TEXT)")
        db.execute("CREATE TABLE IF NOT EXISTS hypotheses(id TEXT PRIMARY KEY, payload TEXT)")
        db.execute("BEGIN IMMEDIATE")
        yield db


def _save(db,kind,data):
    raw=_json(data); key=kind+"-"+hashlib.sha256(raw.encode()).hexdigest()
    db.execute("INSERT OR IGNORE INTO records VALUES(?,?,?,?)",(kind,key,datetime.now(timezone.utc).isoformat(),raw))
    return key


def records(kind):
    if not DB.is_file():return []
    with closing(sqlite3.connect(DB.as_uri()+"?mode=ro",uri=True)) as db:
        return [dict(id=k,created=t,**json.loads(body)) for k,t,body in db.execute(
            "SELECT id,created,payload FROM records WHERE kind=? ORDER BY rowid DESC",(kind,))]


def hypotheses():
    if not DB.is_file():return []
    with closing(sqlite3.connect(DB.as_uri()+"?mode=ro",uri=True)) as db:
        return [json.loads(row[0]) for row in db.execute("SELECT payload FROM hypotheses ORDER BY rowid DESC")]


def backtests():
    from . import vibe_hypothesis_studies as studies
    return studies.catalog()


def change_hypothesis(action, *, title="", thesis="", rule="", universe="", signal="", key="", status="", evidence="", backtest="",link_allowed=None):
    """Commit each upstream registry mutation and its old/new history atomically."""
    if action=="create":
        args=dict(title=_text(title,160),thesis=_text(thesis),invalidation_notes=_text(rule),universe=universe[:300],signal_definition=signal[:800])
    elif action=="link":
        from . import vibe_hypothesis_studies as studies
        record=studies.linked(backtest)
        args=dict(hypothesis_id=key,run_card_path="winter:"+backtest,metrics=record,notes=evidence[:2000])
    elif action=="update":
        if status not in STATUSES: raise ValueError("Unknown status")
        args=dict(hypothesis_id=key,status=status)
        evidence=_text(evidence)
    else:
        raise ValueError("Unknown action")
    with _write() as db:
        old=[json.loads(row[0]) for row in db.execute("SELECT payload FROM hypotheses ORDER BY rowid")]
        before=next((r for r in old if r["hypothesis_id"]==key),None)
        if action!="create" and before is None:raise ValueError("找不到假設 / Unknown hypothesis")
        if action=="link" and link_allowed is not None and not link_allowed(before,record):
            raise ValueError("本題無權引用所選版本。 / The selected version is restricted.")
        if action=="update":
            facts=before["data_sources"]
            args["data_sources"]=facts if evidence in facts else [*facts,evidence]
            if status==before["status"] and evidence in facts:return before
        if action=="link" and any(r["run_card_path"]==args["run_card_path"] for r in before["run_cards"]):return before
        out=_worker("hypothesis",registry=old,action=action,args=args)["record"]
        db.execute("INSERT OR REPLACE INTO hypotheses VALUES(?,?)",(out["hypothesis_id"],_json(out)))
        _save(db,"hypothesis_revision",dict(hypothesis_id=out["hypothesis_id"],operation=action,prior=before,record=out))
    return out


def sample(markdown,title,source_id=""):
    text=_text(markdown,300000)
    sha=hashlib.sha256(text.encode()).hexdigest()
    result=_worker("sample",markdown=text,seed=int(sha[:10],16))
    return dict(title=_text(title,250),source_id=source_id,report_sha256=sha,**result)


def audit(packet,observations,*,parent_id=None,observation_entry=None):
    sampled=packet["sample"]
    if not sampled:raise ValueError("沒有可抽查數字 / No extracted figures")
    available={p["id"] for p in sampled}
    if set(observations)-available:raise ValueError("Unknown sampled point")
    checks=[]
    for p in sampled:
        row=dict(p)
        if p["id"] in observations:
            item=observations[p["id"]]
            for suffix in ("","2"):
                if not suffix or item.get("url2"):
                    value=float(item["value"+suffix])
                    if not math.isfinite(value):raise ValueError("Expected finite source figure")
                    row["fetched_value"+suffix]=value
                    row["fetched_source"+suffix]=_url(item["url"+suffix])
                    row["reference_date"+suffix]=_date(item["date"+suffix])
            if row.get("fetched_source2")==row["fetched_source"]:raise ValueError("Duplicate source")
        checks.append(row)
    native=_worker("verdict",checks=checks,title=packet["title"])
    status="incomplete" if len(observations)<len(sampled) else native["verdict"]
    result=dict(packet=packet,checks=checks,checked=len(observations),sampled=len(sampled),status=status,upstream=native)
    if parent_id is not None:
        result.update(previous_audit=parent_id, observation_entry=observation_entry)
    with _write() as db:key=_save(db,"audit",result)
    return dict(id=key,**result)


def capture(kind, **query):
    if kind not in FEEDS:raise ValueError("Unknown public feed")
    if kind=="fred":
        if not re.fullmatch(r"[A-Z0-9_]{1,40}",query["series"]):raise ValueError("Invalid FRED series")
        if _date(query["start"])>_date(query["end"]):raise ValueError("Invalid date range")
    elif kind=="hkex":
        _date(query["date"])
    elif kind=="13f":
        _text(query["manager"],80)
        if not re.fullmatch(r"(19|20)\d{2}Q[1-4]",query["quarter"]):raise ValueError("Use YYYYQ1–YYYYQ4")
        yr,quarter=query["quarter"].split("Q");today=date.today()
        if (int(yr),int(quarter))>=(today.year,(today.month-1)//3+1):raise ValueError("Quarter has not ended")
    else:
        if type(query["days"])!=int or not 1<=query["days"]<=60:raise ValueError("Invalid lookback")
        if kind=="stockflow" and not re.fullmatch(r"(\d{6}\.(SH|SZ)|\d{5}\.HK)",query["code"]):
            raise ValueError("Use 600519.SH, 000001.SZ or 00700.HK")
    received=datetime.now(timezone.utc).isoformat()
    out=_worker(kind,query=query)
    if not out.get("ok") or not out.get("data") or (kind=="stockflow" and not out["data"].get(query["code"],{}).get("rows")):
        raise ValueError(str(out.get("error") or "供應商沒有可用資料 / No observations from provider")[:420])
    data=out["data"]
    if kind in ("north","south") and not data.get("history") and not data.get("realtime"):
        raise ValueError("供應商沒有可用資料 / No observations from provider")
    result=dict(kind_name=kind,query=query,retrieved_at=received,source=out.get("url") or FEEDS[kind],result=out)
    with _write() as db:key=_save(db,"public_data",result)
    return dict(id=key,**result)

def archive_reports():
    return a1.list_editions()


def archive_report(key):
    return a1._report(key)


def event_symbols():
    from . import custom_pool_data as pool, sector_history_archive as sectors
    symbols=set(sectors.SYMBOLS)
    for path in (pool.ROOT/"manifests").glob("*.json"):
        manifest=json.loads(pool._get("manifests",path.stem))
        symbols.update(manifest["symbols"])
    return sorted(symbols)


def _market(symbol):
    from . import custom_pool_data as pool, sector_history_archive as sectors
    if symbol in sectors.SYMBOLS:
        manifest=json.loads((sectors.SNAPSHOT/"manifest.json").read_bytes())
        if sectors.hash_bytes((sectors.SNAPSHOT/"manifest.json").read_bytes())!=sectors.MANIFEST_SHA256:
            raise ValueError("Unverified sector archive")
        raw=(sectors.SNAPSHOT/(symbol+".json")).read_bytes()
        if sectors.hash_bytes(raw)!=manifest["files"][symbol]["sha256"]:
            raise ValueError("Historical price digest mismatch")
        chart=json.loads(raw)["chart"]["result"][0]
        sectors.decode(raw,symbol)
    else:
        for path in sorted((pool.ROOT/"manifests").glob("*.json")):
            manifest=json.loads(pool._get("manifests",path.stem))
            if symbol in manifest["files"]:
                raw=pool._get("objects",manifest["files"][symbol]["raw"]["1d"])
                chart,_=pool._chart(raw,symbol,"1d")
                break
        else:raise ValueError("未封存該股票行情 / No archived equity history")
    prices=chart["indicators"]["adjclose"][0]["adjclose"]
    series={datetime.fromtimestamp(t,pool.NY).date().isoformat():v for t,v in zip(chart["timestamp"],prices,strict=True)
            if type(v) in (int,float) and math.isfinite(v) and v>0}
    return series,hashlib.sha256(raw).hexdigest()


def study_event(title,source,published_at,asset,benchmark,*,cutoff,brief_id="",evidence_id="",corroboration=None):
    """Anchor on the first scheduled US close after publication; retain a full regular-session calendar."""
    from . import custom_pool_data as pool, sector_history_archive as sectors
    from . import vibe_daily_store
    source=_url(source); title=_text(title,400); end=_date(cutoff)
    if corroboration:
        second=_url(corroboration["url"]); announced=_date(corroboration["date"])
        if announced>end or urlsplit(source).hostname==urlsplit(second).hostname:
            raise ValueError("第二來源須有不同發布者，公布日不得晚於研究截止日 / Use a distinct publisher available by the study cutoff")
        corroboration=dict(url=second,date=announced,note=_text(corroboration["note"],700))
    if brief_id:
        brief=vibe_daily_store.load(brief_id)
        item=next((x for x in brief.get("evidence",[]) if x["id"]==evidence_id),None)
        if not item or item.get("url")!=source or item.get("published_at")!=published_at or item.get("publication_precision") in {"day","date","day_only"}:
            raise ValueError("簡報沒有可驗證的公布時間與原文 / Brief lacks this source and timestamp")
    stamp=datetime.fromisoformat(published_at.replace("Z","+00:00"))
    if stamp.tzinfo is None or stamp>datetime.now(timezone.utc):raise ValueError("須提供已發生事件的時區 / Expected past timestamp with timezone")
    if benchmark not in sectors.SYMBOLS or asset not in event_symbols() or asset==benchmark:
        raise ValueError("請選不同標的與板塊基準 / Select distinct asset and sector benchmark")
    asset_prices, asset_hash=_market(asset)
    bench_prices, bench_hash=_market(benchmark)
    dates=sorted(d for d in bench_prices if d<=end)
    if not dates:raise ValueError("基準行情缺日 / Benchmark history unavailable")
    # Include the publication day when information was public strictly before its close.
    # The anchor includes the pre-publication portion of an intraday announcement day.
    candidates=[d for d in dates if d>=stamp.astimezone(pool.NY).date().isoformat()]
    if not candidates or candidates[0]>end or stamp.astimezone(pool.NY).date().isoformat()<dates[0]:
        raise ValueError("公布日不在可用行情內 / Publication outside available history")
    close_times=_worker("event_calendar",start=dates[max(0,dates.index(candidates[0])-50)],end=dates[-1])
    anchor=next((d for d in candidates if d in close_times and stamp < datetime.fromisoformat(close_times[d])),None)
    if anchor is None:raise ValueError("缺少公布後的完整交易日 / No session after publication")
    ix=dates.index(anchor)
    if ix<45 or ix+2>=len(dates):raise ValueError("估計期或事件窗口行情不足 / Insufficient dated estimation or event observations")
    window=dates[ix-45:ix+3]
    if [d for d in close_times if window[0]<=d<=window[-1]]!=window:
        raise ValueError("基準行情缺日 / Benchmark session missing")
    if not all(d in asset_prices for d in window):raise ValueError("個股行情缺日 / Asset session missing")
    ret=[dict(date=d,asset=asset_prices[d]/asset_prices[prev]-1,
              benchmark=bench_prices[d]/bench_prices[prev]-1) for prev,d in zip(window,window[1:])]
    outcome=_worker("event",returns=ret,anchor=anchor)
    result=dict(title=title,url=source,published_at=published_at,cutoff=end,first_session=anchor,
                sessions=window[-3:],asset=asset,benchmark=benchmark,asset_sha256=asset_hash,
                benchmark_sha256=bench_hash,brief_id=brief_id,evidence_id=evidence_id,corroboration=corroboration,
                return_basis="Provider-adjusted close-to-close prices, arithmetic asset minus benchmark. Single-security CAR.",
                **outcome)
    with _write() as db:key=_save(db,"event",result)
    return dict(id=key,**result)

def public_example(kind):
    """Small dated public records. Stock Connect and FRED examples retain the captured bytes."""
    import csv, io
    folder=Path(__file__).resolve().parents[1]/"data"/"vibe_public_research"
    if kind=="13f":
        return dict(source="SEC Form 13F-HR",manager="H&H International Investment, LLC",
                   filing_date="2026-11-16",as_of="2026-09-30",scope="Two disclosed positions (excerpt)",
                   url="https://www.sec.gov/Archives/edgar/data/1759760/000175976026000008/xslForm13F_X02/infotable.xml",
                   filing="https://www.sec.gov/Archives/edgar/data/1759760/000175976026000008/0001759760-26-000008-index.htm",
                   positions=[dict(issuer="Apple Inc",cusip="037833100",value_usd=7060824247,shares=21202403),
                              dict(issuer="Berkshire Hathaway Class B",cusip="084670702",value_usd=4161266568,shares=8356796)])
    if kind not in ("fred","hkex"):raise ValueError("Unknown example")
    name,digest={"fred":("fred-DGS10.csv","7d73d97a028da561836a2d0909b9fbdec9e051d6d8b9213710e2e0af6563d71e"),
                 "hkex":("hkex-20260602.js","9ef2f7aece9465f39cc371abafca8f478b77e4745188e4d28f0781820b8bede3")}[kind]
    raw=(folder/name).read_bytes()
    if hashlib.sha256(raw).hexdigest()!=digest:raise ValueError("Archive digest mismatch")
    if kind=="fred":
        return dict(source="FRED · DGS10 (%)",url="https://fred.stlouisfed.org/graph/fredgraph.csv?id=DGS10&cosd=2026-06-01&coed=2026-06-05",
                    vintage="retrieved 2026-12-03",sha256=digest,
                    observations=[dict(date=r["observation_date"],value=float(r["DGS10"])) for r in csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))])
    parsed=_worker("hkex_archive",query={"date":"2026-06-02"},source_text=raw.decode("utf-8-sig"))
    return dict(source="HKEX",url=parsed["url"],sha256=digest,**parsed["data"])



