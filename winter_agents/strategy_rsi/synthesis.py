"""Generate executable branching programs from training-only cross-sectional partitions.

The price at a future horizon labels *training* examples; the generated source
contains only observables and learned thresholds. Every new tree goes through
the identical structural and chronological validation path.
"""
from __future__ import annotations

import numpy as np

from . import author, mine

FACTORS = tuple(mine.TERMS)


def _leaf(returns,parts,mask,cost):
    n = int(mask.sum())
    if n<60:
        return None
    ix = np.flatnonzero(mask)
    y = returns[ix]
    fold = parts[ix]
    sizes = np.bincount(fold,minlength=3)
    if min(sizes)<10:
        return None
    means = np.bincount(fold,weights=y,minlength=3)/sizes-cost
    uncertainty = y.std()/np.sqrt(n)
    return dict(n=n,mean=round(float(means.mean()*10000),6),
                conservative=round(float((means.mean()-.5*means.std()-uncertainty)*10000),6))


def _branches(data,plan,revision):
    values,labels,parts=data
    # Winsorization limits a single data spike's influence on hypothesis generation.
    labels=np.clip(labels,-.12,.12)
    cost=2*(plan["book"]["fee_bps"]+plan["book"]["slip_bps"])/10000
    nodes=[([],np.ones(len(labels),dtype=bool))]
    count=0
    for depth in range(3):
        nxt=[]
        for history,mask in nodes:
            parent=_leaf(labels,parts,mask,cost)
            if parent is None or parent["n"]<140:
                nxt.append((history,mask))
                continue
            best=None
            t=revision+depth
            for col,name in enumerate(FACTORS):
                if any(item[0]==name for item in history) or (col+t)%5==4:
                    continue
                x=values[:,col]
                known=np.isfinite(x)&mask
                if known.sum()<.75*mask.sum():
                    continue
                for cut in np.unique(np.quantile(x[known],[.22,.5,.78])):
                    cut=round(float(cut),9)
                    left,right=known&(x<cut),known&(x>=cut)
                    a,b=(_leaf(labels,parts,m,cost) for m in (left,right))
                    count+=1
                    if not a or not b:
                        continue
                    spread=abs(a["conservative"]-b["conservative"])
                    stability=np.sqrt(min(a["n"],b["n"])/parent["n"])
                    gain=spread*stability
                    if not best or gain>best[0]:
                        best=(gain,name,cut,left,right)
            if best is None:
                nxt.append((history,mask))
                continue
            _,name,cut,left,right=best
            nxt.append((history+[[name,"<",cut]],left))
            nxt.append((history+[[name,">=",cut]],right))
        nodes=nxt
    leaves=[dict(path=path,**leaf) for path,mask in nodes if path and (leaf:=_leaf(labels,parts,mask,cost))]
    leaves.sort(key=lambda v:-v["conservative"])
    return leaves,count


def _expression(path):
    return "("+" and ".join(mine.render(p) for p in path)+")"


def generate(frames,plan,horizon,revision,*,search=None):
    data=mine._extract(frames,horizon,plan)
    if data is None:
        return None
    leaves,tests=_branches(data,plan,revision)
    if search is not None:
        search["tested"]=tests
    if len(leaves)<3:
        return None
    k = 2 if len(leaves)>=5 and revision%2 else 1
    entry = " or ".join(_expression(x["path"]) for x in leaves[:k])
    leave = _expression(leaves[-1]["path"])
    rank = "0"
    for x in reversed(leaves[:k]):
        rank=f"{x['conservative']} if {_expression(x['path'])} else ({rank})"
    lines=[
        f"regime = {entry}", f"weak = {leave}", "enter = False",
        "if bar.day_start:", "    memory.phase = 0", "    memory.armed = False",
        "if weak:", "    memory.armed = False",
        "if memory.armed:",
        "    memory.age = memory.age + 1",
        "    if bar.low < memory.anchor or memory.age > 6:",
        "        memory.armed = False",
    ]
    trigger = ["bar.close > memory.trigger","bar.position > 0.5 and bar.close > bar.vwap",
               "bar.bottom5 and bar.close > bar.open"][revision%3]
    lines += [f"    elif {trigger} and bar.required:",
              "        enter = True","        memory.phase = 1","        memory.armed = False",
              "if regime and not weak and not memory.phase and not memory.armed and valid(bar.atr12):",
              "    memory.anchor = max(0, bar.low - bar.atr12)","    memory.trigger = bar.high",
              "    memory.armed = True","    memory.age = 0",f"    memory.score = {rank}",
              "return enter, weak, memory.anchor if enter else 0, memory.score"]
    chosen="、".join(mine.TERMS[x[0]] for x in leaves[0]["path"])
    proposal=author.hypothesis("new_theory",f"學習條件分支 · {chosen}",
        f"把開發標籤改成 {horizon} 根後的變動，從 {tests} 個候選切分推導進出場分支。等待新確認，每天只進場一次。",
        "如果優勢集中在單一區段、成本後反轉或確認時已失效，就撤回這套分支。",
        author._body(*lines),origin="local")
    proposal["partitions"]=dict(horizon=horizon,tested=tests,entry=leaves[:k],exit=leaves[-1],revision=revision)
    return proposal
