"""Fixed, historical-only Alpha Zoo experiments on the verified long sector snapshot.

Public API: eligibility(meta), run(factor_id, direction), history(), load(key).
The six windows and cost scenarios are fixed. Existing SC ledgers are immutable
controls; research only references them. No paper/forward or brokerage imports.
"""
from contextlib import closing
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import sqlite3
import time
import zlib

from . import a1, sector_history_archive as archive, strategy_comparison as baseline, vibe_factors
from .qlib_worker_io import run_worker
from .vibe_factor_worker import SOURCE_TREE_SHA256, VERSION as VIBE

VERSION = "winter-long-factor-v1"
SYMBOLS = baseline.SYMBOLS
CASES = {"base": 5, "double": 10}
DIRECTIONS = ("strongest", "weakest")
CONTROL_KEYS = ("momentum20", "equal_hold")


def eligibility(meta):
    """Local column compatibility only; evaluated observations must still score."""
    fields = sorted(vibe_factors.required_fields(meta))
    missing = vibe_factors.missing_inputs(meta)
    return dict(eligible=not missing and bool(fields), missing=missing, fields=fields,
                reason=("缺少長期資料欄位 / Missing historical inputs: " + ", ".join(missing)) if missing
                else ("" if fields else "因子沒有可驗證輸入 / No verifiable inputs."))


def _hash(obj):
    return sha256(baseline._encoded(obj)).hexdigest()


def _db():
    return a1.PRIVATE / "long_factor_research.sqlite3"


def _summary(raw, key):
    return dict(id=key, factor_id=raw["factor_id"], direction=raw["direction"],
                source_sha256=raw["source"]["sha256"], period_count=len(raw["periods"]))


def _unpack(row):
    if row is None:
        raise ValueError("找不到已保存的長期因子研究。 / Unknown long factor study.")
    key,request,summary,packed = row
    try:
        data=zlib.decompress(packed)
        if "FL-"+sha256(data).hexdigest()!=key:
            raise ValueError("長期因子紀錄核對失敗。 / Historical factor record digest mismatch.")
        raw=json.loads(data)
        refs=[p["control_comparison_id"] for p in raw["periods"]]
        if (raw.get("research_only") is not True or raw["version"]!=VERSION
                or raw["factor_id"]!=raw["metadata"]["id"] or raw["direction"] not in DIRECTIONS
                or raw["protocol"]["factor_source_sha256"]!=raw["metadata"]["source_sha256"]
                or request!=_request(raw["metadata"],raw["direction"],raw["source"]["sha256"],refs)
                or len(raw["periods"])!=len(baseline.PERIODS) or
                [(p["requested_start"],p["requested_end"]) for p in raw["periods"]]!=
                [(s,e) for s,e,_ in baseline.PERIODS] or _summary(raw,key)!=json.loads(summary)):
            raise ValueError("長期因子研究規則不符。 / Factor request or summary mismatch.")
    except (zlib.error,KeyError,TypeError,UnicodeError) as exc:
        raise ValueError("長期因子研究檔案損毀。 / Invalid factor archive.") from exc
    return dict(raw,id=key)


def _read(column,value):
    if column not in {"id","request"}:
        raise ValueError("Unknown index")
    if not _db().is_file():
        return None
    with closing(sqlite3.connect(_db().as_uri()+"?mode=ro",uri=True)) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='studies'").fetchone():
            return None
        return conn.execute("SELECT id,request,summary,evidence FROM studies WHERE "+column+"=?",(value,)).fetchone()


def history():
    """List preserved runs without creating the research database."""
    if not _db().is_file():
        return []
    with closing(sqlite3.connect(_db().as_uri()+"?mode=ro",uri=True)) as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='studies'").fetchone():
            return []
        return [json.loads(s) for (s,) in conn.execute("SELECT summary FROM studies ORDER BY rowid DESC")]


def _request(meta,direction,source_sha,refs):
    return _hash(dict(version=VERSION,factor_id=meta["id"],factor_sha=meta["source_sha256"],
                      formula_tree=SOURCE_TREE_SHA256,direction=direction,source_sha=source_sha,
                      periods=list(baseline.PERIODS),controls=refs))


def _store(raw,request):
    data=baseline._encoded(raw)
    key="FL-"+sha256(data).hexdigest()
    summ=_summary(raw,key)
    with closing(sqlite3.connect(_db(),timeout=40)) as conn,conn:
        conn.execute("CREATE TABLE IF NOT EXISTS studies(id TEXT PRIMARY KEY, request TEXT UNIQUE NOT NULL,"
                     "summary TEXT NOT NULL, evidence BLOB NOT NULL)")
        conn.execute("INSERT OR IGNORE INTO studies VALUES(?,?,?,?)",
                     (key,request,json.dumps(summ,ensure_ascii=False),zlib.compress(data,4)))
        row=conn.execute("SELECT id,request,summary,evidence FROM studies WHERE request=?",(request,)).fetchone()
        if row is None or row[0]!=key:
            raise ValueError("同一規則的結果指紋不符。 / Conflicting immutable study.")
        _unpack(row)
    return summ


def _check_control(control,req,source_sha):
    proto=control["protocol"]
    if (control.get("research_only") is not True or control["source"]["sha256"]!=source_sha or
        (control["requested_start"],control["requested_end"])!=req or
        proto.get("policy_version")!=baseline.VERSION or proto.get("initial_cash")!=100000. or
        proto.get("universe")!=list(SYMBOLS) or proto.get("top_k")!=3 or proto.get("rebalance")!="weekly" or
        proto.get("factor_ids",{}).get("momentum20")!="qlib158_roc20" or
        proto.get("directions",{}).get("momentum20")!="weakest" or
        proto.get("vibe_version")!=VIBE or proto.get("factor_tree_sha256")!=SOURCE_TREE_SHA256 or
        set(control["scenarios"])!=set(CASES)):
        raise ValueError("對照組研究條件不同。 / Reference conditions differ.")
    for cost,bps in CASES.items():
        sc=control["scenarios"][cost]
        if sc["commission_bps"]!=bps or sc["slippage_bps"]!=bps or not set(CONTROL_KEYS)<=set(sc["books"]):
            raise ValueError("對照組成本或基準不同。 / Reference costs or benchmarks differ.")
    return control


def _control_reports(source_sha):
    all_recs=baseline.history()
    controls=[]
    for start,end,_ in baseline.PERIODS:
        uniq=[]
        for r in all_recs:
            if (r["requested_start"],r["requested_end"])==(start,end):
                record=baseline.load(r["id"])
                if record["source"]["sha256"]==source_sha:
                    uniq.append(_check_control(record,(start,end),source_sha))
        if len(uniq)!=1:
            raise ValueError(f"{start} – {end} 未找到唯一同源基準。 / Missing or ambiguous matched control.")
        controls.append(uniq[0])
    return controls


def load(key):
    """Verify the saved result and hydrate the two original benchmark ledgers."""
    if not isinstance(key,str) or not re.fullmatch(r"FL-[a-f0-9]{64}",key):
        raise ValueError("Invalid long factor study ID.")
    bundle=_unpack(_read("id",key))
    for p in bundle["periods"]:
        control=_check_control(baseline.load(p["control_comparison_id"]),
                               (p["requested_start"],p["requested_end"]),bundle["source"]["sha256"])
        if any(p[k]!=control[k] for k in ("start","end","sessions","first_signal","label")):
            raise ValueError("對照組交易日曆不符。 / Reference calendar mismatch.")
        for k in CASES:
            p["scenarios"][k]["books"].update({b:control["scenarios"][k]["books"][b] for b in CONTROL_KEYS})
    return bundle


def _panel(bars,days,fields,*,symbols=SYMBOLS):
    import pandas as pd
    required=set(fields)
    index=pd.to_datetime(days)
    panel={}
    need=(required-{"returns"}) | ({"close"} if "returns" in required else set())
    for field in sorted(need):
        panel[field]=pd.DataFrame({s:[bars[s][d][field] for d in days] for s in symbols},index=index)
    if "returns" in required:
        panel["returns"]=panel["close"].pct_change(fill_method=None)
        # The first daily percentage change has no preceding close. Drop the
        # same row from all fields. Never replace a missing return with zero.
        panel={k:v.iloc[1:] for k,v in panel.items()}
    return {k:v for k,v in panel.items() if k in required}


def _evaluate(factor_id,panel,signals):
    """Bound each expensive Alpha Zoo call; each formula still sees the entire causal prefix."""
    import pandas as pd
    deadline=time.monotonic()+600
    def batch(points):
        if time.monotonic()>deadline:
            raise ValueError("這項因子已超過本機研究時間上限，未保存部分結果。 / "
                             "Local factor study time budget exceeded; no partial result was saved.")
        frames={k:f.loc[:points[-1]] for k,f in panel.items()}
        try:
            return vibe_factors.compute(factor_id,frames,signal_dates=points)
        except RuntimeError as exc:
            if "timed out" not in str(exc).lower():
                raise
            if len(points)==1:
                raise ValueError(f"{points[0]} 因子計算逾時，沒有保存部分結果。 / "
                                 "Factor timed out on a single signal. No partial study was saved.") from exc
            mid=len(points)//2
            return pd.concat([batch(points[:mid]),batch(points[mid:])])
    # There is no rolling truncation within an evaluation. The batch boundary
    # changes how work is scheduled, never the sample of bars used for a score.
    return pd.concat([batch(signals[i:i+96]) for i in range(0,len(signals),96)])


def _factor_ranks(meta,direction,bars,days,signals):
    required=vibe_factors.required_fields(meta)
    available=days.index(signals[0])+1-int("returns" in required)
    if type(meta["min_warmup_bars"]) is not int or meta["min_warmup_bars"]>available:
        raise ValueError(f"{signals[0]} 預熱期不足 / Insufficient warm-up: "
                         f"{available} / {meta['min_warmup_bars']}.")
    panel=_panel(bars,days,required)
    scores=_evaluate(meta["id"],panel,signals)
    if list(scores.index.strftime("%Y-%m-%d"))!=signals or list(scores.columns)!=list(SYMBOLS):
        raise ValueError("因子輸出日期或 ETF 不符。 / Factor grid mismatch.")
    ranked={}
    for d,row in zip(signals,scores.itertuples(index=False,name=None),strict=True):
        bad=[s for s,x in zip(SYMBOLS,row,strict=True) if not math.isfinite(x)]
        if bad:
            raise ValueError(f"{d} 缺少有效分數，沒有縮短期間 / Missing scores: {', '.join(bad)}.")
        if min(row)==max(row):
            raise ValueError(f"{d} 全部 11 隻 ETF 同分，已停止 / All eleven scores are identical.")
        ordered=sorted(zip(SYMBOLS,row),key=lambda t:(-t[1] if direction=="strongest" else t[1],t[0]))
        ranked[d]=[dict(symbol=s,score=x) for s,x in ordered]
    return ranked


def run(factor_id,direction="strongest"):
    """Verify all inputs, run both costs in all six windows, commit only on full success."""
    if direction not in DIRECTIONS:
        raise ValueError("無效排名方向。 / Invalid ranking direction.")
    meta=next((m for m in vibe_factors.active_catalog() if m["id"]==factor_id),None)
    if not meta:
        raise ValueError("找不到已安裝的因子。 / Unknown installed factor.")
    check=eligibility(meta)
    if not check["eligible"]:
        raise ValueError(check["reason"])
    bars,source=archive.load_verified()
    days=baseline._calendar(bars,source)
    controls=_control_reports(source["sha256"])
    refs=[c["id"] for c in controls]
    request=_request(meta,direction,source["sha256"],refs)
    row=_read("request",request)
    if row:
        cached=_unpack(row)
        return _summary(cached,cached["id"])
    plans=[baseline._window(days,s,e) for s,e,_ in baseline.PERIODS]
    signals=sorted({sig for weekly,_ in plans for _,sig,_ in weekly})
    ranks=_factor_ranks(meta,direction,bars,days,signals)
    proto=dict(controls[0]["protocol"])
    for k in ("high52w_sessions","factor_ids","directions"): proto.pop(k,None)
    proto.update(policy_version=VERSION, fixed_reference_policy=baseline.VERSION, factor_id=factor_id,
                 direction=direction, factor_source_sha256=meta["source_sha256"],
                 momentum_factor_id="qlib158_roc20",momentum_direction="weakest",
                 data_fields=check["fields"],factor_warmup_sessions=meta["min_warmup_bars"],
                 ranking_ties="exact equal scores use ascending ticker; all eleven equal abort the study")
    periods=[]
    for (weekly,trading),ref in zip(plans,controls,strict=True):
        schedule=[dict(signal_date=sig,trade_date=trade,ranking=ranks[sig],selected=[r["symbol"] for r in ranks[sig][:3]])
                  for _,sig,trade in weekly]
        if (ref["start"]!=trading[0] or ref["end"]!=trading[-1] or ref["sessions"]!=len(trading) or
            [(x["signal_date"],x["trade_date"]) for x in ref["rankings"]["momentum20"]]!=
            [(x["signal_date"],x["trade_date"]) for x in schedule]):
            raise ValueError("基準交易時點不符。 / Benchmark and factor trading sessions differ.")
        worker_days=days[weekly[0][0]-20:days.index(trading[-1])+1]
        job=dict(bars={s:{d:bars[s][d] for d in worker_days} for s in SYMBOLS}, decisions=schedule,
                 start=trading[0],end=trading[-1])
        ans=run_worker(Path(__file__).with_name("long_factor_worker.py"),job,isolated=True)
        if ans["qlib_version"]!=ref["protocol"]["qlib_version"]:
            raise ValueError("Qlib 版本與基準不同。 / Qlib version differs from the benchmark.")
        date_fields=("start","end","requested_start","requested_end","label","sessions","first_signal")
        periods.append(dict({k:ref[k] for k in date_fields}, control_comparison_id=ref["id"],
                            warmup_start=days[weekly[0][0]+1-meta["min_warmup_bars"]-int("returns" in check["fields"])],
                            rankings=schedule,scenarios=ans["scenarios"]))
    return _store(dict(version=VERSION,schema_version=1,research_only=True,factor_id=factor_id,direction=direction,
                       metadata=meta,source=source,protocol=proto,periods=periods),request)


if __name__=="__main__":
    import argparse
    parser=argparse.ArgumentParser(description="Run the fixed local six-period research comparison")
    parser.add_argument("factor_id")
    parser.add_argument("direction",choices=DIRECTIONS)
    args=parser.parse_args()
    print(json.dumps(run(args.factor_id,args.direction),ensure_ascii=False))
