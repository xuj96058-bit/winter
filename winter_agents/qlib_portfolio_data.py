"""Prepare a common, split-safe session calendar for Winter's sector portfolios."""
from datetime import date
import math
import os
from pathlib import Path

from . import a1, a3


def load_portfolio_data(as_of):
    """Return archived daily bars and their original source metadata through as_of."""
    cutoff = date.fromisoformat(as_of).isoformat()
    bars, sources = {}, []
    for symbol in (*sorted(a1.SECTORS), "SPY"):
        history, source = a3._history(symbol, cutoff, extra_fields=("volume",))
        if not history:
            raise ValueError(f"{symbol} 在截止日 {cutoff} 前缺少可用日線。")
        bars[symbol] = history
        sources.append(source)

    start = max(min(history) for history in bars.values())
    end = min(max(history) for history in bars.values())
    if start > end:
        raise ValueError("板塊 ETF 和 SPY 沒有共同的行情區間。")
    calendar = sorted(day for day in bars["SPY"] if start <= day <= end)
    for symbol, history in bars.items():
        if sorted(day for day in history if start <= day <= end) != calendar:
            raise ValueError(f"{symbol} 與 SPY 的交易日在共同區間內不一致。")
        series = [history[day] for day in calendar]
        if any(not math.isfinite(row["dividend"]) or row["dividend"] < 0 for row in series):
            raise ValueError(f"{symbol} 的股息資料無效。")
        bars[symbol] = series
    return bars, sources


def worker_python():
    """Resolve the dedicated Qlib interpreter without changing Winter's environment."""
    configured = os.environ.get("WINTER_QLIB_PYTHON")
    if configured:
        executable = Path(configured).expanduser()
    else:
        name = Path("Scripts/python.exe") if os.name == "nt" else Path("bin/python")
        executable = a1.ENGINE / ".venv-qlib" / name
    if not executable.is_file():
        raise RuntimeError("找不到 Qlib Python 環境，請安裝 engine/.venv-qlib 或設定 WINTER_QLIB_PYTHON。")
    return executable.resolve()
