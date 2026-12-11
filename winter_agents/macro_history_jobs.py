"""Bounded 2025 macro replay requests, isolated from the forward account and credentials."""
from contextlib import closing, contextmanager
from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING
import json
import math
from pathlib import Path
import re
import sqlite3
from threading import Lock, Thread
from time import monotonic, sleep
from zoneinfo import ZoneInfo

from . import macro_research, macro_research_model as model_api, research_budget
from .news_signal_auto import _machine_lock


MODEL = "gpt-6.2-sol"
PATH = Path(__file__).resolve().parents[1] / "engine/memory_training/private/macro_history_jobs.sqlite3"
NY = ZoneInfo("America/New_York")
_thread_lock = Lock()
_thread = None
_SCHEMA = """
CREATE TABLE IF NOT EXISTS jobs(
    id TEXT PRIMARY KEY, dataset_sha256 TEXT NOT NULL, cap INTEGER, frequency TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS requests(
    job TEXT NOT NULL REFERENCES jobs(id), as_of TEXT NOT NULL, period TEXT NOT NULL,
    stage TEXT NOT NULL, context TEXT NOT NULL, state TEXT NOT NULL, cost INTEGER NOT NULL DEFAULT 0,
    answer TEXT, receipt TEXT, reason TEXT, PRIMARY KEY(job,as_of,stage), UNIQUE(job,period,stage));
"""


def _money(usd):
    return int((Decimal(str(usd)) * 1_000_000).to_integral_value(rounding=ROUND_CEILING))


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _time(value):
    moment = datetime.fromisoformat(value)
    if moment.utcoffset() is None:
        raise ValueError("timezone_required")
    return moment.astimezone(timezone.utc)


@contextmanager
def _db(*, write=False):
    with closing(sqlite3.connect(PATH.resolve().as_uri() + ("?mode=rw" if write else "?mode=ro"),
                                uri=True, timeout=15)) as db, db:
        db.row_factory = sqlite3.Row
        if write:
            db.execute("PRAGMA foreign_keys=ON")
            db.execute("BEGIN IMMEDIATE")
        yield db


def approve(job_id, dataset_sha256, max_usd, frequency):
    """Explicitly approve one immutable dataset, annual USD total and sampling frequency."""
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,96}", job_id) or not re.fullmatch(r"[a-fA-F0-9]{64}", dataset_sha256):
        raise ValueError("invalid_replay_identity")
    if max_usd is not None and (type(max_usd) not in (int, float) or not math.isfinite(max_usd) or max_usd <= 0):
        raise ValueError("invalid_annual_budget")
    if frequency not in ("weekly", "daily", "hourly", "event"):
        raise ValueError("invalid_frequency")
    PATH.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(PATH, timeout=15)) as db:
        db.executescript(_SCHEMA)
    values = (job_id, dataset_sha256.lower(), None if max_usd is None else _money(max_usd), frequency)
    with _db(write=True) as db:
        db.execute("INSERT OR IGNORE INTO jobs VALUES(?,?,?,?)", values)
        if tuple(db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()) != values:
            raise ValueError("existing_approval_differs")


def _validate(stage, context, as_of):
    if not isinstance(context, dict) or _time(context["as_of"]) != as_of or as_of.astimezone(NY).year != 2025:
        raise ValueError("invalid_replay_date")
    if stage not in ("research", "strategy"):
        raise ValueError("invalid_replay_stage")
    fields = ({"as_of", "evidence", "paper_positions", "universe"} if stage == "research" else
              {"as_of", "idea", "evidence", "subsequent_events", "market_reference", "paper_account"})
    if set(context) != fields or not 1 <= len(context["evidence"]) <= 16 or len(context.get("subsequent_events", [])) > 8:
        raise ValueError("invalid_replay_context")
    account = context["paper_positions" if stage == "research" else "paper_account"]
    if not isinstance(account, dict) or not isinstance(account.get("positions"), dict):
        raise ValueError("invalid_paper_account")
    for row in [*context["evidence"], *context.get("subsequent_events", [])]:
        if not row.get("id") or not row.get("quote") or len(row["quote"]) > 1400:
            raise ValueError("invalid_replay_evidence")
        if not row.get("available_at") or any(_time(row[k]) > as_of for k in ("published_at", "available_at", "processed_at") if row.get(k)):
            raise ValueError("future_or_undated_evidence")
    if stage == "research":
        if context["universe"] != model_api.universe(context["evidence"], account["positions"]):
            raise ValueError("research_universe_differs")
    else:
        quote = context["market_reference"]
        if (quote.get("symbol") != context["idea"]["symbol"] or _time(quote["as_of"]) > as_of
                or (quote.get("daily_as_of") and _time(quote["daily_as_of"]) > as_of)
                or type(quote.get("price")) not in (int, float) or not math.isfinite(quote["price"]) or quote["price"] <= 0):
            raise ValueError("invalid_historical_quote")


def enqueue(job_id, as_of, stage, context):
    """Idempotently enqueue the normal macro research or strategy context for one decision."""
    instant = _time(as_of)
    _validate(stage, context, instant)
    encoded = _json(context)
    if len(encoded.encode()) > 100_000:
        raise ValueError("oversized_replay_context")
    stamp, local = instant.isoformat(), instant.astimezone(NY)
    with _db(write=True) as db:
        job = db.execute("SELECT frequency FROM jobs WHERE id=?", (job_id,)).fetchone()
        if not job:
            raise ValueError("missing_replay_approval")
        period = {"daily": local.date().isoformat(), "weekly": local.strftime("%G-W%V"),
                  "event": stamp, "hourly": instant.strftime("%Y-%m-%dT%H")}[job[0]]
        if stage == "strategy":
            research = db.execute("SELECT state,answer,context FROM requests WHERE job=? AND as_of=? AND stage='research'",
                                  (job_id, stamp)).fetchone()
            if not research or research["state"] != "done":
                raise ValueError("missing_research_receipt")
            idea = json.loads(research["answer"])
            previous = json.loads(research["context"])
            retained = [e for e in previous["evidence"] if e["id"] in idea["evidence_ids"]]
            if (idea != context["idea"] or idea["action"] != "investigate"
                    or retained != context["evidence"] or previous["paper_positions"] != context["paper_account"]):
                raise ValueError("strategy_research_mismatch")
        existing = db.execute("SELECT as_of,context FROM requests WHERE job=? AND period=? AND stage=?",
                              (job_id, period, stage)).fetchone()
        if existing:
            if tuple(existing) != (stamp, encoded):
                raise ValueError("replay_period_already_used")
            return
        db.execute("INSERT INTO requests(job,as_of,period,stage,context,state) VALUES(?,?,?,?,?,'queued')",
                   (job_id, stamp, period, stage, encoded))


def result(job_id, as_of, stage):
    with _db() as db:
        row = db.execute("SELECT state,answer,receipt,reason FROM requests WHERE job=? AND as_of=? AND stage=?",
                         (job_id, _time(as_of).isoformat(), stage)).fetchone()
        if row is None:
            return None
        return dict(state=row["state"], answer=json.loads(row["answer"]) if row["answer"] else None,
                    receipt=json.loads(row["receipt"]) if row["receipt"] else None, reason=row["reason"])


def summary(job_id):
    with _db() as db:
        row = db.execute("SELECT * FROM jobs WHERE id=?", (job_id,)).fetchone()
        if row is None:
            raise ValueError("missing_replay_approval")
        used = db.execute("SELECT COALESCE(SUM(cost),0) FROM requests WHERE job=?", (job_id,)).fetchone()[0]
        counts = dict(db.execute("SELECT state,COUNT(*) FROM requests WHERE job=? GROUP BY state", (job_id,)))
        return dict(model=MODEL, dataset_sha256=row["dataset_sha256"], frequency=row["frequency"],
                    cap_usd=None if row["cap"] is None else row["cap"] / 1_000_000,
                    charged_or_reserved_usd=used / 1_000_000, states=counts)


def _process():
    """Own one send with the machine lock; interrupted paid requests keep their full reservation."""
    with _machine_lock(PATH) as acquired:
        if not acquired:
            return False
        with _db(write=True) as db:
            db.execute("UPDATE requests SET state='uncertain',reason='interrupted_send' WHERE state='sending'")
            row = db.execute("""SELECT r.rowid AS request_id,r.*,j.cap FROM requests r JOIN jobs j ON j.id=r.job
                    WHERE state='queued' AND NOT EXISTS(SELECT 1 FROM requests b WHERE b.job=r.job
                    AND b.state IN ('uncertain','blocked','failed')) ORDER BY r.rowid LIMIT 1""").fetchone()
            if not row:
                return False
            connection = macro_research._connection()
            if not connection or connection[0] != MODEL:
                return False
            key = connection[1]
            request_id, stage, job, stamp = row["request_id"], row["stage"], row["job"], row["as_of"]
            try:
                context = json.loads(row["context"])
                _validate(stage, context, _time(stamp))
                payload, ceiling_usd = model_api.request(stage, MODEL, key, context)
                ceiling = _money(ceiling_usd)
            except (ValueError, TypeError, KeyError):
                db.execute("UPDATE requests SET state='failed',reason='invalid_request' WHERE rowid=?", (request_id,))
                return True
            used, round_used = db.execute("""SELECT COALESCE(SUM(cost),0),
                COALESCE(SUM(CASE WHEN as_of=? THEN cost ELSE 0 END),0) FROM requests WHERE job=?""", (stamp, job)).fetchone()
            if ((row["cap"] is not None and used + ceiling > row["cap"])
                    or round_used + ceiling > _money(research_budget.task_limit())):
                db.execute("UPDATE requests SET state='blocked',reason='replay_budget' WHERE rowid=?", (request_id,))
                return True
            db.execute("UPDATE requests SET state='sending',cost=? WHERE rowid=?", (ceiling, request_id))
        try:
            answer, receipt = model_api.send(payload, key)
        except Exception as error:
            status = getattr(error, "http_status", None)
            rejected = status in (401, 403, 429)
            state, reason = ("failed", f"provider_http_{status}") if rejected else ("uncertain", "provider_unconfirmed")
            with _db(write=True) as db:
                db.execute("UPDATE requests SET state=?,reason=?,cost=? WHERE rowid=?",
                           (state, reason, 0 if rejected else ceiling, request_id))
            return True
        charged = _money(receipt.get("upper_usd", ceiling_usd))
        if charged > ceiling or charged < 0:
            with _db(write=True) as db:
                db.execute("UPDATE requests SET state='blocked',reason='usage_overrun',cost=?,receipt=? WHERE rowid=?",
                           (max(charged, ceiling), _json(receipt), request_id))
            return True
        try:
            if stage == "research":
                answer = model_api.validate_idea(answer, context)
            else:
                held = context["paper_account"]["positions"].get(context["idea"]["symbol"], 0)
                answer = model_api.validate_strategy(answer, context["market_reference"], held)
        except (ValueError, TypeError, KeyError):
            with _db(write=True) as db:
                db.execute("UPDATE requests SET state='invalid',reason='invalid_response',cost=?,receipt=? WHERE rowid=?",
                           (charged, _json(receipt), request_id))
            return True
        with _db(write=True) as db:
            db.execute("UPDATE requests SET state='done',answer=?,receipt=?,cost=? WHERE rowid=?",
                       (_json(answer), _json(receipt), charged, request_id))
        return True


def retry_rejection(job_id, as_of, stage):
    """Explicitly requeue a known nonbillable authentication or throttling rejection."""
    with _db(write=True) as db:
        return bool(db.execute("""UPDATE requests SET state='queued',reason=NULL WHERE job=? AND as_of=? AND stage=?
            AND state='failed' AND reason IN ('provider_http_401','provider_http_403','provider_http_429')
            AND cost=0""", (job_id, _time(as_of).isoformat(), stage)).rowcount)


def _drain():
    last_work = monotonic()
    while monotonic() - last_work < 65:
        if _process():
            last_work = monotonic()
        else:
            sleep(1)


def start_if_queued():
    global _thread
    if not PATH.is_file():
        return
    with _thread_lock:
        if _thread is not None and _thread.is_alive():
            return
        with _db() as db:
            if not db.execute("SELECT 1 FROM requests WHERE state IN ('queued','sending') LIMIT 1").fetchone():
                return
        _thread = Thread(target=_drain, name="winter-historical-macro", daemon=True)
        _thread.start()
