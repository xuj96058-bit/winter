"""Version-bound local paper mandates. No broker, paid model, or Futu executor.

The original DepartmentWorkflow remains the registry for signed A3 artifacts.
A local review never grants permission to submit a brokerage order.
"""
from __future__ import annotations

from contextlib import contextmanager
from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
import json
import math
from pathlib import Path
import re
from uuid import uuid4

from . import a1, a3, custom_backtest, portfolio_draft, qlib_ranking, strategy_library
from . import vibe_paper_quotes as calendar
from .department_workflow import _json, _percent, _summarize

SECTOR = "sector_relative_strength_v1"
CUSTOM = "custom_rules_v1"
ROTATION = portfolio_draft.METHOD
SCOPE = "local_paper_only"
_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS strategy_paper_reviews(
         review_id TEXT PRIMARY KEY, version_id TEXT NOT NULL REFERENCES versions(id),
         account_id TEXT NOT NULL, receipt TEXT NOT NULL)""",
    """CREATE TABLE IF NOT EXISTS strategy_paper_grants(
         grant_id TEXT PRIMARY KEY, review_id TEXT NOT NULL UNIQUE REFERENCES strategy_paper_reviews(review_id),
         version_id TEXT NOT NULL REFERENCES versions(id), account_id TEXT NOT NULL,
         authorized_at TEXT NOT NULL, revoked_at TEXT)""",
    """CREATE UNIQUE INDEX IF NOT EXISTS strategy_paper_active_account
       ON strategy_paper_grants(account_id) WHERE revoked_at IS NULL""",
)


def _now():
    return datetime.now(timezone.utc)


@contextmanager
def _db(workflow, write=False):
    with workflow._db(write=write) as db:
        if write:
            for statement in _SCHEMA:
                db.execute(statement)
        yield db


def _code_version():
    root = Path(__file__).parent
    sources = ("strategy_paper", "custom_backtest", "a3", "strategy_rules", "rule_expression",
               "qlib_ranking", "portfolio_draft", "vibe_paper_quotes", "ndxbots_intraday_quotes")
    paths = [root / (name + ".py") for name in sources]
    paths.append(root.parent / "engine/src/early_winter/sector_backtest.py")
    return a1._digest([sha256(path.read_bytes().replace(b"\r\n", b"\n")).hexdigest() for path in paths])


def _version(workflow, db, version_id):
    version = workflow._version(db, version_id)
    if not strategy_library.is_available("strategy", version_id):
        raise ValueError("strategy_removed")
    row = db.execute("SELECT * FROM versions WHERE id=?", (version_id,)).fetchone()
    artifact = json.loads(row["artifact"])
    summary, fingerprint = _summarize(artifact)
    if (fingerprint != row["fingerprint"] or artifact["id"] != row["artifact_id"]
            or a1._digest(summary) != a1._digest(json.loads(row["summary"]))
            or row["strategy_id"] != summary["strategy_id"]
            or version_id != f"{row['strategy_id']}-v{row['number']}"):
        raise ValueError("version_integrity_failed")
    return version, artifact, fingerprint


def _symbols(version):
    if version["method"] == ROTATION:
        return [*sorted(a1.SECTORS), "SPY"]
    if version["method"] not in (SECTOR, CUSTOM):
        raise ValueError("unsupported_paper_method")
    return list(dict.fromkeys([version["symbol"], "SPY"]))


def _archived(version, artifact):
    """Keep the original warm-up start, including the EMA seed, on every restart."""
    fields = set()
    if version["method"] == CUSTOM:
        for side in ("entry", "exit"):
            rule = version["rule_spec"][side]
            if rule["kind"] == "expression":
                fields |= custom_backtest.required_fields(rule["expr"])
    expected = {row["symbol"]: row["sha256"] for row in artifact["history_sources"]}
    bars = {}
    for ticker in _symbols(version):
        extras = sorted(fields & {"high", "low", "volume"}) if ticker == version["symbol"] else []
        rows, source = a3._history(ticker, version["end"], extra_fields=extras)
        if not rows or source["sha256"] != expected.get(ticker) or max(rows) != version["end"]:
            raise ValueError("archive_identity_changed")
        bars[ticker] = rows
    first = max(min(rows) for rows in bars.values())
    return {s: {day: row for day, row in series.items() if day >= first} for s, series in bars.items()}


def _custom(spec, days, bars):
    series = bars[spec["symbol"]]
    close = [series[d]["close"] for d in days]
    spy = [bars["SPY"][d]["close"] for d in days]

    def hits(rule):
        if rule["kind"] != "expression":
            return custom_backtest._condition(rule, days, close, spy)
        fields = custom_backtest.required_fields(rule["expr"]) & {"high", "low", "volume"}
        columns = {k: [series[d][k] for d in days] for k in fields}
        columns.update(close=close, spy_close=spy)
        return custom_backtest.evaluate_expression(rule["expr"], days, columns)

    start_entry, entry = hits(spec["entry"])
    start_exit, exit_hits = hits(spec["exit"])
    first = max(start_entry, start_exit)
    if first >= len(days):
        raise ValueError("insufficient_warmup")
    return days[first:], entry, exit_hits


def _verify_replay(version, artifact, bars):
    """Require historical decision parity before issuing a local paper mandate."""
    days = sorted(bars["SPY"])
    if any(sorted(rows) != days for rows in bars.values()):
        raise ValueError("archive_calendar_mismatch")
    method = version["method"]
    if method == ROTATION:
        observed = qlib_ranking.rank(bars, days, days[0], qlib_ranking.DEFAULT, sorted(a1.SECTORS))
        expected = artifact["rankings"]
    else:
        full = artifact["full"]
        if (not full["protocol"]["long_only"] or full["protocol"]["borrowed_cash"]
                or full["protocol"]["fill"] != "strictly_next_available_session_open"):
            raise ValueError("incompatible_backtest_protocol")
        if method == CUSTOM:
            spec = version["rule_spec"]
            eligible, entry, exit_hits = _custom(spec, days, bars)
            cutoff = min(artifact["as_of"], spec.get("end_date", artifact["as_of"]))
            schedule = custom_backtest._evaluation_days(days, spec["frequency"], cutoff)
            observed, holding = [], False
            for day in eligible:
                if day < full["start"] or day not in schedule:
                    continue
                if day in (exit_hits if holding else entry):
                    observed.append([day, "sell" if holding else "buy", schedule[day].isoformat()])
                    holding = not holding
            expected = [[e["date"], e["side"], e["decision_at"]] for e in full["signals"]]
        else:
            from early_winter import sector_backtest
            symbol = version["symbol"]
            cycles = a3._cycles(days, bars, symbol, 10)
            rerun = a3._period(sector_backtest, full["start"], full["end"], days, bars, cycles,
                               symbol, version["commission_bps"], version["slippage_bps"], version["target_pct"])
            expected, observed = full["fills"], rerun["fills"]
    if not observed or a1._digest(observed) != a1._digest(expected):
        raise ValueError("no_matching_historical_decisions")
    return dict(count=len(observed), sha256=a1._digest(observed))


def _evaluate(version, artifact, max_position_pct, max_drawdown_pct):
    reasons = []
    if version["method"] == CUSTOM and (
            artifact.get("document") or any(s.get("adjusted") or s.get("split_basis") for s in artifact.get("history_sources", [])) or
            {"stop_loss_pct", "take_profit_pct", "trailing_stop_pct", "max_holding_days", "benchmark",
             "initial_cash", "split_date"}.intersection(version.get("rule_spec", {}))):
        reasons.append("historical_rules_only")
    if version["round_count"] < 2:
        reasons.append("two_distinct_rounds_required")
    if version["state"] != "selected":
        reasons.append("candidate_required")
    target = 100 / 3 if version["method"] == ROTATION else version["target_pct"]
    if target > max_position_pct:
        reasons.append("position_limit_exceeded")
    if version["worst_drawdown_pct"] > max_drawdown_pct:
        reasons.append("historical_drawdown_exceeded")
    if version["method"] != ROTATION and not artifact["holdout"]["sessions"]:
        reasons.append("holdout_missing")
    if any(type(version[k]) not in (float, int) or not 0 <= version[k] <= 100
           for k in ("commission_bps", "slippage_bps")):
        reasons.append("invalid_cost_policy")
    parity = None
    if not reasons:
        try:
            parity = _verify_replay(version, artifact, _archived(version, artifact))
        except (KeyError, OSError, ArithmeticError, TypeError, ValueError, IndexError) as exc:
            reason = str(exc)
            reasons.append(reason if re.fullmatch(r"[a-z_]{1,64}", reason) else "replay_check_failed")
    return reasons, parity


def review(workflow, version_id, account_id, *, max_position_pct=40, max_drawdown_pct=20):
    """Persist a risk decision only. Authorizing a reviewed version is separate."""
    if not isinstance(account_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9-]{0,63}", account_id):
        raise ValueError("invalid_local_account_id")
    cap = _percent(max_position_pct, "Max position", positive=True)
    drawdown = _percent(max_drawdown_pct, "Max drawdown", positive=True)
    with _db(workflow, write=True) as db:
        version, artifact, fingerprint = _version(workflow, db, version_id)
        reasons, parity = _evaluate(version, artifact, cap, drawdown)
        if db.execute("SELECT 1 FROM strategy_paper_grants WHERE account_id=? AND version_id<>?",
                      (account_id, version_id)).fetchone():
            reasons.append("account_bound_to_another_version")
        receipt = dict(scope=SCOPE, version_id=version_id, account_id=account_id, method=version["method"],
                       strategy_id=version["strategy_id"], fingerprint=fingerprint, code_version=_code_version(),
                       artifact_revision=artifact["revision_id"], reviewed_at=_now().isoformat(), replay=parity,
                       max_position_pct=cap, max_drawdown_pct=drawdown, worst_drawdown_pct=version["worst_drawdown_pct"],
                       commission_bps=version["commission_bps"], slippage_bps=version["slippage_bps"],
                       decision="rejected" if reasons else "approved", reasons=reasons)
        receipt["review_id"] = a1._digest(receipt)
        db.execute("INSERT INTO strategy_paper_reviews VALUES(?,?,?,?)",
                   (receipt["review_id"], version_id, account_id, _json(receipt)))
        return receipt


def _receipt(db, key):
    row = db.execute("SELECT * FROM strategy_paper_reviews WHERE review_id=?", (key,)).fetchone()
    if not row:
        raise ValueError("unknown_local_review")
    data = json.loads(row["receipt"])
    if (data.pop("review_id") != key or a1._digest(data) != key or data["scope"] != SCOPE
            or data["version_id"] != row["version_id"] or data["account_id"] != row["account_id"]):
        raise ValueError("review_integrity_failed")
    return dict(data, review_id=key)


def _current(workflow, db, receipt):
    if receipt["decision"] != "approved" or receipt["reasons"] or not receipt["replay"]:
        raise ValueError("paper_risk_rejected")
    version, artifact, fingerprint = _version(workflow, db, receipt["version_id"])
    if (receipt["code_version"] != _code_version() or receipt["fingerprint"] != fingerprint
            or receipt["artifact_revision"] != artifact["revision_id"]
            or version["state"] != "selected" or version["round_count"] < 2):
        raise ValueError("paper_review_stale")
    return version, artifact


def _grant(db, grant_id):
    row = db.execute("SELECT * FROM strategy_paper_grants WHERE grant_id=?", (grant_id,)).fetchone()
    if row is None:
        raise ValueError("unknown_local_grant")
    receipt = _receipt(db, row["review_id"])
    if receipt["version_id"] != row["version_id"] or receipt["account_id"] != row["account_id"]:
        raise ValueError("grant_integrity_failed")
    return dict(receipt, **dict(row), active=row["revoked_at"] is None)


def authorize(workflow, review_id, *, confirmed=False):
    if confirmed is not True:
        raise ValueError("explicit_local_authorization_required")
    with _db(workflow, write=True) as db:
        receipt = _receipt(db, review_id)
        _current(workflow, db, receipt)
        account = receipt["account_id"]
        latest = db.execute("SELECT review_id FROM strategy_paper_reviews WHERE account_id=? ORDER BY rowid DESC LIMIT 1",
                            (account,)).fetchone()
        if latest[0] != review_id:
            raise ValueError("paper_review_superseded")
        existing = db.execute("SELECT grant_id, revoked_at FROM strategy_paper_grants WHERE review_id=?",
                              (review_id,)).fetchone()
        if existing:
            if existing["revoked_at"]:
                raise ValueError("revoked_review_requires_new_review")
            return _grant(db, existing["grant_id"])
        if db.execute("SELECT 1 FROM strategy_paper_grants WHERE account_id=? AND (revoked_at IS NULL OR version_id<>?)",
                      (account, receipt["version_id"])).fetchone():
            raise ValueError("account_already_bound")
        grant_id = "paper-" + uuid4().hex
        db.execute("INSERT INTO strategy_paper_grants VALUES(?,?,?,?,?,NULL)",
                   (grant_id, review_id, receipt["version_id"], account, _now().isoformat()))
        return _grant(db, grant_id)


def revoke(workflow, grant_id):
    with _db(workflow, write=True) as db:
        db.execute("UPDATE strategy_paper_grants SET revoked_at=? WHERE grant_id=? AND revoked_at IS NULL",
                   (_now().isoformat(), grant_id))
        return _grant(db, grant_id)


def snapshot(workflow):
    with _db(workflow) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='strategy_paper_reviews'").fetchone():
            return dict(reviews=[], grants=[])
        reviews = [_receipt(db, row[0]) for row in db.execute(
            "SELECT review_id FROM strategy_paper_reviews ORDER BY rowid DESC LIMIT 100")]
        grants = [_grant(db, row[0]) for row in db.execute(
            "SELECT grant_id FROM strategy_paper_grants ORDER BY rowid DESC")]
        return dict(reviews=reviews, grants=grants)


def _validated(workflow, grant_id):
    with _db(workflow) as db:
        grant = _grant(db, grant_id)
        if not grant["active"]:
            raise ValueError("paper_grant_revoked")
        version, artifact = _current(workflow, db, grant)
        return grant, version, artifact


def validated_grant(workflow, grant_id):
    """Recheck immediately before a fill, including after a network round trip."""
    return _validated(workflow, grant_id)[0]

def _when(grant, version, now):
    if not isinstance(now, datetime) or now.utcoffset() is None:
        raise ValueError("paper_timezone_required")
    if now < datetime.fromisoformat(grant["authorized_at"]):
        raise ValueError("paper_not_authorized_at_decision")
    session = calendar.latest(now)
    trade_date = calendar.following(session)
    opening = calendar.opens(trade_date)
    if now >= opening:
        raise ValueError("missed_entry_open")
    if session <= version["end"] or session < version.get("rule_spec", {}).get("start_date", ""):
        raise ValueError("not_out_of_sample")
    frequency = version.get("rule_spec", {}).get("frequency", "weekly")
    if frequency == "weekly":
        if not calendar.rebalance("weekly", session, trade_date):
            return session, trade_date, "not_rebalance_day"
        if version["method"] != ROTATION:
            last = date.fromisoformat(session)
            saturday = last + timedelta(days=5 - last.weekday())
            if now < datetime.combine(saturday, time(12), calendar.NY):
                raise ValueError("weekly_decision_not_due")
    return session, trade_date, None


def _number(value):
    if type(value) not in (int, float) or not math.isfinite(value) or value <= 0:
        raise ValueError("invalid_paper_quote")
    return value


def _checked_days(version, bars, session):
    """Reject gaps, misaligned or future data, including a missing shared session."""
    required = _symbols(version)
    days = sorted(bars["SPY"])
    if not days or days[-1] != session:
        raise ValueError("latest_completed_session_missing")
    for ticker in required:
        if ticker not in bars or sorted(bars[ticker]) != days:
            raise ValueError("paper_market_alignment_error")
        for day, row in bars[ticker].items():
            if (row.get("symbol", ticker) != ticker or row.get("date", day) != day
                    or row.get("split_on_session") or row.get("split_ratio", 1) != 1):
                raise ValueError("paper_market_identity_or_split")
            _number(row["close"])
    for previous, day in zip(days, days[1:]):
        if previous >= "2026-01-01" and calendar.following(previous) != day:
            raise ValueError("paper_session_gap")
    return days


def _targets(version, bars, days, trade_date, positions):
    session = days[-1]
    ticker = version["symbol"]
    if version["method"] == SECTOR:
        if len(days) < 11:
            raise ValueError("insufficient_warmup")
        cycles = a3._cycles([*days[-11:], trade_date], bars, ticker, 10)
        if len(cycles) != 1 or cycles[0]["signal_date"] != session:
            raise ValueError("unexpected_rebalance")
        strong = cycles[0]["candidates"][0]["direction"] == "overweight"
        if strong:
            return {ticker: version["target_pct"]}, "sector_overweight"
        return ({ticker: 0} if ticker in positions else {}), "sector_underweight"
    if version["method"] == CUSTOM:
        _, entries, exits = _custom(version["rule_spec"], days, bars)
        if ticker in positions:
            return ({ticker: 0}, "custom_exit") if session in exits else ({}, "keep_position")
        return ({ticker: version["target_pct"]}, "custom_entry") if session in entries else ({}, "no_entry")
    if version["method"] == ROTATION:
        decisions = qlib_ranking.rank(bars, [*days[-21:], trade_date], trade_date,
                                      qlib_ranking.DEFAULT, sorted(a1.SECTORS))
        if len(decisions) != 1 or decisions[0]["signal_date"] != session:
            raise ValueError("insufficient_rotation_history")
        selected = decisions[0]["selected"]
        targets = {symbol: 0 for symbol in sorted(set(positions) - set(selected))}
        targets.update({symbol: 100 / len(selected) for symbol in selected})
        return targets, "ranked_top3"
    raise ValueError("unsupported_paper_method")


def signal(workflow, grant_id, *, as_of, bars, positions):
    """Evaluate verified USD daily bars. No future open is needed for a decision."""
    grant, version, _ = _validated(workflow, grant_id)
    session, trade_date, reason = _when(grant, version, as_of)
    universe = set(a1.SECTORS) if version["method"] == ROTATION else {version["symbol"]}
    if not isinstance(positions, dict) or set(positions) - universe or any(
            type(qty) is not int or qty <= 0 for qty in positions.values()):
        raise ValueError("unexpected_paper_holdings")
    targets, market_hash, references = {}, None, {}
    if reason is None:
        days = _checked_days(version, bars, session)
        targets, reason = _targets(version, bars, days, trade_date, positions)
        market_hash = a1._digest({s: bars[s] for s in _symbols(version)})
        references = {ticker: bars[ticker][session]["close"] for ticker in targets}
    if any(not 0 <= pct <= grant["max_position_pct"] for pct in targets.values()) or math.fsum(targets.values()) > 100.0000001:
        raise ValueError("paper_target_exceeds_limits")
    # One decision identity per account, version and completed market session.
    # A provider revision, process restart, or repeated authority cannot create a second order.
    key = a1._digest([SCOPE, grant["account_id"], grant["version_id"], session])
    return dict(status="ready" if targets else "hold", reason=reason, targets=targets,
                signal_id=key, scope=SCOPE, grant_id=grant_id, version_id=grant["version_id"],
                account_id=grant["account_id"], method=version["method"], session=session,
                trade_date=trade_date, reference_closes=references, market_sha256=market_hash,
                decision_at=as_of.isoformat(), next_open_at=calendar.opens(trade_date).isoformat(),
                commission_bps=grant["commission_bps"], slippage_bps=grant["slippage_bps"])


def _extend(ticker, history, session):
    """Verify an overlapping close before continuing the original indicator history."""
    from .ndxbots_intraday_quotes import _chart, _local
    anchor = max(history)
    start = datetime.combine(date.fromisoformat(anchor), time(), calendar.NY)
    end = datetime.combine(date.fromisoformat(session) + timedelta(days=1), time(), calendar.NY)
    if start.year < 2026:
        raise ValueError("paper_calendar_coverage_insufficient")
    series = _chart(ticker, start, end, "1d", allow_etfs=True)
    if series.get("events", {}).get("splits"):
        raise ValueError("split_requires_revalidated_history")
    quotes = series["indicators"]["quote"][0]
    rows = {}
    keys = ("open", "high", "low", "close", "volume")
    for stamp, *values in zip(series["timestamp"], *(quotes[k] for k in keys), strict=True):
        day = _local(stamp).date().isoformat()
        if not anchor <= day <= session or day in rows or not calendar.session(date.fromisoformat(day)):
            raise ValueError("invalid_or_future_daily_session")
        row = {name: _number(value) for name, value in zip(keys, values, strict=True)}
        if not (row["low"] <= min(row["open"], row["close"]) <= max(row["open"], row["close"]) <= row["high"]):
            raise ValueError("invalid_daily_range")
        rows[day] = dict(row, symbol=ticker, date=day)
    if anchor not in rows or not math.isclose(history[anchor]["close"], rows[anchor]["close"], rel_tol=1e-7):
        raise ValueError("archive_overlap_mismatch")
    return {**history, **{d: r for d, r in rows.items() if d != anchor}}


def daily_signal(workflow, grant_id, *, now, positions):
    """Read a pinned archive and public market data only for an active paper mandate."""
    from concurrent.futures import ThreadPoolExecutor
    grant, version, artifact = _validated(workflow, grant_id)
    session, trade_date, reason = _when(grant, version, now)
    bars = {}
    if reason is None:
        history = _archived(version, artifact)
        with ThreadPoolExecutor(max_workers=min(4, len(history))) as pool:
            requests = {ticker: pool.submit(_extend, ticker, rows, session) for ticker, rows in history.items()}
            bars = {ticker: request.result() for ticker, request in requests.items()}
        if _now() >= calendar.opens(trade_date):
            raise ValueError("missed_entry_open")
    return signal(workflow, grant_id, as_of=now, positions=positions, bars=bars)
