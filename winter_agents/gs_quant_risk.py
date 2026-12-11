"""Read-only, signal-close analytics for saved Qlib sector portfolios."""
from functools import lru_cache
import json
import os
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory

from . import a1, portfolio_draft, qlib_portfolio_data, qlib_ranking


_MISMATCH = ("封存行情或排名與原回測不符。請用原行情，或重新回測後再查看。 / "
             "Archive or rankings differ from the backtest. Restore the original bars or run a new comparison.")


def _fingerprints(sources):
    expected = set(a1.SECTORS) | {"SPY"}
    digests = {s["symbol"]: s["sha256"] for s in sources}
    if digests.keys() != expected or len(sources) != len(expected) or not all(digests.values()):
        raise ValueError(_MISMATCH)
    return digests


def prepare(result, row=None):
    """Bind either a comparison row or a classic chat artifact to its original archive."""
    try:
        if result["strategy_version"] not in (portfolio_draft.METHOD, qlib_ranking.VERSION):
            raise ValueError(_MISMATCH)
        if row is not None and row not in result["scenarios"]:
            raise ValueError(_MISMATCH)
        saved = result if row is None else row
        bars, sources = qlib_portfolio_data.load_portfolio_data(result["as_of"])
        if _fingerprints(sources) != _fingerprints(result["history_sources"]):
            raise ValueError(_MISMATCH)
        symbols = sorted(a1.SECTORS)
        days = [bar["date"] for bar in bars["SPY"] if bar["date"] <= saved["end"]]
        data = {s: {b["date"]: b for b in bars[s] if b["date"] <= saved["end"]} for s in symbols}
        rule = qlib_ranking.normalize_strategy(saved.get("strategy"))
        decisions = qlib_ranking.rank(data, days, saved["start"], rule, symbols)
        if (not decisions or decisions[0]["trade_date"] != saved["start"] or days[-1] != saved["end"]
                or len(days) - days.index(saved["start"]) != saved["sessions"]):
            raise ValueError(_MISMATCH)
        if row is None:
            if decisions != result["rankings"]:
                raise ValueError(_MISMATCH)
        elif len(decisions) != row["decisions"]:
            raise ValueError(_MISMATCH)
        return dict(decisions=decisions, symbols=symbols, days=days, data=data)
    except (KeyError, TypeError, IndexError, OSError) as exc:
        raise ValueError(_MISMATCH) from exc


def worker_python():
    name = "Scripts/python.exe" if os.name == "nt" else "bin/python"
    path = Path(os.environ.get("WINTER_GSQUANT_PYTHON") or a1.ENGINE / ".venv-gsquant" / name)
    if not path.is_file():
        raise RuntimeError("找不到 gs-quant 環境。請依 engine/requirements-gsquant.txt 安裝。 / "
                           "Missing gs-quant environment. See engine/requirements-gsquant.txt.")
    return path.absolute()


@lru_cache(maxsize=128)
def _compute(python, payload):
    """Cache only identical input windows. No account, model or API credentials are passed."""
    env = {k: v for k, v in os.environ.items()
           if k.upper() in {"SYSTEMROOT", "WINDIR", "PATH", "TEMP", "TMP", "LANG", "LC_ALL"}}
    script = Path(__file__).resolve().with_name("gs_quant_worker.py")
    try:
        with TemporaryDirectory(prefix="winter-gs-") as folder:
            request, response = Path(folder) / "in.json", Path(folder) / "out.json"
            request.write_text(payload, encoding="utf-8")
            env.update(HOME=folder, USERPROFILE=folder, OPENBLAS_NUM_THREADS="1")
            subprocess.run([str(python), "-I", "-B", "-X", "utf8", str(script),
                            "--input", str(request), "--output", str(response)],
                           check=True, cwd=folder, env=env, capture_output=True, timeout=90,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return response.read_text(encoding="utf-8")
    except (OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("本機 gs-quant 分析未完成。請檢查獨立環境和行情。 / "
                           "Local gs-quant analysis failed. Check the worker environment and data.") from exc


def analyze(prepared, signal_date, window, *, add_symbol=None):
    """Send only past total returns. Selection remains Qlib's price-only ranking."""
    if type(window) is not int or window not in (20, 60):
        raise ValueError("請選 20 或 60 個交易日。 / Choose 20 or 60 sessions.")
    decision = next((d for d in prepared["decisions"] if d["signal_date"] == signal_date), None)
    if decision is None:
        raise ValueError("請選回測內的排名日。 / Choose a signal date in this backtest.")
    selected = list(decision["selected"])
    if add_symbol is not None:
        if add_symbol not in prepared["symbols"] or add_symbol in selected:
            raise ValueError("請選一隻未入選的板塊 ETF。 / Choose an unselected sector ETF.")
        selected.append(add_symbol)
    idx = prepared["days"].index(signal_date)
    if idx < window:
        raise ValueError(f"截至 {signal_date} 只有 {idx} 個交易日的回報，未滿 {window} 日。"
                         "請選較後的排名日或較短的視窗。 / "
                         f"Only {idx} returns through {signal_date}. Choose a later date or a shorter window.")
    dates = prepared["days"][idx-window:idx+1]
    returns = {}
    for symbol in prepared["symbols"]:
        history = prepared["data"][symbol]
        returns[symbol] = [(history[b]["close"] + history[b]["dividend"]) / history[a]["close"] - 1
                           for a, b in zip(dates, dates[1:])]
    request = dict(dates=dates[1:], returns=returns, selected=selected)
    measures = json.loads(_compute(worker_python(), json.dumps(request, allow_nan=False)))
    return dict(measures, start=dates[1], signal_date=signal_date, trade_date=decision["trade_date"],
                window=window, selected=selected)
