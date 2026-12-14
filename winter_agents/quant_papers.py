"""Causal, close-of-session research signals for the Winter paper library.

Row t is known only after *all* observations for that session are final.
Execution, slippage, cash interest, short availability and borrow fees belong to
the caller. A current adjusted-price snapshot cannot establish historical
availability, universe membership or an unrevised data vintage.
"""
from __future__ import annotations

from numbers import Integral

import numpy as np
import pandas as pd
from numpy.lib.stride_tricks import sliding_window_view


PAPERS = {
    "tsmom": {
        "title": "時序動能 · Time Series Momentum",
        "authors": "Moskowitz, Ooi & Pedersen (2012)",
        "source": "https://www.aqr.com/insights/research/journal-article/time-series-momentum",
        "description": "按各 ETF 過去約一年累積回報的正負做多或做空。以最近 60 日波動率的倒數分配風險，總曝險上限 100%。",
        "limitations": "以 ETF 調整收市價代替期貨超額回報，無風險利率設為零。每日重算，未複製原文跨資產組合或槓桿。",
        "windows": [210, 252, 294],
    },
    "bab": {
        "title": "低貝塔多空 · Betting Against Beta",
        "authors": "Frazzini & Pedersen (2014)",
        "source": "https://www.aqr.com/Insights/Research/Journal-Article/Betting-Against-Beta",
        "description": "以滾動日回報估計市場貝塔，向 1 收縮 40%。按排名距中位的幅度做多低貝塔、做空高貝塔，平衡兩邊估計貝塔。",
        "limitations": "單一滾動窗口及每日再平衡。無 SPY 時以當日等權組合代理市場。估計貝塔中性不保證實際中性，兩邊任一貝塔過低時空倉。",
        "windows": [210, 252, 294],
    },
    "stat_arb": {
        "title": "統計套利 · 殘差均值回歸",
        "authors": "Avellaneda & Lee (2010)",
        "source": "https://math.nyu.edu/~avellane/AvellanedaLeeStatArb20090616.pdf",
        "description": "對市場回報做滾動迴歸，以累積殘差估算均值回歸。偏離逾 1.25 個標準差時逆向建倉，多倉回至 −0.50、空倉回至 0.75 時退出。",
        "limitations": "用行業 ETF 相對 SPY 或等權組合的單因子殘差，無個股主成分、成交量時鐘或日內訊號。失去快速均值回歸特徵會平倉。",
        "windows": [50, 60, 70],
    },
    "vrp": {
        "title": "方差風險溢酬 · SPY 配置代理",
        "authors": "Bollerslev, Tauchen & Zhou (2009)",
        "source": "https://public.econ.duke.edu/~boller/Published_Papers/rfs_09.pdf",
        "description": "以 (VIX/100)² 減去 SPY 過去約一個月日對數回報平方的年化均值。正值持有 SPY，其餘持現金。VIX 只供觀察。",
        "limitations": "日線代替原文高頻已實現方差，正負門檻為策略假設。未交易期權、方差互換或 VIX。2004 年前不採用回填指數，須待 VIX 和 SPY 均收市。",
        "windows": [16, 21, 26],
        "index_source": "https://www.cboe.com/tradable-products/vix/vix-historical-data",
    },
}


def _validate(close):
    if not isinstance(close, pd.DataFrame) or not isinstance(close.index, pd.DatetimeIndex):
        raise ValueError("Provide a DataFrame indexed by session dates")
    dates = close.index
    if dates.hasnans or not dates.is_monotonic_increasing or not dates.normalize().is_unique:
        raise ValueError("Expected unique ascending daily session dates")
    if (not len(close.columns) or not close.columns.is_unique or
            any(not isinstance(s, str) or not s or s != s.strip() or s.upper() == "VIX" or
                (s.startswith("^") and s != "^VIX") for s in close.columns) or
            len(set(s.upper() for s in close.columns)) != len(close.columns) or
            any(s.upper() in ("SPY", "^VIX") and s != s.upper() for s in close.columns)):
        raise ValueError("Use distinct ticker names and exact SPY and ^VIX identifiers")
    if any(not pd.api.types.is_numeric_dtype(dtype) or pd.api.types.is_bool_dtype(dtype)
           or pd.api.types.is_complex_dtype(dtype) for dtype in close.dtypes):
        raise ValueError("Prices must be real numbers")
    prices = close.to_numpy(dtype=np.float64, na_value=np.nan)
    if not np.isfinite(prices).all() or (prices <= 0).any():
        raise ValueError("Require complete, finite and positive adjusted prices on a common calendar")
    return np.ascontiguousarray(prices)


def _divide(num, den, *, minimum=1e-14):
    return np.divide(num, den, out=np.zeros(np.broadcast_shapes(np.shape(num), np.shape(den))),
                     where=den > minimum)


def _tsmom(prices, ret, window):
    direction = np.sign(prices[window:] - prices[:-window])
    vol = sliding_window_view(ret, 60, axis=0)[window-60:].std(axis=-1, ddof=1)
    risk = _divide(direction, vol, minimum=1e-10)
    return _divide(risk, np.abs(risk).sum(axis=1, keepdims=True))


def _bab(ret, market, window):
    # Ordinary daily OLS with intercept over the same trailing observations
    # for every ETF. A flat benchmark leaves no beta to rank.
    m = sliding_window_view(market, window)
    centered = m - m.mean(axis=1, keepdims=True)
    variance = np.einsum("tw,tw->t", centered, centered)
    y = sliding_window_view(ret, window, axis=0)
    cross = np.einsum("tnw,tw->tn", y, centered)
    beta = 0.6 * _divide(cross, variance[:, None]) + 0.4
    # Preserve ties rather than using ticker order to fabricate a spread.
    ranks = pd.DataFrame(beta.round(12)).rank(axis=1, method="average").to_numpy()
    relative = ranks - (ret.shape[1] + 1) / 2
    low, high = np.maximum(-relative, 0), np.maximum(relative, 0)
    low = _divide(low, low.sum(axis=1, keepdims=True))
    high = _divide(high, high.sum(axis=1, keepdims=True))
    b_low = (low * beta).sum(axis=1, keepdims=True)
    b_high = (high * beta).sum(axis=1, keepdims=True)
    valid = (b_low > .05) & (b_high > .05) & (variance[:, None] > 1e-14)
    # Rescale the entire spread by the same amount to cap gross exposure,
    # preserving the matching of long and short estimated market exposures.
    spread = _divide(low, b_low) - _divide(high, b_high)
    return np.where(valid, _divide(spread, np.abs(spread).sum(axis=1, keepdims=True)), 0.)


def _residual_scores(ret, market, window):
    """One fit per trailing window. No residual or coefficient is carried back in time."""
    y = sliding_window_view(ret, window, axis=0)
    m = sliding_window_view(market, window)[:, None, :]
    scores = np.full(y.shape[:2], np.nan)
    betas = np.zeros(y.shape[:2])
    for first in range(0, len(y), 256):
        # Bound transient arrays even when many years of daily bars are loaded.
        rows = slice(first, first + 256)
        factor = m[rows] - m[rows].mean(axis=-1, keepdims=True)
        assets = y[rows] - y[rows].mean(axis=-1, keepdims=True)
        variance = (factor**2).sum(axis=-1)
        beta = _divide((assets * factor).sum(axis=-1), variance)
        path = np.cumsum(assets - beta[..., None] * factor, axis=-1)
        # The fitted intercept forces the final cumulative residual to zero.
        # Estimate the equilibrium of that path with X[n+1] = a + b X[n] + noise.
        x, z = path[..., :-1], path[..., 1:]
        mx, mz = x.mean(axis=-1), z.mean(axis=-1)
        dx, dz = x - mx[..., None], z - mz[..., None]
        b = _divide((dx * dz).sum(axis=-1), (dx**2).sum(axis=-1))
        innovation = dz - b[..., None] * dx
        sigma = innovation.std(axis=-1, ddof=1)
        valid = (variance > 1e-14) & (b > 0) & (b < np.exp(-1/30)) & (sigma > 1e-10)
        equilibrium = _divide(mz - b * mx, 1 - b)
        count = valid.sum(axis=1, keepdims=True)
        center = _divide(np.where(valid, equilibrium, 0).sum(axis=1, keepdims=True), count)
        # Center only when there is a cross-section to compare.
        equilibrium -= np.where(count > 1, center, 0)
        score = -equilibrium * _divide(np.sqrt(np.maximum(1 - b*b, 0)), sigma)
        scores[rows] = np.where(valid, score, np.nan)
        betas[rows] = beta
    return scores, betas


def _stat_arb(ret, market, window, use_spy):
    scores, beta = _residual_scores(ret, market, window)
    # A missing fit cancels an open position. Holding thresholds depend only
    # on yesterday's decision and today's score, never on a future crossing.
    decisions = np.zeros_like(scores)
    previous = np.zeros(ret.shape[1])
    for i, s in enumerate(scores):
        long = (s < -1.25) | ((previous > 0) & (s < -.50))
        short = (s > 1.25) | ((previous < 0) & (s > .75))
        previous = long.astype(float) - short
        decisions[i] = previous
    bets = decisions / ret.shape[1]
    hedge = -(bets * beta).sum(axis=1, keepdims=True)
    # Hedge the fitted benchmark exposure with SPY or the same equal-weight
    # ETF basket used above. Net overlapping holdings before the gross cap.
    portfolio = np.hstack((bets, hedge)) if use_spy else bets + hedge / ret.shape[1]
    return portfolio / np.maximum(1., np.abs(portfolio).sum(axis=1, keepdims=True))


def weights(kind, close, *, variant=0):
    """Return target weights at each close. Execution must be later than that close.

    All ETF columns are adjusted closes, ^VIX is the unscaled index level.
    A supplied SPY is a benchmark for BAB and a tradable hedge for stat_arb.
    TSMOM trades the ETF universe excluding a separate SPY benchmark, or
    SPY alone if no other equity is supplied. VRP only allocates to SPY.
    """
    if not isinstance(kind, str) or kind not in PAPERS:
        raise ValueError("Unsupported paper")
    if not isinstance(variant, Integral) or isinstance(variant, bool) or variant not in (-1, 0, 1):
        raise ValueError("variant must be one of -1, 0, 1")
    window = PAPERS[kind]["windows"][int(variant)+1]
    prices = _validate(close)
    spy = close.columns.get_loc("SPY") if "SPY" in close else None
    names = [i for i, ticker in enumerate(close.columns) if ticker not in ("SPY", "^VIX")]
    if kind == "vrp":
        if spy is None or "^VIX" not in close:
            raise ValueError("VRP requires both SPY and ^VIX on the same sessions")
    elif kind == "tsmom" and spy is not None and not names:
        names = [spy]
    elif len(names) < (2 if kind == "bab" or (kind == "stat_arb" and spy is None) else 1):
        raise ValueError("Insufficient distinct tradable ETFs for this strategy")
    result = np.zeros(prices.shape, dtype=np.float64)
    if len(prices) > window:
        with np.errstate(over="raise", invalid="raise", divide="raise"):
            if kind == "vrp":
                # This is lagged realized variance, never the future payoff.
                log_ret = np.diff(np.log(prices[:, spy]))
                realized = 252 * sliding_window_view(log_ret**2, window).mean(axis=1)
                implied = (prices[window:, close.columns.get_loc("^VIX")] / 100)**2
                # Avoid using the retrospectively reconstructed SPX VIX series
                # before the 2003 methodology transition.
                result[window:, spy] = (implied > realized) & (close.index.year[window:] >= 2004)
            else:
                assets = np.ascontiguousarray(prices[:, names])
                ret = assets[1:] / assets[:-1] - 1
                if kind == "tsmom":
                    result[window:, names] = _tsmom(assets, ret, window)
                else:
                    market = ret.mean(axis=1) if spy is None else prices[1:, spy] / prices[:-1, spy] - 1
                    if kind == "bab":
                        result[window:, names] = _bab(ret, market, window)
                    else:
                        columns = names if spy is None else [*names, spy]
                        result[window:, columns] = _stat_arb(ret, market, window, spy is not None)
    if not np.isfinite(result).all() or (np.abs(result).sum(axis=1) > 1+1e-10).any():
        raise ValueError("Invalid portfolio exposure")
    return pd.DataFrame(result, index=close.index, columns=close.columns)
