"""Conservative bounds on a typical constituent's return and state. No imputed return enters a book."""
from __future__ import annotations

from collections import Counter
import math
from typing import Iterable

import numpy as np
import pandas as pd

FAST, SLOW, MINIMUM, EPS = 20, 63, 5, 1.e-10
WIDTH = FAST+SLOW
NAMES = ("up_calm", "up_stress", "down_calm", "down_stress", "unknown")


def valid(x):
    return isinstance(x, (int, float, np.integer, np.floating)) and not isinstance(x, (bool, np.bool_)) and math.isfinite(x)


def bounds(observed: Iterable[float], absent: int):
    """The median is monotone in each sample. Missing long-only simple returns lie in [-1,+inf)."""
    data = list(observed)
    if type(absent) is not int or absent < 0 or any(not valid(v) or v < -1. for v in data):
        raise ValueError("前期成員或簡單回報不合規。")
    n = len(data)+absent
    if n < MINIMUM or absent*2 >= n:
        return None
    ordered = sorted(float(v) for v in data)
    # The upper median is finite because more than half the stocks have observations.
    a, b = (n-1)//2, n//2
    def lower(j):
        return -1. if j < absent else ordered[j-absent]
    lo = .5*lower(a)+.5*lower(b)
    hi = .5*ordered[a]+.5*ordered[b]
    return (lo, hi)


def trend_vol(window):
    """Euclidean projection onto demeaned returns is a contraction.

    The uncertain vector lies at most ||radii||_2 from the centre. The distance between
    the two demeaned vectors is no larger. Sample sigma is the length divided by sqrt(19).
    """
    if len(window) != FAST:
        raise ValueError("二十日觀測窗長度不符。")
    if any(x is None for x in window):
        return None, None
    if any(not valid(lo) or not valid(hi) or not -1 <= lo <= hi for lo,hi in window):
        raise ValueError("中位數區間錯誤。")
    trend = (math.prod(1.+lo for lo,_ in window)-1., math.prod(1.+hi for _,hi in window)-1.)
    mid = [.5*a+.5*b for a,b in window]
    rad = [.5*(b-a) for a,b in window]
    centre = math.fsum(v/FAST for v in mid)
    scale = math.sqrt(252./(FAST-1))
    base = math.hypot(*(v-centre for v in mid))*scale
    tolerance = math.hypot(*rad)*scale
    # Round away from the interior. Classification adds a second margin at any boundary.
    cushion = 1.e-13*(1.+max(abs(v) for x in window for v in x))
    vol = (max(0.,base-tolerance-cushion), base+tolerance+cushion)
    if not all(map(math.isfinite, (*vol,*trend))):
        return None, None
    return trend, vol


def threshold(history):
    if len(history) != SLOW:
        raise ValueError("壓力門檻必須另取之前六十三個完整觀察值。")
    if any(v is None for v in history):
        return None
    if any(not valid(a) or not valid(b) or not 0 <= a <= b for a,b in history):
        raise ValueError("波動區間錯誤。")
    # Linear interpolation of the 75th percentile, positions 46 and 47 among 63 ordered values.
    return tuple(sum(.5*x for x in sorted(v[j] for v in history)[46:48]) for j in (0,1))


def classify(trend, vol, cutoff):
    if trend is None or vol is None or cutoff is None:
        return "unknown", "unbounded_or_short"
    if not all(valid(v) for pair in (trend,vol,cutoff) for v in pair) or any(x>y for x,y in (trend,vol,cutoff)):
        raise ValueError("狀態分類輸入不合規。")
    if min(vol[0],cutoff[0]) <= EPS:
        return "unknown", "vol_floor"
    direction = "up" if trend[0]>EPS else "down" if trend[1]<-EPS else None
    pressure = "stress" if vol[0]>cutoff[1]+EPS else "calm" if vol[1]<cutoff[0]-EPS else None
    if direction is None:
        return "unknown", "mixed_sign"
    if pressure is None:
        return "unknown", "mixed_volatility"
    return direction+"_"+pressure, "bounded"


def analyse(panel, old, scored, tick=lambda:None):
    if (not isinstance(panel,pd.DataFrame) or not panel.columns.is_unique
            or set(panel.columns)!={"day","symbol","close","member"}):
        raise ValueError("市況證據只接收成員和收市資料。")
    times=pd.DatetimeIndex(panel.day.unique())
    names=list(panel.symbol.unique())
    if (not len(scored) or not names or times.tz is not None or not times.equals(times.normalize())
            or not times.is_monotonic_increasing or panel.member.isna().any()
            or not pd.api.types.is_bool_dtype(panel.member)
            or not pd.MultiIndex.from_product((times,names)).equals(pd.MultiIndex.from_frame(panel[["day","symbol"]]))):
        raise ValueError("成分、證券或交易日面板錯位。")
    days=times.strftime("%Y-%m-%d").tolist()
    if (len(days)-len(scored)<WIDTH or days[-len(scored):]!=scored or list(old)!=days
            or any(old[d]["day"]!=d or old[d]["regime"] not in NAMES for d in days)):
        raise ValueError("舊時鐘與新證據的日期不一致。")
    shape=(len(times),len(names))
    prices=panel.close.to_numpy(float).reshape(shape)
    live=np.isfinite(prices)&(prices>0)
    universe=panel.member.to_numpy(bool).reshape(shape)&live
    returns=[None]
    gap_symbols={}
    observations={}
    for i in range(1,len(times)):
        if not i%50:
            tick()
        day=days[i]
        prior=universe[i-1]
        good=prior & live[i]
        with np.errstate(all="ignore"):
            r=np.where(good,prices[i]/prices[i-1]-1.,np.nan)
        good &= np.isfinite(r)&(r>-1)
        missing=[names[j] for j in np.flatnonzero(prior & ~good)]
        if missing:
            gap_symbols[day]=missing
        state=old[day]
        ordinary=math.fsum(r[good])/prior.sum() if prior.sum()>=MINIMUM and not missing else None
        if (state["market_count"]!=prior.sum() or state["market_missing"]!=len(missing)
                or (ordinary is None)!=(state["market_return"] is None)
                or ordinary is not None and not math.isclose(ordinary,state["market_return"],abs_tol=1.e-11,rel_tol=1.e-11)):
            raise ValueError("市場成員或舊回報重建不一致。")
        returns.append(bounds(r[good],len(missing)))
        observations[day]=dict(total=int(prior.sum()),seen=int(good.sum()),missing=missing)
    records=[]
    volatility=[]
    gap_footprint=Counter()
    for i,day in enumerate(days):
        trend,vol=trend_vol(returns[i-FAST+1:i+1]) if i>=FAST else (None,None)
        cutoff=threshold(volatility[-SLOW:]) if len(volatility)>=SLOW else None
        volatility.append(vol)
        if i<len(days)-len(scored):
            continue
        if i%50==0:
            tick()
        missing=[d for d in days[i-WIDTH+1:i+1] if d in gap_symbols]
        gap_footprint.update(missing)
        state,reason=classify(trend,vol,cutoff)
        original=old[day]["regime"]
        if missing and original!="unknown":
            raise ArithmeticError("原始均值遇缺價卻獲得市況。")
        records.append(dict(day=day,original=original,regime=state,reason=reason,median=returns[i],
                            trend=trend,volatility=vol,threshold=cutoff,earlier_gaps=missing,**observations[day]))
    if [r["day"] for r in records]!=scored:
        raise ArithmeticError("評估日缺漏。")
    counts=dict(Counter(r["regime"] for r in records))
    prior_counts=dict(Counter(r["original"] for r in records))
    transition={k:dict(Counter(r["regime"] for r in records if r["original"]==k)) for k in NAMES}
    covered=sum(r["original"]=="unknown" and r["regime"]!="unknown" for r in records)
    agree=sum(r["regime"]!="unknown" and r["regime"]==r["original"] for r in records)
    shared=sum("unknown" not in (r["regime"],r["original"]) for r in records)
    gaps=[dict(day=day,symbols=gap_symbols[day],sessions=n,training=day<scored[0])
          for day,n in sorted(gap_footprint.items())]
    return dict(daily=records,counts=counts,original_counts=prior_counts,transition=transition,
                additional=covered,common=shared,agree=agree,
                original_affected=sum(bool(r["earlier_gaps"]) for r in records),
                reasons=dict(Counter(r["reason"] for r in records)),gaps=gaps)
