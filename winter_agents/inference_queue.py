"""Bounded cross-process wait queue for the local GPU. No text enters this DB."""
from contextlib import ExitStack, closing, contextmanager
import math
import sqlite3
import threading
import time
from uuid import uuid4

from runtime import storage_root


# Rank 4 has a 12 s wait budget. It must be able to age to the front *before*
# this expires. Equal ranks are FIFO, even when timestamps tie.
AGE_STEP = 2.0
STALE = 8.0
WAITS = (32, 22, 0, 18, 12)


def priority(name):
    if name.startswith(("winter-forward-macro", "winter-research-targets")):
        return 0
    if name == "winter-vibe-daily":
        return 1
    if name == "winter-local-news":
        return 3
    if name == "winter-automation-quant":
        return 4
    return 2


def _path():
    return storage_root() / "data" / "commander" / "inference_queue.sqlite3"


def _turn(path, ticket, rank, now):
    with closing(sqlite3.connect(path, timeout=0.15)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS queue (ticket TEXT UNIQUE, rank INTEGER, born REAL, seen REAL)")
        db.execute("BEGIN IMMEDIATE")
        db.execute("DELETE FROM queue WHERE seen < ? OR seen > ? OR born > ?", (now-STALE, now+5, now+5))
        db.execute("INSERT INTO queue VALUES(?,?,?,?) ON CONFLICT(ticket) DO UPDATE SET seen=excluded.seen",
                   (ticket, rank, now, now))
        winner = db.execute("""SELECT ticket FROM queue
          ORDER BY max(0, rank - cast((? - born)/? AS INTEGER)), born, rowid LIMIT 1""",
                            (now, AGE_STEP)).fetchone()
        return winner[0] == ticket


def _leave(path, ticket):
    try:
        with closing(sqlite3.connect(path, timeout=0.15)) as db, db:
            db.execute("DELETE FROM queue WHERE ticket=?", (ticket,))
    except (OSError, sqlite3.Error):
        # An abandoned row has no lock and expires after STALE seconds.
        pass


def _acquire(backend, locks, rank, wait):
    deadline = time.monotonic() + wait
    path, ticket = _path(), uuid4().hex
    if path.resolve() != path or (path.exists() and path.stat().st_nlink != 1):
        return False
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        while True:
            try:
                selected = _turn(path, ticket, rank, time.time())
            except sqlite3.OperationalError as exc:
                if getattr(exc, "sqlite_errorcode", None) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                    raise
                selected = False
            if selected and backend._LOCK.acquire(blocking=False):
                locks.callback(backend._LOCK.release)
                if locks.enter_context(backend._machine_slot()):
                    return True
                locks.close()
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(.35, remaining))
    finally:
        _leave(path, ticket)


@contextmanager
def slot(backend, *, wait=None):
    """Workers queue before locking. The existing OS lock remains authoritative."""
    rank = priority(threading.current_thread().name)
    if wait is None:
        wait = WAITS[rank]
    if type(wait) not in (float, int) or not math.isfinite(wait) or not 0 <= wait <= 300:
        raise ValueError("Invalid inference wait")
    with ExitStack() as locks:
        try:
            acquired = _acquire(backend, locks, rank, wait)
        except (OSError, sqlite3.Error):
            locks.close()
            acquired = False
        # Errors from inference must propagate to the existing model error handler.
        yield acquired
