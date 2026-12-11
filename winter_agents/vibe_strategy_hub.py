"""Read-only Winter evidence adapters for Vibe's historical strategy research tools."""
import base64
from datetime import date
from hashlib import sha256
import io
import json
import math
from pathlib import Path
import subprocess
import tempfile
from zipfile import ZipFile

from . import blend_backtest as blend, blend_risk_review, long_factor_research as factors
from . import qqq_lab, sector_history_archive as archive, vibe_bridge

WORKER = Path(__file__).with_name("vibe_strategy_hub_worker.py")
MAX_UPLOAD = 4*1024*1024


def _run(action, **fields):
    env=vibe_bridge.environment()
    payload=json.dumps(dict(action=action,**fields),allow_nan=False,separators=(",",":")).encode()
    with tempfile.TemporaryDirectory(dir=env["TEMP"]) as tmp:
        env.update({key:tmp for key in ("HOME","USERPROFILE","VIBE_TRADING_HOME","APPDATA","LOCALAPPDATA","TEMP","TMP")})
        env.update(OPENBLAS_NUM_THREADS="1", OMP_NUM_THREADS="1", MKL_NUM_THREADS="1")
        proc=subprocess.run([str(vibe_bridge.PY),"-I","-B","-X","utf8",str(WORKER)],
                            input=payload,capture_output=True,cwd=tmp,env=env,
                            timeout=180,creationflags=vibe_bridge.FLAGS)
    if proc.returncode:
        message=proc.stderr.decode("utf-8","replace").strip().splitlines()[-1:]
        if action=="journal":
            raise ValueError("請核對檔案格式、日期、買賣方向、數量及價格。 / Check format, dates, sides, quantities and prices.")
        raise ValueError("Vibe local worker · "+" ".join(message)[:280])
    result=json.loads(proc.stdout)
    return dict(result,research_only=True,trading_authorization=False)


def journal(blob, suffix, closes=None, *, as_of=None):
    if suffix not in {".csv",".xlsx",".xls"} or not 0<len(blob)<=MAX_UPLOAD:
        raise ValueError("支援 4 MiB 以內的 CSV、XLSX 或 XLS。 / Upload CSV, XLSX or XLS up to 4 MiB.")
    if suffix==".xlsx":
        with ZipFile(io.BytesIO(blob)) as z:
            if sum(f.file_size for f in z.infolist())>40*1024*1024:
                raise ValueError("Workbook is too large when expanded")
    if closes is not None and not 0<len(closes)<=MAX_UPLOAD:
        raise ValueError("Closing prices CSV must be at most 4 MiB.")
    return _run("journal",blob=base64.b64encode(blob).decode(),ext=suffix,as_of=as_of,
                closing_csv=base64.b64encode(closes).decode() if closes is not None else None)


def candidates(include_single=False):
    out={x["id"]:f"{x['mode']} · {x['start']} – {x['end']} · {x['id'][-8:]}" for x in blend.history()}
    if include_single:
        out.update({x["id"]:f"{x['factor_id']} · {x['direction']} · {x['id'][-8:]}" for x in factors.history()})
    return out


def load(key):
    if key.startswith("FL-"):return factors.load(key)
    return blend_risk_review._bind(key)


def periods(result):
    return [f"{p['start']} – {p['end']}" for p in result["periods"]]


def _opening_price(frame, minute, field):
    bar=frame.get(minute,{})
    if bar.get("volume",0)<=0:
        return None
    return bar[field]


def _prices(r):
    if r["id"].startswith("FL-"):
        bars,meta=archive.load_verified()
        if meta["sha256"]!=r["source"]["sha256"]: raise ValueError("ETF price archive differs")
        return bars,None,None
    bars,_,intra,imeta,source=blend._inputs(r["spec"])
    if source!=r["source"]: raise ValueError("Price archive differs from the confirmed result")
    return bars,intra,imeta


def decay(result_id, period=0, component="blend"):
    import pandas as pd
    r=load(result_id)
    p=r["periods"][period]
    daily,intra,imeta=_prices(r)
    single=r["id"].startswith("FL-")
    ranks=p["rankings"]
    all_days=sorted(daily[next(iter(daily))])
    days=[d for d in all_days if p["start"]<=d<=p["end"]]
    positions={d:i for i,d in enumerate(days)}
    observations=[]
    skipped=[]
    inverted=single and r["direction"]=="weakest"
    for i,rank in enumerate(ranks):
        day=rank["trade_date"]
        if rank["signal_date"]>=day:raise ValueError("Signal must precede the trade")
        last=positions[ranks[i+1]["trade_date"]] if i+1<len(ranks) else len(days)
        held=days[positions[day]:last]
        values,returns=[],[]
        for row in rank["ranking"]:
            s=row["symbol"]
            value=(-1 if inverted else 1)*row["score"]
            if not single and component!="blend":value=row["components"][component]["directed_rank"]
            if intra is not None:
                spec=r["spec"]
                bars=intra[s][day]
                entry=blend._hm(blend.ENTRY_MINUTE[spec["entry"]])
                exit_bar=blend._hm(blend._minute(imeta["session_last"][day])-5)
                opening=_opening_price(bars,entry,"open")
                closing=_opening_price(bars,exit_bar,"open" if spec["exit"]=="close_minus_5m" else "close")
                if not opening or not closing: continue
                outcome=closing/opening-1
            else:
                bars=daily[s]
                dividends=math.fsum(bars[d]["dividend"] for d in held[1:])
                outcome=(bars[held[-1]]["close"]+dividends)/bars[day]["open"]-1
            values.append(value)
            returns.append(outcome)
        if len(values)<3 or len(set(values))<2 or len(set(returns))<2:
            skipped.append(day);continue
        ic=pd.Series(values).rank().corr(pd.Series(returns).rank())
        observations.append(dict(signal_date=rank["signal_date"],start=day,end=held[-1],n=len(values),ic=float(ic)))
    if not observations:raise ValueError("缺乏可計算橫截面排名相關的時段。 / No usable cross-sectional rankings.")
    output=_run("decay",observations=observations)
    return dict(output,result_id=result_id,study_period=periods(r)[period],component=component,skipped=skipped)


def _replay_rows(r, period):
    p,s=r["periods"][period],r["spec"]
    book=p["scenarios"]["base"]["books"]["blend"]
    marks=book["nav"]
    selections={v["trade_date"]:v for v in p["rankings"]}
    which=s["mode"]
    if which=="rotation":
        prices,_,_=_prices(r)
    else:
        fills={}
        for f in book["fills"]:
            key=(f["date"],f["side"],f["symbol"])
            if key in fills:raise ValueError("Duplicate historical fill")
            fills[key]=f
    rows=[]
    for mark in marks:
        day=mark["date"]
        rank=selections.get(day)
        row=dict(date=day,selection=None)
        if rank:
            names=rank["selected"]
            top=rank["ranking"][:s["top_k"]]
            if ([v["symbol"] for v in top]!=names or len(names)!=s["top_k"]
                    or rank["signal_date"]>=day):raise ValueError("Selection differs or signal arrives late")
            row.update(selection=names,signal_date=rank["signal_date"],score=math.fsum(v["score"] for v in top)/len(top))
        if which=="rotation":
            row["bars"]={sym:[prices[sym][day][k] for k in ("open","close","dividend")] for sym in s["universe"]}
        else:
            if not rank:raise ValueError("Expected a daily ranking")
            ratios=[]
            for sym in names:
                buy,sell=(fills[day,side,sym] for side in ("buy","sell"))
                if (buy["signal_date"]!=rank["signal_date"] or sell["signal_date"]!=rank["signal_date"]
                        or buy["shares"]!=sell["shares"]):raise ValueError("Mismatched historical fill")
                ratios.append(sell["reference_price"]/buy["reference_price"])
            row["gross"]=math.fsum(ratios)/len(ratios)
        rows.append(row)
    if rows[0]["date"]!=p["start"] or rows[-1]["date"]!=p["end"] or len(rows)!=p["sessions"]:
        raise ValueError("Historical period mismatch")
    return rows


def plan_size(n):
    # Native minima are five training observations and two test observations per fold.
    if n<9:raise ValueError("至少需要 9 個交易日以分配訓練、驗證及最終留出。 / Need nine sessions.")
    final=max(2,n//5)
    folds=2 if n>=15 else 1
    width=max(2,n//(folds*4))
    training=n-final-width*folds
    return training,width,folds,final


def fixed(result_id, period, threshold):
    if type(threshold) not in (int,float) or threshold not in qqq_lab.THRESHOLDS:
        raise ValueError("Unknown threshold")
    r=blend_risk_review._bind(result_id)
    rows=_replay_rows(r,period)
    return _run("fixed",rows=rows,threshold=threshold,mode=r["spec"]["mode"])


def validation(result_id,period=0):
    r=blend_risk_review._bind(result_id)
    rows=_replay_rows(r,period)
    training,test,folds,holdout=plan_size(len(rows))
    output=_run("validation",rows=rows,mode=r["spec"]["mode"],k=r["spec"]["top_k"],
                draft_id=r["draft_id"],result_id=result_id,period=period,thresholds=list(qqq_lab.THRESHOLDS),
                train=training,test=test,holdout=holdout,folds=folds)
    return dict(output,result_id=result_id,draft_id=r["draft_id"],period=periods(r)[period],
                train=training,test=test,holdout=holdout)

