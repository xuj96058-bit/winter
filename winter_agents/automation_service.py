"""Server-owned paper work queues. Authorization always lives outside the browser worker."""
from datetime import timedelta
import json
import logging
import threading
import time
from uuid import uuid4

from . import automation_book as book


def _beat(name, state, detail=""):
    with book.connection(write=True) as db:
        db.execute("INSERT OR REPLACE INTO heartbeat VALUES(?,?,?,?)",
                   (name,book.iso(book.now()),state,detail[:480]))


def _job(db):
    row = db.execute("SELECT body FROM local_jobs WHERE name='quant'").fetchone()
    return json.loads(row[0]) if row else {}


def _store(db, row):
    db.execute("INSERT OR REPLACE INTO local_jobs VALUES('quant',?)",(book.encode(row),))


def schedule_quant(mode, rounds):
    if mode != "rules" or type(rounds) is not int or not 0 <= rounds <= 20:
        raise ValueError("invalid_local_only_job")
    with book.connection(write=True) as db:
        job = _job(db)
        if not rounds:
            job.update(remaining=0,state="stopped")
        else:
            if job.get("remaining") or (job.get("lease") and book.stamp(job["lease"]) > book.now()):
                raise ValueError("local_research_in_progress")
            job = dict(mode=mode,remaining=rounds,state="queued",id=uuid4().hex)
        _store(db,job)


def _quant():
    with book.connection(write=True) as db:
        job = _job(db)
        if not job.get("remaining"):
            return []
        if job.get("lease") and book.stamp(job["lease"]) > book.now():
            return []
        # Interrupted round may have committed in the research ledger. Never silently replay it.
        if job.get("lease"):
            job.update(state="interrupted",remaining=0,lease=None)
            _store(db,job)
            return ["interrupted"]
        job.update(lease=book.iso(book.now()+timedelta(minutes=30)),state="running")
        _store(db,job)
    error = None
    try:
        from . import quant_desk
        report = quant_desk.cycle(mode="rules")  # older offline schedules cannot authorize API calls
    except Exception as exc:
        error = type(exc).__name__
    with book.connection(write=True) as db:
        current = _job(db)
        if current.get("id") != job["id"]:
            return []
        current.update(lease=None,updated_at=book.iso(book.now()))
        if error:
            current.update(state="failed",remaining=0,error=error)
        elif current["remaining"]:
            remaining = 0 if report["complete"] else current["remaining"]-1
            current.update(remaining=remaining,state="queued" if remaining else "complete",last=report)
        _store(db,current)
    return [error] if error else []


def start(workflow):
    from . import automation_signals, automation_match
    stop = threading.Event()
    workers = {
        "paper": (25,lambda: automation_match.tick(workflow)),
        "news": (30,automation_signals.collect_news),
        "strategy": (120,lambda: automation_signals.collect_strategies(workflow)),
        "quant": (60,_quant),
    }

    def run(name,interval,action):
        while not stop.is_set():
            tick = time.monotonic()
            try:
                _beat(name,"running")
                errors = action() or []
                _beat(name,"degraded" if errors else "ok",", ".join(errors))
            except Exception as exc:
                logging.getLogger(__name__).error("Paper worker %s: %s",name,type(exc).__name__)
                try:
                    _beat(name,"failed",type(exc).__name__)
                except Exception:
                    logging.getLogger(__name__).error("No heartbeat for %s",name)
            stop.wait(max(2,interval-(time.monotonic()-tick)))

    for name,(interval,action) in workers.items():
        threading.Thread(target=run,args=(name,interval,action),daemon=True,
                         name="winter-automation-"+name).start()
    return stop
