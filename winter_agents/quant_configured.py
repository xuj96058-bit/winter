"""Read-only reproducibility audit of a revision-pinned configured backtest.

Matching the archived run is neither evidence of out-of-sample performance nor
a claim that the historical universe/quotes were available point in time.
"""
from copy import deepcopy
from datetime import date, datetime, time
from hashlib import sha256
import json
import math
import re

from . import a1, a3, department_backtest_runner as runner, research_archives as archives

_CUSTOM = "custom_rules_v1"
_RELATIVE = "sector_relative_strength_v1"
_SINGLE = (_CUSTOM, _RELATIVE)
_COSTS = ("commission_bps", "slippage_bps")
_METADATA = {"title", "strategy_id", "method", "rule", "settings", "source",
             "source_jobs", "research_only", "version"}


class _Problem(Exception):
    pass


def _need(ok, code):
    if not ok:
        raise _Problem(code)


def _encoded(obj):
    return json.dumps(obj, sort_keys=True, ensure_ascii=False,
                      allow_nan=False, separators=(",", ":")).encode()


def _read(identifier):
    _need(isinstance(identifier, str) and re.fullmatch(r"configured-[0-9a-f]{128}", identifier),
          "invalid_identifier")
    archive = archives.read_archive(a1.INSTALL, identifier)
    _need(archive is not None, "archive_unavailable")
    data = archive["detail"]
    digest = sha256(_encoded(data)).hexdigest()
    _need(identifier == archive["id"] == archives._identifier("configured", digest, digest)
          and archive["revision"] == digest, "archive_identity_mismatch")
    _need(data["research_only"] is True and data["version"] == 1
          and _METADATA <= data.keys(), "unsupported_archive")
    _need(runner.strategy_library.is_available("strategy", data["strategy_id"]), "strategy_unavailable")
    # Also enforce the dependencies inside the hash-pinned document, even if
    # the uncompressed archive index was damaged independently of the payload.
    if data["source_jobs"]:
        from early_winter.department_access import blocked_dependencies
        _need(archives._configured_sources_visible(a1.INSTALL, data["source_jobs"],
              blocked_dependencies(a1.PRIVATE / "knowledge.db"), None), "source_unavailable")
    return data


def _day(value):
    _need(date.fromisoformat(value).isoformat() == value, "invalid_date")
    return value


def _number(n):
    _need(type(n) in (float, int) and math.isfinite(n), "invalid_number")
    return n


def _validate(doc):
    method, spec, settings = doc["method"], doc["rule"], doc["settings"]
    start, end = _day(settings["start"]), _day(settings["end"])
    _need(start <= end and settings["currency"] == "USD" and _number(settings["initial_cash"]) > 0
          and all(0 <= _number(settings[k]) <= 100 for k in _COSTS), "invalid_settings")
    _need(doc["source"] and all(re.fullmatch(r"[0-9a-f]{64}", s["sha256"]) for s in doc["source"]),
          "missing_source_identity")
    datasets = {"price_cache", "sector_daily"}
    if method in _SINGLE:
        datasets = {"price_cache"}
        _need(re.fullmatch("[A-Z]{1,6}", spec["symbol"]), "invalid_symbol")
        if method == _RELATIVE:
            _need(spec["lookback_sessions"] == 10 and 0 < _number(spec["target_pct"]) <= 100,
                  "invalid_rule")
        # run_custom_backtest itself validates the complete custom rule.
    elif method == runner.portfolio_draft.METHOD:
        runner.portfolio_draft.validate_spec(spec)
    elif method == "factor":
        _need(set(spec) == {"factor", "strategy", "direction"}
              and spec["direction"] in ("strongest", "weakest")
              and runner.qlib_ranking.normalize_strategy(spec["strategy"]) == spec["strategy"],
              "invalid_rule")
    elif method == "blend":
        runner.blend_backtest._check_spec(spec)
        if spec["mode"] == "day_trade":
            datasets = {spec["sources"]["market"] if spec.get("pool_kind") else "sector_5m"}
            if spec.get("pool_kind") == "qqq_holdings":
                _need(start > _day(spec["pool_info"]["as_of"]), "fixed_roster_lookahead")
    else:
        raise _Problem("unsupported_method")
    _need(settings["dataset_id"] in datasets, "incompatible_dataset")


def _stamp(value):
    when = datetime.fromisoformat(value)
    _need(when.utcoffset() is not None, "ambiguous_timestamp")
    return when.astimezone(a3.NY)


def _chronology(book, method, days):
    index = {day: i for i, day in enumerate(days)}
    if method in _SINGLE:
        signals = {}
        for row in book.get("signals", []):
            when = _stamp(row["decision_at"])
            details = row.get("details", {})
            prior_keys = ("from", "previous_date", "previous_pivot_date", "pivot_date")
            _need(row["date"] in index and row["cycle_id"] not in signals
                  and all(_day(details[k]) < row["date"] for k in prior_keys if k in details)
                  and details.get("confirmed_on", row["date"]) == row["date"]
                  and datetime.combine(date.fromisoformat(row["date"]), time(16), a3.NY) <= when,
                  "signal_time_violation")
            signals[row["cycle_id"]] = (when, row["side"], index[row["date"]])
        for fill in book["fills"]:
            decision, execution = _stamp(fill["decision_at"]), _stamp(fill["executed_at"])
            day = execution.date().isoformat()
            _need(day in index and decision.date() < execution.date() and execution.time() == time(9, 30),
                  "execution_time_violation")
            if method == _CUSTOM:
                _need(signals.get(fill["cycle_id"]) == (decision, fill["side"], index[day] - 1),
                      "fill_without_prior_signal")
        return
    selected = {}
    for row in book["selections"]:
        signal, trade = _day(row["signal_date"]), row["trade_date"]
        _need(trade in index and trade not in selected and signal < trade
              and (not index[trade] or days[index[trade] - 1] == signal)
              and ("lookback_start" not in row or _day(row["lookback_start"]) < signal),
              "signal_time_violation")
        selected[trade] = signal
    for fill in book["fills"]:
        _need(fill["date"] in selected and fill["signal_date"] == selected[fill["date"]],
              "fill_without_prior_signal")


def _costs(fills, settings):
    """Check realized costs independently, including the stress run."""
    for fill in fills:
        side = fill["side"]
        shares = _number(fill["shares"])
        reference = _number(fill.get("reference_price", fill["open"]))
        _need(side in ("buy", "sell") and shares > 0 and reference > 0, "invalid_fill")
        signed_slip = settings["slippage_bps"] * (1 if side == "buy" else -1) / 10000
        price = reference * (1 + signed_slip)
        pairs = ((fill.get("execution_price", fill.get("price")), price),
                 (fill["commission"], price * shares * settings["commission_bps"] / 10000),
                 (fill.get("slippage_cost", fill.get("slippage")), shares * abs(price - reference)))
        _need(all(math.isclose(_number(a), _number(b), abs_tol=1e-9, rel_tol=1e-9)
                  for a, b in pairs), "fill_cost_mismatch")


def _summary(book, method, settings):
    nav, metrics = book["nav"], book["metrics"]
    days = [_day(x["date"]) for x in nav]
    _need(days and days == sorted(set(days)) and len(days) == book["sessions"]
          and settings["start"] <= book["start"] == days[0]
          and days[-1] == book["end"] <= settings["end"], "invalid_calendar")
    _chronology(book, method, days)
    _costs(book["fills"], settings)
    field = "strategy" if method in _SINGLE else "nav"
    initial = peak = settings["initial_cash"]
    worst = 0.
    marks = book.get("intraday_nav", nav)
    _need(marks and marks[-1]["date"] == days[-1], "missing_marks")
    for row in marks:
        value = _number(row[field])
        _need(value >= 0, "invalid_nav")
        peak = max(peak, value)
        worst = max(worst, (1 - value / peak) * 100)
    ending = _number(nav[-1][field])
    total = (ending / initial - 1) * 100
    for actual, reported in ((ending, metrics.get("final_nav", metrics.get("ending_nav"))),
                             (total, metrics["return_pct"]), (worst, metrics["max_drawdown_pct"])):
        _need(math.isclose(_number(actual), _number(reported), abs_tol=1e-8, rel_tol=1e-10),
              "metric_mismatch")
    _need(metrics["trade_count"] == len(book["fills"]), "fill_count_mismatch")
    return dict(return_pct=total, max_drawdown_pct=worst, sessions=len(days),
                trade_count=len(book["fills"]), **{k: settings[k] for k in _COSTS})


def _replay(doc, settings):
    rule = deepcopy(doc["rule"])
    if doc["method"] in _SINGLE:
        return runner._single(doc["method"], rule, doc["strategy_id"], dict(settings))
    return runner._multi(doc["method"], rule, dict(settings))


def _comparisons(doc, out):
    method, settings = doc["method"], doc["settings"]
    checks, reasons = out["checks"], out["reason_codes"]
    signal_key = "signals" if method in _SINGLE else "selections"
    book, source = _replay(doc, settings)
    checks["source"] = _encoded(doc["source"]) == _encoded(source)
    _need(checks["source"], "source_identity_mismatch")
    evidence = {k: v for k, v in doc.items() if k not in _METADATA}
    for name, key in (("nav", "nav"), ("fills", "fills"), ("signals", signal_key)):
        if key not in doc and method == _RELATIVE and name == "signals":
            reasons.append("signals_not_archived")
            continue
        checks[name] = key in evidence and key in book and _encoded(evidence[key]) == _encoded(book[key])
        _need(checks[name], name + "_mismatch")
    checks["ledger"] = _encoded(book) == _encoded(evidence)
    _need(checks["ledger"], "ledger_mismatch")
    checks["timing"] = False
    out["base"] = _summary(book, method, settings)
    checks["timing"] = True
    if not book["fills"]:
        reasons.append("no_fills")
    if not any(settings[k] for k in _COSTS):
        reasons.append("zero_cost_baseline")
    double = dict(settings, **{k: 2 * settings[k] for k in _COSTS})
    _need(all(double[k] <= 100 for k in _COSTS), "double_cost_out_of_range")
    stress, identity = _replay(doc, double)
    checks["double_source"] = _encoded(identity) == _encoded(source)
    _need(checks["double_source"], "double_source_mismatch")
    _need([row["date"] for row in stress["nav"]] == [row["date"] for row in book["nav"]]
          and _encoded(stress.get(signal_key)) == _encoded(book.get(signal_key)), "double_schedule_mismatch")
    _need(not book["fills"] or stress["fills"], "double_no_fills")
    out["double"] = _summary(stress, method, double)


def _empty(status, *codes):
    blank = dict.fromkeys(("return_pct", "max_drawdown_pct", "sessions", "trade_count", *_COSTS))
    checks = dict.fromkeys(("source", "nav", "fills", "signals", "ledger", "timing", "double_source"))
    return dict(status=status, reason_codes=list(codes), base=blank.copy(), double=blank.copy(),
                checks=checks, execution_authorized=False, research_only=True)


def review(identifier):
    """Replay a readable configured archive without persisting a new result.

    All figures come from verified, matching inputs. A null scenario means the
    scenario was unavailable or failed verification. No cached permission grant.
    """
    try:
        doc = _read(identifier)
        _validate(doc)
    except _Problem as exc:
        status = "limited" if str(exc) in ("missing_source_identity", "unsupported_method",
                                          "fixed_roster_lookahead") else "rejected"
        return _empty(status, str(exc))
    except Exception:
        return _empty("rejected", "archive_unverifiable")
    out = _empty("matched")
    try:
        _comparisons(doc, out)
    except _Problem as exc:
        out["reason_codes"].append(str(exc))
    except Exception:
        # A missing local cache, unavailable isolated Qlib or invalid payload
        # must not cause a fallback to the archived performance summary.
        out["reason_codes"].append("double_replay_failed" if out["checks"]["timing"] else "replay_failed")
    try:
        _read(identifier)
    except Exception:
        return _empty("rejected", "archive_unavailable")
    if out["reason_codes"]:
        out["status"] = "limited"
    return out
