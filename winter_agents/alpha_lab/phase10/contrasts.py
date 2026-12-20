"""Post-prediction comparisons at like-for-like opportunities, with no ex-post replacement."""
from __future__ import annotations

import numpy as np
import pandas as pd

from .design import SEEDS, PAIRS
from .. import protocol

PAIR_ARMS=("A","C","D")


def _mature_labels(frame):
    """Do not trust a populated target column when the holding period is out of range."""
    valid=(frame.label_end.notna() & (frame.label_end<=frame.day.max()) & (frame.label_end>frame.day))
    return np.where(valid.to_numpy(),frame.target.to_numpy(float),np.nan)


def valid(b):
    return bool(b and b.get("matched") and b.get("trades",0)>0 and b.get("net") is not None
                and not any(b.get(k,0) for k in ("quality_issues","unresolved","missing_prices","missing_liquidity","stale_marks")))


def distribution(values, observed):
    """Never turn a partially observed permutation distribution into a tail probability."""
    data=[float(x) for x in values if x is not None and np.isfinite(x)]
    full=len(data)==len(values) and bool(data) and observed is not None and np.isfinite(observed)
    exceed=sum(x>=observed for x in data) if full else None
    return dict(n=len(data), total=len(values), complete=bool(full), observed=observed,
                mean=float(np.mean(data)) if data else None,
                p05=float(np.quantile(data,.05)) if data else None,
                median=float(np.median(data)) if data else None,
                p95=float(np.quantile(data,.95)) if data else None,
                not_lower=exceed, right_tail=(exceed+1)/(1+len(data)) if full else None, values=list(values))


def net_series(books, audit):
    ok=audit["complete_by_arm"]
    return {k:np.asarray(b["daily_returns"],float) for k,b in books.items() if valid(b) and ok.get(k)
            and b.get("daily_returns") is not None}


def economic(books, audit):
    observed={k:b["net"] if valid(b) and audit["complete_by_arm"].get(k) else None for k,b in books.items()}
    results={}
    for a,b in PAIRS:
        comparable=observed.get(a) is not None and observed.get(b) is not None
        diff=lambda k: books[a][k]-books[b][k] if comparable else None
        gross,cost,net=diff("gross"),diff("cost"),diff("net")
        if comparable and abs(gross-cost-net)>1e-9:
            raise ArithmeticError("回報差、費用差與毛利差不符。")
        results[a+"_"+b]=dict(comparable=comparable,gross=gross,cost=cost,net=net,
                              drawdown=diff("drawdown"),turnover=diff("turnover"))
    return results,distribution([observed.get(f"E_{i}") for i in range(len(SEEDS))],observed.get("D"))


def _mean(data):
    return float(np.mean(data)) if len(data) else None


def _slots(books,clock):
    common=[books[k]["slots"].get(clock) for k in PAIR_ARMS]
    if not all(s and s["cash"]>1e-10 and s["free"]>0 for s in common):
        return (),0
    return sorted(set.intersection(*(set(slot["available"]) for slot in common))),min(s["free"] for s in common)


def _tieorder(frame):
    # Freeze the same deterministic rotating tie-break that the chronological replay uses.
    sym=frame.symbol.to_numpy()
    unique=np.unique(sym)
    codes={s:int(protocol.digest([protocol.SEED,str(s)])[:8],16) for s in unique}
    u=frame.symbol.map(codes).to_numpy(dtype="uint64")
    return (u^(frame.clock.to_numpy(dtype="uint64")*2654435761))%4294967291


def matched_draws(frame, scores, books, *, tick=lambda:None):
    """Same free slots, same clocks, same candidate intersection. No account simulation here."""
    random=[np.random.default_rng(np.random.SeedSequence([s,17])) for s in SEEDS]
    keys=list(PAIR_ARMS)
    pred=scores[keys].to_numpy(float)
    passed=frame.formula.to_numpy(float)>0
    y=_mature_labels(frame)
    ties=_tieorder(frame)
    dates=frame.day.to_numpy(dtype="datetime64[D]")
    daily=[]
    paths=[]
    attempts=0
    for j,clock in enumerate(sorted(books["A"]["slots"])):
        if not j%64:tick()
        possible,n=_slots(books,clock)
        ids=np.asarray([i for i in possible if passed[i]],int)
        n=min(n,len(ids))
        if n<1:continue
        picks={key:ids[np.lexsort((ties[ids],-pred[ids,k]))[:n]] for k,key in enumerate(keys)}
        draws=np.stack([rng.choice(ids,n,replace=False) for rng in random])
        summary=dict(signal=str(dates[ids[0]]),candidates=len(ids),slots=n,
                     allocation_sha256=protocol.digest({k:x.tolist() for k,x in picks.items()}),
                     draws_sha256=protocol.digest(draws.tolist()))
        # Only after the complete allocation exists do we access subsequent outcomes.
        score_ok=bool(np.isfinite(pred[ids]).all())
        missing=int(np.sum(~np.isfinite(y[ids])))
        summary.update(score_coverage=score_ok,missing_labels=missing,used=score_ok and not missing)
        if summary["used"]:
            v=y[draws].mean(axis=1)
            paths.append(v)
            summary.update({k:float(np.mean(y[p])) for k,p in picks.items()})
            summary.update(random_mean=float(v.mean()),equal=float(y[ids].mean()))
        daily.append(summary)
        attempts+=n
    complete=[x for x in daily if x["used"]]
    by_method={key:_mean([r[key] for r in complete]) for key in (*keys,"equal")}
    gains=np.mean(paths,axis=0).tolist() if paths else [None]*len(SEEDS)
    return dict(scope="A、C、D 同時有現金及名額，取共同可買池。忽略分數正負，每日等權。"
                      "固定 20 bp 來回標籤。名額先鎖定，整池有缺才於事後另列。重疊持有期，非投資組合或顯著性檢定。",
                dates=len(daily),slots=attempts,usable_dates=len(complete),
                usable_slots=sum(r["slots"] for r in complete),excluded_dates=len(daily)-len(complete),
                means=by_method,random=distribution(gains,by_method["D"]),daily=daily,
                trials=len(SEEDS),seed_domain=17)


def rank_placebo(frame, scores, witness, tick=lambda:None):
    """Keep entire pre-outcome pools intact. Incomplete days are shown and never reranked."""
    cols=["C","D"]+[f"E_{i}" for i in range(len(SEEDS))]
    x=scores[cols].to_numpy(dtype=float)
    y=_mature_labels(frame)
    pools=frame[(scores.fold>0) & frame.eligible & (frame.formula>0) & ~frame.symbol.isin(witness)]
    groups=pools.groupby("day",sort=True).groups
    corr=[]
    dates=[]
    stats=dict(missing_target=0,missing_score=0,too_small=0,degenerate=0)
    intended=set(int(f) for f in np.unique(scores.fold) if f>0)
    seen=set()
    for j,(day,idx) in enumerate(groups.items()):
        if not j%50:tick()
        ids=idx.to_numpy()
        if len(ids)<3:
            stats["too_small"]+=1
            continue
        if not np.isfinite(x[ids]).all():
            stats["missing_score"]+=1
            continue
        if not np.isfinite(y[ids]).all():
            stats["missing_target"]+=1
            continue
        ranks=pd.DataFrame(np.column_stack((y[ids],x[ids]))).rank().to_numpy(copy=True)
        ranks-=(len(ids)+1)/2
        denom=np.sqrt((ranks**2).sum(axis=0))
        if (denom==0).any():
            stats["degenerate"]+=1
            continue
        ic=(ranks[:,0]@ranks[:,1:])/(denom[0]*denom[1:])
        corr.append(ic)
        seen.add(int(scores.fold.iloc[ids[0]]))
        dates.append(dict(day=day.date().isoformat(),C=float(ic[0]),D=float(ic[1]),pool=len(ids),
                          placebo_mean=float(ic[2:].mean())))
    values=np.mean(corr,axis=0).tolist() if corr else [None]*len(cols)
    dist=distribution(values[2:],values[1])
    if intended-seen:
        dist.update(complete=False,not_lower=None,right_tail=None)
    return dict(scope="同日公式正分候選，候選全體都有成熟標籤與可計算排名的共同日期。含收尾未到期日的剔除數。",
                eligible_days=len(groups),common_days=len(corr),excluded=stats,control=values[0],
                missing_folds=sorted(intended-seen),distribution=dist,daily=dates)


def exposure(panel, cfg, witness, books):
    """Ex-post market sensitivity only. Construct the universe before seeing the next close."""
    dates=panel.day.unique()
    shape=(len(dates),-1)
    close=panel.close.to_numpy(float).reshape(shape)
    eligible=(panel.member & (panel.close>0) & (panel.volume>0) & ~panel.symbol.isin(witness)).to_numpy().reshape(shape)
    before=eligible[:-1]
    with np.errstate(divide="ignore",invalid="ignore"):
        moves=close[1:]/close[:-1]-1
    denominator=before.sum(axis=1)
    ok=((~before|np.isfinite(moves)).all(axis=1)) & (denominator>=5)
    mkt=(np.where(before,moves,0.).sum(axis=1)/np.maximum(1,denominator))[cfg["train_days"]-1:]
    ok=ok[cfg["train_days"]-1:]
    result=dict(source="上一收市已知的非跨股組合資格股票，等權收市至收市。任一成員缺價則整日不估 β。"
                       "回歸斜率僅描述同步市場敏感度，截距非可投資超額收益。",days=len(ok),complete_days=int(ok.sum()),arms={})
    for key in PAIR_ARMS+("B","F","stock","market"):
        book=books.get(key,{})
        if not valid(book) or not book.get("daily") or not book.get("daily_returns"): continue
        r=np.asarray(book["daily_returns"],float)
        if len(r)!=len(ok):raise ValueError("市場日曆與策略日收益不一致。")
        w=np.asarray([rec["exposure"]/rec["nav"] for rec in book["daily"]])
        v=dict(mean_weight=float(w.mean()),flat_closes=int((w<=1e-12).sum()),beta=None,intercept_bp=None,r_squared=None)
        if ok.sum()>=30 and np.std(mkt[ok])>1e-12 and np.std(r[ok])>1e-12:
            a,b=mkt[ok],r[ok]
            beta=float(np.cov(a,b,ddof=0)[0,1]/np.var(a))
            v.update(beta=beta,intercept_bp=float((b.mean()-beta*a.mean())*1e4),
                     r_squared=float(np.corrcoef(a,b)[0,1]**2))
        result["arms"][key]=v
    return result
