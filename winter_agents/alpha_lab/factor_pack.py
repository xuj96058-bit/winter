"""Fixed single-security estimators, evaluated at each completed daily close.

These are the untrained baselines in quant_science.daily.compute. Restart every
filter and every minimum-history count after a missing quote. No peers, labels,
parameter tuning, full-sample smoothing or execution prices are used here.
"""
from __future__ import annotations

import numpy as np
import pandas as pd

from ..quant_science import estimators as est
from ..quant_science.catalog import DEFS


_SOURCES = ("ewma", "kalman", "adaptive", "hmm", "cusum", "hawkes", "garch",
            "hurst", "adf", "kpss", "vr")
FEATURES = tuple("f_" + name for name in _SOURCES)
_LABELS = {
    "ewma": "指數加權日波動率（EWMA）",
    "garch": "固定係數 GARCH(1,1) 日波動率",
    "vr": "五日對單日方差比",
    "adf": "ADF(1) 單根檢驗統計量",
    "kpss": "KPSS 平穩性檢驗統計量",
}


def catalog() -> list[dict]:
    """Return fresh display records. Source is the exact quant_science catalog ID."""
    return [dict(key=key, name=_LABELS.get(src, DEFS[src][0]), source=src)
            for key, src in zip(FEATURES, _SOURCES)]


def _run(price, ret):
    """One contiguous log-price history. ret[0] is always missing."""
    r = pd.Series(ret)
    ew = np.sqrt((r * r).ewm(alpha=.06, adjust=False, min_periods=12,
                             ignore_na=False).mean()).where(r.notna())
    z = est.divide(ret, ew.shift().to_numpy())
    vol = ew.to_numpy()
    hmm, cusum, hawkes, garch = est.states(ret, z)
    # No peer series is available to the estimator. Only its univariate
    # statistics are retained, each on the trailing 64 closes.
    adf, kpss = est.stationarity(price, np.full_like(price, np.nan))[:2]
    vr = est.divide(pd.Series(price).diff(5).rolling(60).var().to_numpy(),
                    5 * r.rolling(60).var().to_numpy())
    return dict(ewma=vol, kalman=est.kalman(price, vol), adaptive=est.kalman(price, vol, True),
                hmm=hmm, cusum=cusum, hawkes=hawkes, garch=garch, hurst=est.variogram(price),
                adf=adf, kpss=kpss, vr=vr)


def _layout(block):
    index = block.index
    if not isinstance(index, pd.MultiIndex) or list(index.names) != ["day", "symbol"]:
        raise ValueError("擴展因子需要按交易日及股票排列的雙層索引。")
    days, names = index.unique("day"), index.unique("symbol")
    if (not isinstance(days, pd.DatetimeIndex) or not days.is_monotonic_increasing or days.hasnans
            or names.hasnans or len(days) * len(names) != len(index)
            or not index.equals(pd.MultiIndex.from_product([days, names]))):
        raise ValueError("擴展因子面板未按交易日對齊，缺報價須保留空行。")
    return len(days), len(names)


def attach(block, *, tick=lambda: None) -> pd.DataFrame:
    """Return extra columns on the exact untrimmed features.daily_block index.

    If adjusted close is supplied, use its log directly. For a feature-only block
    reconstruct the same log path up to an additive constant from f_ret. f_range
    distinguishes a priced first observation from a missing calendar session.
    """
    size = _layout(block)
    close = block.close.to_numpy(float).reshape(size) if "close" in block else None
    if close is None and not {"f_ret", "f_range"}.issubset(block):
        raise ValueError("擴展因子需要復權收市價或完整的日收益和振幅欄位。")
    if close is None:
        returns = block.f_ret.to_numpy(float).reshape(size)
        valid = np.isfinite(block.f_range.to_numpy(float).reshape(size))
        # A fresh run has a valid price but no return at its first observation.
        # Missing differences inside an otherwise quoted run also break state.
        valid[1:] &= ~(valid[:-1] & ~np.isfinite(returns[1:]))
    else:
        valid = np.isfinite(close) & (close > 0)
    output = np.full((*size, len(FEATURES)), np.nan)
    minimum = min(DEFS[k][2] for k in _SOURCES)
    for j in range(size[1]):
        tick()
        breaks = np.diff(np.r_[False, valid[:, j], False].astype(np.int8))
        for first, end in zip(np.flatnonzero(breaks == 1), np.flatnonzero(breaks == -1)):
            if end - first < minimum:
                continue
            if close is None:
                ret = np.r_[np.nan, returns[first + 1:end, j]]
                price = np.r_[0., np.cumsum(ret[1:])]
            else:
                price = np.log(close[first:end, j])
                ret = np.r_[np.nan, np.diff(price)]
            values = _run(price, ret)
            for k, name in enumerate(_SOURCES):
                offset = DEFS[name][2] - 1
                x = values[name][offset:]
                output[first + offset:end, j, k] = np.where(np.isfinite(x), x, np.nan)
    return pd.DataFrame(output.reshape(len(block), len(FEATURES)), index=block.index, columns=FEATURES)
