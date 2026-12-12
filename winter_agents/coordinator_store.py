"""Extracted SQLite queue, lease, per-conversation FIFO claiming, and timing persistence for Coordinator."""
from __future__ import annotations

import json
import sqlite3
import time


TIMINGS_SCHEMA = """
CREATE TABLE IF NOT EXISTS job_timings (
    job_id TEXT PRIMARY KEY REFERENCES jobs(id),
    queue_ms REAL,
    classify_ms REAL,
    execution_ms REAL
)
"""


def ensure_timing_schema(db: sqlite3.Connection) -> None:
    db.execute(TIMINGS_SCHEMA)


def record_timings(
    db: sqlite3.Connection,
    job_id: str,
    *,
    queue_ms: float | None = None,
    classify_ms: float | None = None,
    execution_ms: float | None = None,
) -> None:
    ensure_timing_schema(db)
    db.execute(
        """INSERT INTO job_timings(job_id, queue_ms, classify_ms, execution_ms)
           VALUES (?, ?, ?, ?)
           ON CONFLICT(job_id) DO UPDATE SET
               queue_ms = COALESCE(excluded.queue_ms, job_timings.queue_ms),
               classify_ms = COALESCE(excluded.classify_ms, job_timings.classify_ms),
               execution_ms = COALESCE(excluded.execution_ms, job_timings.execution_ms)""",
        (job_id, queue_ms, classify_ms, execution_ms),
    )


def get_timings(db: sqlite3.Connection, job_id: str) -> dict:
    if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='job_timings'").fetchone():
        return {}
    row = db.execute(
        "SELECT queue_ms, classify_ms, execution_ms FROM job_timings WHERE job_id = ?", (job_id,)
    ).fetchone()
    if row is None:
        return {}
    return {
        "queue_ms": row["queue_ms"],
        "classify_ms": row["classify_ms"],
        "execution_ms": row["execution_ms"],
    }


def claim_next_job(
    db: sqlite3.Connection,
    *,
    now_epoch: float,
    now_iso: str,
    lease_seconds: float,
    token: str,
):
    """Claim the oldest eligible job while enforcing strict per-conversation FIFO serialization.

    Different conversations can be claimed concurrently by multiple workers;
    jobs inside the same conversation strictly execute one at a time in submission order.
    """
    row = db.execute(
        """SELECT j.* FROM jobs AS j LEFT JOIN jobs AS parent ON parent.id = j.report_job_id
           WHERE (j.status = 'queued' OR (j.status = 'running' AND j.lease_until < ?))
             AND (parent.id IS NULL OR parent.status IN ('completed', 'failed') OR parent.result <> '{}')
             AND NOT EXISTS (
                 SELECT 1 FROM jobs earlier
                 WHERE earlier.conversation_id = j.conversation_id
                   AND earlier.rowid < j.rowid
                   AND earlier.status IN ('queued', 'running')
             )
             AND NOT EXISTS (
                 SELECT 1 FROM jobs active
                 WHERE active.conversation_id = j.conversation_id
                   AND active.status = 'running'
                   AND active.lease_until >= ?
                   AND active.id != j.id
             )
           ORDER BY j.rowid ASC
           LIMIT 1""",
        (now_epoch, now_epoch),
    ).fetchone()
    if row is None:
        return None
    cur = db.execute(
        """UPDATE jobs
           SET status = 'running', lease_owner = ?, lease_until = ?,
               started_at = COALESCE(started_at, ?)
           WHERE id = ?
             AND (status = 'queued' OR (status = 'running' AND lease_until < ?))""",
        (token, now_epoch + lease_seconds, now_iso, row["id"], now_epoch),
    )
    if cur.rowcount != 1:
        return None
    return row


def renew_lease(db: sqlite3.Connection, job_id: str, token: str, *, lease_seconds: float) -> bool:
    changed = db.execute(
        "UPDATE jobs SET lease_until = ? WHERE id = ? AND lease_owner = ? AND status = 'running'",
        (time.time() + lease_seconds, job_id, token),
    ).rowcount
    return changed > 0


def owns_lease(db: sqlite3.Connection, job_id: str, token: str) -> bool:
    return (
        db.execute(
            "SELECT 1 FROM jobs WHERE id = ? AND lease_owner = ? AND status = 'running'",
            (job_id, token),
        ).fetchone()
        is not None
    )
