"""Historical news to execution-department proposals. This module has no broker transport."""
from contextlib import closing
from datetime import date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
from pathlib import Path
import sqlite3

from . import news_signal_events, news_signal_risk
from runtime import storage_root

DEFAULT_DAY = "2026-11-05"
DEFAULT_CAPITAL = 100000
VERSION = "news-intent-v1"
MANAGED_VERSION = "news-intent-manager-v2"
MODE = "historical_intents_only"
DB_PATH = storage_root() / "data" / "commander" / "news_signal_intents.sqlite3"

_SCHEMA = """
CREATE TABLE IF NOT EXISTS replay_runs (
    id TEXT PRIMARY KEY, created_at TEXT NOT NULL, summary TEXT NOT NULL, snapshot TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS execution_intents (
    id TEXT PRIMARY KEY, record TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS run_intents (
    run_id TEXT NOT NULL REFERENCES replay_runs(id), intent_id TEXT NOT NULL REFERENCES execution_intents(id),
    PRIMARY KEY(run_id, intent_id)
);
CREATE TABLE IF NOT EXISTS collection_schedule (
    singleton INTEGER PRIMARY KEY CHECK(singleton=1), enabled INTEGER NOT NULL, started_at TEXT,
    last_batch TEXT, last_run_id TEXT, last_error TEXT
);
"""


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _id(prefix, value):
    return prefix + sha256(_json(value).encode()).hexdigest()


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _connect(path):
    path = Path(path)
    path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=15)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    db.executescript(_SCHEMA)
    return db


def _read(path):
    db = sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=15)
    db.row_factory = sqlite3.Row
    return db


def _date(text):
    if not isinstance(text, str) or len(text) != 10:
        raise ValueError("日期請使用 YYYY-MM-DD。")
    value = date.fromisoformat(text)
    if value.isoformat() != text:
        raise ValueError("日期請使用 YYYY-MM-DD。")
    return value


def _cash(value):
    try:
        amount = Decimal(str(value))
        if not amount.is_finite() or not Decimal("0.01") <= amount <= Decimal("1000000000") or amount != amount.quantize(Decimal("0.01")):
            raise ValueError
        return amount
    except (InvalidOperation, ValueError):
        raise ValueError("假設本金須介乎 0.01 至 1,000,000,000 美元，最多兩位小數。") from None


def _stamp(value):
    stamp = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if stamp.tzinfo is None:
        raise ValueError("新聞時間缺少時區。")
    return stamp.astimezone(timezone.utc)


def manager_policy():
    from .vibe_paper_risk import default_limits
    limits = default_limits()
    policy = dict(news_signal_risk.MANAGED_POLICY)
    cap = min(limits["max_position_pct"] / 100, policy["gross_cap_fraction"])
    policy.update(stock_cap_fraction=cap, etf_cap_fraction=cap)
    return policy


def _calculate(events, capital, opening_symbol, opening_shares, cutoff, *, decision_at=None, prior_intents=(),
               manager=False, policy=None, paper_book=None):
    if manager:
        from . import investment_research
        from .equity_etfs import exposure_group
        policy = manager_policy() if policy is None else policy
    remaining = capital
    held_now = (paper_book or {}).get("positions", {})
    marked = (paper_book or {}).get("marks", {})
    outstanding = {}
    booked = set((paper_book or {}).get("pending", {}))
    handled_events = set()
    prices = {}
    records = []
    counts = dict(events=0, signals=0, intents=0, blocked=0, no_action=0)
    for proposal in prior_intents:
        handled_events.add(proposal["event_id"])
        expiry = _stamp(proposal["expires_at"])
        if paper_book is not None and proposal["id"] not in booked:
            continue
        if decision_at and expiry > decision_at:
            reserved = Decimal(str(proposal["reserved_cash"]))
            remaining -= reserved
            outstanding[proposal["symbol"]] = (expiry, reserved)

    def release_expired(at):
        nonlocal remaining
        for symbol in [s for s, (expiry, _) in outstanding.items() if expiry <= at]:
            _, reserved = outstanding.pop(symbol)
            remaining += reserved

    def history(symbol, moment):
        key = (symbol, moment)
        if key not in prices:
            try:
                prices[key] = news_signal_risk.load_price_history(symbol, as_of=moment.isoformat(),
                                                                  require_observed=bool(decision_at))
            except (ValueError, OSError):
                prices[key] = ({}, {"status": "unavailable", "symbol": symbol})
        return prices[key]

    for event in sorted(events, key=lambda row: (_stamp(row["available_at"]), row["evidence_id"])):
        observed = decision_at or _stamp(event["available_at"])
        release_expired(observed)
        symbol = event.get("symbol")
        if manager:
            event = dict(event, research_report=investment_research.build_report(event, as_of=observed))
        actionable = event.get("direction") in ("buy", "sell") and bool(symbol)
        bars, source = history(symbol, observed) if actionable else ({}, {})
        held = held_now.get(symbol, 0) if paper_book is not None else (opening_shares if symbol == opening_symbol else 0)
        others = capital - remaining
        related = Decimal(0)
        sector = None
        if manager and actionable:
            sector = exposure_group(symbol)
            related = sum((reserve for ticker, (_, reserve) in outstanding.items()
                           if ticker != symbol and exposure_group(ticker) == sector), Decimal(0))
        if paper_book is not None and actionable:
            for ticker, shares in held_now.items():
                if ticker != symbol:
                    value = Decimal(str(marked[ticker])) * shares
                    others += value
                    if manager and exposure_group(ticker) == sector:
                        related += value
        missing_valuation = False
        if actionable and opening_shares and symbol != opening_symbol:
            try:
                mark = news_signal_risk.reference_close(opening_symbol, history(opening_symbol, observed)[0], observed.isoformat())
                holding_value = Decimal(str(mark)) * opening_shares
                others += holding_value
                if manager and exposure_group(opening_symbol) == sector:
                    related += holding_value
            except ValueError:
                missing_valuation = True
        result = news_signal_risk.evaluate_event(
            event, as_of=observed.isoformat(), bars=bars,
            portfolio={"cash": float(remaining), "held_shares": held, "other_exposure": float(others),
                       "related_exposure": float(related)}, manager=manager, policy=policy,
        )
        strategy, risk = result["strategy"], result["risk"]
        intent = None
        if risk["status"] == "approved":
            reason = None
            if missing_valuation:
                reason = "unpriced_opening_holding"
            elif event["event_id"] in handled_events:
                reason = "duplicate_event"
            elif symbol in outstanding:
                reason = "outstanding_proposal_for_symbol"
            expiry = min(observed + timedelta(hours=24), _stamp(event["published_at"]) +
                         timedelta(hours=news_signal_risk.DEFAULT_POLICY["max_event_age_hours"]))
            if expiry <= observed:
                reason = "expired_evidence"
            elif decision_at and source.get("archive") == "daily_equity_snapshot":
                from .news_signal_market import proposal_session
                market_window = proposal_session(source, observed.isoformat(), expiry.isoformat())
                if not market_window or not market_window.get("valid_before_expiry"):
                    reason = "no_executable_session" if market_window else "unverified_price"
            if reason:
                risk = dict(risk, status="blocked", reason=reason, quantity=0, position_value=0,
                            estimated_cash_required=0, limit_reasons=[reason])
                if manager and (receipt := risk.get("manager")):
                    receipt.update(final_weight_pct=receipt["inputs"]["current_weight_pct"], binding_limits=[reason])
            else:
                # The ledger reserves a BUY budget. A proposal never creates a position, a fill, or SELL proceeds.
                side = strategy["action"]
                required = Decimal(str(risk["estimated_cash_required"]))
                if (risk["quantity"] <= 0 or not required.is_finite() or side not in ("buy", "sell")
                        or (side == "buy" and not 0 < required <= remaining)
                        or (side == "sell" and (risk["quantity"] > held or required != 0))):
                    raise ValueError("擬單與歷史假設帳戶的可用金額或持倉不符。")
                intent = dict(status="proposed", side=side, symbol=symbol, quantity=risk["quantity"],
                              entry_price=risk["entry_price"], stop_loss=risk["stop_loss"], take_profit=risk["take_profit"],
                              reserved_cash=float(required), as_of=observed.isoformat() if decision_at else event["available_at"],
                              evidence_id=event["evidence_id"],
                              event_id=event["event_id"], policy_version=MANAGED_VERSION if manager else VERSION,
                              strategy_version=strategy["version"],
                              expires_at=expiry.isoformat(), reserved_shares=risk["quantity"] if side == "sell" else 0)
                if event.get("event_type") == "weekly_sector_news":
                    intent.update(strategy_kind="sector_etf", decision_cutoff=event["decision_cutoff"],
                                  evidence_ids=event["evidence_ids"], evidence=event["evidence"],
                                  replaces_target=event.get("replaces_target"))
                if manager:
                    intent.update(manager=risk["manager"], sector_etf=sector,
                                  research_report=event["research_report"])
                intent["id"] = _id("NI-", intent)
                remaining -= required
                handled_events.add(event["event_id"])
                outstanding[symbol] = (expiry, required)
        records.append(dict(event=event, strategy=strategy, risk=risk, intent=intent, price_source=source))
        counts["events"] += 1
        counts["signals"] += int(strategy["action"] in ("buy", "sell"))
        if intent:
            counts["intents"] += 1
        elif risk["status"] == "pending":
            counts["pending"] = counts.get("pending", 0) + 1
        elif risk["status"] == "blocked":
            counts["blocked"] += 1
        else:
            counts["no_action"] += 1
    release_expired(cutoff)
    return records, counts, remaining


def _write_snapshot(snapshot, db):
    run_id = _id("NR-", snapshot)
    previous = db.execute("SELECT snapshot FROM replay_runs WHERE id=?", (run_id,)).fetchone()
    if previous:
        return json.loads(previous[0])
    snapshot = dict(snapshot, id=run_id, created_at=_now())
    summary = {key: value for key, value in snapshot.items() if key != "records"}
    db.execute("INSERT INTO replay_runs VALUES(?,?,?,?)", (run_id, snapshot["created_at"], _json(summary), _json(snapshot)))
    for row in snapshot["records"]:
        if intent := row["intent"]:
            db.execute("INSERT OR IGNORE INTO execution_intents VALUES(?,?)", (intent["id"], _json(intent)))
            db.execute("INSERT INTO run_intents VALUES(?,?)", (run_id, intent["id"]))
    return snapshot


def _save(snapshot, path):
    with closing(_connect(path)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if snapshot.get("scope") == "scheduled":
            state = _schedule(db)
            if not state["enabled"] or snapshot["observed_from"] != state["started_at"]:
                raise ValueError("排程已關閉或重設，已取消此批擬單。")
        return _write_snapshot(snapshot, db)


def replay(start_date=DEFAULT_DAY, end_date=DEFAULT_DAY, capital=DEFAULT_CAPITAL, use_model=True,
           opening_symbol=None, opening_shares=0, *, managed=False,
           path=None, observed_from=None, observed_until=None, known_topics=None):
    first, last = _date(start_date), _date(end_date)
    now = _stamp(observed_until or _now())
    upper = min(now, datetime.combine(last, time.max, timezone.utc))
    lower = _stamp(observed_from) if observed_from else None
    if first > last or last > now.date() or (not lower and (last-first).days > 365):
        raise ValueError("請選擇已發生的日期，單次手動重播最多 366 天。")
    if type(use_model) is not bool or type(managed) is not bool:
        raise ValueError("新聞主題標記選項須為布林值。")
    if type(opening_shares) is not int or not 0 <= opening_shares <= 10000000:
        raise ValueError("期初持股須為非負整數，最多一千萬股。")
    from . import news_signal_market
    if opening_symbol is not None and not (news_signal_market.symbol_pool(opening_symbol) if managed
                                           else opening_symbol in news_signal_risk.EVENT_TYPES):
        raise ValueError("請選擇此研究模式支援的期初持倉標的。")
    if opening_shares and not opening_symbol:
        raise ValueError("有期初持股時須指定股票。")
    if not opening_shares:
        opening_symbol = None
    amount = _cash(capital)
    coverage = {}
    events = news_signal_events.collect_events(start_date, end_date, use_model=use_model and not managed, coverage=coverage,
                                               observed_from=observed_from, observed_until=upper, known_topics=known_topics,
                                               managed=managed)
    if managed:
        from itertools import groupby
        from .news_signal_dispatch import dispatch
        from .investment_research import flag_conflicting_disclosures
        for when, group in groupby(events, key=lambda e: _stamp(e["available_at"])):
            batch = list(group)
            dispatch(batch, events, when, lambda stats: None)
            flag_conflicting_disclosures(batch, events, as_of=when)
    policy = manager_policy() if managed else dict(news_signal_risk.DEFAULT_POLICY)
    records, counts, remaining = _calculate(events, amount, opening_symbol, opening_shares, upper,
                                             manager=managed, policy=policy)
    result = dict(mode=MODE, policy_version=MANAGED_VERSION if managed else VERSION, start_date=start_date, end_date=end_date,
                  capital=float(amount), use_model=use_model or managed, currency="USD", counts=counts,
                  remaining_cash=float(remaining), reserved_cash=float(amount-remaining), records=records,
                  scope="scheduled" if lower else "manual", observed_from=observed_from,
                  opening_symbol=opening_symbol, opening_shares=opening_shares,
                  risk_policy=policy, coverage=coverage)
    return _save(result, path or DB_PATH)


def list_runs(path=None):
    path = Path(path or DB_PATH)
    if not path.is_file():
        return []
    with closing(_read(path)) as db:
        rows = [json.loads(row[0]) for row in db.execute(
            "SELECT summary FROM replay_runs ORDER BY created_at DESC, id DESC LIMIT 30")]
        if rows and not any(r["counts"]["intents"] for r in rows):
            older = db.execute("""SELECT summary FROM replay_runs r WHERE EXISTS
                (SELECT 1 FROM run_intents i WHERE i.run_id=r.id)
                ORDER BY r.created_at DESC,r.id DESC LIMIT 1""").fetchone()
            if older:
                rows.append(json.loads(older[0]))
        return rows


def get_run(key, path=None):
    path = Path(path or DB_PATH)
    if not path.is_file():
        return None
    with closing(_read(path)) as db:
        row = db.execute("SELECT snapshot FROM replay_runs WHERE id=?", (key,)).fetchone()
    if not row:
        return None
    saved = json.loads(row[0])
    if saved.get("scope") == "auto_run":
        from .news_signal_market import proposal_session
        for record in saved["records"]:
            intent = record.get("intent")
            if intent:
                record["market_session"] = proposal_session(record["price_source"], intent["as_of"], intent["expires_at"])
    return saved


def _schedule(db):
    row = db.execute("SELECT * FROM collection_schedule WHERE singleton=1").fetchone() if db else None
    if row:
        return dict(enabled=bool(row["enabled"]), started_at=row["started_at"], last_batch=row["last_batch"],
                    last_run_id=row["last_run_id"], last_error=row["last_error"])
    return dict(enabled=False, started_at=None, last_batch=None, last_run_id=None, last_error=None)


def schedule_status(path=None):
    from . import vibe_daily
    path = Path(path or DB_PATH)
    from . import news_signal_auto
    master = news_signal_auto.status(path)
    if master["enabled"]:
        cycle = master.get("last_cycle") or {}
        return dict(enabled=True, daily_enabled=True, feed_enabled=True, auto_managed=True,
                    started_at=master["started_at"], last_batch=cycle.get("finished_at"),
                    last_run_id=cycle.get("run_id"), last_error=master.get("last_error"))
    state = _schedule(None)
    if path.is_file():
        with closing(_read(path)) as db:
            state = _schedule(db)
    cfg = vibe_daily.settings()
    return dict(state, daily_enabled=cfg["enabled"], feed_enabled=cfg["feed_enabled"])


def set_schedule(enabled, path=None):
    if type(enabled) is not bool:
        raise ValueError("排程選項須為布林值。")
    with closing(_connect(path or DB_PATH)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        state = _schedule(db)
        if state["enabled"] != enabled:
            if enabled:
                db.execute("INSERT OR REPLACE INTO collection_schedule VALUES(1,1,?,NULL,NULL,NULL)", (_now(),))
            else:
                db.execute("UPDATE collection_schedule SET enabled=0 WHERE singleton=1")
    return schedule_status(path)


def after_collection(batch, *, use_model=False, path=None):
    """Replay observations since opt-in after the existing daily public-feed collector commits its batch."""
    target = Path(path or DB_PATH)
    if not batch or not target.is_file():
        return None
    with closing(_read(target)) as db:
        state = _schedule(db)
    if not state["enabled"] or state["last_batch"] == batch:
        return None
    start = state["started_at"]
    if _stamp(batch) < _stamp(start):
        return None
    now = _now()
    # Only include locally observed evidence. Reconstruct reservations from opt-in, including across restarts.
    try:
        previous = get_run(state["last_run_id"], target) if state["last_run_id"] and use_model else None
        topics = {row["event"]["evidence_id"]: row["event"] for row in previous["records"]} if previous else None
        result = replay(start_date=_stamp(start).date().isoformat(), end_date=_stamp(now).date().isoformat(),
                        use_model=use_model, path=target, observed_from=start, observed_until=now, known_topics=topics)
    except Exception as exc:
        with closing(_connect(target)) as db, db:
            db.execute("UPDATE collection_schedule SET last_error=? WHERE singleton=1 AND enabled=1 AND started_at=?",
                       (type(exc).__name__, start))
        raise
    with closing(_connect(target)) as db, db:
        db.execute("""UPDATE collection_schedule SET last_batch=?,last_run_id=?,last_error=NULL
                      WHERE singleton=1 AND enabled=1 AND started_at=? AND (last_batch IS NULL OR last_batch<?)""",
                   (batch, result["id"], start, batch))
    return result["id"]
