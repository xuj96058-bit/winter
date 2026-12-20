"""Search US data by coverage, dates and provenance only. No return enters the sampler."""
from __future__ import annotations

from datetime import date
from functools import lru_cache
import hashlib
import json
from pathlib import Path
import re

import numpy as np
import pandas as pd

from runtime import storage_root
from .. import chan_data
from ..lab_data_sources import close_hour, sessions
from ..strategy_rsi import judge, mandate, sources
from . import samples, store

TABLES = ("us_sip_5m","intraday_coverage","us_actions","index_intervals")
BLOCK_DAYS = 630
MIN_DAYS = 490
MAX_CSV = 20*1024*1024
HUB_NOTE = ("僅限歷史研究。採供應商復權價，拆股與股息按除權日另行核對，沒有重複入帳。"
            "按起始日重建成分與可用覆蓋選樣，有存續與修訂偏差。未模擬無報價退市清算。")


class Waiting(ValueError):
    def __init__(self, message, *, kind="data", delay=3600):
        super().__init__(message)
        self.kind, self.delay = kind, delay


def _root():
    return storage_root()/"data"/"market_hub"


def index():
    path = _root()/"catalog.json"
    if not path.is_file():
        return {}
    raw = json.loads(path.read_bytes())
    if raw.get("schema")!=1:
        raise ValueError("無法識別數據中心版本。")
    tables = raw["tables"]
    return {k: tables[k] for k in TABLES if k in tables}


@lru_cache(maxsize=24)
def _verify(name, size, modified, sha):
    h = hashlib.sha256()
    with Path(name).open("rb") as f:
        for block in iter(lambda:f.read(1<<20),b""):
            h.update(block)
    if h.hexdigest()!=sha:
        raise ValueError("數據中心行情指紋不一致，停止使用。")


def _table(record):
    sha = record["sha256"]
    if not re.fullmatch("[a-f0-9]{64}",sha):
        raise ValueError("不支援的行情版本。")
    p = _root()/"tables"/(sha+".parquet")
    st = p.stat()
    if not p.resolve().is_relative_to(_root().resolve()) or st.st_size!=record["bytes"]:
        raise ValueError("數據中心檔案位置或大小不符。")
    _verify(str(p),st.st_size,st.st_mtime_ns,sha)
    return p


def _read(record, columns, filters=None):
    import pyarrow.parquet as pq
    return pq.read_table(_table(record),columns=columns,filters=filters,
                         use_threads=False,pre_buffer=False).to_pandas(use_threads=False)


def _filters(symbol, start, end):
    return [("symbol","=",symbol),("day",">=",date.fromisoformat(start)),("day","<=",date.fromisoformat(end))]


def hub_market(s,start,end):
    idx = index()
    rec = idx["us_sip_5m"]
    dates = _filters(s,start or rec["start"],end or rec["end"])
    data = _read(rec, ["end_ms","day","available_on",*sources.COLS], dates)
    if data.empty or (data.available_on>data.day).any():
        raise ValueError(f"{s} 沒有當時可用的美股歷史行情。")
    stamps = pd.DatetimeIndex(pd.to_datetime(data.end_ms,unit="ms",utc=True)).tz_convert(sources.NY)-pd.Timedelta(minutes=5)
    frame = data[sources.COLS].astype("float64").set_axis(stamps).sort_index()
    frame.index.name="timestamp"
    chan_data._check(frame)
    dates_arr = stamps.tz_localize(None).to_numpy().astype("datetime64[D]")
    days, indices = np.unique(dates_arr,return_inverse=True)
    hours = np.array([(close_hour("XNYS", d) or 0)*60 for d in days.tolist()])[indices]
    minute = stamps.hour*60+stamps.minute
    if (not np.array_equal(dates_arr,data.day.to_numpy(dtype="datetime64[D]"))
            or (minute%5).any() or (minute<570).any() or (minute>=hours).any()):
        raise ValueError("美股時段或行情時間戳不符。")
    acts = _read(idx["us_actions"],["day","available_on","dividend","split"],dates)
    if (acts.available_on>acts.day).any() or not np.isfinite(acts[["dividend","split"]].fillna(0)).all().all():
        raise ValueError("企業行動的生效日期或數值未通過檢查。")
    split = acts.loc[~acts.split.fillna(0).isin((0,1))]
    # Large unresolved price scale changes fail closed. A split never causes a second adjustment.
    first = frame.open.groupby(frame.index.normalize()).first()
    prev = frame.close.groupby(frame.index.normalize()).last().shift(1)
    if ((first/prev).dropna().pipe(lambda s:(s<.48)|(s>2.08))).any():
        raise ValueError(f"{s} 存在尚未解釋的價格尺度跳動，需要覆核。")
    checks = _read(idx["intraday_coverage"],["status","close_gap_bps"],dates)
    gaps = int(checks.status.eq("price_gap").sum())
    if checks.status.eq("vendor_flag").any() or gaps>len(checks)*.03:
        raise ValueError("供應商標記問題或逾 3% 交易日存在收盤差異。")
    return frame, dict(provider="Winter 金融數據中心 · 美股 SIP 5 分鐘",revision=rec["version"],
                       close_gap_days=gaps,coverage_version=idx["intraday_coverage"]["sha256"],
                       sha256=rec["sha256"],warnings=[HUB_NOTE],research_only=True,
                       corporate_actions=dict(source=idx["us_actions"]["sha256"],splits=len(split),
                                              dividends=int(acts.dividend.fillna(0).ne(0).sum()),
                                              first=idx["us_actions"]["start"],last=idx["us_actions"]["end"]))


def inbox():
    return store.folder()/"approved_us"


def approved():
    result = {}
    for p in sorted(inbox().glob("*.csv"))[:512]:
        if (re.fullmatch(r"[A-Z]{1,6}(?:-[A-Z])?",p.stem) and p.is_file()
                and not p.is_symlink() and p.resolve().parent==inbox().resolve()
                and 0<p.stat().st_size<=MAX_CSV):
            result[p.stem]=p
    return result


def catalog_id():
    # New data may reactivate a paused theory. A change of path alone does not erase exposure.
    idx = index()
    return mandate.fingerprint([{k:v["sha256"] for k,v in idx.items()},
                          [(s,p.stat().st_size,p.stat().st_mtime_ns) for s,p in approved().items()],
                          sources.CATALOG_SHA, sources.available()])


def chunks(start,end):
    days = list(sessions("XNYS",date.fromisoformat(start),date.fromisoformat(end)))
    # Anchor from the beginning, never slide a window to improve a particular strategy.
    return [(str(days[i]),str(days[min(i+BLOCK_DAYS,len(days))-1])) for i in range(0,len(days),BLOCK_DAYS)
            if len(days)-i>=MIN_DAYS]


class _Coverage(dict):
    """Keep selection diagnostics beside the existing symbol-to-coverage mapping."""


def _membership(base,first,last,pool,names,flags,source):
    at_end=set(base.loc[(base.day<=last)&(base.valid_to>=last)&(base.available_on<=last),"symbol"])
    eligible=set(pool)
    if not eligible<=names:
        raise ValueError("出現起始日成分以外的股票。")
    # End membership is descriptive only. Never add or drop a name according to this field.
    return dict(source=source,asof=str(first),members=len(names),admitted=len(eligible),
                excluded=len(names-eligible),flags=len(names & flags),exits=len(names-at_end),
                exits_covered=len(eligible-at_end),entries_excluded=len(at_end-names),
                pool_digest=mandate.fingerprint(sorted(eligible)),point_in_time_filter=True)


@lru_cache(maxsize=3)
def _pool(root_key, cov, ids, start, end):
    coverage = _read(json.loads(cov),["symbol","day","actual5","expected5","status"],
                     [("actual5",">",0)])
    membership = _read(json.loads(ids),["symbol","provider","index_id","day","valid_to","available_on"])
    base = membership.loc[(membership.provider=="auto") & membership.index_id.isin(("NDX","SPX"))]
    results = []
    for a,b in chunks(start,end):
        first,last = date.fromisoformat(a), date.fromisoformat(b)
        expected = sum((close_hour("XNYS",d)*60-570)//5 for d in sessions("XNYS",first,last))
        names = set(base.loc[(base.day<=first)&(base.valid_to>=first)&(base.available_on<=first),"symbol"])
        rows = coverage[coverage.day.between(first,last)&coverage.symbol.isin(names)]
        stats = rows.groupby("symbol",sort=True).agg(n=("actual5","sum"),lo=("day","min"),hi=("day","max"))
        flags = set(rows.loc[rows.status.eq("vendor_flag"),"symbol"])
        gaps = rows.loc[rows.status.eq("price_gap")].groupby("symbol").size()
        flags.update(gaps[gaps>len(list(sessions("XNYS",first,last)))*.03].index)
        pool = {s:round(row.n/expected,5) for s,row in stats.iterrows()
                if re.fullmatch("[A-Z]{1,6}",s) and s not in flags and row.lo==first and row.hi==last
                and judge.RULES["min_coverage"]<=row.n/expected<=1}
        pool=_Coverage(pool)
        pool.audit=_membership(base,first,last,pool,names,flags,json.loads(ids)["sha256"])
        results.append((a,b,pool))
    return results


def pools():
    idx = index()
    if not all(k in idx for k in TABLES):
        return []
    bars = idx["us_sip_5m"]
    first = max(bars["start"],idx["us_actions"]["start"])
    last = min(bars["end"],idx["us_actions"]["end"])
    return _pool(str(_root()),store.encode(idx["intraday_coverage"]),store.encode(idx["index_intervals"]),first,last)


def _blocked(history, a, b):
    return {x["symbol"] for x in history if x["lo"]<=b and x["hi"]>=a}


def _data_record(key, status, meta):
    with store.connect(True) as db:
        db.execute("INSERT OR REPLACE INTO cr_data VALUES(?,?,?,?)",(key,status,store.now(),store.encode(meta)))


def _priority(seed, symbol):
    return mandate.fingerprint([seed,symbol])


def _rejected():
    with store.connect() as db:
        return {r[0] for r in db.execute("SELECT key FROM cr_data WHERE status='rejected'")}


def _stock_key(source, s, a, b):
    if source=="csv":
        path=approved()[s]
        mark=[path.stat().st_size,path.stat().st_mtime_ns]
    elif source=="hub":
        idx=index()
        mark=[idx[k]["sha256"] for k in TABLES]
    else:
        mark=sources.CATALOG_SHA
    return mandate.fingerprint([s,source,a,b,mark])


def _screen(source, syms, a, b, budget, heartbeat, *, count, skip):
    good, views, receipts, raw = [], {}, [], {}
    for s in syms:
        key = _stock_key(source,s,a,b)
        if key in skip:
            continue
        heartbeat()
        if budget[0]<=0:
            break
        budget[0]-=1
        try:
            payload = approved()[s].read_bytes() if source=="csv" else None
            if source=="academic" and not sources.cache_path(s).exists():
                download(s)
            frame, receipt = sources.market(s,source,start=a,end=b,upload=payload)
            if (receipt["coverage"]<judge.RULES["min_coverage"] or receipt["first"]!=a
                    or receipt["last"]!=b or receipt["zero_volume"]>len(frame)*.03):
                raise ValueError("期間不齊、成交不足或覆蓋率低於 97%。")
        except (ValueError,KeyError) as exc:
            _data_record(key,"rejected",dict(symbol=s,source=source,start=a,end=b,
                         issue=str(exc)[:120] if isinstance(exc,ValueError) else "目錄不完整"))
            continue
        good.append(s)
        views[s]=frame
        receipts.append(receipt)
        if payload is not None:
            raw[s]=payload
        _data_record(key,"ok",dict(symbol=s,source=source,start=a,end=b,coverage=receipt["coverage"]))
        if len(good)>=count:
            break
    if len(good)<count:
        return None
    periods=judge.periods(views)
    if periods["final"]["days"]<judge.RULES["min_final_days"]:
        return None
    training = sorted(good[:-2])
    witness = sorted(good[-2:])
    return (dict(symbols=training,witness=witness,source=source,start=a,end=b,periods=periods,
                 signatures={r["symbol"]:r["fingerprint"] for r in receipts},
                 coverage={r["symbol"]:r["coverage"] for r in receipts},
                 data_snapshot=mandate.fingerprint(sorted(receipts,key=lambda r:r["symbol"]))),
            raw)


def download(s):
    size = sources.catalog()["files"][s][0]
    if not 0<size<=sources.MAX_FILE:
        raise ValueError("超出資料限制。")
    with store.connect(True) as db:
        state = store.control(db)
        day = store.day()
        used = db.execute("SELECT COALESCE(SUM(bytes),0) FROM cr_transfers WHERE day=?",(day,)).fetchone()[0]
        if not state["config"]["network"] or state["intent"]!="run":
            raise Waiting("尚未允許公開學術資料。")
        if used+size>state["config"]["network_mb"]*1024*1024:
            raise Waiting("今日下載額度已用完，香港時間明天再查。",kind="quota",delay=store.next_day()-store.now())
        tid=db.execute("INSERT INTO cr_transfers(day,symbol,bytes,outcome) VALUES(?,?,?,'claimed')",
                       (day,s,size)).lastrowid
    try:
        sources.acquire(s,network=True)
    except ValueError:
        with store.connect(True) as db:
            db.execute("UPDATE cr_transfers SET outcome='interrupted' WHERE id=?",(tid,))
        raise Waiting("公開行情暫時無法核實，已下載的檔案會沿用。",kind="network",delay=90) from None
    with store.connect(True) as db:
        db.execute("UPDATE cr_transfers SET outcome='verified' WHERE id=?",(tid,))


def find(topic, config, heartbeat=lambda:None):
    """Bounded scan. It is safe to repeat after interruption. Existing holdings exclude all sources."""
    history = samples.snapshot()
    skip = _rejected()
    seed = topic["key"]
    n = 8 if topic["plan"].get("need")=="breadth" else 6
    budget = [24]
    choices = []
    composition={}
    for a,b,pool in pools():
        choices.append(("hub",a,b,set(pool),0))
        composition[a,b]=getattr(pool,"audit",{})
    # Approved CSV updates must be aligned and continuous. Do not read arbitrary user folders.
    windows = {}
    for s,p in approved().items():
        heartbeat()
        try:
            bars=chan_data.from_csv(p.read_bytes(),s)
            for a,b in chunks(str(bars.index[0].date()),str(bars.index[-1].date())):
                windows.setdefault((a,b),set()).add(s)
        except ValueError:
            _data_record(_stock_key("csv",s,"",""),"rejected",dict(symbol=s,source="csv",issue="CSV 未通過基本檢查。"))
    choices.extend(("csv",a,b,syms,1) for (a,b),syms in windows.items())
    academic = {s for s,(size,_) in sources.catalog()["files"].items()
                if size<=sources.MAX_FILE} if config["network"] else set(sources.available())
    for a,b in chunks("2022-03-07","2026-11-12"):
        choices.append(("academic",a,b,academic,2))
    options=[]
    for source,a,b,pool,price in choices:
        available=pool-_blocked(history,a,b)
        # Do not repeatedly rescan a few valid files from an exhausted window.
        # A changed version/CSV timestamp gets a new key and is eligible for review again.
        if skip and len(available)>=n:
            available={s for s in available if _stock_key(source,s,a,b) not in skip}
        if len(available)>=n:
            fresh=not any(h["lo"]<=b and h["hi"]>=a for h in history)
            # Prefer longer periods for persistence and a larger pool when events are rare.
            days=(date.fromisoformat(b)-date.fromisoformat(a)).days
            fit={"persistence":-days,"breadth":-len(available)}.get(topic["plan"]["need"],0)
            options.append((price,not fresh,fit,_priority(seed,a),source,a,b,available))
    for _,_,_,_,source,a,b,available in sorted(options):
        syms=sorted(available,key=lambda s:(source=="academic" and not sources.cache_path(s).exists(),
                                            _priority(seed,s)))
        found=_screen(source,syms,a,b,budget,heartbeat,count=n,skip=skip)
        if found:
            result,raw=found
            result.update(eligible=len(available),need=topic["plan"]["need"],selection="membership_coverage_hash_v2",
                          inspected=24-budget[0],catalog=catalog_id())
            if config.get("science") and result.get("symbols"):
                selected=result["symbols"]+result["witness"]
                if len(set(selected))!=n or not set(selected)<=available:
                    raise ValueError("抽樣結果與預先篩選清單不符。")
                audit=composition.get((a,b),{}) if source=="hub" else {}
                result["universe_audit"]={**audit,"eligible_after_history":len(available),
                    "selected":len(selected),"selected_in_pool":True,"provider":source,
                    "coverage_conditioned":True,"verified":False}
            return result,raw
        if budget[0]<=0:
            raise Waiting("本次資料檢查已達 24 檔，將跳過未合格檔案再查。",delay=120,kind="scanning")
    raise Waiting("沒有足夠的未用美股時段與留出股票。會定期檢查新版本，保留現有封存區。",delay=3*3600)
