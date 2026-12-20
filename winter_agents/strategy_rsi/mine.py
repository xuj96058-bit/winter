"""Discover paired conditions on development data only.

Forward movements are research labels. Neither these labels nor the scores are
available to strategy code. The downstream event simulator is the only source
of performance metrics. A search failure is retained even if all edges are negative.
"""
from __future__ import annotations

import itertools
import numpy as np

TERMS = {
    "roc3":"短線變動", "roc12":"小時變動", "roc24":"兩小時變動", "momentum30":"半小時動能",
    "distance_vwap":"偏離日內均價", "stretch":"偏離近期均值", "gap":"隔夜跳空", "intraday":"日內報酬",
    "vol12":"短線波動", "volume_shock":"相對量能", "range_pct":"振幅", "position":"收盤相對位置",
    "pressure":"量價壓力", "range_break":"前高距離", "low_break":"前低距離", "daily_return":"前日方向",
    "body":"實體變動", "upper_wick":"上影線", "lower_wick":"下影線",
}


def search_log(doc,kind,**dimensions):
    """Keep discarded splits and empty searches on the attempt that consumed them.

    Recomputing the same deterministic search after a pause replaces its record.
    A repair, a different horizon or a different tree revision counts separately.
    """
    if not doc.get("science"):
        return {}
    repair=len(doc.get("repairs",[]))
    key=".".join([kind,str(repair),*(str(dimensions[k]) for k in sorted(dimensions))])
    record=dict(kind=kind,repair=repair,tested=0,**dimensions)
    doc.setdefault("pending_searches",{})[key]=record
    return dict(search=record)


def _extract(frames, horizon, plan, vocabulary=None):
    rows = []
    for f in frames.values():
        # Approximate hypotheses only; uniformly subsample to bound search work.
        step = max(3,len(f)//6000)
        if plan.get("higher") and plan.get("cloud"):
            sel = np.flatnonzero((f.h4_ready|f.d1_ready).to_numpy())
            sel = sel[sel+horizon<len(f)]
        else:
            sel = np.arange(0,len(f)-horizon-1,step)
        if not len(sel):
            continue
        block = f.block.to_numpy()
        valid = (block[sel]==block[sel+horizon]) & (f.volume.to_numpy()[sel+1]>0)
        if plan["flat_daily"]:
            day = f.index.normalize().asi8
            valid &= day[sel+horizon] == day[sel]
        if "first_minute" in f:
            valid &= f.first_minute.to_numpy()[sel+1]==0
        sel = sel[valid]
        if not len(sel):
            continue
        labels = f.close.to_numpy()[sel+horizon]/f.open.to_numpy()[sel+1]-1
        rows.append((f[list(vocabulary or TERMS)].to_numpy()[sel],labels,sel*3//len(f)))
    if not rows:
        return None
    return [np.concatenate(part) for part in zip(*rows)]


def discover(frames, plan, horizon=12, *, limit=32):
    vocabulary = list(TERMS)
    if plan.get("higher") and plan.get("cloud"):
        vocabulary.extend(("h4_ret","d1_ret"))
    data = _extract(frames,horizon,plan,vocabulary)
    if data is None:
        return [],0
    values,labels,fold = data
    cost = 2*(plan["book"]["fee_bps"]+plan["book"]["slip_bps"])/10000
    # Standardize the feature vocabulary at the available prefix. No external market data.
    conditions = []
    for col,name in enumerate(vocabulary):
        x = values[:,col]
        clean = x[np.isfinite(x)]
        if len(clean) < 32:
            continue
        lo,hi = np.quantile(clean,[.25,.75])
        if hi<=lo:
            continue
        for op,cut,mask in (("<",lo,x<lo),(">",hi,x>hi)):
            conditions.append((name,op,round(float(cut),9),mask))
    hits = []
    tested = 0
    parts = [fold==i for i in range(3)]
    for a,b in itertools.combinations(conditions,2):
        if a[0] == b[0]:
            continue
        tested += 1
        mask = a[3]&b[3]
        count = int(mask.sum())
        if count < max(18,len(labels)//120):
            continue
        sample = [labels[mask&part] for part in parts]
        if min(map(len,sample)) < 4:
            continue
        means = np.array([np.mean(x)-cost for x in sample])
        # Robust ranking only. No claim of statistical significance after searching pairs.
        score = means.mean()-.55*means.std()-np.std(labels[mask])/np.sqrt(count)
        hits.append(dict(a=list(a[:3]),b=list(b[:3]),n=count,score_bps=round(float(score*10000),5),
                         horizon=horizon,fold_bps=[round(float(x*10000),4) for x in means]))
    chosen = []
    per_feature = {}
    for item in sorted(hits,key=lambda r:-r["score_bps"]):
        names = (item["a"][0],item["b"][0])
        if any(per_feature.get(k,0)>=max(2,limit//4) for k in names):
            continue
        chosen.append(item)
        for name in names:
            per_feature[name] = per_feature.get(name,0)+1
        if len(chosen)>=limit:
            break
    return chosen,tested


def render(term):
    name,op,value = term
    return f"(bar.{name} {op} {value!r})"


def explain(term):
    name,op,value = term
    return TERMS[name]+("偏低" if op=="<" else "偏高")
