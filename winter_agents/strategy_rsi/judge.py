"""Frozen evaluation policy. The researcher never sees the sealed evaluation input."""
from __future__ import annotations

from hashlib import sha256
from pathlib import Path

import numpy as np
import pandas as pd

from ..lab_data_sources import sessions, canonical, digest
from . import critique

RULES = {
    "split":[55,20,25],"purge_sessions":1,"min_dev_trades":24,"min_validation_trades":15,
    "min_final_trades":30,"min_validation_days":60,"min_final_days":120,
    "min_coverage":.97,"cost_stress":2,"min_positive_blocks":2,"max_symbol_share":.65,
    "max_day_share":.35,"boot_samples":3000,"block_days":5,"lower_quantile":.05,
    "min_active":2,"version":1,
}


def engine_hash():
    folder = Path(__file__).resolve().parent
    paths = [p for p in folder.glob("*.py") if p.stem not in ("ui","report","navigation","dashboard")] + [folder.parent / name for name in
             ("intraday_program.py","intraday_replay.py","chan_structure.py","lab_data_calendar.py")]
    return digest(canonical({p.name:digest(p.read_bytes()) for p in sorted(paths)}))


def periods(markets):
    low = max(f.index[0].date() for f in markets.values())
    high = min(f.index[-1].date() for f in markets.values())
    days = list(sessions("XNYS",low,high))
    n = len(days)
    if n<20:
        raise ValueError("所有標的共同歷史不足 20 個交易日。請換用跨年樣本或補齊資料。")
    first,second = int(.55*n),int(.75*n)
    result = {}
    for name,part in (("train",days[:first]),("validation",days[first+1:second]),("final",days[second+1:])):
        start,end = str(part[0]),str(part[-1])
        if min(len(f.loc[start:end]) for f in markets.values()) < 60:
            raise ValueError("有標的在分段內不足 60 根 K 線。請核對來源和日期。")
        result[name] = dict(start=start,end=end,days=len(part))
    return result


def _quality(data):
    return [f"{x['symbol']} 五分鐘覆蓋不足 97%。" for x in data if x["coverage"]<RULES["min_coverage"]]


def screen(m,plan, *, phase="validation"):
    reasons = []
    if m["trades"] < (RULES["min_dev_trades"] if phase=="train" else RULES["min_"+phase+"_trades"]):
        reasons.append("成交筆數不足。")
    if phase!="train" and m["days"]<RULES["min_"+phase+"_days"]:
        reasons.append("獨立時段太短。")
    if m["return_pct"]<=0:
        reasons.append("扣除成本後沒有正收益。")
    if m["drawdown_pct"] > plan["max_dd"]:
        reasons.append("回撤超出事先鎖定的上限。")
    if plan["objective"]=="excess" and m["excess_pct"]<=0:
        reasons.append("未超越同期等權持有。")
    if m["positive_blocks"]<RULES["min_positive_blocks"]:
        reasons.append("三個時段中少於兩段為正。")
    if len(plan["symbols"])>=RULES["min_active"]:
        if m["active_symbols"]<RULES["min_active"] or (m["largest_symbol_share"] or 0)>RULES["max_symbol_share"]:
            reasons.append("結果過度集中於少數標的。")
    if (m["best_day_share"] or 0)>RULES["max_day_share"]:
        reasons.append("獲利過度集中於單日。")
    if m.get("overnight_breaches"):
        reasons.append("收市時未能全部平倉，違反不隔夜限制。")
    if m["unresolved"]:
        reasons.append("期末持倉缺少可成交價格。")
    return reasons


def shortlist(attempts,plan):
    """All development proposals are closed before any validation performance is computed."""
    ordered = [r for r in attempts if r.get("train") and not r.get("duplicate")]
    ordered.sort(key=lambda a:(bool(a["dev_reasons"]),-a["score"],a["index"]))
    return [a["index"] for a in ordered[:3]]


def decide(attempts,validations,receipts,plan):
    eligible = []
    reviewed = []
    for result in validations:
        i = result["index"]
        item = attempts[i]
        reasons = list(item["dev_reasons"])
        if "error" in result:
            reasons.append(result["error"])
            score = -1e6
        else:
            v = result["metrics"]
            reasons.extend(screen(v,plan))
            if _stress_failed(result["stress"],plan):
                reasons.append("驗證期雙倍成本壓力測試未過。")
            score = critique.utility(v,plan)
        reasons += _quality(receipts)
        row = dict(index=i,reasons=list(dict.fromkeys(reasons)),score=score)
        reviewed.append(row)
        if not reasons:
            eligible.append(row)
    eligible.sort(key=lambda x:(-x["score"],x["index"]))
    return dict(winner=eligible[0]["index"] if eligible else None,reviewed=reviewed)


def commitment(plan,snapshot,trial,version):
    return digest(canonical(dict(plan=plan,snapshot=snapshot,program=trial["sha256"],
                                 policy=RULES,engine=version)))


def lower_bound(curve, initial):
    """Moving-block bootstrap of mean daily net return; not an annual forecast."""
    nav = np.array([initial]+[point[1] for point in curve],dtype=float)
    daily = nav[1:]/nav[:-1]-1
    k = RULES["block_days"]
    if len(daily)<2*k:
        return None
    blocks = np.lib.stride_tricks.sliding_window_view(daily,k).sum(axis=1)
    n = len(daily)//k
    rng = np.random.default_rng(932871)
    boot = rng.choice(blocks,(RULES["boot_samples"],n),replace=True).mean(axis=1)/k
    return round(float(np.quantile(boot,RULES["lower_quantile"]))*10000,6)


def _stress_failed(stress,plan):
    return (stress["return_pct"]<=0 or stress["drawdown_pct"]>plan["max_dd"]
            or stress.get("unresolved") or stress.get("overnight_breaches"))


def final_check(result,stress,plan):
    m = result["metrics"]
    reasons = screen(m,plan,phase="final")
    lower = lower_bound(result["curve"],plan["book"]["initial_cash"])
    if lower is None or lower<=0:
        reasons.append("五日區塊重抽樣的平均每日淨報酬第 5 百分位未大於零。")
    if _stress_failed(stress,plan):
        reasons.append("獨立期雙倍成本壓力測試未過。")
    return dict(passed=not reasons,reasons=reasons,lower_daily_bps=lower)
