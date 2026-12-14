"""Persistent desktop controller for daily public research and local order proposals."""
from contextlib import closing, contextmanager
from datetime import datetime, time, timedelta, timezone
from pathlib import Path
from threading import Event
import json
import logging
import os

from . import news_signal_replay as ledger
from .investment_research import POLICY as STOCK_POLICY
from .news_sector_strategy import RESEARCH_POLICY
from .news_risk_manager import VERSION as MANAGER_VERSION

HK = timezone(timedelta(hours=8))
WAKE = Event()
_SCHEMA = """
CREATE TABLE IF NOT EXISTS auto_control (id INTEGER PRIMARY KEY CHECK(id=1), value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS auto_seen (evidence_id TEXT PRIMARY KEY, run_id TEXT NOT NULL, retry INTEGER NOT NULL);
CREATE TABLE IF NOT EXISTS auto_proposals (event_id TEXT PRIMARY KEY, intent_id TEXT UNIQUE NOT NULL REFERENCES execution_intents(id));
CREATE TABLE IF NOT EXISTS auto_sector_scans (
    cutoff TEXT PRIMARY KEY, decision TEXT NOT NULL, final INTEGER NOT NULL, desired_target TEXT NOT NULL
);
"""
STRATEGY_VERSIONS = {"stock": STOCK_POLICY, "sector": RESEARCH_POLICY, "risk_manager": MANAGER_VERSION}
RETRY_PRICES = {"missing_session","stale_price","outside_verified_calendar","insufficient_history",
                "missing_price_archive","market_snapshot_unavailable","unverified_price","risk_manager_unavailable"}


class ModeChanged(Exception):
    pass


def _now():
    return datetime.now(timezone.utc)


def _next_morning(now):
    due = datetime.combine(now.astimezone(HK).date(), time(8), HK)
    if due <= now:
        due += timedelta(days=1)
    return due.astimezone(timezone.utc).isoformat()


def _default():
    return dict(enabled=False, state="manual", heartbeat_at=None, next_due_at=None, last_error=None,
                current_stage=None, started_at=None, last_cycle=None, progress={}, daily_hour_hk=8,
                strategy_versions=dict(STRATEGY_VERSIONS))


def _load(db):
    row = db.execute("SELECT value FROM auto_control WHERE id=1").fetchone()
    return dict(json.loads(row[0]), strategy_versions=dict(STRATEGY_VERSIONS)) if row else _default()


def _store(db, state):
    db.execute("INSERT OR REPLACE INTO auto_control VALUES(1,?)", (ledger._json(state),))


def status(path=None):
    path = Path(path or ledger.DB_PATH)
    if not path.is_file():
        return _default()
    with closing(ledger._read(path)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='auto_control'").fetchone():
            return _default()
        return _load(db)


@contextmanager
def _write(path):
    with closing(ledger._connect(path)) as db, db:
        db.executescript(_SCHEMA)
        db.execute("BEGIN IMMEDIATE")
        yield db


def set_enabled(enabled, path=None):
    if type(enabled) is not bool:
        raise ValueError("請選擇手動或自動運行模式。")
    now = _now().isoformat()
    with _write(path or ledger.DB_PATH) as db:
        state = _load(db)
        if state["enabled"] != enabled:
            state.update(enabled=enabled, state="queued" if enabled else "manual", started_at=now if enabled else None,
                         next_due_at=now if enabled else None, last_error=None, progress={}, current_stage=None)
            _store(db, state)
    WAKE.set()
    return state


def request_run(path=None):
    with _write(path or ledger.DB_PATH) as db:
        state = _load(db)
        if not state["enabled"]:
            raise ValueError("先選擇自動運行模式。")
        if state["state"] != "running":
            state.update(state="queued", next_due_at=_now().isoformat())
            _store(db, state)
    WAKE.set()
    return state


@contextmanager
def _machine_lock(path):
    # A process exit releases this OS lock even if the last persisted stage says running.
    with path.with_suffix(".auto.lock").open("a+b") as stream:
        if stream.tell() == 0:
            stream.write(b"1")
            stream.flush()
        stream.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            yield False
            return
        yield True


def _guard(state, generation):
    if not state["enabled"] or state["started_at"] != generation:
        raise ModeChanged()


def _progress(path, generation, stage, progress):
    with _write(path) as db:
        state = _load(db)
        _guard(state, generation)
        state.update(heartbeat_at=_now().isoformat(), state="running", current_stage=stage, progress=progress)
        _store(db, state)


def _daily_brief(now):
    from . import vibe_daily as daily, vibe_daily_store as store
    day = daily._last_due(now).isoformat()
    with store.db(write=True) as db:
        old = db.execute("SELECT brief_id FROM scheduled WHERE day=?", (day,)).fetchone()
    if old:
        return old[0]
    # The daily brief uses its 08:00 cutoff. The auto research receipt carries the model's individual tool calls.
    report = daily.run(day, use_model=False)
    with store.db(write=True) as db:
        db.execute("INSERT OR IGNORE INTO scheduled VALUES(?,?)", (day, report["id"]))
        return db.execute("SELECT brief_id FROM scheduled WHERE day=?", (day,)).fetchone()[0]


def _weekly_sector(path, now):
    """Review a closed seven-day window. Issue once before its first NYSE regular open."""
    from . import news_sector_strategy as sector, news_signal_events, news_signal_market
    cutoff = sector.latest_cutoff(now)
    key = cutoff.isoformat()
    with closing(ledger._read(path)) as db:
        row = db.execute("SELECT decision, final FROM auto_sector_scans WHERE cutoff=?", (key,)).fetchone()
        previous = db.execute("SELECT desired_target FROM auto_sector_scans WHERE final=1 AND cutoff<? "
                              "ORDER BY cutoff DESC LIMIT 1", (key,)).fetchone()
    prior = previous[0] if previous else "CASH"
    saved = json.loads(row[0]) if row else {}
    if row and row[1]:
        return dict(saved, already_processed=True), [], None
    opening = news_signal_market.weekly_entry_open(cutoff)
    release = datetime.combine(opening.astimezone(HK).date(), time(8), HK)
    info = dict(cutoff=key, entry_open=opening.isoformat(), issue_from=release.isoformat(),
                prior_target=prior, policy=STRATEGY_VERSIONS["sector"], evidence=[])
    if now < release:
        return dict(info,status="waiting",reason="first_session_morning"), [], None
    if now >= opening:
        return dict(info,status="missed",reason="entry_open_passed"), [], None
    if saved.get("policy") == RESEARCH_POLICY and saved.get("status") in {"selected","hold"}:
        selection = saved
    else:
        lower = sector.latest_cutoff(cutoff - timedelta(days=1))
        events = news_signal_events.collect_events(lower.date().isoformat(), cutoff.date().isoformat(),
                                                  observed_from=lower, observed_until=cutoff)
        selection = sector.select_sector(events,cutoff,require_direct=True)
    receipt = info | {k:v for k,v in selection.items() if k!="event"}
    received = _now()
    if received >= opening:
        return dict(receipt, status="missed",reason="entry_open_passed"), [], None
    target = receipt.get("target") if receipt.get("status")=="selected" else prior
    issues = []
    if target != prior:
        # A sell recommendation goes through risk too. Unfilled proposals do not create inventory.
        if prior != "CASH":
            issues.append(sector.make_event(receipt, received, symbol=prior, direction="sell"))
        if target != "CASH":
            issues.append(sector.make_event(receipt, received))
        for issue in issues:
            issue["replaces_target"] = prior
    disposition = "awaiting_retry" if receipt["status"]=="retry" else "proposed_change" if issues else "unchanged_target"
    receipt["disposition"] = disposition
    return receipt, issues, (key, target)



def _cycle(path, generation, started):
    from .local_trading_desk import current_trace, dispatch
    from . import news_signal_channels, news_signal_dispatch, news_signal_events, news_signal_market, news_signal_risk
    progress = {"started_at": started.isoformat()}
    if trace := current_trace():
        progress["trace_id"] = trace
    _progress(path, generation, "market", progress)
    try:
        progress["market"] = news_signal_market.refresh_market()
    except (OSError, ValueError, RuntimeError) as exc:
        progress["market"] = dict(news_signal_market.market_status(), refresh_error=str(exc)[:180])
    try:
        progress["sector_market"] = news_signal_market.refresh_market(symbols=news_signal_market.SECTOR_SYMBOLS)
    except (OSError, ValueError, RuntimeError) as exc:
        progress["sector_market"] = dict(news_signal_market.market_status(symbols=news_signal_market.SECTOR_SYMBOLS),
                                         refresh_error=str(exc)[:180])
    _progress(path, generation, "channels", progress)
    progress["channels"] = dispatch("News", "news.collect_public_sources", {"as_of": started.isoformat()},
                                    news_signal_channels.refresh)
    _progress(path, generation, "analysis", progress)
    now = _now()
    lower = max(ledger._stamp(generation).replace(hour=0, minute=0, second=0, microsecond=0), now-timedelta(hours=72))
    coverage = {}
    context = news_signal_events.collect_events(lower.date().isoformat(), now.date().isoformat(), coverage=coverage,
                                                observed_from=lower, observed_until=now, managed=True)
    seen_prefix = ledger.MANAGED_VERSION + ":"
    with closing(ledger._read(path)) as db:
        done = {r[0][len(seen_prefix):] for r in db.execute(
            "SELECT evidence_id FROM auto_seen WHERE retry=0 AND evidence_id LIKE ?", (seen_prefix+"%",))}
        prior = [json.loads(r[0]) for r in db.execute(
            "SELECT e.record FROM execution_intents e JOIN auto_proposals p ON e.id=p.intent_id")]
    pending = [e for e in context if e["evidence_id"] not in done]

    def update(stats):
        progress["analysis"] = stats
        _progress(path, generation, "analysis", progress)

    stats = dispatch("A1", "research.review_public_evidence",
                     {"as_of": now.isoformat(), "events": len(pending)},
                     lambda: news_signal_dispatch.dispatch(pending, context, now, update))
    from .investment_research import flag_conflicting_disclosures
    flag_conflicting_disclosures(pending, context, as_of=now)
    stats["already_processed"] = len(context) - len(pending)
    _progress(path, generation, "strategy", progress)
    try:
        weekly, sector_events, sector_state = dispatch("A3", "strategy.weekly_sector_news",
            {"as_of": now.isoformat()}, lambda: _weekly_sector(path, _now()))
    except (ValueError, OSError, RuntimeError) as exc:
        weekly, sector_events, sector_state = dict(status="retry",reason=str(exc)[:180], evidence=[]), [], None
    progress["sector"] = weekly
    _progress(path, generation, "risk", progress)
    extra_symbols = sorted({e["symbol"] for e in [*pending, *sector_events]
                            if e.get("direction") in ("buy", "sell") and e.get("symbol")
                            and news_signal_market.symbol_pool(e["symbol"]) == (e["symbol"],)})
    extra_market = {}
    for ticker in extra_symbols:
        try:
            extra_market[ticker] = news_signal_market.refresh_market(symbols=(ticker,))
        except (OSError, ValueError, RuntimeError) as exc:
            extra_market[ticker] = dict(news_signal_market.market_status(symbols=(ticker,)), refresh_error=str(exc)[:180])
    progress["candidate_market"] = extra_market
    decision = _now()
    from .automation_book import current_news
    paper_book = current_news() if path.resolve() == Path(ledger.DB_PATH).resolve() else None
    capital = (ledger.Decimal(str(paper_book["cash"])) if paper_book is not None
               else ledger._cash(ledger.DEFAULT_CAPITAL))
    if sector_events and decision >= ledger._stamp(weekly["entry_open"]):
        weekly.update(status="missed", disposition="entry_open_passed")
        sector_events, sector_state = [], None
    pending.extend(sector_events)
    policy = ledger.manager_policy()
    records, counts, remaining = dispatch("A3", "strategy.evaluate_news_signals",
        {"as_of": decision.isoformat(), "event_count": len(pending)},
        lambda: ledger._calculate(pending, capital, None, 0, decision, manager=True, policy=policy,
                                  decision_at=decision, prior_intents=prior, paper_book=paper_book))
    sector_retry = weekly.get("status")=="retry"
    if sector_events:
        decisions = [r for r in records if r["event"].get("event_type")=="weekly_sector_news"]
        sector_retry = any(r["risk"]["reason"] in RETRY_PRICES for r in decisions)
        weekly.update(disposition="drafted" if any(r["intent"] for r in decisions) else "risk_blocked",
                      risk_decisions=[dict(symbol=r["event"]["symbol"],action=r["strategy"]["action"],
                                           reason=r["risk"]["reason"],intent_id=r["intent"]["id"] if r["intent"] else None)
                                      for r in decisions])
        if sector_state and weekly.get("target") != "CASH" and not any(
                r["intent"] and r["strategy"]["action"] == "buy" for r in decisions):
            sector_state = (sector_state[0], weekly["prior_target"])
    progress.update(counts=counts, decision_at=decision.isoformat())
    _progress(path, generation, "execution", progress)
    progress["brief_id"] = _daily_brief(decision)
    snapshot = dict(mode="automatic_intents_only", scope="auto_run", policy_version=ledger.MANAGED_VERSION,
                    start_date=lower.date().isoformat(), end_date=decision.date().isoformat(), capital=float(capital),
                    use_model=True, currency="USD", counts=counts, remaining_cash=float(remaining),
                    reserved_cash=float(capital-remaining), records=records, observed_from=lower.isoformat(),
                    decision_at=decision.isoformat(), opening_symbol=None, opening_shares=0,
                    risk_policy=policy, coverage=coverage)
    if paper_book:
        snapshot.update(paper_account=paper_book["account"], paper_version=paper_book["version"],
                        paper_authorized_at=paper_book["since"], paper_head=paper_book["head"],
                        paper_generation=generation, opening_positions=paper_book["positions"])
    snapshot.update(sector=weekly, strategy_versions=dict(STRATEGY_VERSIONS))
    if trace:
        snapshot["trace_id"] = trace
    finished = _now()
    market = progress["market"]
    source_rows = progress["channels"].get("sources", [])
    succeeded = [s for s in source_rows if s.get("status") in ("ok", "empty", "partial", "unchanged")]
    # A ready market snapshot can still lack a required session for an individual symbol.
    record_retry = any(r["risk"]["reason"] in RETRY_PRICES for r in records)
    quote_retry = any(s.get("status") != "ready" for s in extra_market.values())
    critical = stats["failed"] or market.get("status") != "ready" or not succeeded or sector_retry or record_retry or quote_retry
    sector_market = progress["sector_market"]
    degraded = critical or market.get("refresh_error") or sector_market.get("refresh_error") or sector_market.get("status") != "ready" or any(s.get("status") in ("failed","partial","unavailable","error") for s in source_rows)

    def commit_cycle():
        with _write(path) as db:
            state = _load(db)
            _guard(state, generation)
            run = ledger._write_snapshot(snapshot, db)
            if sector_state:
                key, desired = sector_state
                db.execute("INSERT OR REPLACE INTO auto_sector_scans VALUES(?,?,?,?)",
                           (key,ledger._json(weekly),int(not sector_retry),desired))
            for record in records:
                e = record["event"]
                retry = e.get("workflow_status") == "pending_retry" or record["risk"]["reason"] in RETRY_PRICES
                db.execute("INSERT OR REPLACE INTO auto_seen VALUES(?,?,?)", (seen_prefix + e["evidence_id"],run["id"],int(retry)))
                if intent := record["intent"]:
                    db.execute("INSERT INTO auto_proposals VALUES(?,?)", (e["event_id"], intent["id"]))
            progress.update(run_id=run["id"], finished_at=finished.isoformat())
            next_due = _next_morning(finished)
            if critical:
                next_due = min(next_due, (finished+timedelta(minutes=30)).isoformat())
            state.update(state="partial" if degraded else "completed", last_cycle=progress, heartbeat_at=finished.isoformat(),
                         current_stage=None, progress={}, next_due_at=next_due, last_error=None)
            _store(db, state)
        return state

    return dispatch("Execution", "execution.persist_proposals",
                    {"as_of": decision.isoformat(), "intents": counts["intents"]}, commit_cycle)


def tick(path=None, *, desk_factory=None):
    target = Path(path or ledger.DB_PATH)
    old = status(target)
    if not old["enabled"]:
        return old
    with _machine_lock(target) as acquired:
        if not acquired:
            return status(target)
        state = status(target)
        if not state["enabled"]:
            return state
        now = _now()
        if state["state"] != "running" and state["next_due_at"] and ledger._stamp(state["next_due_at"]) > now:
            with _write(target) as db:
                current = _load(db)
                if current["enabled"]:
                    current["heartbeat_at"] = now.isoformat()
                    _store(db, current)
            return current
        generation = state["started_at"]
        try:
            if desk_factory is None:
                return _cycle(target, generation, now)
            with desk_factory().activate():
                return _cycle(target, generation, now)
        except ModeChanged:
            return status(target)
        except Exception as exc:
            logging.exception("Winter automatic research cycle interrupted")
            with _write(target) as db:
                current = _load(db)
                if current["enabled"] and current["started_at"] == generation:
                    current.update(state="failed", last_error=f"{type(exc).__name__}: {str(exc)[:180]}",
                                   next_due_at=(_now()+timedelta(minutes=15)).isoformat(), heartbeat_at=_now().isoformat())
                    _store(db, current)
            return current
