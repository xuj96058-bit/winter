"""Causal features and guarded execution of generated programs."""
from __future__ import annotations

from hashlib import sha256
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

import numpy as np
import pandas as pd

from .. import chan_structure, intraday_program
from ..lab_data_sources import close_hour
from . import machine

MAX_WAIT = 18
OUTPUT = ["enter", "leave", "stop", "rank", "armed", "cancelled"]


def _rolling(series, groups, op, n):
    g = series.groupby(groups,sort=False)
    if op == "lag":
        return g.shift(n)
    if op in ("ema","rsi"):
        def ewm(s):
            if op == "ema":
                return s.ewm(span=n,adjust=False,min_periods=n).mean()
            x = s.diff()
            plus = x.clip(lower=0).ewm(alpha=1/n,adjust=False,min_periods=n).mean()
            minus = (-x.clip(upper=0)).ewm(alpha=1/n,adjust=False,min_periods=n).mean()
            return (100*plus/(plus+minus)).mask((plus+minus)==0,50)
        return g.transform(ewm)
    roll = g.rolling(n, min_periods=n)
    method = {"highest":"max","lowest":"min","sma":"mean","stdev":"std","recent":"max","all_true":"min"}[op]
    result = getattr(roll,method)().droplevel(0)
    return result.reindex(series.index)


def _rules(frame, expr):
    # A local formula may contain a nested window. Its state never spans an observation hole.
    if not expr:
        return pd.Series(False, index=frame.index)
    if "(" not in expr or not any(fn+"(" in expr for fn in machine.WINDOWS | {"cross_above","cross_below"}):
        return intraday_program.evaluate(expr,frame)
    return pd.concat([intraday_program.evaluate(expr,part)
                      for _,part in frame.groupby("block",sort=False)])


def _chan_lock(f, picks):
    """Independent admissibility check for the original anchor and confirmations."""
    n = len(f)
    directed = f.daily_up.to_numpy(dtype=bool)
    allowed = np.zeros(n)
    pull = np.zeros(n,dtype=bool)
    reset = f.reset_state.to_numpy(dtype=bool)
    fresh = f.bull5_event.to_numpy(dtype=bool)
    start = f.day_start.to_numpy(dtype=bool)
    lows = f.low.to_numpy(dtype=float)
    bull = f.bull5.to_numpy(dtype=bool)
    # The pullback is recognized only on a confirmed top after the breakout.
    tracking = False
    descending = seen = False
    anchor = 0.
    highs = f.center_high.to_numpy(dtype=float)
    br = f.breakout30.to_numpy(dtype=bool)
    top = f.top30.to_numpy(dtype=bool)
    third = f.buy3.to_numpy(dtype=bool)
    for i in np.flatnonzero(reset | br | top | third | fresh | start):
        if reset[i]:
            tracking = descending = seen = False
        elif start[i]:
            seen = False
        if br[i]:
            tracking, descending, seen, anchor = True, False, False, highs[i]
        if tracking and top[i]:
            descending = True
        if descending and fresh[i]:
            seen = True
        if third[i]:
            pull[i] = tracking and seen and anchor == f.stop3.iat[i]
            tracking = descending = seen = False
    eligible = np.zeros(n,dtype=bool)
    for kind in picks:
        events = f["buy"+kind].to_numpy(dtype=bool)
        levels = f["stop"+kind].to_numpy(dtype=float)
        current = events & directed
        if kind != "1":
            current &= (bull | pull) if kind == "3" else bull
            for i in np.flatnonzero(events & directed):
                # An arm expires within the same session. Reconfirm with a NEW divergence.
                for j in range(i+1, min(i+1+MAX_WAIT,n)):
                    if reset[j] or start[j] or lows[j] < levels[i] or not directed[j]:
                        break
                    if fresh[j]:
                        allowed[j] = max(allowed[j],levels[i])
                        eligible[j] = True
                        break
        allowed[current] = np.maximum(allowed[current],levels[current])
        eligible |= current
    return eligible, allowed, pull


def prepare(bars, plan):
    """No future shift. Each interval is initialized independently with a flat book."""
    f = bars[["open","high","low","close","volume"]].join(chan_structure.features(bars))
    f["minute"] = f.index.hour * 60 + f.index.minute + 5
    f["close30"] = f.close.where(f.ready30)
    if "first_minute" in bars:
        f["first_minute"] = bars.first_minute
    idx = f.index
    days = idx.normalize()
    unique, ids = np.unique(idx.tz_localize(None).to_numpy().astype("datetime64[D]"), return_inverse=True)
    end = np.array([close_hour("XNYS", d)*60 for d in unique.tolist()])[ids]
    minutes = f.minute.to_numpy()
    _, gaps = chan_structure._sessions(idx,minutes-575,f.close.to_numpy())
    gaps[0] = True
    f["reset_state"] = gaps
    f["block"] = groups = gaps.cumsum()
    f["day_start"] = minutes == 575
    f["day_end"] = minutes == end
    f["first_hour"] = minutes <= 630
    f["last_hour"] = minutes > end-60
    for field in ("daily_up", "daily_down"):
        f[field] = f[field].fillna(False).astype(bool)
    # Reset the last confirmed values at missing bars, including unformed centers.
    for field in ("macd30","close30","center_high","center_low"):
        f[field] = f[field].groupby(groups,sort=False).ffill()
    complete = f.close.groupby(days,sort=False).size().to_numpy() == (end[np.r_[True,ids[1:]!=ids[:-1]]]-570)//5
    prior_closes = f.close.groupby(days,sort=False).last().where(complete)
    f["prev_day_close"] = days.map(prior_closes.shift(1))
    f["daily_return"] = days.map(prior_closes.pct_change(fill_method=None).shift(1))
    f.loc[~(f.daily_up | f.daily_down | f.daily_return.eq(0)),["prev_day_close","daily_return"]] = np.nan
    daykey = [days,groups]
    day = f.groupby(daykey,sort=False)
    f["day_open"] = day.open.transform("first")
    f["high_so_far"] = day.high.cummax()
    f["low_so_far"] = day.low.cummin()
    f["vwap"] = (((f.high+f.low+f.close)/3)*f.volume).groupby(daykey).cumsum()/day.volume.cumsum().replace(0,np.nan)
    f["gap"] = f.day_open/f.prev_day_close-1
    f["overnight"] = f.gap
    f["intraday"] = f.close/f.day_open-1
    f["distance_vwap"] = f.close/f.vwap-1
    grouped = f.groupby(groups,sort=False)
    for n in (1,3,6,12,24):
        f["roc"+str(n)] = f.close/grouped.close.shift(n)-1
    f["momentum30"] = f.close30/grouped.close30.shift(6)-1
    avg = _rolling(f.close,groups,"sma",24)
    sd = _rolling(f.close,groups,"stdev",24)
    f["vol12"] = _rolling(f.roc1,groups,"stdev",12)
    f["trend"] = f.close/avg-1
    f["stretch"] = (f.close-avg)/sd.replace(0,np.nan)
    f["rel_volume"] = f.volume/_rolling(f.volume,groups,"sma",12).replace(0,np.nan)
    f["volume_shock"] = f.rel_volume-1
    rng = f.high-f.low
    f["body"] = (f.close-f.open)/f.open
    f["range_pct"] = rng/f.open
    f["upper_wick"] = (f.high-np.maximum(f.close,f.open))/f.open
    f["lower_wick"] = (np.minimum(f.close,f.open)-f.low)/f.open
    f["position"] = ((f.close-f.low)/rng.replace(0,np.nan)).fillna(.5)
    f["pressure"] = (f.position-.5)*f.rel_volume
    prior = grouped.close.shift(1)
    f["atr12"] = _rolling(np.maximum(rng,np.maximum((f.high-prior).abs(),(f.low-prior).abs())), groups,"sma",12)
    f["range_break"] = f.close/_rolling(grouped.high.shift(1),groups,"highest",12)-1
    f["low_break"] = f.close/_rolling(grouped.low.shift(1),groups,"lowest",12)-1
    f["rule_entry"] = _rules(f,plan.get("entry"))
    f["rule_exit"] = _rules(f,plan.get("exit"))
    f["required"] = _rules(f,plan["must"]) if plan.get("must") else True
    f["locked_stop"] = 0.
    f["pull"] = False
    if plan.get("basis") == "chan" and plan["mode"] != "C":
        eligible, locked, pull = _chan_lock(f, plan["picks"])
        f["pull"] = pull
        f["locked_stop"] = locked
        f["required"] &= eligible
    elif plan.get("basis") == "formula" and plan["mode"] in ("A","B"):
        f["required"] &= f.rule_entry
    if plan.get("flat_daily"):
        f["required"] &= f.minute < end-5
    if plan.get("higher"):
        from . import higher
        f = f.join(higher.features(f))
    return f


def _write_input(fd, frame, check):
    if any(k not in frame for k in check.fields) or any(k not in frame for _,k,_ in check.windows):
        raise ValueError("本題沒有啟用此時間級別的欄位，請只用已列出的 bar 欄位。")
    columns = [frame.reset_state]
    columns.extend(frame[n] for n in sorted(check.fields))
    for op,field,n in check.windows:
        values = _rolling(frame[field],frame.block,op,n)
        columns.append(values.fillna(0) if field in machine.FLAGS else values)
    arr = np.column_stack([c.to_numpy(dtype="<f8",na_value=np.nan) for c in columns])
    if np.isinf(arr).any():
        raise ValueError("策略輸入有無限值。")
    fd.write(arr.astype("<f8",copy=False).tobytes())


def execute(source, frames, *, timeout=45):
    _, check = machine.validate(source)
    if not frames or len(machine.layout(check)) > 64:
        raise ValueError("無資料或需要的欄位過多。")
    total = sum(map(len,frames.values()))
    if not 0 < total <= 3400000:
        raise ValueError("行情棒數不適用。")
    # Temporary files are anonymous/delete-on-close. No job, key, source path or user profile in env.
    with tempfile.TemporaryDirectory(prefix="winter-strategy-") as tmp, tempfile.TemporaryFile(dir=tmp) as fd:
        fd.write(json.dumps(dict(source=source,n=total), ensure_ascii=True).encode()+b"\n")
        for f in frames.values():
            _write_input(fd,f,check)
        fd.seek(0)
        try:
            proc = subprocess.run([sys.executable, "-I", "-S", "-B", str(Path(machine.__file__).resolve())],
                       cwd=tmp,env={k:os.environ[k] for k in ("SystemRoot","WINDIR") if k in os.environ},
                       stdin=fd,capture_output=True,timeout=timeout,check=False,
                       creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        except subprocess.TimeoutExpired:
            raise ValueError("受限程序超時，已終止這版策略。") from None
    if proc.returncode or len(proc.stdout) != total*8*len(OUTPUT):
        text = proc.stderr.decode("utf8",errors="ignore")
        raise ValueError(text if proc.returncode==2 and 0<len(text)<=180 and "\n" not in text
                         else "隔離程序未正常回傳訊號。")
    matrix = np.frombuffer(proc.stdout,dtype="<f8").reshape(total,len(OUTPUT))
    outputs = {}
    cursor = 0
    for s,frame in frames.items():
        values = matrix[cursor:cursor+len(frame)].copy()
        cursor += len(frame)
        buy = values[:,0] == 1
        if np.any(buy & ~frame.required.to_numpy(dtype=bool)):
            raise ValueError("策略違反已鎖定的進場條件。請加入 bar.required，保留原訊號及失效位。")
        values[buy,2] = np.maximum(values[buy,2],frame.locked_stop.to_numpy()[buy])
        if np.any(buy & (values[:,2]>=frame.close.to_numpy())):
            raise ValueError("進場訊號的失效價不低於收盤價，請先檢查再進場。")
        outputs[s] = values
    return outputs


def behavior(outputs):
    # Ignore position size and risk numbers. Entry/exit decisions must actually change.
    h = sha256()
    for s in sorted(outputs):
        h.update(s.encode("ascii"))
        h.update(outputs[s][:,:2].astype(np.uint8).tobytes())
    return h.hexdigest()
