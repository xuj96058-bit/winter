"""Research with dated extended inputs. Standard ETF contracts live in vibe_factors."""
from contextlib import closing
from datetime import date
from hashlib import sha256
from io import BytesIO
from pathlib import Path
import csv
import gzip
import json
import math
import sqlite3

import numpy as np
import pandas as pd
from . import a1, vibe_factors as zoo

ROOT = Path(__file__).resolve().parents[1]/"data"/"extended_factors"
BASE_COLUMNS = {"date","symbol","available_on","source"}
BUILTINS = {"cn":"A 股成交額與基準", "us":"美股行情與申報財報", "us_vwap":"美股原生 VWAP",
            "us_vwap_broad":"美股跨行業常規時段 VWAP"}
MAX_BYTES = 12_000_000


def canonical(value):
    return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False).encode()


def bundled(name):
    if name not in BUILTINS:
        raise ValueError("Unknown factor panel")
    manifest=json.loads((ROOT/(name+".json")).read_bytes())
    blob=(ROOT/(name+".csv.gz")).read_bytes()
    if sha256(blob).hexdigest()!=manifest["sha256"]:
        raise ValueError("本機研究行情指紋不符。 / Market data digest mismatch.")
    return gzip.decompress(blob),manifest


def observed_example(factor):
    """Prefer an observed, variable cross-section in the factor's stated market."""
    receipt = ROOT / "registry-check.json"
    if not receipt.exists():
        return None
    observations = json.loads(receipt.read_bytes())["results"].get(factor, [])
    eligible = [row for row in observations if row.get("ranking") and row["panel"] in BUILTINS]
    return max(eligible, key=lambda row: (row["declared"], row["finite"], row["date"]), default=None)


def parse(raw):
    if len(raw)>MAX_BYTES:
        raise ValueError("Maximum 12 MB")
    meta=zoo.catalog()
    valid=set(zoo.FIELDS).union(*(zoo.required_fields(m) for m in meta))
    header=next(csv.reader([raw.decode("utf-8-sig").splitlines()[0]]),[]) if raw.strip() else []
    if not BASE_COLUMNS<=set(header) or set(header)-BASE_COLUMNS-valid or len(header)!=len(set(header)):
        raise ValueError("Required: date, symbol, available_on, source, plus factor fields.")
    table=pd.read_csv(BytesIO(raw),encoding="utf-8-sig",dtype=str,keep_default_na=False)
    if table.empty or len(table)>zoo.MAX_CELLS or len(table.symbol.unique())>zoo.MAX_SYMBOLS:
        raise ValueError("Dataset size exceeds the supported range")
    for k in ("date","available_on"):
        if not table[k].str.fullmatch(r"\d{4}-\d{2}-\d{2}").all():
            raise ValueError("Expected ISO calendar dates")
        pd.to_datetime(table[k],format="%Y-%m-%d",errors="raise")
    if table.duplicated(["date","symbol"]).any() or (table.available_on>table.date).any():
        raise ValueError("Duplicate observations or data released after the signal date.")
    if not table.symbol.str.fullmatch(r"[A-Za-z0-9^][A-Za-z0-9.^_-]{0,23}").all() or not table.source.str.strip().str.len().between(1,500).all():
        raise ValueError("Invalid symbol or missing source")
    for key in set(header)-BASE_COLUMNS:
        if key=="sector":
            if (table[key].str.len()>80).any(): raise ValueError("Invalid sector")
            table[key]=table[key].replace("",np.nan)
        else:
            v=pd.to_numeric(table[key].replace("",np.nan),errors="raise")
            if np.isinf(v).any() or (key in {"open","high","low","close","benchmark_close","vwap"} and (v<=0).any()) or (key in {"volume","amount"} and (v<0).any()):
                raise ValueError("Invalid values for "+key)
            table[key]=v
    if table.date.nunique()*table.symbol.nunique()>zoo.MAX_CELLS or table.date.nunique()>zoo.MAX_ROWS:
        raise ValueError("Panel dimensions exceed the workspace limit")
    return table.sort_values(["date","symbol"])


def compute(table, meta, targets):
    fields=sorted(zoo.required_fields(meta))
    if set(fields)-set(table): raise ValueError("Missing inputs: "+", ".join(sorted(set(fields)-set(table))))
    days=sorted(table.date.unique()); symbols=sorted(table.symbol.unique())
    if not targets or list(targets)!=sorted(set(targets)) or set(targets)-set(days):
        raise ValueError("Invalid signal dates")
    if meta.get("zoo") == "custom":
        from .strategy_library import custom_scores
        close = table.pivot(index="date",columns="symbol",values="close").reindex(index=days,columns=symbols)
        return custom_scores(meta, close).loc[targets]
    panels={}
    for k in fields:
        frame=table.pivot(index="date",columns="symbol",values=k).reindex(index=days,columns=symbols).astype(object)
        panels[k]=frame.where(frame.notna(),None).values.tolist()
    points=[days.index(d) for d in targets]
    scores=zoo._request(dict(op="extended",id=meta["id"],dates=days,symbols=symbols,panel=panels,points=points))
    return pd.DataFrame(scores,index=targets,columns=symbols,dtype=float)


def study(table, factors, start, end, top, fee_bps):
    days=sorted(table.date.unique())
    if start not in days or end not in days or start>=end or not 1<=len(factors)<=5:
        raise ValueError("Select a period and one to five factors")
    if type(top)!=int or not 1<=top<=table.symbol.nunique() or not math.isfinite(fee_bps) or not 0<=fee_bps<=100:
        raise ValueError("Invalid holding count or execution cost")
    if set(("open","close"))-set(table):raise ValueError("Backtests require opening and closing prices")
    if len(factors)!=len(set(f[0] for f in factors)) or any(d not in ('high','low') or not math.isfinite(w) or w<=0 for _,d,w in factors):
        raise ValueError("Invalid factor selections or weights")
    i,j=days.index(start),days.index(end)
    # Signal at the prior close; enter next open, liquidate the same day at close.
    targets=days[i:j]
    if len(targets)>120:raise ValueError("Select up to 120 trading sessions")
    catalog={m["id"]:m for m in zoo.active_catalog()}
    frames=[compute(table[table.date<=end],catalog[k],targets) for k,_,_ in factors]
    prices=table.set_index(["date","symbol"])
    nav=1.; peak=1.; worst=0.;rows=[]
    for ix,(signal,day) in enumerate(zip(targets,days[i+1:j+1])):
        raw=pd.concat([frame.iloc[ix].rename(factor_id) for frame,(factor_id,_,_) in zip(frames,factors)],axis=1)
        if raw.isna().any().any():
            raise ValueError(f"{signal} 有股票缺少因子分數。請調整範圍或使用資料完整的股票池。 / Incomplete cross-section.")
        if any(raw[c].nunique()<2 for c in raw):raise ValueError(f"{signal} 沒有可區分的因子排名。 / No ranking dispersion.")
        score=sum(raw.iloc[:,n].rank(pct=True,ascending=order=="high")*weight for n,(_,order,weight) in enumerate(factors))
        basket=score.sort_index().sort_values(ascending=False,kind="mergesort").index[:top].tolist()
        held=prices.reindex([(day,s) for s in basket])
        if held[["open","close"]].isna().any().any() or ("volume" in held and (held.volume.fillna(0)<=0).any()):
            raise ValueError(f"{day} 缺少成交價量。 / Incomplete execution data.")
        gross=float((held.close/held.open).mean())
        rate=fee_bps/10000.
        ret=gross*(1-rate)/(1+rate)-1
        nav*=1+ret;peak=max(peak,nav);worst=max(worst,1-nav/peak)
        rows.append(dict(signal=signal,date=day,symbols=basket,return_pct=100*ret,nav=nav))
    from . import vibe_factor_worker
    method = dict(vibe_version=vibe_factor_worker.VERSION,
                  winter_worker_sha256=sha256(Path(vibe_factor_worker.__file__).read_bytes()).hexdigest(),
                  native_formulas={f:catalog[f]["source_sha256"] for f,_,_ in factors})
    return dict(protocol="prior close ranks; next open to close; equal weights; bps per side; end-of-day drawdown",
                method=method,
                universe=sorted(table.symbol.unique()),first_signal=start,last_trade=end,
                factors=factors,top=top,fee_bps=fee_bps,return_pct=(nav-1)*100,drawdown_pct=worst*100,days=rows,research_only=True)


def save_result(raw,report):
    source_hash=sha256(raw).hexdigest()
    packed=canonical(dict(dataset_sha256=source_hash,report=report))
    key="XF-"+sha256(packed).hexdigest()
    with closing(sqlite3.connect(a1.PRIVATE/"extended_factor_runs.sqlite3")) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS results(id TEXT PRIMARY KEY,body BLOB NOT NULL)")
        db.execute("CREATE TABLE IF NOT EXISTS inputs(id TEXT PRIMARY KEY,body BLOB NOT NULL)")
        db.execute("INSERT OR IGNORE INTO inputs VALUES(?,?)",(source_hash,gzip.compress(raw,mtime=0)))
        db.execute("INSERT OR IGNORE INTO results VALUES(?,?)",(key,packed))
    return key


def input_for(key):
    with closing(sqlite3.connect((a1.PRIVATE/"extended_factor_runs.sqlite3").as_uri()+"?mode=ro",uri=True)) as db:
        row=db.execute("SELECT body FROM inputs WHERE id=?",(key,)).fetchone()
    if row is None: raise ValueError("Dataset not found")
    raw=gzip.decompress(row[0])
    if sha256(raw).hexdigest()!=key:raise ValueError("Historical dataset digest mismatch")
    return raw


def history():
    path=a1.PRIVATE/"extended_factor_runs.sqlite3"
    if not path.is_file():return {}
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as db:
        rows=db.execute("SELECT id,body FROM results ORDER BY rowid DESC LIMIT 50").fetchall()
    result={}
    for key,body in rows:
        if key!="XF-"+sha256(body).hexdigest():raise ValueError("Saved factor study digest mismatch")
        result[key]=json.loads(body)
    return result

