"""Fixed, historical-only comparisons of Winter's two candidates and an equal-weight hold.

Public read API: history(), load(id). Writes are explicit and separated from generation.
Only public market data and research evidence are used. There is no account or order API.
"""
from __future__ import annotations

from contextlib import closing
from datetime import date
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import sqlite3
import zlib

from . import a1


VERSION = "winter-sector-comparison-v1"
SYMBOLS = tuple(sorted(a1.SECTORS))
FACTORS = {"high52w": ("academic_high52w", "strongest"), "momentum20": ("qlib158_roc20", "weakest")}
PERIODS = (
    ("2020-01-01", "2026-11-13", "全期 / Full period"),
    ("2020-01-01", "2021-12-31", "2020–2021"),
    ("2022-01-01", "2023-12-31", "2022–2023"),
    ("2024-01-01", "2025-12-31", "2024–2025"),
    ("2026-01-01", "2026-11-13", "2026 年初至截止日 / 2026 YTD"),
    ("2026-10-19", "2026-11-13", "原有短期研究 / Original short window"),
)


def _date(s):
    if not isinstance(s, str) or date.fromisoformat(s).isoformat() != s:
        raise ValueError("Expected ISO date")
    return s


def _calendar(bars, source):
    if set(bars) != set(SYMBOLS):
        raise ValueError("Expected exactly the 11 US sector ETFs")
    if (not source.get("label") or
            not re.fullmatch(r"[0-9a-f]{64}", str(source.get("sha256", "")))):
        raise ValueError("Missing verified source identity")
    days = sorted(bars[SYMBOLS[0]])
    if not days or [days[0], days[-1]] != [source["start"], source["end"]]:
        raise ValueError("Source coverage mismatch")
    for d in days:
        if date.fromisoformat(_date(d)).weekday() >= 5:
            raise ValueError("Weekend bar in sector archive")
    for s in SYMBOLS:
        if sorted(bars[s]) != days:
            raise ValueError("Incomplete common ETF calendar")
        for d, r in bars[s].items():
            if r.get("date", d) != d or any(type(r.get(k)) not in (int, float) or
                    not math.isfinite(r[k]) or (r[k] <= 0 if k in ("open","close") else r[k] < 0)
                    for k in ("open","close","volume","dividend")):
                raise ValueError(f"Invalid daily bar: {s} {d}")
    return days


def _window(days, start, end):
    if not days[0] <= _date(start) <= _date(end) <= days[-1]:
        raise ValueError("Requested research dates outside verified source coverage")
    # Identify the first eligible weekly open even if the source lacks warm-up for it.
    # A short archive may not silently replace the beginning of a requested window.
    weekly = [(i, days[i], days[i+1]) for i in range(len(days)-1)
              if start <= days[i+1] <= end and
              date.fromisoformat(days[i]).isocalendar()[:2] != date.fromisoformat(days[i+1]).isocalendar()[:2]]
    if not weekly or weekly[0][0] < 251 or start <= days[0]:
        raise ValueError("Insufficient 252-session warm-up or no eligible weekly opening")
    trading = [d for d in days if weekly[0][2] <= d <= end]
    return weekly, trading


def _score(bars, days, signal_dates):
    # Run the same verified Alpha Zoo source as the saved strategy. The worker truncates
    # its price panel at each signal close before evaluating the factor.
    import pandas as pd
    from . import vibe_factors
    panel = {"close": pd.DataFrame({s: [bars[s][d]["close"] for d in days] for s in SYMBOLS},
                                   index=pd.to_datetime(days))}
    by_factor = {}
    for key, (factor_id, direction) in FACTORS.items():
        scores = vibe_factors.compute(factor_id, panel, signal_dates=signal_dates)
        if (scores.index.strftime("%Y-%m-%d").tolist() != signal_dates or list(scores.columns) != list(SYMBOLS)):
            raise ValueError("Alpha Zoo returned a different date or symbol grid")
        by_date = {}
        for d, row in zip(signal_dates, scores.itertuples(index=False, name=None), strict=True):
            if not all(math.isfinite(v) for v in row):
                raise ValueError(f"No complete factor ranking for {factor_id} on {d}")
            pairs = sorted(zip(SYMBOLS,row), key=lambda x: (-x[1] if direction == "strongest" else x[1], x[0]))
            by_date[d] = [{"symbol": s, "score": v} for s,v in pairs]
        by_factor[key] = by_date
    return by_factor


def build_many(bars, source, periods=PERIODS):
    """Yield one complete research report per pre-specified period without persisting it.

    Caller supplies daily bars and a manifest verified by sector_history_archive.load_verified().
    Input periods are (requested_start, requested_end, display label) triples.
    """
    from .qlib_worker_io import run_worker
    days = _calendar(bars,source)
    plan = [(start,end,label,*_window(days,start,end)) for start,end,label in periods]
    signals = sorted({d for _,_,_,weekly,_ in plan for _,d,_ in weekly})
    if not signals:
        raise ValueError("No comparison periods provided")
    ranks = _score(bars,days,signals)
    for start,end,label,weekly,trading in plan:
        decisions = {name: [{"signal_date": signal, "trade_date": trade, "ranking": ranks[name][signal],
                             "selected": [i["symbol"] for i in ranks[name][signal][:3]]}
                            for _,signal,trade in weekly] for name in FACTORS}
        # The worker uses the shared Qlib adapter's 20-session calendar to independently
        # verify every execution date; only the final 20+ warm-up rows are needed there.
        worker_days = days[weekly[0][0]-20:days.index(trading[-1])+1]
        job = dict(bars={s:{d:bars[s][d] for d in worker_days} for s in SYMBOLS},
                   decisions=decisions, start=trading[0], end=trading[-1])
        result = run_worker(Path(__file__).with_name("strategy_comparison_worker.py"), job, isolated=True)
        from .vibe_factor_worker import SOURCE_TREE_SHA256, VERSION as VIBE_VERSION
        protocol = dict(policy_version=VERSION, initial_cash=100000.0, currency="USD",
                        universe=list(SYMBOLS), top_k=3, rebalance="weekly", high52w_sessions=252,
                        momentum_sessions=20, vibe_version=VIBE_VERSION, factor_tree_sha256=SOURCE_TREE_SHA256,
                        qlib_version=result["qlib_version"], factor_ids={k:v[0] for k,v in FACTORS.items()},
                        directions={k:v[1] for k,v in FACTORS.items()}, tie_break="ticker ascending",
                        execution="next session opening price after previous exchange week's last close",
                        dividends="prior-close holdings receive ex-date dividend income; not reinvested",
                        terminal="mark remaining holdings at closing price; no forced sale",
                        initial_allocation="equal-weight fractional shares; separately funded per strategy, cost and period",
                        source_units="shares in the snapshot split-adjusted unit basis")
        yield dict(schema_version=1, research_only=True, label=label, requested_start=start, requested_end=end,
                   start=trading[0], end=trading[-1], sessions=len(trading), source=source, protocol=protocol,
                   warmup_start=days[weekly[0][0]-251], first_signal=weekly[0][1],
                   rankings=decisions, scenarios=result["scenarios"])


def build(bars, source, requested_start, requested_end, label):
    return next(build_many(bars,source,[(requested_start,requested_end,label)]))


def _db():
    return a1.PRIVATE / "sector_strategy_comparisons.sqlite3"


def _encoded(report):
    return json.dumps(report, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",",":")).encode()


def _summary(r):
    return {k:r[k] for k in ("id","label","start","end","sessions","requested_start","requested_end")}


def store(report):
    """Archive an immutable, compressed historical report in the research-only database."""
    raw = {k:v for k,v in report.items() if k != "id"}
    if raw.get("schema_version") != 1 or raw.get("research_only") is not True or raw["protocol"]["policy_version"] != VERSION:
        raise ValueError("Unsupported historical evidence")
    encoded = _encoded(raw)
    key = "SC-" + sha256(encoded).hexdigest()
    if "id" in report and report["id"] != key:
        raise ValueError("Comparison digest mismatch")
    summary = _summary(dict(raw,id=key))
    with closing(sqlite3.connect(_db(),timeout=30)) as conn, conn:
        conn.execute("CREATE TABLE IF NOT EXISTS comparisons (id TEXT PRIMARY KEY, summary TEXT, evidence BLOB)")
        conn.execute("INSERT OR IGNORE INTO comparisons VALUES (?,?,?)",
                     (key,json.dumps(summary,ensure_ascii=False),zlib.compress(encoded,level=4)))
    return dict(raw,id=key)


def history():
    path = _db()
    if not path.is_file():
        return []
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as conn:
        rows=[json.loads(row[0]) for row in conn.execute("SELECT summary FROM comparisons ORDER BY rowid DESC")]
    return sorted(rows, key=lambda r:-r["sessions"])


def load(key):
    path = _db()
    if not path.is_file():
        raise ValueError("No historical strategy comparison is installed")
    with closing(sqlite3.connect(path.as_uri()+"?mode=ro",uri=True)) as conn:
        row=conn.execute("SELECT summary,evidence FROM comparisons WHERE id=?",(key,)).fetchone()
    if row is None:
        raise ValueError("Unknown historical comparison")
    try:
        evidence=zlib.decompress(row[1])
    except zlib.error as exc:
        raise ValueError("Historical comparison archive is damaged") from exc
    if "SC-"+sha256(evidence).hexdigest() != key:
        raise ValueError("Historical comparison content mismatch")
    report=dict(json.loads(evidence),id=key)
    if _summary(report)!=json.loads(row[0]):
        raise ValueError("Historical comparison summary mismatch")
    return report


if __name__ == "__main__":
    from .sector_history_archive import load_verified
    bars, source = load_verified()
    for report in build_many(bars, source):
        result = store(report)
        print(result["id"], result["start"], result["end"], result["sessions"], flush=True)
