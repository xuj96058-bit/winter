"""Ex-post evidence for a saved Winter Qlib sector selection. No model, broker or orders."""
import hashlib
import json
import math
import os
from pathlib import Path
from statistics import mean
import subprocess
from tempfile import TemporaryDirectory

from . import a1, gs_quant_risk, qlib_ranking, vibe_ranking_worker as core


def worker_python():
    return a1.ENGINE / ".venv-vibe" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def _compute(request):
    python = worker_python()
    if not python.is_file():
        raise RuntimeError("請先安裝 Winter 的獨立 Vibe-Trading 環境。 / "
                           "Install Winter's separate Vibe-Trading environment first.")
    script = Path(__file__).resolve().with_name("vibe_ranking_worker.py")
    # Only numeric panels cross the process boundary. Never inherit app keys or profiles.
    env = {k: v for k, v in os.environ.items() if k.upper() in {"SYSTEMROOT", "WINDIR", "TEMP", "TMP"}}
    try:
        with TemporaryDirectory(prefix="winter-vibe-") as temp:
            env.update(HOME=temp, USERPROFILE=temp, OPENBLAS_NUM_THREADS="1")
            process = subprocess.run([str(python), "-I", "-B", "-X", "utf8", str(script)],
                                     input=request, encoding="utf-8", capture_output=True, check=True,
                                     env=env, cwd=temp, timeout=90,
                                     creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            return json.loads(process.stdout)
    except (ValueError, OSError, subprocess.SubprocessError) as exc:
        raise RuntimeError("排名檢驗未完成。請檢查 Vibe-Trading 0.1.20 和 pandas 安裝。 / "
                           "Ranking test failed. Check Vibe-Trading 0.1.20 and pandas.") from exc


def _periods(prepared, rule, raw_field="price_momentum"):
    decisions, days = prepared["decisions"], prepared["days"]
    indexes = {day: i for i, day in enumerate(days)}
    sign = -1 if rule["rank_direction"] == "weakest" else 1
    # The final rebalance has no following execution open in this archive window.
    for decision, following in zip(decisions, decisions[1:]):
        start, end = decision["trade_date"], following["trade_date"]
        ex_dates = days[indexes[start] + 1:indexes[end] + 1]
        selected = decision["selected"]
        details = {}
        for item in decision["ranking"]:
            symbol = item["symbol"]
            bars = prepared["data"][symbol]
            entry, exit_price = bars[start]["open"], bars[end]["open"]
            if not all(math.isfinite(x) and x > 0 for x in (entry, exit_price)):
                raise ValueError("開盤價格無效。 / Invalid opening price.")
            # As in Qlib, ex-date cash belongs to the previous close's holders.
            dividends = math.fsum(bars[d]["dividend"] for d in ex_dates)
            details[symbol] = dict(score=sign * item["score"],
                                   entry=entry, exit=exit_price, dividend=dividends,
                                   forward_return=(exit_price + dividends) / entry - 1)
            details[symbol][raw_field] = item["score"]
        picked = mean(details[s]["forward_return"] for s in selected)
        rest = [v["forward_return"] for s, v in details.items() if s not in selected]
        others = mean(rest) if rest else None
        yield dict(signal=decision["signal_date"], start=start, end=end, selected=selected,
                   selected_return=picked, other_return=others, spread=picked - others if rest else None,
                   assets=details)


def analyze(result, row=None):
    """Verify original source hashes and dates, then test the direction of the saved rule."""
    prepared = gs_quant_risk.prepare(result, row)
    saved = result if row is None else row
    rule = qlib_ranking.normalize_strategy(saved.get("strategy"))
    return _analyze(prepared, result, saved, rule, "price_momentum")


def analyze_factor(report):
    from .vibe_review import prepared_book
    rule = dict(report["strategy"], rank_direction=report["direction"])
    rule.pop("lookback_sessions")
    rule["factor_id"] = report["factor_id"]
    result = {"id": report["id"], "history_sources": report["source_details"]}
    saved = {"start": report["start"], "end": report["end"], "name": report["scenario"]}
    return _analyze(prepared_book(report), result, saved, rule, "raw_factor")


def _analyze(prepared, result, saved, rule, raw_field):
    periods = list(_periods(prepared, rule, raw_field))
    if not periods:
        raise ValueError("需要至少兩次調倉才能計算一個完整持有期。 / "
                         "At least two rebalances are needed for one complete holding period.")
    panels = {r["signal"]: {
        "scores": {s: a["score"] for s, a in r["assets"].items()},
        "returns": {s: a["forward_return"] for s, a in r["assets"].items()}
    } for r in periods}
    payload = json.dumps(panels, sort_keys=True, allow_nan=False)
    response = _compute(payload)
    valid = {day for day, panel in panels.items()
             if len(set(panel["scores"].values())) > 1 and len(set(panel["returns"].values())) > 1}
    ic = response["ic"]
    if (response["version"] != core.VERSION or response["core_sha256"] != core.CORE_SHA256
            or set(ic) != valid or any(not math.isfinite(x) or abs(x) > 1 + 1e-12 for x in ic.values())):
        raise ValueError("排名分析的日期或數值無效。 / Invalid ranking output or dates.")
    for r in periods:
        r["ic"] = ic.get(r["signal"])
    spreads = [r["spread"] for r in periods if r["spread"] is not None]
    return dict(version=response["version"], core_sha256=response["core_sha256"],
                input_sha256=hashlib.sha256(payload.encode()).hexdigest(),
                comparison_id=result.get("id"), scenario=saved.get("name"),
                source_sha256={s["symbol"]: s["sha256"] for s in result["history_sources"]},
                start=saved["start"], end=saved["end"], rule=rule, periods=periods,
                excluded_signal=prepared["decisions"][-1]["signal_date"],
                ic_count=len(ic), ic_mean=mean(ic.values()) if ic else None,
                ic_positive=sum(x > 1e-12 for x in ic.values()),
                wins=sum(x > 1e-12 for x in spreads) if spreads else None,
                mean_spread=mean(spreads) if spreads else None)
