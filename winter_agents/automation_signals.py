"""Durable handoffs. A proposal has no path to a brokerage order."""
from contextlib import closing
from datetime import timedelta
import json
import math
import re
import sqlite3

from . import automation_book as book
from . import news_signal_replay as ledger, news_signal_market, news_signal_auto
from . import strategy_paper, vibe_paper_quotes as cal


def _news_rows(since):
    if not ledger.DB_PATH.is_file():
        return
    with closing(ledger._read(ledger.DB_PATH)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='auto_proposals'").fetchone():
            return
        for row in db.execute("""
            SELECT p.event_id,p.intent_id,e.record,r.snapshot FROM auto_proposals p
            JOIN execution_intents e ON p.intent_id=e.id
            JOIN run_intents i ON i.intent_id=e.id JOIN replay_runs r ON r.id=i.run_id
            WHERE julianday(json_extract(e.record,'$.as_of')) >= julianday(?) ORDER BY r.rowid""", (since,)):
            intent, run = json.loads(row["record"]), json.loads(row["snapshot"])
            if run.get("scope") != "auto_run" or run.get("mode") != "automatic_intents_only":
                continue
            if run.get("paper_authorized_at") != since or run.get("paper_account") != book.NEWS:
                continue
            if (run.get("paper_version") != ledger.MANAGED_VERSION
                    or run.get("strategy_versions") != news_signal_auto.STRATEGY_VERSIONS
                    or run["id"] != ledger._id("NR-", {k:v for k,v in run.items() if k not in ("id","created_at")})
                    or intent["id"] != ledger._id("NI-", {k:v for k,v in intent.items() if k != "id"})
                    or intent["event_id"] != row[0] or intent["id"] != row[1]):
                raise ValueError("invalid_news_receipt")
            found = [r for r in run["records"] if r["intent"] == intent and r["risk"]["status"] == "approved"]
            if len(found) != 1:
                raise ValueError("missing_approved_evidence")
            if book.stamp(intent["as_of"]) < book.stamp(since):
                raise ValueError("unauthorized_news_date")
            yield intent, found[0]["price_source"], run


def news_reason(intent, source, at):
    if (intent.get("status") != "proposed" or intent.get("historical_only")
            or intent.get("policy_version") != ledger.MANAGED_VERSION or intent.get("side") not in ("buy","sell")
            or not re.fullmatch(r"[A-Z]{1,6}(?:-[A-Z])?",intent["symbol"])
            or source.get("symbol") != intent["symbol"] or type(intent["quantity"]) is not int
            or intent["quantity"] <= 0):
        return "invalid_proposal"
    issued, expiry = (book.stamp(intent[k]) for k in ("as_of","expires_at"))
    if not issued <= at < expiry or expiry-issued > timedelta(hours=24):
        return "expired_or_future"
    window = news_signal_market.proposal_session(source, book.iso(at), intent["expires_at"])
    if not window or window.get("valid_before_expiry") is not True:
        return "no_executable_session"
    entry = intent["entry_price"]
    if not math.isfinite(entry) or entry <= 0:
        return "invalid_limit"
    if intent["side"] == "buy":
        if not (0 < (intent["stop_loss"] or 0) < entry < (intent["take_profit"] or 0) < math.inf):
            return "invalid_protection"
    return None


def collect_news():
    account = book.current_news()
    if not account or not news_signal_auto.status()["enabled"]:
        return
    candidates = list(_news_rows(account["since"]))
    if not candidates:
        return
    at = book.now()
    with book.connection(write=True) as db:
        b = book.read(db,book.NEWS)
        if not b["enabled"] or b["since"] != account["since"] or b["halt"]:
            return
        state = news_signal_auto.status()
        if not state["enabled"]:
            return
        initial_head = b["head"]
        for proposal,source,run in candidates:
            key = proposal["id"]
            if book.seen(db,b,key):
                continue
            reason = news_reason(proposal,source,at)
            ticker = proposal["symbol"]
            if ticker in {o["symbol"] for o in b["pending"].values()}:
                reason = "pending_symbol"
            if proposal["side"] == "buy" and ticker in b["positions"]:
                reason = "position_already_open"
            if proposal["side"] == "sell" and ticker not in b["positions"]:
                reason = "nothing_to_sell"
            if (not state.get("started_at") or run.get("paper_generation") != state["started_at"]
                    or run.get("paper_head") != initial_head or run.get("opening_positions") != b["positions"]):
                reason = "stale_news_decision"
            if not reason:
                order = {k:proposal[k] for k in ("id","symbol","entry_price","expires_at","side","quantity",
                                                "stop_loss","take_profit","evidence_id","event_id","strategy_version")}
                b["pending"][key] = dict(order, created=book.iso(at), source="news", commission_bps=10.,
                                         generation=state["started_at"], version=run["paper_version"])
            book.log(db,b,key,reason or "queued",at,symbol=ticker,event_id=proposal["event_id"],
                     evidence=proposal["evidence_id"],version=proposal["strategy_version"],side=proposal["side"],
                     expires=proposal["expires_at"])
        book.save(db,b)


def _strategy(workflow, grant):
    account = "strategy:"+grant["account_id"]
    at = book.now()
    with book.connection(write=True) as db:
        b = book.read(db, account)
        if not b:
            b = book.create(db,account,grant["version_id"],20000.,at,
                            grant["max_position_pct"],grant["max_drawdown_pct"])
        if b["version"] != grant["version_id"]:
            raise ValueError("version_mismatch")
        if b["last_signal"] == cal.latest(at):
            return
    signal = strategy_paper.daily_signal(workflow,grant["grant_id"],now=at,positions=b["positions"])
    at = book.now()
    with book.connection(write=True, registry=workflow.path) as db:
        checked = strategy_paper.validated_grant(workflow,grant["grant_id"])
        current = book.read(db,account)
        if (current["head"] != b["head"] or current["positions"] != b["positions"]
                or signal["version_id"] != checked["version_id"] or signal["account_id"] != checked["account_id"]
                or signal["grant_id"] != grant["grant_id"] or signal["scope"] != strategy_paper.SCOPE):
            raise ValueError("paper_decision_changed")
        if book.seen(db,current,signal["signal_id"]):
            return
        opening = cal.opens(signal["trade_date"])
        if (opening <= at or signal["session"] != cal.latest(at)
                or cal.following(signal["session"]) != signal["trade_date"]):
            raise ValueError("missed_entry_open")
        current.update(max_position_pct=checked["max_position_pct"],max_drawdown_pct=checked["max_drawdown_pct"])
        for ticker,pct in signal["targets"].items():
            if not 0 <= pct <= current["max_position_pct"]:
                raise ValueError("paper_allocation_exceeded")
            key = signal["signal_id"]+":"+ticker
            current["pending"][key] = dict(id=key, source="strategy", symbol=ticker, created=book.iso(at),
                expires_at=book.iso(opening+timedelta(minutes=4)), opening=book.iso(opening),
                grant_id=signal["grant_id"], version=signal["version_id"], target_pct=pct,
                commission_bps=signal["commission_bps"], slippage_bps=signal["slippage_bps"])
        current["last_signal"] = signal["session"]
        book.log(db,current,signal["signal_id"],signal["status"],at,**signal)
        book.save(db,current)


def collect_strategies(workflow):
    failures = []
    for grant in strategy_paper.snapshot(workflow)["grants"]:
        if not grant["active"]:
            continue
        try:
            _strategy(workflow, grant)
        except (ValueError, OSError, ArithmeticError, KeyError, sqlite3.Error, TypeError) as err:
            reason = str(err) if re.fullmatch("[a-z_]{1,64}",str(err)) else type(err).__name__
            if reason == "weekly_decision_not_due":
                continue
            if reason == "missed_entry_open":
                at = book.now()
                with book.connection(write=True) as db:
                    b = book.read(db, "strategy:"+grant["account_id"])
                    day = cal.latest(at)
                    if b and b["last_signal"] != day:
                        b["last_signal"] = day
                        book.log(db,b,"missed:"+day,reason,at,session=day)
                        book.save(db,b)
                continue
            failures.append(grant["account_id"]+":"+reason)
    return failures
