"""Offline risk estimates from one archived window of sector ETF total returns.

The caller ends the window at the chosen signal close. Both hypothetical
baskets have equal weights each day. No prices, sessions or credentials are
requested from an external service.
"""
import argparse
from datetime import date
from importlib.metadata import version
import json
import math
from pathlib import Path
import sys


SECTORS = ("XLB", "XLC", "XLE", "XLF", "XLI", "XLK", "XLP", "XLRE", "XLU", "XLV", "XLY")


def _offline(event, args):
    if event in ("socket.connect", "socket.getaddrinfo", "socket.gethostbyname",
                 "socket.gethostbyaddr", "socket.sendto", "socket.sendmsg"):
        raise PermissionError("Network access is disabled in Winter's GS Quant worker.")


def _panel(payload):
    import pandas as pd

    if not isinstance(payload, dict):
        raise ValueError("Expected a sector return window.")
    dates = payload.get("dates")
    if not isinstance(dates, list) or len(dates) not in (20, 60):
        raise ValueError("Expected 20 or 60 session dates.")
    if any(not isinstance(d, str) or date.fromisoformat(d).isoformat() != d for d in dates):
        raise ValueError("Dates must use YYYY-MM-DD.")
    if sorted(set(dates)) != dates:
        raise ValueError("Session dates must be strictly increasing.")
    returns, selected = payload.get("returns"), payload.get("selected")
    if not isinstance(returns, dict) or set(returns) != set(SECTORS):
        raise ValueError("Expected all 11 sector ETFs.")
    if (not isinstance(selected, list) or not selected
            or any(s not in SECTORS for s in selected) or len(set(selected)) != len(selected)):
        raise ValueError("Select distinct ETFs from the sector universe.")
    for symbol, values in returns.items():
        if not isinstance(values, list) or len(values) != len(dates):
            raise ValueError(f"{symbol} must have one return per date.")
        if any(type(x) not in (float, int) or not math.isfinite(x) or x < -1 for x in values):
            raise ValueError(f"{symbol} requires finite fractional total returns of at least -1.")
    return pd.DataFrame(returns, columns=SECTORS, index=pd.DatetimeIndex(dates), dtype=float), selected


def _vol_pct(series):
    from gs_quant.timeseries.econometrics import volatility

    # Ratios of successive prices and offsetting positions can leave small
    # roundoff errors even where the underlying return is constant.
    if series.max() - series.min() <= 1e-14:
        return 0.0
    result = float(volatility(series, returns_type=None, annualization_factor=252).iloc[-1])
    if not math.isfinite(result) or result <= 0:
        raise ValueError("Invalid sample volatility.")
    return result


def run(payload):
    from gs_quant.timeseries.econometrics import SeriesType, correlation

    panel, selected = _panel(payload)
    basket = panel[selected]
    # Center before taking products for stability on nearly constant windows.
    # Translation preserves sample volatility and Pearson correlation.
    centered = basket - basket.mean()
    portfolio = centered.mean(axis=1)
    basket_vol = _vol_pct(portfolio)
    size = len(selected)
    assets, pairs = [], []
    matrix = [[None] * size for _ in selected]
    for i, symbol in enumerate(selected):
        series = centered[symbol]
        asset_vol = _vol_pct(series)
        share = None
        if basket_vol:
            # 100 * w_i * Cov(r_i, r_p) / Var(r_p). The N-1 factors cancel.
            share = float(100 / size * series.dot(portfolio) / portfolio.dot(portfolio)) if asset_vol else 0.0
        assets.append({"symbol": symbol, "vol_pct": asset_vol, "risk_share_pct": share})
        if not asset_vol:
            continue
        matrix[i][i] = 1.0
        for j in range(i):
            if matrix[j][j] is None:
                continue
            value = float(correlation(series, centered[selected[j]], type_=SeriesType.RETURNS).iloc[-1])
            if not math.isfinite(value) or abs(value) > 1 + 1e-10:
                raise ValueError("Invalid pair correlation.")
            value = min(1.0, max(-1.0, value))
            matrix[i][j] = matrix[j][i] = value
            pairs.append(value)
    return {
        "version": version("gs-quant"),
        "vol_pct": basket_vol,
        "universe_vol_pct": _vol_pct((panel - panel.mean()).mean(axis=1)),
        "mean_corr": math.fsum(pairs) / len(pairs) if pairs else None,
        "all_down_days": int((basket < 0).all(axis=1).sum()),
        "assets": assets,
        "correlations": matrix,
    }


if __name__ == "__main__":
    # Install only in the isolated command, before importing the analytics SDK.
    sys.addaudithook(_offline)
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    report = run(json.loads(args.input.read_text(encoding="utf-8")))
    args.output.write_text(json.dumps(report, allow_nan=False), encoding="utf-8")
