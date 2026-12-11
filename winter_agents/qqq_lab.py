"""Research-only test of a strength filter on frozen QQQ top-three rankings.

Returns on inactive days are exactly zero. On active days the original
each-side proportional costs and fractional-share fills scale with NAV.
Drawdowns here use closing NAV only. There is no order, risk or approval API.
"""
from datetime import date
import hashlib
import json
import math
from pathlib import Path
import re
import subprocess
import tempfile

THRESHOLDS = (0.0, 0.80, 0.85, 0.90)
WORKER = Path(__file__).with_name("qqq_lab_worker.py")


def _bytes(value):
    return json.dumps(value, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()


def _hash(value):
    return hashlib.sha256(_bytes(value)).hexdigest()


def _seal(value):
    return dict(value, sha256=_hash(value))


def _require(condition, message):
    if not condition:
        raise ValueError(message)


def _equal(a, b):
    _require(math.isclose(a, b, rel_tol=1e-9, abs_tol=1e-10),
             "Replay and archived evidence disagree")


def _day(value):
    _require(date.fromisoformat(value).isoformat() == value, "Expected canonical dates")
    return value


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _checked(rows):
    _require(0 < len(rows) <= 5000, "No sessions or too many sessions")
    previous = ""
    output = []
    for row in rows:
        day, signal = _day(row["date"]), _day(row["signal_date"])
        _require(previous <= signal < day, "Signals must precede their trades on an ordered calendar")
        previous = day
        symbols, scores = list(row["symbols"]), list(row["scores"])
        _require(len(symbols) == len(set(symbols)) == len(scores) == 3 and
                 all(re.fullmatch("[A-Z][A-Z0-9.-]{0,9}", s) for s in symbols),
                 "Expected three distinct tickers")
        _require(all(_number(s) and 0 <= s <= 1 for s in scores) and
                 scores == sorted(scores, reverse=True), "Invalid top-three rank scores")
        _require(("zero" in row) == ("zero" in rows[0]), "Inconsistent zero-cost evidence")
        costs = {k:row[k] for k in ("base", "double", "zero") if k != "zero" or k in row}
        _require(all(_number(r) and r > -1 for r in costs.values()) and
                 costs["double"] <= costs["base"] <= costs.get("zero", math.inf),
                 "Invalid net fractional returns")
        output.append(dict(date=day, signal_date=signal, symbols=symbols, scores=scores, **costs))
    return output


def from_six_month(signals, results):
    """Verify the flat-day blend ledger; never insert missing prices or estimated returns."""
    ranking = {r["trade_date"]: r for r in signals["ranking"]}
    window = results["windows"][0]
    _require(len(ranking) == len(signals["ranking"]) == 127 and
             window["omitted_dates"] == ["2026-06-17"], "Unexpected archived calendar")
    days = sorted(set(ranking) - set(window["omitted_dates"]))
    rows = []
    for d in days:
        r = ranking[d]
        top = r["ranking"][:3]
        rows.append(dict(date=d, signal_date=r["signal_date"],
                         symbols=[x["symbol"] for x in top], scores=[x["score"] for x in top]))
    for level, cost in (("base", .0005), ("double", .001)):
        book = window["scenarios"][level]["books"]["blend"]
        _require([n["date"] for n in book["nav"]] == days, "Trade and NAV calendars differ")
        fills = {(f["date"], f["symbol"], f["side"]):f for f in book["fills"]}
        _require(len(fills) == len(book["fills"]) == 6 * len(rows), "Missing or duplicate fills")
        previous = 100000.0
        for row, nav in zip(rows, book["nav"]):
            _require(not nav["holdings"] and nav["nav"] > 0, "Replay requires daily liquidation")
            ratios = []
            for symbol in row["symbols"]:
                buy, sell = [fills[row["date"],symbol,side] for side in ("buy","sell")]
                _require(buy["signal_date"] == sell["signal_date"] == row["signal_date"] and
                         buy["time"] == "10:00" and sell["time"] in ("12:55", "15:55") and
                         buy["reference_price"] > 0 and sell["reference_price"] > 0,
                         "Signal, timing or price of archived trade is invalid")
                _equal(buy["shares"], sell["shares"])
                ratios.append(sell["reference_price"] / buy["reference_price"])
            gross = math.fsum(ratios) / 3
            _equal(row.get("zero", gross - 1), gross - 1)
            row["zero"] = gross - 1
            row[level] = nav["nav"] / previous - 1
            _equal(1 + row[level], gross * ((1 - cost) / (1 + cost)) ** 2)
            previous = nav["nav"]
        _equal(100 * (math.prod(1 + x["zero"] for x in rows) - 1), book["gross_pct"])
    return _checked(rows)


def _decisions(rows, threshold):
    return [dict(r, threshold=threshold, mean_score=math.fsum(r["scores"]) / 3,
                 trade=math.fsum(r["scores"]) / 3 >= threshold) for r in rows]


def _summary(rows):
    trades = [x for x in rows if x["trade"]]
    result = dict(sessions=len(rows), traded=len(trades), skipped=len(rows) - len(trades))
    for cost in ("base", "double", "zero"):
        if cost not in rows[0]:
            continue
        nav = peak = 100000.0
        dd = 0.
        for row in trades:
            nav *= 1 + row[cost]
            peak = max(peak, nav)
            dd = max(dd, 1 - nav / peak)
        result[cost] = dict(return_pct=100*(nav/100000-1), ending_nav=nav, eod_max_drawdown_pct=100*dd,
                            mean_trade_day_pct=100*math.fsum(r[cost] for r in trades)/len(trades)
                            if trades else None)
    return result


def _compare(rows):
    return dict(filtered=_summary(rows), always=_summary(_decisions(rows, 0)),
                cash=_summary(_decisions(rows, 2)))


def _train(rows):
    options = []
    for threshold in THRESHOLDS:
        summary = _summary(_decisions(rows, threshold))
        options.append(dict(threshold=threshold, return_pct=summary["base"]["return_pct"],
                            traded=summary["traded"]))
    best = max(options, key=lambda x:x["return_pct"])
    return dict(train_start=rows[0]["date"], train_end=rows[-1]["date"],
                threshold=best["threshold"], training=options)


def _native(payload):
    from . import vibe_bridge
    env = vibe_bridge.environment()
    with tempfile.TemporaryDirectory(dir=env["TEMP"]) as scratch:
        env.update(HOME=scratch, USERPROFILE=scratch, VIBE_TRADING_HOME=scratch)
        process = subprocess.run([str(vibe_bridge.PY), "-I", "-B", "-X", "utf8", str(WORKER)],
            cwd=scratch, env=env, input=_bytes(payload), capture_output=True,
            timeout=120, creationflags=vibe_bridge.FLAGS)
        if process.returncode:
            raise RuntimeError("Vibe Research Lab replay failed: " +
                               process.stderr.decode("utf-8", errors="replace")[-900:])
        return json.loads(process.stdout)


def _run(rows, draft_id, *, earlier, train_sessions=42):
    rows = _checked(rows)
    _require(isinstance(draft_id, str) and 0 < len(draft_id) < 120, "Invalid strategy identity")
    start, end = rows[0]["date"], rows[-1]["date"]
    if earlier:
        _require(type(train_sessions) is int and 21 <= train_sessions <= len(rows)-2 and end < "2026-06-03",
                 "Need at least 21 verified training sessions and two later verified evaluation sessions")
    else:
        _require(len(rows) == 126 and start == "2026-06-03" and end == "2026-12-02" and
                 all(r["date"] != "2026-06-17" for r in rows), "Expected the verified 126 sessions")
    test_bars, count = (len(rows)-train_sessions, 1) if earlier else (21, 4)
    payload = dict(rows=rows, thresholds=list(THRESHOLDS), draft_id=draft_id,
                   test_bars=test_bars, fold_count=count)
    if earlier:
        payload["train_sessions"] = train_sessions
    native = _native(payload)
    _require(native["input_manifest_sha256"] == _hash(payload) and
             native["strategy_sha256"] == hashlib.sha256(WORKER.read_bytes()).hexdigest() and
             len(native["folds"]) == count and native["oos_bars"] == len(rows)-train_sessions and
             native["unused_validation_bars"] == 0, "Unexpected native study evidence")
    folds, decisions = [], []
    for i, fold in enumerate(native["folds"]):
        split = train_sessions + i*test_bars
        selected = _train(rows[:split])
        test = _decisions(rows[split:split+test_bars], selected["threshold"])
        _require(selected["threshold"] == fold["parameters"]["threshold"] and
                 [fold[k][:10] for k in ("training_start","training_end","test_start","test_end")] ==
                 [start, selected["train_end"], test[0]["date"], test[-1]["date"]],
                 "Fold selection or test windows differ")
        for a,b in zip(selected["training"],fold["training"], strict=True):
            _equal(a["return_pct"]/100, b["score"])
            _equal(a["traded"], b["metrics"]["traded"])
        comparison = _compare(test)
        _equal(comparison["filtered"]["base"]["return_pct"]/100, fold["test"]["metrics"]["total_return"])
        folds.append(dict(**selected, test_start=test[0]["date"], test_end=test[-1]["date"],
                          comparison=comparison))
        decisions.extend(test)
    comparison = _compare(decisions)
    _equal(comparison["filtered"]["base"]["return_pct"]/100, native["oos_total_return"])
    # No re-selection using the earlier historical test segment.
    lock = _train(rows[:train_sessions] if earlier else rows)
    return _seal(dict(kind="earlier_single_split" if earlier else "seen_expanding",
                      research_only=True, independent_oos=False, draft_id=draft_id,
                      start=start, end=end, sessions=len(rows), thresholds=list(THRESHOLDS),
                      score_rule="mean of prior-session top-three scores >= threshold",
                      objective="base compounded return; lower threshold wins ties",
                      folds=folds, comparison=comparison, decisions=decisions,
                      native=native, final_lock=lock))


def run(rows, draft_id):
    """Retrospective walk-forward on already seen data. No independent test implied."""
    return _run(rows, draft_id, earlier=False)


def run_earlier(rows, draft_id, train_sessions=42):
    """Fixed exchange-date split. Pass the count of verified sessions before that cut."""
    return _run(rows, draft_id, earlier=True, train_sessions=train_sessions)


def validate_segment(report, new_rows):
    """Score a disjoint segment only, with no tuning; provenance is caller verified."""
    _require(report["sha256"] == _hash({k:v for k,v in report.items() if k != "sha256"}),
             "Study or threshold changed after sealing")
    rows = _checked(new_rows)
    start, end = rows[0]["date"], rows[-1]["date"]
    _require(rows[0]["signal_date"] >= report["end"] or end < report["start"],
             "Validation overlaps the development window")
    threshold = report["final_lock"]["threshold"]
    decisions = _decisions(rows, threshold)
    return _seal(dict(report_sha256=report["sha256"], draft_id=report["draft_id"], threshold=threshold,
                      direction="retrospective" if end < report["start"] else "later",
                      research_only=True, independent_oos=False, start=start, end=end, sessions=len(rows),
                      comparison=_compare(decisions), decisions=decisions))
