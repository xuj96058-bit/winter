"""Independent admission tests. Strategies receive neither this module nor any tested outcomes."""
from __future__ import annotations

import math
from pathlib import Path
import numpy as np
import pandas as pd

from ..lab_data_sources import digest
from ..strategy_rsi import judge, mandate, portfolio, signals

PROTOCOL = dict(version=1, folds=3, minimum_positive=2, high_cost=3, delay_bars=1, perturbation=.1,
                breadth=2, regime_lookback=5, regime_band=.01, minimum_regime_days=5, alpha=.05,
                block=5, forward_days=63, timestamp="America/New_York", long_only=True)


def fingerprint():
    paths = ("evaluator","design","data","planner","protocol","samples","review","funding","agenda")
    parent=Path(__file__).parent
    from ..quant_science import catalog
    entries={name:digest((parent/(name+".py")).read_bytes()) for name in paths}
    entries["quant_science"]=catalog.source_hash()
    return mandate.fingerprint(entries)


def _summary(m):
    return {k:m[k] for k in ("trades","return_pct","drawdown_pct","cost_pct","missing_held","unresolved")}


def delayed(frames, outputs):
    """Move only the entry one complete bar. Cancel at gaps, conflicts or breached anchors."""
    displaced={}
    for s, f in frames.items():
        old=outputs[s]
        arr=old.copy()
        arr[:,[0,2,3]]=0
        arr[1:,0]=old[:-1,0]
        arr[1:,2:4]=old[:-1,2:4]
        cancel=(f.reset_state.to_numpy(dtype=bool)|~f.required.to_numpy(dtype=bool)|
                (arr[:,1]!=0)|(arr[:,2]>=f.close.to_numpy())|(arr[:,2]>=f.low.to_numpy())|(old[:,1]!=0))
        arr[cancel,0]=0
        displaced[s]=arr
    return displaced


def _regimes(frames, result, initial):
    panel = pd.concat({s:f.close.groupby(f.index.normalize()).last() for s,f in frames.items()},axis=1)
    panel.index=panel.index.strftime("%Y-%m-%d")
    # A lagged equal-weight proxy of the registered universe. No future returns define a regime.
    trailing = panel.pct_change(PROTOCOL["regime_lookback"],fill_method=None).mean(axis=1).shift(1)
    curve = result["curve"]
    groups={k:[] for k in ("up","flat","down")}
    for day,nav,*_ in curve:
        v=trailing.get(day,np.nan)
        if np.isfinite(v):
            key="up" if v>PROTOCOL["regime_band"] else "down" if v< -PROTOCOL["regime_band"] else "flat"
            groups[key].append(nav/initial-1)
        initial=nav
    return {k:dict(days=len(x),net_pct=round(float(np.prod(1+np.array(x))-1)*100,6)) for k,x in groups.items()}


def validate(frames, unseen, source, plan, checkpoint=lambda *_:None):
    """One chosen finalist, never search for a second if this one fails."""
    report={"protocol":PROTOCOL}
    issues=[]
    def reject(cond,note):
        if cond:
            issues.append(note)
    def check(name, result, note):
        m=result["metrics"]
        report[name]=_summary(m)
        reject(judge._stress_failed(m,plan),note)
        checkpoint(name,report[name])
    orders=signals.execute(source,frames)
    base=portfolio.run(frames,orders,plan)
    dates = sorted({str(d.date()) for f in frames.values() for d in f.index.normalize().unique()})
    windows=[]
    for times in np.array_split(dates,PROTOCOL["folds"]):
        # Re-initialize indicators, strategy memory and cash on each successive out-of-sample fold.
        # The code is locked, not refitted. Only completed earlier observations may precede a trade.
        sub={s:signals.prepare(f.loc[str(times[0]):str(times[-1]),["open","high","low","close","volume"]+
                                (["first_minute"] if "first_minute" in f else [])],plan)
             for s,f in frames.items()}
        for symbol,f in frames.items():
            if "qs_score" in f:
                sub[symbol]["qs_score"]=f["qs_score"].reindex(sub[symbol].index)
        segment=portfolio.run(sub,signals.execute(source,sub),plan)
        m=segment["metrics"]
        windows.append(dict(start=str(times[0]),end=str(times[-1]),**_summary(m)))
        checkpoint("fold",windows[-1])
    report["folds"]=windows
    reject(sum(1 for f in windows if f["return_pct"]>0 and not f["unresolved"] and f["drawdown_pct"]<=plan["max_dd"])<2,
           "三個順序驗證窗口中未有兩段達標。")
    report["regimes"]=_regimes(frames,base,plan["book"]["initial_cash"])
    good=[x for x in report["regimes"].values() if x["days"]>=PROTOCOL["minimum_regime_days"]]
    reject(len(good)<3 or sum(x["net_pct"]>0 for x in good)<2 or any(x["net_pct"]< -plan["max_dd"] for x in good),
           "上升、下跌、盤整狀態不足，或未能跨狀態重現。")
    fees={k:plan["book"][k]*PROTOCOL["high_cost"] for k in ("fee_bps","slip_bps")}
    cost_book={**plan["book"],**fees}
    check("triple",portfolio.run(frames,orders,{**plan,"book":cost_book}),"三倍交易摩擦下未達標。")
    check("delayed",portfolio.run(frames,delayed(frames,orders),plan),"延遲一根進場後未達標。")
    for key in ("risk_pct","max_hold"):
        for sign in (-1,1):
            value=plan["book"][key]*(1+sign*PROTOCOL["perturbation"])
            if key=="max_hold":
                value=round(value)
            p={**plan,"book":{**plan["book"],key:value}}
            check(key+("_minus" if sign<0 else "_plus"),portfolio.run(frames,orders,p),
                  "小幅改動持有或停損條件後不再穩健。")
    trades = base["trades"]
    pnl=[t["pnl"] for t in trades]
    report["without_best_usd"]=round(sum(pnl)-max(pnl,default=0.),5)
    report["without_best_symbol_usd"]=round(sum(pnl)-max(base["metrics"]["by_symbol"].values(),default=0.),5)
    reject(min(report["without_best_usd"],report["without_best_symbol_usd"])<=0,"剔除最佳單筆或最佳股票後無正淨收益。")
    reject(len(unseen)<PROTOCOL["breadth"] or bool(set(frames)&set(unseen)),"留出股票數不足或與開發重疊。")
    if unseen:
        result=portfolio.run(unseen,signals.execute(source,unseen),plan)
        check("witness",result,"未參與開發的股票沒有重現淨收益或超出回撤限制。")
        reject(result["metrics"]["active_symbols"]<2 or result["metrics"]["trades"]<10,
               "留出股票的成交證據不足。")
    return {**report,"passed":not issues,"reasons":list(dict.fromkeys(issues))}


def multiplicity(curve, initial, n, tries):
    """Conservative diagnostic, not a claim of independent returns.

    Spend .05/(n*(n+1)) across successive jobs and divide again by all attempted
    program versions including rejected ones. A binomial sign tail assumes
    independent symmetric five-session blocks under the null. Ties count as failures.
    """
    if n<1 or tries<1:
        raise ValueError("未登記試驗次數。")
    steps=[initial]+[x[1] for x in curve]
    k=PROTOCOL["block"]
    changes=[steps[i]-steps[i-k] for i in range(k,len(steps),k)]
    count=len(changes)
    wins=sum(x>0 for x in changes)
    p=sum(math.comb(count,i) for i in range(wins,count+1))/(2**count)
    alpha=PROTOCOL["alpha"]/n/(n+1)/tries
    return dict(index=n,trials=tries,blocks=count,positive=wins,tail=p,threshold=alpha,
                passed=bool(count>=20 and p<=alpha))


def final(result,stress,plan,*,n,tries):
    base=judge.final_check(result,stress,plan)
    test=multiplicity(result["curve"],plan["book"]["initial_cash"],n,tries)
    if not test["passed"]:
        base["reasons"].append("未通過按歷次研究與版本數收緊的五日區塊方向檢查。")
    profit=[t["pnl"] for t in result["trades"]]
    if sum(profit)-max(profit,default=0.)<=0:
        base["reasons"].append("最終樣本剔除最大贏家後淨收益未大於零。")
    return {**base,"passed":not base["reasons"],"multiplicity":test}
