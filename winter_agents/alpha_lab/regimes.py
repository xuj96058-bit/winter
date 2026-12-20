"""Causal state of the admitted non-witness universe. Never uses trade outcomes."""
from __future__ import annotations

import numpy as np
import pandas as pd

from .protocol import GUARDS

STATES = ("up_calm","up_stress","down_calm","down_stress","unknown")
WEAK_STRESS, UNKNOWN = 3, 4
DEFINITION = ("日線以訊號收盤為準，盤中只用上一交易日。排除跨股組，當日成分股須有至少 5 隻且一半有資料。"
              "20 日動量為正的比例達 50% 屬強勢。20 日波動中位數高於之前 63 日的第 75 百分位屬高波動"
              "（最少 20 個有效值）。資料不足另列。按訊號分組的損益以初始資金為分母，只計已平倉交易。")
BUFFER = ("模型預測須高於指定費後門檻。賣出後同股日線暫停持有期一半的交易日（向下取整，最少 1 日最多 5 日），"
          "盤中暫停至當日結束。非回報分數只套用冷卻期。狀態限制在弱勢高波動或未知時暫停新倉。")
ENSEMBLE = ("同一候選範圍的兩個提升樹預測各佔一半。動態版高波動時新倉投入一半，狀態未知時不開倉，"
            "餘款保留現金。這些比較僅作開發診斷。")


def observations(panel, witness):
    days = pd.DatetimeIndex(panel.day.unique())
    if not days.is_monotonic_increasing:
        raise ValueError("市場狀態須按交易日排序。")
    if not {"member","f_mom20","f_vol20"}.issubset(panel.columns):
        return pd.DataFrame(index=days,columns=["breadth","vol"],dtype=float)
    active = panel.member.eq(True) & ~panel.symbol.isin(witness)
    valid = active & np.isfinite(panel.f_mom20) & np.isfinite(panel.f_vol20) & (panel.f_vol20>=0)
    counts = valid.groupby(panel.day).sum().reindex(days)
    members = active.groupby(panel.day).sum().reindex(days)
    ok = ((counts>=GUARDS["breadth_min_names"]) & (counts>=members*GUARDS["breadth_min_coverage"]))
    positive = (valid & panel.f_mom20.gt(0)).groupby(panel.day).sum().reindex(days)
    vol = panel.f_vol20.where(valid).groupby(panel.day).median().reindex(days)
    return pd.DataFrame({"breadth":(positive/counts.where(counts>0)).where(ok),"vol":vol.where(ok)},index=days)


def classify(panel, witness, intraday, *, reference=None):
    obs = observations(panel,witness)
    days = obs.index
    if reference is not None and not reference.empty:
        if (not reference.index.is_monotonic_increasing or not reference.index.is_unique
                or reference.index[-1]>=days[0]):
            raise ValueError("市場狀態參考期必須完全早於評分日。")
        obs = pd.concat([reference.tail(GUARDS["volatility_history"]+1),obs])
    threshold = (obs.vol.shift(1).rolling(GUARDS["volatility_history"],min_periods=GUARDS["volatility_min"])
                 .quantile(GUARDS["volatility_quantile"]))
    ok = obs.notna().all(axis=1) & threshold.notna()
    codes = 2*obs.breadth.lt(GUARDS["breadth_threshold"]).astype(int) + obs.vol.gt(threshold).astype(int)
    state = codes.where(ok,UNKNOWN)
    if intraday:
        state = state.shift(1,fill_value=UNKNOWN)
    return state.reindex(days).to_numpy(dtype=np.int8)


def cooldown(cfg):
    return 0 if cfg["mode"]=="breakout" else min(GUARDS["daily_cooldown_cap"],max(1,cfg["horizon"]//2))
