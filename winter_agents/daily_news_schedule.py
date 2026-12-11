"""Daily public collection and a resumable, single-slot local news worker."""
from contextlib import closing
from datetime import datetime, time, timedelta, timezone
import json
import logging
from pathlib import Path
import sqlite3
from threading import Event, Thread

from . import news_signal_auto, news_signal_channels


HK = timezone(timedelta(hours=8))
UTC = timezone.utc
LOG = logging.getLogger(__name__)


def _now():
    return datetime.now(UTC)


def _window(now):
    morning = datetime.combine(now.astimezone(HK).date(), time(8), HK).astimezone(UTC)
    return morning if now >= morning else morning - timedelta(days=1)


def _read(path):
    return sqlite3.connect(Path(path).resolve().as_uri() + "?mode=ro", uri=True, timeout=5)


def _stored(path):
    if not path.is_file():
        return {}
    with closing(_read(path)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='settings'").fetchone():
            return {}
        return {key: json.loads(value) for key, value in db.execute("SELECT name,value FROM settings")}


def _save(path, **values):
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS settings (name TEXT PRIMARY KEY, value TEXT NOT NULL)")
        db.executemany("INSERT OR REPLACE INTO settings VALUES (?,?)",
                       ((key, json.dumps(value)) for key, value in values.items()))


def _source_plan(news_path, now):
    """Reuse today's public collection receipts, including the existing proposal worker's."""
    morning = _window(now)
    tomorrow = morning + timedelta(days=1)
    schedules, recent = {}, {}
    if news_path.is_file():
        with closing(_read(news_path)) as db:
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "collection_schedules" in tables:
                schedules = {sid: (bool(on), last, interval) for sid, on, last, interval in db.execute(
                    "SELECT source_id,enabled,last_run_at,interval_minutes FROM collection_schedules")}
            if "collection_runs" in tables:
                for sid, stamp, result in db.execute(
                        "SELECT source_id,run_at,status FROM collection_runs WHERE run_at>=? "
                        "AND run_at<=? ORDER BY run_at,id", (morning.isoformat(), now.isoformat())):
                    recent[sid] = (stamp, result)
    counts = dict(checked=0, successful=0, unavailable=0, partial=0, enabled=0)
    due, checked = [], []
    next_time = tomorrow
    for source in news_signal_channels.catalog():
        on, last, interval = schedules.get(source.id, (source.enabled, None, 0))
        if not on:
            continue
        counts["enabled"] += 1
        retry = morning
        if source.id in recent:
            stamp, result = recent[source.id]
            checked.append(stamp)
            counts["checked"] += 1
            if result in ("ok", "empty"):
                counts["successful"] += 1
                continue
            counts["partial" if result == "partial" else "unavailable"] += 1
            retry = datetime.fromisoformat(stamp) + timedelta(hours=2)
        if last:
            retry = max(retry, datetime.fromisoformat(last) + timedelta(minutes=interval))
        if retry <= now:
            due.append(source)
        else:
            next_time = min(next_time, retry)
    return due, counts, max(checked, default=None), next_time


def _other_collector_due(now):
    owner = news_signal_auto.status()
    if not owner["enabled"]:
        return False
    if owner["state"] == "running":
        heartbeat = owner.get("heartbeat_at")
        return bool(heartbeat and owner.get("current_stage") in (None, "market", "channels")
                    and now - datetime.fromisoformat(heartbeat) < timedelta(minutes=10))
    due = owner.get("next_due_at")
    return bool(due and now - timedelta(minutes=10) <= datetime.fromisoformat(due) <= now)


def _retention_due(state, now):
    # Older stores wrote "enabled" only after explicit activation, even if the
    # owner later paused. Polling a never-enabled installation writes nothing.
    if not state.get("retention_active", "enabled" in state):
        return False
    saved = state.get("retention") or {}
    if saved.get("scheduled_for") != _window(now).isoformat():
        return True
    if saved.get("state") == "complete":
        return False
    retry = saved.get("next_attempt_at")
    return not retry or now >= datetime.fromisoformat(retry)


class DailyNewsMonitor:
    def __init__(self, state_dir, news_path):
        self.path = Path(state_dir) / "daily_news_schedule.sqlite3"
        self.news_path = Path(news_path)
        self.stop = Event()
        self.wake = Event()
        self.thread = Thread(target=self._run, name="winter-local-news", daemon=True)

    def set(self):
        self.stop.set()
        self.wake.set()

    def set_enabled(self, enabled):
        if type(enabled) is not bool:
            raise ValueError("Expected a boolean enabled setting")
        if enabled != bool(_stored(self.path).get("enabled")):
            _save(self.path, enabled=enabled, retention_active=True, state="queued" if enabled else "paused",
                  next_process_at=None, next_collection_at=None, last_error=None)
        self.wake.set()
        return self.snapshot()

    def snapshot(self):
        state = _stored(self.path)
        result = dict(enabled=False, state="paused", last_collection_at=None, next_collection_at=None,
                      collection={}, last_error=None, processing={}, daily_hour_hk=8)
        result.update(state, worker_online=self.thread.is_alive() and not self.stop.is_set())
        if not result["enabled"]:
            result["state"] = "paused"
        return result

    def _collect(self, now):
        previous = _stored(self.path).get("state", "queued")
        if previous == "collecting":
            previous = "queued"
        due, counts, latest, next_time = _source_plan(self.news_path, now)
        if due:
            if _other_collector_due(now):
                next_time = min(next_time, now + timedelta(minutes=2))
            else:
                _save(self.path, state="collecting")
                news_signal_channels.refresh(path=self.news_path, sources=due)
                done = _now()
                outstanding, counts, latest, next_time = _source_plan(self.news_path, done)
                if outstanding:
                    next_time = min(next_time, done + timedelta(minutes=10))
        receipt = dict(collection=counts, next_collection_at=next_time.isoformat(), collection_error=None,
                       state=previous)
        if latest:
            receipt["last_collection_at"] = latest
        _save(self.path, **receipt)

    def _maintain_retention(self, state, now):
        scheduled = _window(now)
        key = scheduled.isoformat()
        previous = state.get("retention") or {}
        same_run = previous.get("scheduled_for") == key
        receipt = dict(scheduled_for=key, attempted_at=now.isoformat(),
                       last_success=previous.get("last_success"),
                       retries=previous.get("retries", 0) if same_run else 0)
        try:
            from . import daily_news_retention
            batch = daily_news_retention.prune_batch(self.news_path, now=now, scheduled_for=scheduled, limit=128)
            receipt.update(cutoff_date=batch["cutoff_date"], cutoff_utc=batch["cutoff_utc"], counts=batch["counts"])
            if batch["more_pending"]:
                retry = now + timedelta(seconds=15)
                if batch.get("deferred_until"):
                    retry = max(retry, datetime.fromisoformat(batch["deferred_until"]))
                receipt.update(state="pending", next_attempt_at=retry.isoformat())
            else:
                receipt.update(state="complete", next_attempt_at=(scheduled + timedelta(days=1)).isoformat(),
                               last_success={k: receipt[k] for k in ("scheduled_for", "cutoff_utc", "cutoff_date", "counts", "retries")})
                receipt["last_success"]["finished_at"] = _now().isoformat()
        except Exception as exc:
            LOG.exception("Daily news retention deferred")
            if same_run:
                receipt.update({k: previous[k] for k in ("counts", "cutoff_date", "cutoff_utc") if k in previous})
            receipt["retries"] += 1
            delay = min(60, 5 * 2 ** min(4, receipt["retries"] - 1))
            receipt.update(state="retry", error=type(exc).__name__, next_attempt_at=(now + timedelta(minutes=delay)).isoformat())
        _save(self.path, retention_active=True, retention=receipt)

    def _tick(self):
        state = _stored(self.path)
        if not state.get("enabled") and not _retention_due(state, _now()):
            return
        # Multiple local launchers can attach to the same workspace on different ports.
        # A crashed process releases the file lock and its unfinished durable work is retried.
        with news_signal_auto._machine_lock(self.path) as acquired:
            if not acquired:
                return
            state = _stored(self.path)
            now = _now()
            if _retention_due(state, now):
                self._maintain_retention(state, now)
                state = _stored(self.path)
            if not state.get("enabled"):
                return
            if not state.get("next_collection_at") or now >= datetime.fromisoformat(state["next_collection_at"]):
                try:
                    self._collect(now)
                except Exception as exc:
                    LOG.exception("Daily news collection deferred")
                    _save(self.path, collection_error=type(exc).__name__,
                          next_collection_at=(now + timedelta(minutes=10)).isoformat())
            if self.stop.is_set() or not _stored(self.path).get("enabled"):
                return
            if state.get("next_process_at") and now < datetime.fromisoformat(state["next_process_at"]):
                return
            from . import daily_news_events, daily_news_retrieval
            watched = daily_news_retrieval.tracked_symbols(db_path=self.news_path)
            symbols = set().union(*watched.values())
            _save(self.path, state="processing")
            batch = daily_news_events.process_batch(db_path=self.news_path, tracked_symbols=symbols, max_chunks=2)
            progress = daily_news_events.status(db_path=self.news_path)
            outcome = batch["status"]
            wait = {"pending": 10, "busy": 40, "complete": 300, "empty": 300}.get(outcome, 300)
            _save(self.path, state=outcome, processing=progress, last_batch=batch,
                  last_error=batch.get("reason") if outcome in ("failed", "unavailable") else None,
                  next_process_at=(_now() + timedelta(seconds=wait)).isoformat())

    def _run(self):
        while not self.stop.is_set():
            self.wake.clear()
            try:
                self._tick()
            except Exception as exc:
                LOG.exception("Daily local news worker deferred")
                if self.path.is_file():
                    _save(self.path, state="failed", last_error=type(exc).__name__,
                          next_process_at=(_now() + timedelta(minutes=5)).isoformat())
            self.wake.wait(15)


def start_monitor(state_dir, news_path):
    monitor = DailyNewsMonitor(state_dir, news_path)
    monitor.thread.start()
    return monitor
