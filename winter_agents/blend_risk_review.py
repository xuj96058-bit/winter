"""Historical drawdown only. A review cannot authorize paper or live trading.

Re-rank archived factor scores and reprice confirmed strategy books. The linked
supplement has a distinct market source and may overlap the original dates.
Review observed windows separately; never pool, extrapolate or replace fills.
"""
from contextlib import closing
from datetime import datetime, timezone
from hashlib import sha256
import json
import math
import re
import sqlite3

from . import a1, blend_backtest as blend, factor_idea_drafts as drafts
from . import qqq_holdings, vibe_paper_risk as risk

POLICY = "winter-blend-historical-drawdown-v1"
LIMIT = 10.0
BAD = "回測版本、確認或風控證據不一致。 / Historical risk evidence mismatch."


def _require(test):
    if not test:
        raise ValueError(BAD)


def _id(value, prefix):
    _require(isinstance(value, str) and re.fullmatch(prefix + r"-[0-9a-f]{64}", value))
    return value


def _bind(key):
    r = blend.load(_id(key, "BR"))
    s = r["spec"]
    blend._check_spec(s)
    d = drafts.load(_id(r["draft_id"], "FD"))
    c = drafts.confirmation(d["id"])
    _require(r["id"] == key and r["research_only"] is True and d["state"] == "draft"
             and not d["questions"] and d["spec"] == s and d["id"] == r["draft_id"]
             and c and c["id"] == _id(r["confirmation_id"], "DC")
             and c["draft_id"] == d["id"] and c["spec_sha256"] == blend._digest(s)
             and c["permission"] == "historical_backtest_only"
             and c["paper"] is False and c["live"] is False
             and c["source_sha256"] == s["sources"] == r["source"])
    return r


def _ranks(spec, ranks, pairs):
    symbols = spec["universe"]
    _require([(r["signal_date"], r["trade_date"]) for r in ranks] == pairs)
    for r in ranks:
        signal, items = r["signal_date"], r["ranking"]
        _require(len(items) == len(symbols))
        raw = {f["id"]: {signal: {x["symbol"]: x["components"][f["id"]]["raw"]
                                  for x in items}} for f in spec["factors"]}
        ranking, selection = blend._combine(spec["factors"], raw, signal, spec["top_k"], symbols)
        _require(ranking == items and selection == r["selected"])


def _number(x):
    _require(type(x) in (int, float) and math.isfinite(x))
    return x


def _near(a, b):
    _require(math.isclose(_number(a), _number(b), abs_tol=1e-7, rel_tol=1e-10))


def _row(p, case, source, capital, intraday, omitted, fixed_roster):
    book = p["scenarios"][case]["books"]["blend"]
    metrics = book["metrics"]
    nav = book["nav"]
    dates = [v["date"] for v in nav]
    missing = p.get("omitted_dates", [])
    _require(dates and len(dates) == p["sessions"] and dates == sorted(set(dates))
             and p["start"] <= dates[0] <= dates[-1] <= p["end"]
             and type(omitted) is int and omitted >= 0
             and sorted(set(missing)) == missing and not set(dates).intersection(missing)
             and all(p["start"] <= d <= p["end"] for d in missing))
    if intraday:
        _require(dates == [r["trade_date"] for r in p["rankings"]])
    peak, eod = capital, 0.
    for v in nav:
        amount = _number(v["nav"])
        _require(amount > 0)
        peak = max(peak, amount)
        dd = 100 * (1 - amount / peak)
        _near(dd, v["drawdown_pct"])
        eod = max(eod, dd)
    _near(amount, metrics["ending_nav"])
    _near(100 * (amount / capital - 1), metrics["return_pct"])
    _near(eod, metrics["eod_max_drawdown_pct" if intraday else "max_drawdown_pct"])
    worst = _number(metrics["max_drawdown_pct"])
    _require(0 <= worst <= 100 and worst + 1e-7 >= eod)
    return dict(source=source, label=p["label"], start=p["start"], end=p["end"],
                case=case, sessions=p["sessions"], drawdown_pct=worst,
                eod_drawdown_pct=eod, return_pct=metrics["return_pct"],
                exceeds=worst > LIMIT + 1e-9, omitted_count=omitted, omitted_dates=missing,
                incomplete=bool(fixed_roster or omitted or missing), fixed_roster=fixed_roster)


def _original(r):
    s = r["spec"]
    pool = s.get("pool_kind") in blend.POOL_KINDS
    qqq = s.get("pool_kind") == "qqq_holdings"
    symbols = s["universe"]
    if qqq:
        roster = qqq_holdings.load_verified(s["sources"]["holdings"])
        _require(roster["symbols"] == symbols)
    data, meta, intra, intr_meta, source = blend._inputs(s)
    _require(source == r["source"] and (intra is not None) == (s["mode"] == "day_trade"))
    days = blend._pool_days(symbols, data, meta) if pool else blend.fixed._calendar(data, meta)
    plans = blend._calendar_plan(days, s["mode"], s["frequency"], meta if pool else None)
    _require(len(plans) == len(r["periods"]) == len(s["periods"]))
    omit = set()
    if intra is not None:
        blend._intraday_calendar(intra, intr_meta, plans[0][3], symbols)
        _require(r["protocol"]["intraday_regular_end"] == intr_meta["session_last"])
        if pool:
            omit = blend._unpriced_intervals(intra, intr_meta, s["entry"], s["exit"])
            marks = [[d, blend._hm(blend._minute(t) + 5)] for d, t in sorted(omit)]
            _require(marks == r["protocol"]["omitted_intraday_marks"])
    rows = []
    for p, (a, b, label, dates, pairs) in zip(r["periods"], plans, strict=True):
        _require((p["requested_start"], p["requested_end"], p["label"], p["start"], p["end"],
                  p["sessions"], p["first_signal"]) ==
                 (a, b, label, dates[0], dates[-1], len(dates), pairs[0][0]))
        ranks = p["rankings"]
        _ranks(s, ranks, pairs)
        _require(set(p["scenarios"]) == set(blend.COSTS))
        for case, fees in blend.COSTS.items():
            scenario = p["scenarios"][case]
            _require(all(scenario[k] == v for k, v in fees.items()))
            book = scenario["books"]["blend"]
            if intra is None:
                prepared = dict(days=dates, symbols=symbols, decisions=ranks, data=data)
                risk._ledger(dict(capital=s["capital"], **fees), prepared, book)
            else:
                expected = blend._day_book(intra, intr_meta, dates, ranks, s["entry"], s["exit"],
                                           fees["commission_bps"], symbols=symbols, omit=omit)
                _require(book == expected)
            rows.append(_row(p, case, "blend", s["capital"], intra is not None, len(omit), qqq))
    return rows


def _extended(r, ext):
    # qqq_study.load_for verifies the sealed source. The strategy-only window
    # includes observed fills and daily NAV, but no archived five-minute NAV.
    # Its intraday DD comes from that source. Check its EOD lower bound here.
    s = r["spec"]
    _id(ext["id"], "QS")
    _require(s.get("pool_kind") == "qqq_holdings" and ext["result_id"] == r["id"]
             and ext["draft_id"] == r["draft_id"] and ext["confirmation_id"] == r["confirmation_id"]
             and ext["research_only"] is True and ext["trading_authorization"] is False
             and ext["incomplete"] is True and len(ext["windows"]) == 1)
    p = ext["windows"][0]
    _require(set(p["scenarios"]) == set(blend.COSTS))
    for x in p["rankings"]:
        _require(x["signal_date"] < x["trade_date"] and
                 len(set(x["selected"])) == len(x["selected"]) == s["top_k"]
                 and set(x["selected"]) <= set(s["universe"]))
    for case, fees in blend.COSTS.items():
        book = p["scenarios"][case]["books"]["blend"]
        _require(len(book["fills"]) == book["metrics"]["trade_count"] == 2*s["top_k"]*p["sessions"])
        _near(book["metrics"]["total_commission"],
              fees["commission_bps"] / 10000 * book["metrics"]["total_traded_notional"])
        # This supplemental source stores all leg-level evidence, including the
        # execution reference. Reconcile it to NAV without inventing missing days.
        fee, slippage = fees["commission_bps"]/10000, fees["slippage_bps"]/10000
        cash, cumulative_fee, cumulative_slip, turnover = float(s["capital"]), 0., 0., 0.
        fills = iter(book["fills"])
        _require(len(book["nav"]) == len(p["rankings"]) == p["sessions"])
        for nav, sig in zip(book["nav"], p["rankings"], strict=True):
            basket, day = sig["selected"], sig["trade_date"]
            allocation, holdings = cash / len(basket), {}
            for side in ("buy", "sell"):
                for symbol in basket:
                    f = next(fills)
                    _require(f["date"] == day == nav["date"] and f["signal_date"] == sig["signal_date"]
                             and (f["side"], f["symbol"]) == (side, symbol)
                             and _number(f["reference_price"]) > 0 and _number(f["shares"]) > 0)
                    sign = 1 if side == "buy" else -1
                    ref, qty = f["reference_price"], f["shares"]
                    price = ref * (1 + sign*slippage)
                    amount = qty * price
                    _near(f["price"], price)
                    _near(f["notional"], amount)
                    _near(f["commission"], fee * amount)
                    _near(f["slippage"], abs(price-ref)*qty)
                    if side == "buy":
                        _near(amount*(1+fee), allocation)
                        holdings[symbol] = qty
                    else:
                        _near(holdings.pop(symbol), qty)
                    cash -= sign*amount + fee*amount
                    cumulative_fee += fee * amount
                    cumulative_slip += abs(price-ref)*qty
                    turnover += amount
            _require(not holdings and nav["holdings"] == {})
            _near(cash, nav["nav"])
        for k, amount in (("total_traded_notional", turnover), ("total_commission", cumulative_fee),
                          ("total_slippage", cumulative_slip), ("total_cost", cumulative_fee+cumulative_slip)):
            _near(book["metrics"][k], amount)
    return [_row(p, case, "supplement", s["capital"], True, p["omitted_count"], True)
            for case in blend.COSTS]


def _decision(rows):
    _require(rows)
    partial = any(row["incomplete"] for row in rows)
    worst = max(row["drawdown_pct"] for row in rows)
    status = ("exceeded" if worst > LIMIT + 1e-9 else
              "incomplete" if partial else "within_limit")
    return dict(status=status, incomplete=partial, worst_drawdown_pct=worst)


def assess(result_id):
    """Preview against current linked evidence. Never writes or changes a confirmation."""
    from . import qqq_study
    try:
        r = _bind(result_id)
        ext = qqq_study.load_for(r)
        rows = _original(r)
        if ext is not None:
            rows.extend(_extended(r, ext))
        return dict(policy=POLICY, research_only=True, trading_authorization=False,
                    mode=r["spec"]["mode"], result_id=result_id, draft_id=r["draft_id"],
                    confirmation_id=r["confirmation_id"], spec_sha256=blend._digest(r["spec"]),
                    source_sha256=r["source"], supplement_id=ext["id"] if ext is not None else None,
                    limit_pct=LIMIT, rows=rows, **_decision(rows))
    except (KeyError, TypeError, IndexError, OverflowError) as exc:
        raise ValueError(BAD) from exc


def _db():
    return a1.PRIVATE / "blend_risk_reviews.sqlite3"


def _read(row):
    if row is None:
        raise ValueError("未有這份歷史風控複核。 / No such historical risk review.")
    key, stamp, body, receipt = row
    _require(key == "BDR-" + sha256(body).hexdigest()
             and sha256(stamp.encode() + b"\0" + body).hexdigest() == receipt)
    report = json.loads(body)
    _require(report["policy"] == POLICY and report["limit_pct"] == LIMIT
             and report["research_only"] is True and report["trading_authorization"] is False
             and all(report[k] == v for k, v in _decision(report["rows"]).items()))
    return dict(report, id=key, created_at=stamp)


def review(result_id):
    """Append a scoped review. Identical evidence keeps its original receipt."""
    body = blend._raw(assess(result_id))
    key = "BDR-" + sha256(body).hexdigest()
    stamp = datetime.now(timezone.utc).isoformat(timespec="microseconds")
    receipt = sha256(stamp.encode() + b"\0" + body).hexdigest()
    with closing(sqlite3.connect(_db(), timeout=30)) as c, c:
        c.execute("CREATE TABLE IF NOT EXISTS reviews("
                  "id TEXT PRIMARY KEY, created TEXT NOT NULL, evidence BLOB NOT NULL, receipt TEXT NOT NULL)")
        c.execute("INSERT OR IGNORE INTO reviews VALUES(?,?,?,?)", (key, stamp, body, receipt))
        return _read(c.execute("SELECT * FROM reviews WHERE id=?", (key,)).fetchone())


def load(review_id):
    """Read an archived assessment at its original evidence version."""
    _id(review_id, "BDR")
    if not _db().is_file():
        return _read(None)
    with closing(sqlite3.connect(_db().as_uri()+"?mode=ro", uri=True)) as c:
        return _read(c.execute("SELECT * FROM reviews WHERE id=?", (review_id,)).fetchone())


def history():
    if not _db().is_file():
        return []
    with closing(sqlite3.connect(_db().as_uri()+"?mode=ro", uri=True)) as c:
        return [{k: v for k, v in _read(row).items() if k != "rows"}
                for row in c.execute("SELECT * FROM reviews ORDER BY rowid DESC")]

