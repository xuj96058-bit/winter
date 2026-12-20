"""Higher timeframes, available only on the last underlying bar's CLOSE.

An h4 bar contains 240 minutes of regular trading, not wall time. The leftover
minutes at 16:00 continue next session. A d1 bar includes a scheduled early close.
Higher-timeframe quality is checked independently of the execution clock. A
window with <97% of its scheduled slots, or no closing slot, resets that level.
Keep five-minute gaps in the execution tape; no fill or rescaling of OHLCV.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from .. import chan_structure
from ..lab_data_sources import sessions, close_hour
from . import machine

NOTE = ("四小時線從每段首個交易日開市起，每 48 個五分鐘時段合併，跨日累計常規交易時間。"
        "日線按美東交易日曆收線，含提早收市。兩者均須至少 97% 時段有成交且最後一格有成交，"
        "否則該級別清空重算。只合併實際可見價格，五分鐘缺口仍重置策略記憶。訊號待收線才出現。"
        "各級別獨立去包含、認定分型，成筆至少五根，三筆重疊近似中樞。")
_COLUMNS = ("open","high","low","close","volume")
_FLAGS = {"ready":"ready30","bottom":"bottom30","top":"top30","breakout":"breakout30",
          "buy1":"buy1","buy2":"buy2","buy3":"buy3","buy3_close":"buy3_close","exit":"exit"}
_SIGNED = {"stroke":"stroke30","div":"div30","segment":"segment30"}
_STOPS = ("stop1","stop2","stop3")
_LEVELS = {"macd":"macd30","center_high":"center_high","center_low":"center_low"}


def _reduce(raw, starts, ends):
    # Inputs are adjacent *complete* windows, possibly with a partial head/tail omitted.
    values = raw[:ends[-1]+1]
    return np.column_stack((values[starts,0],np.maximum.reduceat(values[:,1],starts),
                            np.minimum.reduceat(values[:,2],starts),values[ends,3],
                            np.add.reduceat(values[:,4],starts)))


def _project(store, prefix, raw, starts, ends, right, coverage):
    if not len(ends):
        return
    bars = _reduce(raw,starts,ends)
    n = len(bars)
    # Reuse the 30m structure kernel at this frequency, on compact OHLCV.
    work = {name:np.zeros(n,dtype=bool) for name in _FLAGS.values()}
    work.update({name:np.zeros(n,dtype=np.int8) for name in _SIGNED.values()})
    work.update({name:np.full(n,np.nan) for name in (*_STOPS,"stop3_close",*_LEVELS.values())})
    chan_structure._setups(np.arange(n),bars,work,5)
    # Events, signed annotations and stops only on their confirmation bar.
    for key,field in {**_FLAGS,**_SIGNED,**{s:s for s in _STOPS}}.items():
        store[prefix+key][ends] = work[field]
    # Carry the most recent completed bar's observations, never the partial bar.
    widths = np.diff(np.r_[ends,right])
    prev = np.r_[np.nan,bars[:-1,3]]
    levels = dict(zip(_COLUMNS,bars.T))
    levels.update(prev_close=prev,ret=bars[:,3]/prev-1,coverage=coverage)
    levels.update({name:work[field] for name,field in _LEVELS.items()})
    for key,values in levels.items():
        store[prefix+key][ends[0]:right] = np.repeat(values,widths)


def _aggregate(store,prefix,raw,slots,group,limits):
    """Calendar-aligned buckets. Never use later coverage to drop earlier decisions."""
    starts = np.flatnonzero(np.r_[True,group[1:]!=group[:-1]])
    ends = np.r_[starts[1:],len(group)]-1
    ids = group[starts]
    counts = ends+1-starts
    size = limits[ids+1]-limits[ids]
    coverage = counts/size
    valid = np.flatnonzero((slots[ends]==limits[ids+1]-1) & (100*counts>=97*size))
    if not len(valid):
        return
    for run in np.split(valid,np.flatnonzero(np.diff(ids[valid])!=1)+1):
        # A later disqualified bar invalidates the state at its scheduled close.
        following = ids[run[-1]]+2
        right = len(raw) if following>=len(limits) else np.searchsorted(slots,limits[following]-1)
        _project(store,prefix,raw,starts[run],ends[run],right,coverage[run])


def features(f):
    n = len(f)
    result = {key:np.zeros(n,dtype=bool) for key in sorted(machine.HIGH_FLAGS)}
    for key in sorted(machine.HIGH_NUMBERS):
        result[key] = np.zeros(n,dtype=np.int8) if key.split("_",1)[1] in _SIGNED else np.full(n,np.nan)
    raw = f[list(_COLUMNS)].to_numpy(dtype=float)
    idx = f.index.tz_convert("America/New_York")
    calendar = list(sessions("XNYS",idx[0].date(),idx[-1].date()))
    limits = np.r_[0,np.cumsum([(close_hour("XNYS",day)*60-570)//5 for day in calendar])]
    day_ids = np.searchsorted(np.asarray(calendar,dtype="datetime64[D]"),
                              idx.tz_localize(None).to_numpy().astype("datetime64[D]"))
    slots = limits[day_ids]+(idx.hour.to_numpy()*60+idx.minute.to_numpy()-570)//5
    _aggregate(result,"d1_",raw,slots,day_ids,limits)
    _aggregate(result,"h4_",raw,slots,slots//48,np.arange(0,slots[-1]+49,48))
    return pd.DataFrame(result,index=f.index)
