"""Learn a new order confirmation from the last development run's own failed trades.

The grouping variable must have been observable at the signal close. Realized P&L
is only a training label. Never call this fitter on the validation or final set.
"""
from __future__ import annotations

import ast
import numpy as np
import pandas as pd

from . import author, machine, mine


def pattern(frames, trades, *, search=None):
    """Find an adverse condition that recurs in multiple chronological training blocks."""
    if len(trades)<60 or sum(t["pnl"]<0 for t in trades)<15:
        return None
    by_symbol={}
    for t in trades:
        by_symbol.setdefault(t["symbol"],[]).append(t)
    cols=list(mine.TERMS)
    samples=[]
    for s,items in by_symbol.items():
        f=frames[s]
        closes=pd.to_datetime([t["signal"] for t in items],utc=True)
        indices=f.index.get_indexer(closes-pd.Timedelta(minutes=5))
        if (indices<0).any():
            return None
        x=f[cols].to_numpy()[indices]
        y=np.array([1e4*t["pnl"]/(t["shares"]*t["entry"]) for t in items])
        samples.append((x,y,indices*3//len(f)))
    values,bps,part=[np.concatenate(x) for x in zip(*samples)]
    if not np.isfinite(bps).all():
        return None
    candidates=[]
    tested=0
    for j,name in enumerate(cols):
        col=values[:,j]
        known=np.isfinite(col)
        if known.sum()<len(trades)*.8:
            continue
        for op,q in (("<",.3),(">",.7)):
            cutoff=round(float(np.quantile(col[known],q)),9)
            flag=col<cutoff if op=="<" else col>cutoff
            other=known&~flag
            tested+=1
            bad,rest=[],[]
            for i in range(3):
                a=bps[flag&(part==i)]
                b=bps[other&(part==i)]
                if min(len(a),len(b))<5:
                    break
                bad.append(float(a.mean()))
                rest.append(float(b.mean()))
            if len(bad)!=3:
                continue
            difference=np.array(rest)-np.array(bad)
            adverse=(np.array(bad)<0)&(difference>0)
            score=float(difference.mean()-.5*difference.std())
            if adverse.sum()<2 or score<=0 or bps[flag].mean()>=0:
                continue
            candidates.append(dict(condition=[name,op,cutoff],count=int(flag.sum()),total=len(trades),
                           losing=int((bps[flag]<0).sum()),blocks=int(adverse.sum()),
                           flagged_bps=round(float(bps[flag].mean()),4),other_bps=round(float(bps[other].mean()),4),
                           evidence=round(score,4)))
    if search is not None:
        search["tested"]=tested
    if not candidates:
        return None
    return dict(max(candidates,key=lambda p:p["evidence"]),tested=tested)


def propose(parent):
    """Modify a real preceding program. Do not adjust an existing window or threshold."""
    evidence=parent.get("diagnosis",{}).get("adverse_pattern")
    if not evidence or parent.get("outcome") not in ("disproved","inconclusive"):
        return None
    tree,check=machine.validate(parent["source"])
    if (any(x.startswith("case_") for x in check.names)
            or any(getattr(n,"attr","").startswith("retry_") for n in ast.walk(tree))):
        return None
    body=tree.body[0].body
    # Preserve the original proposal exactly, then intercept vulnerable entries.
    setup=[ast.unparse(line) for line in body[:-1]]
    for name,node in zip(("enter","leave","stop","rank"),body[-1].value.elts):
        setup.append("case_"+name+" = "+ast.unparse(node))
    cond=mine.render(evidence["condition"])
    setup += [
        "if bar.day_start or case_leave:", "    memory.retry_on = False",
        f"case_weak = case_enter and {cond}",
        "case_buy = case_enter and not case_weak and not case_leave",
        "if case_buy:", "    memory.retry_on = False",
        "if memory.retry_on:",
        "    memory.retry_age = memory.retry_age + 1",
        "    if memory.retry_age > 6 or bar.low < memory.retry_low:",
        "        memory.retry_on = False",
        "    elif bar.close > memory.retry_high and bar.required:",
        "        case_buy = True", "        case_stop = memory.retry_low",
        "        case_rank = memory.retry_rank", "        memory.retry_on = False",
        "if case_weak and not case_leave and not memory.retry_on and not case_buy:",
        "    memory.retry_on = True", "    memory.retry_age = 0",
        "    memory.retry_low = max(bar.low, case_stop)", "    memory.retry_high = bar.high",
        "    memory.retry_rank = case_rank",
        "return case_buy, case_leave, case_stop if case_buy else 0, case_rank",
    ]
    try:
        src=author._body(*setup)
    except ValueError:
        # A large parent can leave too little room under the immutable source budget.
        return None
    label=mine.explain(evidence["condition"])
    item=author.hypothesis("counterexample",f"虧損條件下等收復高位 · {label}",
            f"第 {parent['index']+1} 版在 {label} 時有 {evidence['count']} 筆，其中 {evidence['losing']} 筆虧損。"
            "這組進場延後至同日六根內收復訊號高位，跌破原低位或失效價即撤回。其他進場和原退出保持不變。",
            "若全帳戶開發淨回報沒有改善，或最大回撤增加，撤回這次改動。其餘驗收條件仍須通過。",src)
    item["remedy"]=dict(parent=parent["index"],pattern=evidence)
    return item


def compare(parent,current):
    out=dict(net_points=round(current["return_pct"]-parent["return_pct"],6),
             drawdown_points=round(current["drawdown_pct"]-parent["drawdown_pct"],6),
             cost_points=round(current["cost_pct"]-parent["cost_pct"],6),
             trade_delta=int(current["trades"]-parent["trades"]))
    out["improved"]=out["net_points"]>0 and out["drawdown_points"]<=0
    return out
