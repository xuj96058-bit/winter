"""Development-only screening, ablation design and symbolic model search.

All inspected directions, parents, losses and failed computations are retained. A proxy is used
only to spend research time. The signal engine and portfolio ledger do the actual backtests.
"""
from __future__ import annotations

import random

import numpy as np

from . import algebra, catalog, estimators


def base(k):
    if k in ("hurst","hurst_rs","dfa"):
        ctrl=estimators.scaling_null()[k]
        return f'tanh(({k}-{ctrl["center"]})/{ctrl["sd"]})'
    if k=="coint":
        from .calibration import CRITICAL
        return f"tanh({CRITICAL[1]:.9f}-coint)"
    if k in ("cusum","efficiency"):
        return k
    if k in ("elastic","ridge","ou","kalman","adaptive"):
        return f"tanh({k}/(0.0001+sd({k},12)))"
    return f"tanh(z({k},16))"


def evaluate(signal,target,*,fixed=False):
    """A candidate at close t is paired only with the realised next session, inside train."""
    a=signal.iloc[:-1].to_numpy(dtype=float)
    y=target.iloc[1:].to_numpy(dtype=float)
    ok=np.isfinite(a)&np.isfinite(y)
    n=int(ok.sum())
    if n<max(32,len(a)*a.shape[1]//12) or np.nanstd(a)<1e-10:
        return dict(ok=False,n=n,reason="可用觀察或變異不足")
    # Fixed cut at zero. A screen never learns a threshold from validation.
    candidates=[]
    for direction in ((1,) if fixed else (1,-1)):
        active=(direction*a>0)&ok
        inactive=(direction*a<=0)&ok
        if min(active.sum(),inactive.sum())<max(10,n//16):
            continue
        differences=[]
        profits=[]
        for part in np.array_split(np.arange(len(a)),3):
            pos=active[part]
            rest=inactive[part]
            if min(pos.sum(),rest.sum())<4:
                continue
            # Daily open-to-close after 20bp round trip is a ranking proxy, not a tradable return.
            gross=1e4*float(np.mean(y[part][pos]))
            differences.append(gross-1e4*float(np.mean(y[part][rest])))
            profits.append(gross-20.)
        if len(differences)<2:
            continue
        flips=float(np.sum((active[:-1]!=active[1:])&ok[:-1]&ok[1:])/n)
        stability=float(np.median(differences)-.40*np.std(differences))
        quality=stability-3*flips+min(0.,float(np.mean(profits)))*.1
        candidates.append(dict(ok=True,n=n,direction=direction,net_bp=round(float(np.mean(profits)),5),
                               blocks=[round(x,5) for x in differences],flip=round(flips,6),
                               quality=round(quality,5),coverage=round(n/ok.size,5)))
    return max(candidates,key=lambda v:v["quality"],default=dict(ok=False,n=n,reason="無法形成多段對照"))


def corr(a,b):
    x=a.to_numpy().ravel()
    y=b.to_numpy().ravel()
    take=np.isfinite(x)&np.isfinite(y)
    if take.sum()<25 or min(x[take].std(),y[take].std())<1e-10:
        return 1.
    return abs(float(np.corrcoef(x[take],y[take])[0,1]))


def mutate(rng,a,b,idea):
    """Generate an expression tree from parents and a new operator, then mutate its subexpressions."""
    w=rng.choice((3,5,8,12,20))
    if idea=="cost":
        return f"ema(({a})/(1+abs({b})),{w})"
    if idea=="unstable":
        return f"blend({a},{b},ret)"
    if idea=="drawdown":
        return f"({a})*tanh(1-abs({b}))"
    if idea in ("negative","late"):
        return f"-tanh(residual({a},{b}))"
    if idea in ("silent","sparse"):
        return f"max(rank({a}),{b})"
    if idea=="stop":
        return f"tanh(avg({a},{w})-abs({b}))"
    ops=("sum","robust","difference","dynamic","rank","interaction","residual","memory","transfer","scale","state","kernel")
    kind=rng.choice(ops)
    if idea in ("adapt","rank","interaction","residual","robust","smooth","diff","normalize","state","kernel","blend"):
        kind={"adapt":"dynamic","smooth":"memory","diff":"difference","normalize":"scale"}.get(idea,idea)
    forms={
        "blend":f"blend({a},{b},ret)",
        "kernel":f"tanh(kernel({a},{b}))","state":f"tanh(state({a},tanh({b})))",
        "sum":f"tanh(({a})+({b}))","robust":f"tanh(madz(({a})+({b}),{w}))",
        "difference":f"delta({a},{w})-({b})","dynamic":f"adapt({a},abs({b}))",
        "rank":f"rank(({a})+({b}))","interaction":f"tanh(({a})*({b}))",
        "residual":f"residual({a},{b})","memory":f"ema(({a})+({b}),{w})",
        "transfer":f"({a})-lag({b},{w})","scale":f"({a})/(0.1+abs({b}))"}
    return forms[kind]


def discover(d,features,plan,tick):
    rng=random.Random(plan["seed"])
    target=d["close"]/d["open"]-1
    preferred=set(plan["preference"])
    archive=[]
    evaluated={}
    signals={}
    def try_one(formula,origin,sources=(),parents=(),level=0):
        if len(archive)>=plan["screen_cap"]:
            return None
        try:
            spec=algebra.describe(formula,features)
            key=spec["identity"]
            if origin=="retest" and list(parents)!=[key]:
                raise ValueError("舊公式指紋與目前解譯結果不符，跳過重測。")
            if key in evaluated:
                found=evaluated[key]
                found["source_ids"]=sorted(set(found["source_ids"]).union(sources))
                if origin=="combination" and found["score"].get("direction")!=1:
                    return None
                return found
            result=algebra.compute(spec["formula"],features)
            score=evaluate(result,target,fixed=origin in ("retest","combination"))
        except (ValueError,ArithmeticError) as exc:
            archive.append(dict(formula=formula[:algebra.MAX_LEN],origin=origin,
                                score=dict(ok=False,reason=str(exc)[:100]),source_ids=list(sources)))
            return None
        row=dict(**spec,origin=origin,source_ids=sorted(set(sources)),parents=list(parents),level=level,
                 score=score)
        archive.append(row)
        evaluated[key]=row
        if score["ok"]:
            signals[key]=result
            row["expression"]=spec["formula"] if score["direction"]==1 else "-("+spec["formula"]+")"
            try:
                deployed=algebra.describe(row["expression"],features)
                row["deployed_shape"]=deployed["shape"]
                if deployed["identity"] in plan["prior"].get("avoid",[]):
                    row["score"]=dict(ok=False,reason="過往開發期已撤回此式，保留不同結構的實驗。")
                    return row
            except ValueError:
                row["score"]=dict(ok=False,reason="加入方向後超出公式預算")
                return row
            row["priority"]=round(score["quality"]+.7*sum(k in preferred for k in spec["inputs"])
                                  +.6*bool(sources)-.12*spec["operators"],4)
        if len(archive)%12==0:
            tick()
        return row

    # A replay cannot be relabelled as a free sign search by a matching paper or seed.
    for parent in plan["prior"]["replay"][:3]:
        if set(parent["inputs"])<=set(features):
            try_one(parent["formula"],"retest",parent["source_ids"],[parent["identity"]])
    notes=plan["reading"]["papers"]
    extensions=[]
    # Capture an explicit causal transcription plus a local scale transformation.
    for card in notes:
        for eq in card.get("math",[])[:12]:
            if eq.get("formula") and len(extensions)<5:
                row=try_one(eq["formula"],"equation",[card["id"]])
                if row:
                    row["equation"]=eq["label"]
                    extensions.append(row)
    for card in notes:
        tests=card.get("theory",{}).get("tests",[])
        passed_proof=next((x for x in reversed(tests) if x["passed"]),None)
        if passed_proof:
            try_one(passed_proof["formula"],"paper_test",[card["id"]])
    for name in sorted(features,key=lambda k:(k not in preferred,k)):
        try_one(base(name),"primitive" if name in catalog.DEFS else "factor")
    def passed(kind=None):
        return sorted([r for r in archive if r["score"]["ok"] and (not kind or r["origin"] in kind)],
                      key=lambda r:(r["priority"],r["identity"]),reverse=True)
    primers=passed({"primitive","factor"})
    if len(primers)<2:
        return dict(archive=archive,orders=[],reason="基礎模型缺少足夠可比觀察，保留策略研究。",tries=2*len(archive))
    a=next((r for r in primers if preferred.intersection(r["inputs"])),primers[0])
    def other(r):
        return r["priority"]-8*corr(signals[a["identity"]],signals[r["identity"]])
    b=max((r for r in primers if r is not a),key=other)
    parents=[a["identity"],b["identity"]]
    joint=try_one(f"({a['expression']})+({b['expression']})","combination",parents=parents,level=1)
    if joint is not None and joint["score"]["ok"] is False:
        # A predeclared control still runs even when the proxy cannot form two comparable groups.
        joint["expression"]=joint["formula"]
        joint["deployed_shape"]=joint["shape"]
    # A nonlinear alternative with a fixed, lagged loss rule. It competes with the equal blend.
    if "ret" in features:
        try_one(f"blend({a['expression']},{b['expression']},ret)","experts",parents=parents,level=1)
    # Paper co-occurrence determines which inputs to try together; never trust authors' reported P&L.
    by_key={r["inputs"][0]:r for r in primers}
    for card in notes:
        links=[x.split() for x in card.get("relations",[])]
        hits=[k for k in card["concepts"] if k in by_key]
        if len(hits)>1:
            links.append(hits[:2])
        pair=next((pair for pair in links if len(pair)==2 and set(pair)<=set(by_key)),None)
        if pair is None and hits:
            pair=[hits[0],next(k for k in by_key if k!=hits[0])]
        if pair:
            left,right=map(by_key.get,pair)
            operation=rng.choice(card["operators"]) if card["operators"] else ""
            expr=mutate(rng,left["expression"],right["expression"],operation)
            try_one(expr,"paper_relation",[card["id"]],[left["identity"],right["identity"]],1)
    # Explore high fitness, novelty, repeated-use penalties and changes in tree depth.
    for _ in range(45):
        if len(archive)>=plan["screen_cap"]:
            break
        pool=[r for r in passed() if r["level"]<plan["budget"]["evolution_depth"] and r["operators"]<=13]
        if len(pool)<2:
            break
        left=rng.choice(pool[:9])
        right=rng.choice([r for r in pool if r["identity"]!=left["identity"]])
        expr=mutate(rng,left["expression"],right["expression"],"")
        try_one(expr,"mutation",left["source_ids"]+right["source_ids"],
                [left["identity"],right["identity"]],max(left["level"],right["level"])+1)
    result=dict(archive=archive,orders=parents+[joint["identity"]] if joint else [],
                corr=round(corr(signals[a["identity"]],signals[b["identity"]]),5),
                reason="開發期分三段檢驗方向，按穩定性、成本敏感度、冗餘及研究問題選擇。",
                # Both directions are counted even for failures and for the locked sign control.
                tries=2*len(archive))
    return result
