"""Offline, long-only, single-instrument research. No broker or agent execution imports."""
from __future__ import annotations
import hashlib
import json
import re
import math
from datetime import datetime, timezone

import pandas as pd
import numpy as np

from . import chan_structure, chan_validation, intraday_program as program

PRICE = ["open","high","low","close","volume"]


def prepare(bars):
    if not 1 <= len(bars) <= 200_000:
        raise ValueError("請提供 1 至 200,000 根 5 分鐘 K 線。")
    base = bars[PRICE].copy()
    feats = chan_structure.features(base)
    local = base.index.tz_convert("America/New_York")
    sessions = local.normalize()
    last = base.close.groupby(sessions).last()
    end = local.hour*60 + local.minute + 5
    feats["prev_day_close"] = sessions.map(last.shift())
    feats["trend_sma"] = sessions.map(last.rolling(5).mean().shift())
    feats["minute"] = end
    feats["close30"] = base.close.where(feats.ready30).ffill()
    for col in ["center_high","center_low","macd30"]:
        feats[col] = feats[col].ffill()
    for col in ["daily_up","daily_down"]:
        if col in feats:
            feats[col] = feats[col].astype("boolean").mask(sessions.isin(last.index[:2]))
    return base.join(feats)


def decisions(frame, spec):
    """Divergence stays inside one trading session. Never trade at the pivot itself."""
    frame = frame.copy()
    if spec["params"]["trend_mode"] == 1:
        frame["daily_up"] = (frame.prev_day_close > frame.trend_sma).astype("boolean").mask(frame.trend_sma.isna())
    if spec["params"]["retest_mode"] == 1:
        frame["buy3"] = frame["buy3_close"]
        frame["stop3"] = frame["stop3_close"]
    count = spec["params"]["confirm_bars"]
    for col in ("bull5","bear5"):
        frame[col] = frame[col+"_event"].groupby(frame.index.normalize()).transform(
            lambda s:s.rolling(count,min_periods=1).max()).astype(bool)
    entries = program.evaluate(spec["entry"],frame)
    exits = program.evaluate(spec["exit"],frame)
    stops = np.full(len(frame),np.nan)
    if spec["structural_stop"]:
        for node in re.findall(r"\bbuy([123](?:_close)?)\b",spec["entry"]):
            matches = frame["buy"+node].to_numpy(dtype=bool)
            stops = np.fmax(stops,np.where(matches,frame["stop"+node],np.nan))
        if (entries & ~np.isfinite(stops)).any():
            raise ValueError("有進場訊號缺少當根買點的結構價格。請停用結構停損或限定進場條件。")
    return entries.to_numpy(dtype=bool), exits.to_numpy(dtype=bool), stops


def simulate(frame, spec):
    spec = program.validate(spec)
    entries, exits, levels = decisions(frame,spec)
    p = spec["params"]
    prices = frame[PRICE].to_numpy(dtype=float)
    idx = frame.index
    slip, fee = p["slip_bps"]/10000, p["fee_bps"]/10000
    cash = peak = start = p["initial_cash"]
    drawdown = cost = exposed = cooldown = skipped = 0
    book = pending = None
    trades, equity = [], []
    step = pd.Timedelta(minutes=5)

    def sell(raw, reason, at):
        nonlocal cost, book, cash, cooldown
        price = raw*(1-slip)
        q = book["shares"]
        net = q*price*(1-fee)
        cash += net
        charges = q*(raw-price+price*fee)
        cost += charges
        trades.append(dict(signal_close=book["signal"],entry_time=book["timestamp"],
                           exit_time=at.isoformat(),entry=book["price"],exit=price,
                           shares=q,reason=reason,pnl=net-book["paid"],cost=charges+book["cost"],
                           stop=book["stop"],entry_bar=book["bar"],exit_bar=i))
        book = None
        cooldown = i + p["cooldown"] + 1

    for i,(op,high,low,close,vol) in enumerate(prices):
        if pending=="exit" and book and vol>0:
            sell(op,"rule",idx[i])
            pending = None
        if pending=="buy" and not book:
            pending = None
            price = op*(1+slip)
            level = float(levels[i-1]) if math.isfinite(levels[i-1]) else 0.
            q = math.floor(cash*p["allocation_pct"]/100/(price*(1+fee)))
            if vol<=0 or op<=level or q<1:
                skipped += 1
            else:
                paid = q*price*(1+fee)
                charges = q*(price-op+price*fee)
                cost += charges
                cash -= paid
                if p["risk_pct"]:
                    level = max(level,price*(1-p["risk_pct"]/100))
                book = dict(price=price,stop=level,shares=q,paid=paid,cost=charges,
                            target=price*(1+p["profit_pct"]/100) if p["profit_pct"] else None,
                            timestamp=idx[i].isoformat(),signal=(idx[i-1]+step).isoformat(),bar=i)
        if book:
            exposed += 1
            if vol>0:
                if op<=book["stop"]:
                    sell(op,"gap_stop",idx[i])
                elif book["target"] and op>=book["target"]:
                    sell(op,"gap_target",idx[i])
                elif low<=book["stop"]:
                    sell(book["stop"],"stop",idx[i])
                elif book["target"] and high>=book["target"]:
                    sell(book["target"],"target",idx[i])
        if book and i==len(frame)-1:
            if vol<=0:
                raise ValueError("期末最後一根沒有成交量，無法計算強制平倉。")
            sell(close,"period_end",idx[i]+step)
        if book and (exits[i] or p["max_hold"] and i-book["bar"]+1>=p["max_hold"]):
            pending = "exit"
        if not book and entries[i] and not exits[i] and i+1<len(frame) and i+1>=cooldown:
            pending = "buy"
        nav = float(cash+(book["shares"]*close if book else 0))
        peak = max(nav,peak)
        drawdown = max(drawdown,100*(1-nav/peak))
        equity.append(dict(time=(idx[i]+step).isoformat(),nav=nav))
    metrics = dict(trades=len(trades),return_pct=float(100*(cash/start-1)),drawdown_pct=float(drawdown),
                   cost_pct=float(100*cost/start),exposure_pct=100*exposed/len(frame),
                   signal_count=int(entries.sum()), skipped=skipped, profitable=sum(t["pnl"]>0 for t in trades))
    for t in trades:
        for k,v in t.items():
            if isinstance(v,np.generic):
                t[k] = v.item()
    return dict(metrics=metrics,trades=trades,equity=equity)


def fingerprint(bars):
    values = pd.util.hash_pandas_object(bars[PRICE].astype("float64"),index=True)
    return hashlib.sha256(values.to_numpy().tobytes()).hexdigest()


def run(bars, spec, symbol, *, draft_id="", prepared=None):
    spec = program.validate(spec)
    if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,11}",symbol) or bars.attrs.get("symbol",symbol)!=symbol:
        raise ValueError("請填有效的美股或 ETF 代號。")
    # Record first exposure before computing features. An interrupted replay cannot
    # make a window fresh for the unattended research service.
    overlap = False
    try:
        parts, _, _ = chan_validation._periods(bars)
    except chan_validation._Blocked:
        parts = {}
    if parts:
        from .continuous import samples
        from uuid import uuid4
        overlap = samples.legacy("manual-"+uuid4().hex, [symbol], {
            "old_"+("final" if k=="holdout" else k): (p["start"], p["end"])
            for k, p in parts.items()}, replay=True)
    frame = prepare(bars) if prepared is None else prepared
    if not frame.index.equals(bars.index) or not bars[PRICE].equals(frame[PRICE]):
        raise ValueError("行情和已計算的結構不一致。")
    trials = {}
    def trial(data, version):
        result = simulate(data, version)
        key = (data.index[0], json.dumps(version,sort_keys=True))
        trials[key] = result["trades"]
        return result
    result = chan_validation.study(frame,spec,trial)
    if overlap:
        result["previously_seen"] = True
        if result.get("status")=="passed":
            result.update(status="replay",reasons=["此區段已用於別項研究，僅供重播。"])
    summary = dict(symbol=symbol, source=str(bars.attrs.get("source","local")),
                   warnings=list(bars.attrs.get("warnings",[])), fingerprint=fingerprint(bars),
                   start=str(frame.index[0].date()),end=str(frame.index[-1].date()),
                   days=len(frame.index.normalize().unique()),bars=len(frame))
    result.update(data=summary,method=getattr(chan_structure,"METHOD",""),draft_id=draft_id,
                  created_at=datetime.now(timezone.utc).isoformat(),engine="winter-intraday-v1",
                  features={k:int(frame[k].sum()) for k in ("ready30","bottom30","top30","buy1","buy2","buy3",
                            "buy3_close","bull5_event","bear5_event","exit")})
    if result["final"]:
        if re.search(r"\bbuy[123]",spec["entry"]):
            # Diagnostics shown after selection. They cannot affect the chosen version.
            hits = []
            recent = frame.bull5_event.groupby(frame.index.normalize()).transform(
                lambda s:s.rolling(spec["params"]["confirm_bars"],min_periods=1).max()).astype(bool)
            for name in ("buy1","buy2","buy3","buy3_close"):
                if not re.search(r"\b"+name+r"\b",spec["entry"]) and not (name=="buy3_close" and re.search(r"\bbuy3\b",spec["entry"])):
                    continue
                for stamp in frame.index[frame[name]]:
                    up = frame.at[stamp,"daily_up"]
                    hits.append(dict(time=(stamp+pd.Timedelta(minutes=5)).isoformat(),event=name,
                                     daily_up=None if pd.isna(up) else bool(up),bull5=bool(recent.at[stamp])))
            result["setups"] = sorted(hits,key=lambda h:h["time"])
        selected = json.dumps(result["selected_spec"],sort_keys=True)
        result["selected_trades"] = {key:trials[(frame.loc[part["start"]:part["end"]].index[0],selected)]
                                     for key,part in result["splits"].items()}
    return result
