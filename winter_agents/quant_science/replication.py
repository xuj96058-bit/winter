"""Attempt method-level reproductions on development data only.

A test here targets a statistic or estimator. It can never certify reproduction of a paper's
sample, data licence, numerical findings or a trading return.
"""
from __future__ import annotations

import numpy as np

from . import algebra

DELTA="10.1371/journal.pone.0118399"


def _frequency(score,observed,horizon):
    y=observed.shift(-horizon)
    ok=score.notna()&y.notna()
    pos=ok&(score>0)
    neg=ok&(score<0)
    enough=(pos.sum()>=12)&(neg.sum()>=12)
    up=(y>0).astype(float)
    difference=up.where(pos).mean()-up.where(neg).mean()
    values=difference[enough]
    return dict(horizon=horizon,symbols=len(values),high=int(pos.loc[:,enough].sum().sum()),
                low=int(neg.loc[:,enough].sum().sum()),
                delta_pp=round(float(values.mean()*100),6) if len(values) else None,
                same_direction=int((values>0).sum()))


def nonlocal_volatility(features):
    r=features["ret"]
    # Original descriptive calculation uses the entire development period; never export as a feature.
    std=r.std(ddof=0)
    whole=(r-r.mean())/std.where(std>1e-12)
    asof=algebra.compute("z(ret,60)",features)
    evidence=[]
    for version,y,short,long in [("描述性復算",whole,24,205),("可用當時資料改寫",asof,5,22)]:
        v=y.abs()
        a=v.rolling(short).mean()-v.rolling(long).mean()
        for h in (1,5,20):
            evidence.append(dict(version=version,short=short,long=long,**_frequency(a,y,h)))
    return dict(id=DELTA,test="式 1 至 5 的正收益條件概率差",trials=len(evidence),evidence=evidence,
                finding="按股票分別估算後等權。兩組各不足 12 筆時不下判斷。原文 24 / 205 日為示例。"
                        "全開發期標準化僅供描述，不能輸入交易策略。")


def volatility(features,ref):
    target=features["rv"].pow(2).shift(-1)
    base=features["rv"].pow(2)
    results=[]
    for k in ("har","garch","ewma"):
        forecast=features[k].pow(2)
        use=forecast.notna()&base.notna()&target.notna()
        # Paired variance forecast loss differential in scaled variance units.
        lost=((1e4*(forecast-target))**2-(1e4*(base-target))**2).where(use)
        series=lost.mean(axis=1).dropna()
        results.append(dict(model=k,n=int(use.sum().sum()),valid_days=len(series),
                            mse_delta=round(float(series.mean()),8) if len(series)>=40 else None,
                            lower_loss_days=int((series<0).sum())))
    return dict(id=ref,test="隔日實現方差預測誤差與直接沿用當日值比較",trials=len(results),evidence=results,
                finding="各模型只比較同一日可用的預測對。負的平均平方誤差差值代表估計較佳。"
                        "GARCH 和 EWMA 使用含隔夜的日收益，與日內風險存在口徑差異。")


def information(features,ref):
    """Screen two predeclared directions. Circular shifts are only a bias diagnostic in train."""
    results=[]
    for source,target in (("peer","ret"),("ret","peer")):
        x,y=features[source],features[target]
        f=algebra._flow(x,y)
        vals=f.to_numpy().ravel()
        vals=vals[np.isfinite(vals)]
        shifts=[]
        if len(vals)>=40 and len(x)>100:
            offsets=np.linspace(25,len(x)-25,39,dtype=int)
            for lag in offsets:
                shifted=x.copy()
                shifted.iloc[:]=np.roll(x.to_numpy(),lag,axis=0)
                sim=algebra._flow(shifted,y).to_numpy().ravel()
                sim=sim[np.isfinite(sim)]
                if len(sim)>=40:
                    shifts.append(float(sim.mean()))
        avg=round(float(vals.mean()),7) if len(vals)>=40 else None
        null=round(float(np.mean(shifts)),7) if len(shifts)>=20 else None
        results.append(dict(source=source,target=target,n=len(vals),bits=avg,controls=len(shifts),
                            control_bits=null,excess_bits=round(avg-null,7) if null is not None else None))
    return dict(id=ref,test="轉移熵雙向比較及時移對照",trials=2,evidence=results,
                finding="把原文變數換成單股與同組其餘資產的日收益方向，以 80 日轉移估計。循環移位只在開發期"
                        "用於描述有限樣本偏差，不當作獨立檢驗、未來特徵或因果證據。")


def run(features,reading):
    results=[]
    for ref in reading["papers"]:
        if (ref["id"]==DELTA and ref.get("pages") and
                any(e.get("label")=="(4)" and e.get("formula") for e in ref.get("math",[]))):
            results.append(nonlocal_volatility(features))
        if (ref.get("pages") and any(e.get("formula")=="flow(peer, ret)" for e in ref.get("math",[]))
                and not any("轉移熵" in t["test"] for t in results)):
            results.append(information(features,ref["id"]))
        if {"har","rv"}<=set(ref["concepts"]) and not any("方差" in t["test"] for t in results):
            results.append(volatility(features,ref["id"]))
    return dict(attempts=results,trials=sum(e["trials"] for e in results),evidence="僅限開發資料的方法對照，沒有複製原文股票池或宣稱重現結論。")
