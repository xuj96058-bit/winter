"""Advance running local forward accounts on their strategy's exchange clock."""
from contextlib import contextmanager, nullcontext
from datetime import datetime
from functools import partial
import logging
import re
from threading import Event, Lock, Thread
from time import monotonic

from . import vibe_paper_desk as desk, vibe_paper_quotes as quotes

_LAST_WARN: dict[tuple[str, str], float] = {}
_WARN_COOLDOWN_SEC = 900.0


def _summarize_forward_error(exc: Exception) -> str:
    text = str(exc) or type(exc).__name__
    tickers = re.findall(r"\b(?:US\.)?[A-Z]{1,5}(?:\.[A-Z])?\b", text)
    if len(tickers) > 6 and any(k in text.lower() for k in ("missing", "incomplete", "quote", "price", "缺價")):
        head = text.split(":", 1)[0][:120]
        sample = ", ".join(list(dict.fromkeys(tickers))[:3])
        return f"{head}: missing_symbols_count={len(set(tickers))} (sample={sample})"
    return text[:240]


_SCHEMA = """CREATE TABLE IF NOT EXISTS forward_monitor_status (
    account_id TEXT PRIMARY KEY, attempted_session TEXT, last_attempt_at TEXT,
    successful_session TEXT, last_success_at TEXT, error TEXT)"""


def status(account_id):
    if not desk._db().is_file():
        return {}
    with desk._conn() as conn:
        if not conn.execute("SELECT 1 FROM sqlite_master WHERE name='forward_monitor_status'").fetchone():
            return {}
        row = conn.execute("""SELECT last_attempt_at,last_success_at,error,attempted_session,successful_session
                              FROM forward_monitor_status WHERE account_id=?""", (account_id,)).fetchone()
    return dict(zip(("last_attempt_at", "last_success_at", "error", "attempted_session", "successful_session"), row)) if row else {}


def _claim(account_id, session, now):
    with desk._conn(True) as conn:
        conn.execute(_SCHEMA)
        row = conn.execute("""SELECT attempted_session,last_attempt_at,successful_session
                              FROM forward_monitor_status WHERE account_id=?""", (account_id,)).fetchone()
        if row and (row[2] == session or
                    (row[0] == session and (now - datetime.fromisoformat(row[1])).total_seconds() < 300)):
            return False
        conn.execute("""INSERT INTO forward_monitor_status(account_id,attempted_session,last_attempt_at)
                        VALUES(?,?,?) ON CONFLICT(account_id) DO UPDATE SET
                        attempted_session=excluded.attempted_session,last_attempt_at=excluded.last_attempt_at""",
                     (account_id, session, now.isoformat()))
        return True


def _finish(account_id, session, attempt, *, error=None):
    with desk._conn(True) as conn:
        if error is None:
            conn.execute("""UPDATE forward_monitor_status SET successful_session=?,last_success_at=?,error=NULL
                            WHERE account_id=? AND attempted_session=? AND last_attempt_at=?""",
                         (session, desk._now().isoformat(), account_id, session, attempt.isoformat()))
        else:
            conn.execute("""UPDATE forward_monitor_status SET error=?
                            WHERE account_id=? AND attempted_session=? AND last_attempt_at=?""",
                         (error, account_id, session, attempt.isoformat()))


def _session_key(record, now):
    epoch = record.get("resume_at") or record["authorized_at"]
    if record.get("strategy_kind") == "macro":
        return f"{now:%Y-%m-%dT%H:%M}|{epoch}"
    if record.get("strategy_kind") == "ndxbots":
        local = now.astimezone(quotes.NY)
        day = local.date()
        close = 780 if day.isoformat() in quotes.EARLY else 960
        minute = local.hour * 60 + local.minute
        if quotes.session(day) and 570 <= minute < close + 15:
            return f"{local:%Y-%m-%dT%H:%M}|{epoch}"
    return f"{quotes.latest(now)}|{epoch}"


def run_once(*, strategy_kind=None, updating=nullcontext):
    if strategy_kind in ("macro_news", "macro_research"):
        from .macro_worker import run_department
        for row in desk.realtime_records():
            if row["strategy_kind"] == "macro" and row["state"] == "active" and row["mode"] == "forward_paper":
                with updating(row["id"]):
                    run_department(strategy_kind, row["id"])
        return
    for item in desk.realtime_records(include_settlements=True):
        if item["state"] != "active" or item["mode"] != "forward_paper":
            continue
        kind = item.get("strategy_kind", "vibe_factor")
        if strategy_kind is not None and kind != strategy_kind:
            continue
        account_id = item["id"]
        record = desk.get(account_id)
        if record["state"] != "active":
            continue
        now = desk._now()
        # Starting/resuming before the next open can generate a signal on the current completed bar.
        session = _session_key(record, now)
        if not _claim(account_id, session, now):
            continue
        with updating(account_id):
            try:
                if kind == "macro":
                    from . import macro_paper
                    macro_paper.update(account_id)
                elif kind == "ndxbots":
                    from . import ndxbots_paper_desk
                    updated = ndxbots_paper_desk.update(account_id, refresh=True)
                    pending = updated.get("pending") or {}
                    engine = pending.get("engine") or {}
                    if not pending.get("closed") and engine.get("status") == "blocked":
                        raise ValueError(engine.get("last_message") or "NDXBots execution is blocked")
                else:
                    desk.forward_update(account_id, record["revision"])
            except Exception as exc:
                summary = _summarize_forward_error(exc)
                _finish(account_id, session, now, error=summary)
                if kind == "macro":
                    from . import macro_review
                    try:
                        macro_review.failure(account_id, now)
                    except Exception:
                        logging.getLogger(__name__).exception("Could not record macro monitor failure")
                key = (account_id, summary)
                now_mono = monotonic()
                if now_mono - _LAST_WARN.get(key, -1e9) >= _WARN_COOLDOWN_SEC:
                    _LAST_WARN[key] = now_mono
                    logging.getLogger(__name__).warning("Forward test %s could not update: %s", account_id, summary)
            else:
                _finish(account_id, session, now)


class ForwardMonitor:
    """Research and news have separate workers so an inference cannot delay a paper exit."""

    def __init__(self):
        self._stop = Event()
        self._lock = Lock()
        self._state = {}
        self._threads = {}
        for kind in ("vibe_factor", "ndxbots", "macro", "macro_news", "macro_research"):
            self._state[kind] = dict(account_id=None, checked_at=None, error=None)
            self._threads[kind] = Thread(target=self._watch, args=(kind,),
                                         name="winter-forward-" + kind, daemon=True)
        for thread in self._threads.values():
            thread.start()

    def set(self):
        self._stop.set()

    def _record(self, kind, **values):
        with self._lock:
            self._state[kind].update(values, checked_at=desk._now().isoformat(), observed=monotonic())

    @contextmanager
    def _updating(self, kind, account_id):
        self._record(kind, account_id=account_id)
        try:
            yield
        finally:
            self._record(kind, account_id=None)

    def _watch(self, kind):
        while not self._stop.is_set():
            started = monotonic()
            self._record(kind)
            try:
                run_once(strategy_kind=kind, updating=partial(self._updating, kind))
                if kind == "macro_research":
                    from . import macro_history_jobs
                    macro_history_jobs.start_if_queued()
            except Exception as exc:
                self._record(kind, error=str(exc) or type(exc).__name__)
                logging.getLogger(__name__).exception("Could not check %s forward accounts", kind)
            else:
                self._record(kind, error=None)
            self._stop.wait(max(0, 60 - (monotonic() - started)))

    def snapshot(self):
        with self._lock:
            now = monotonic()
            result = {}
            for kind, state in self._state.items():
                details = state.copy()
                observed = details.pop("observed", now)
                details["online"] = self._threads[kind].is_alive() and not self._stop.is_set()
                details["delayed"] = details["online"] and now - observed > 180
                result[kind] = details
            return result


def start_monitor():
    return ForwardMonitor()
