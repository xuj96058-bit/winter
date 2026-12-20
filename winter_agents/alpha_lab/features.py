"""Daily close information for Phase 8. No labels, model selection or future prices."""
from __future__ import annotations

import numpy as np
import pandas as pd

from ..quant_science import algebra, estimators


# Use names from quant_science where the calculation is the same. The daily
# Amihud denominator deliberately differs from the 5m path in daily.compute.
DAILY = {
    "f_ret": "當日對數收益",
    "f_gap": "開市相對前收的對數跳空",
    "f_range": "當日最高與最低價的對數差",
    "f_mom5": "5 日累計對數收益",
    "f_mom20": "20 日累計對數收益",
    "f_mom60": "60 日累計對數收益",
    "f_vol20": "20 日日對數收益樣本標準差",
    "f_volume": "成交量相對 20 日均量",
    "f_dfa": "DFA 一階去趨勢斜率，126 個連續日收益",
    "f_hurst_rs": "R/S 斜率，126 個連續日收益",
    "f_amihud": "20 日平均絕對簡單收益除以百萬美元日線成交額代理",
    "f_amihud_z": "日線 Amihud 的 16 日標準分數",
    "f_drawdown": "相對 21 日最高收市價",
    "f_efficiency": "20 日有向路徑效率",
    "f_parkinson": "20 日 Parkinson 波動率",
    "f_entropy": "20 日方向熵",
    "f_js": "相鄰 20 日方向分布的 Jensen–Shannon 散度",
    "f_mi": "40 日相鄰方向互資訊",
}


def _divide(a, b):
    return a / b.where(b.abs() > estimators.EPS)


def daily_block(block, days, symbols, tick):
    """Dense, calendar-aligned in one small symbol block. Never compress missing dates."""
    def wide(key):
        return pd.DataFrame(block[key].to_numpy().reshape(len(days), len(symbols)),
                            index=days, columns=symbols, copy=False)

    close = wide("close")
    volume = wide("volume")
    ret = np.log(close).diff()
    amplitude = np.log(wide("high") / wide("low"))
    entropy, js, mi = estimators.information(ret)
    rs = pd.DataFrame(np.nan, index=days, columns=symbols)
    dfa = rs.copy()
    for sym in symbols:
        tick()
        rs[sym], dfa[sym] = estimators.scaling(ret[sym].to_numpy())
    # Keep adjusted returns separate from quoted turnover. Joining a five-minute
    # typical-price sum here would unnecessarily invalidate most of the daily panel.
    amount = wide("_quote") * volume
    illiq = _divide(close.pct_change(fill_method=None).abs(), amount / 1e6).rolling(20).mean()
    mom = ret.rolling(20).sum()
    cols = {
        "f_ret": ret, "f_gap": np.log(wide("open") / close.shift()), "f_range": amplitude,
        "f_mom5": ret.rolling(5).sum(), "f_mom20": mom, "f_mom60": ret.rolling(60).sum(),
        "f_vol20": ret.rolling(20).std(), "f_volume": _divide(volume, volume.rolling(20).mean()),
        "f_dfa": dfa, "f_hurst_rs": rs, "f_amihud": illiq,
        "f_amihud_z": algebra._window("z", illiq, 16),
        "f_drawdown": close / close.rolling(21).max() - 1,
        "f_efficiency": _divide(mom, ret.abs().rolling(20).sum()),
        "f_parkinson": np.sqrt(amplitude.pow(2).rolling(20).mean() / (4 * np.log(2))),
        "f_entropy": entropy, "f_js": js, "f_mi": mi,
    }
    if cols.keys() != DAILY.keys():
        raise ValueError("日線特徵與定義清單不符。")
    return pd.DataFrame({k: x.to_numpy().reshape(-1) for k, x in cols.items()}, index=block.index)
