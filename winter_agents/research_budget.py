"""Persistent task limits and reservations shared by departments on a Commander job."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import math
import os
from pathlib import Path
import re
import sqlite3
import time
import uuid
from zoneinfo import ZoneInfo

DEFAULT_LIMIT = 3.0
DAILY_LIMIT_USD = 5.0
DEFAULT_LEASE_SECONDS = 300
HK_TZ = ZoneInfo("Asia/Hong_Kong")
DEFAULT_ROOT = Path(__file__).resolve().parents[1] / "data" / "commander"
SETTINGS_SCHEMA = "CREATE TABLE IF NOT EXISTS research_settings (id INTEGER PRIMARY KEY CHECK(id=1), cap REAL NOT NULL)"
STAGE_SCHEMA = """CREATE TABLE IF NOT EXISTS research_stage_budget (
    job_id TEXT NOT NULL REFERENCES jobs(id), stage TEXT NOT NULL, ceiling REAL NOT NULL,
    charged REAL, PRIMARY KEY(job_id,stage))"""
DAILY_LEDGER_SCHEMA = """
CREATE TABLE IF NOT EXISTS daily_budget_ledger (
    reservation_id TEXT PRIMARY KEY,
    hk_date TEXT NOT NULL,
    job_id TEXT NOT NULL,
    stage TEXT NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 1,
    state TEXT NOT NULL CHECK(state IN (
        'reserved_unsubmitted', 'in_flight', 'settled', 'released', 'expired_uncertain'
    )),
    reserved_usd REAL NOT NULL,
    charged_usd REAL,
    conservative_estimate INTEGER NOT NULL DEFAULT 0,
    lease_until TEXT NOT NULL,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_daily_budget_hk_date ON daily_budget_ledger(hk_date, state);
CREATE INDEX IF NOT EXISTS idx_daily_budget_job ON daily_budget_ledger(job_id, state);
"""


def is_paid_allowed(options) -> bool:
    """Default unpaid everywhere: paid calls require explicit allow_paid=True."""
    return isinstance(options, dict) and options.get("allow_paid") is True


def hk_today(now: datetime | None = None) -> str:
    dt = now or datetime.now(timezone.utc)
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(HK_TZ).strftime("%Y-%m-%d")


def _utc_now(now: datetime | None = None) -> datetime:
    dt = now or datetime.now(timezone.utc)
    return dt.replace(tzinfo=timezone.utc) if dt.tzinfo is None else dt.astimezone(timezone.utc)


def ensure_daily_schema(db: sqlite3.Connection) -> None:
    for stmt in DAILY_LEDGER_SCHEMA.strip().split(";"):
        sql = stmt.strip()
        if sql:
            db.execute(sql)


def sweep_expired_leases(db: sqlite3.Connection, *, now: datetime | None = None) -> None:
    now_iso = _utc_now(now).isoformat()
    db.execute(
        """UPDATE daily_budget_ledger
           SET state='released', charged_usd=0.0, updated_at=?
           WHERE state='reserved_unsubmitted' AND lease_until <= ?""",
        (now_iso, now_iso),
    )
    db.execute(
        """UPDATE daily_budget_ledger
           SET state='expired_uncertain', charged_usd=reserved_usd, conservative_estimate=1, updated_at=?
           WHERE state='in_flight' AND lease_until <= ?""",
        (now_iso, now_iso),
    )


def daily_budget_status(
    db: sqlite3.Connection,
    *,
    daily_limit_usd: float = DAILY_LIMIT_USD,
    now: datetime | None = None,
) -> dict:
    try:
        ensure_daily_schema(db)
    except sqlite3.OperationalError:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='daily_budget_ledger'").fetchone():
            return {
                "hk_date": hk_today(now),
                "daily_limit_usd": daily_limit_usd,
                "settled_usd": 0.0,
                "reserved_usd": 0.0,
                "available_usd": round(float(daily_limit_usd), 6),
                "conservative_estimated_usd": 0.0,
            }
    ts = _utc_now(now)
    now_iso = ts.isoformat()
    day = hk_today(ts)
    rows = db.execute(
        "SELECT state, reserved_usd, charged_usd, conservative_estimate, lease_until FROM daily_budget_ledger WHERE hk_date=?",
        (day,),
    ).fetchall()
    settled = 0.0
    uncertain_estimated = 0.0
    reserved = 0.0
    for state, res_usd, chg_usd, is_est, lease_until in rows:
        if state == "settled":
            settled += float(chg_usd or 0.0)
            if is_est:
                uncertain_estimated += float(chg_usd or 0.0)
        elif state == "expired_uncertain":
            amt = float(chg_usd if chg_usd is not None else res_usd)
            settled += amt
            uncertain_estimated += amt
        elif state == "reserved_unsubmitted":
            if lease_until and str(lease_until) <= now_iso:
                continue
            reserved += float(res_usd)
        elif state == "in_flight":
            if lease_until and str(lease_until) <= now_iso:
                amt = float(res_usd)
                settled += amt
                uncertain_estimated += amt
            else:
                reserved += float(res_usd)
    settled = round(settled, 6)
    reserved = round(reserved, 6)
    available = max(0.0, round(daily_limit_usd - settled - reserved, 6))
    return {
        "hk_date": day,
        "daily_limit_usd": daily_limit_usd,
        "settled_usd": settled,
        "reserved_usd": reserved,
        "available_usd": available,
        "conservative_estimated_usd": round(uncertain_estimated, 6),
    }


def _enable_wal(db):
    # Simultaneous first opens may both hold a read lock when switching to
    # WAL. SQLite can return BUSY here without invoking the busy handler.
    for attempt in range(7):
        try:
            db.execute("PRAGMA journal_mode=WAL").fetchone()
            return
        except sqlite3.OperationalError as exc:
            if attempt == 6 or getattr(exc, "sqlite_errorcode", None) not in (sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED):
                raise
            time.sleep(0.01 * 2**attempt)


def reserve_paid_call(
    db_path: Path,
    *,
    job_id: str,
    stage: str,
    requested_usd: float,
    job_limit_usd: float,
    daily_limit_usd: float = DAILY_LIMIT_USD,
    lease_seconds: int = DEFAULT_LEASE_SECONDS,
    min_usd: float | None = None,
    now: datetime | None = None,
) -> dict | None:
    amount = round(float(requested_usd), 6)
    if (not math.isfinite(amount) or amount <= 0
            or any(not math.isfinite(x) or x < 0 for x in (job_limit_usd, daily_limit_usd))
            or (min_usd is not None and (not math.isfinite(min_usd) or min_usd < 0))):
        raise ValueError("Invalid spending limits")
    res_id = f"res_{uuid.uuid4().hex}"

    db_path = Path(db_path)
    db_path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(db_path, timeout=30, isolation_level=None)) as db:
        db.execute("PRAGMA busy_timeout=30000")
        _enable_wal(db)
        ensure_daily_schema(db)
        db.execute("BEGIN IMMEDIATE")
        try:
            ts = _utc_now(now)
            day = hk_today(ts)
            lease_until = (ts + timedelta(seconds=lease_seconds)).isoformat()
            sweep_expired_leases(db, now=ts)
            if isinstance(stage,str) and stage.startswith("crsi_"):
                # The department limit is an additional restriction inside this
                # same write transaction. Ordinary jobs keep their original limits.
                from .continuous.funding import authorize_reservation
                authorize_reservation(db,job_id,day,amount,now=ts,daily_limit=daily_limit_usd)
            job_used = db.execute(
                """SELECT COALESCE(SUM(
                       CASE
                           WHEN state IN ('settled', 'expired_uncertain') THEN COALESCE(charged_usd, reserved_usd)
                           WHEN state IN ('reserved_unsubmitted', 'in_flight') THEN reserved_usd
                           ELSE 0.0
                       END
                   ), 0.0), COALESCE(MAX(attempt), 0)
                   FROM daily_budget_ledger WHERE job_id=?""",
                (job_id,),
            ).fetchone()
            job_spent, prev_attempt = float(job_used[0]), int(job_used[1])
            job_remaining = round(job_limit_usd - job_spent, 6)
            day_stat = daily_budget_status(db, daily_limit_usd=daily_limit_usd, now=ts)
            if min_usd is not None:
                effective = round(min(amount, job_remaining, day_stat["available_usd"]), 6)
                if effective <= 0 or effective + 1e-9 < float(min_usd):
                    db.execute("ROLLBACK")
                    return None
                amount = effective
            elif amount > job_remaining + 1e-9 or amount > day_stat["available_usd"] + 1e-9:
                db.execute("ROLLBACK")
                return None
            db.execute(
                """INSERT INTO daily_budget_ledger(
                       reservation_id, hk_date, job_id, stage, attempt, state,
                       reserved_usd, charged_usd, conservative_estimate, lease_until, created_at, updated_at
                   ) VALUES (?,?,?,?,?,'reserved_unsubmitted',?,NULL,0,?,?,?)""",
                (res_id, day, job_id, stage, prev_attempt + 1, amount, lease_until, ts.isoformat(), ts.isoformat()),
            )
            db.execute("COMMIT")
            return {"reservation_id": res_id, "hk_date": day, "attempt": prev_attempt + 1, "reserved_usd": amount}
        except Exception:
            db.execute("ROLLBACK")
            raise


def mark_call_in_flight(db_path: Path, reservation_id: str, *, now: datetime | None = None) -> None:
    with closing(sqlite3.connect(db_path, timeout=30, isolation_level=None)) as db:
        db.execute("PRAGMA busy_timeout=30000")
        db.execute("BEGIN IMMEDIATE")
        try:
            instant = _utc_now(now)
            ts = instant.isoformat()
            claimed = db.execute(
                """UPDATE daily_budget_ledger SET state='in_flight', updated_at=?
                   WHERE reservation_id=? AND state='reserved_unsubmitted'
                     AND lease_until > ? AND hk_date=?""",
                (ts, reservation_id, ts, hk_today(instant)),
            )
            if claimed.rowcount != 1:
                raise ValueError("Paid reservation expired or already used")
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise


def settle_paid_call(
    db_path: Path,
    reservation_id: str,
    *,
    actual_usd: float | None,
    released: bool = False,
    conservative_estimate: bool = False,
    now: datetime | None = None,
) -> None:
    ts = _utc_now(now).isoformat()
    with closing(sqlite3.connect(db_path, timeout=30, isolation_level=None)) as db:
        db.execute("PRAGMA busy_timeout=30000")
        db.execute("BEGIN IMMEDIATE")
        try:
            row = db.execute(
                "SELECT reserved_usd FROM daily_budget_ledger WHERE reservation_id=?", (reservation_id,)
            ).fetchone()
            if row is None:
                raise KeyError(reservation_id)
            if released:
                db.execute(
                    """UPDATE daily_budget_ledger
                       SET state='released', charged_usd=0.0, conservative_estimate=0, updated_at=?
                       WHERE reservation_id=?""",
                    (ts, reservation_id),
                )
            else:
                charged = float(row[0]) if actual_usd is None else max(0.0, round(float(actual_usd), 6))
                est_flag = 1 if (conservative_estimate or actual_usd is None) else 0
                db.execute(
                    """UPDATE daily_budget_ledger
                       SET state='settled', charged_usd=?, conservative_estimate=?, updated_at=?
                       WHERE reservation_id=?""",
                    (charged, est_flag, ts, reservation_id),
                )
            db.execute("COMMIT")
        except Exception:
            db.execute("ROLLBACK")
            raise


def checked(value):
    if type(value) not in (float, int) or not math.isfinite(value) or not 0 <= value <= 15:
        raise ValueError("研究預算須為 0 至 15 美元。 / Use a research limit of US$0–15.")
    return float(value)


def requested_limit(question):
    """A dollar value in a price, portfolio, commission or return assumption is not a research budget."""
    if re.search(r"不(?:用|要|得|可)付費|不(?:用|要|得|可)付费|(?:本[題题]|研究)[^。\n]{0,8}(?:免費|免费)|\b(?:free only|no paid research|zero research budget)\b", question, re.I):
        return 0.0
    if re.search(r"(?:^|[，,；;])\s*(?:US\$\s*0(?:\.0+)?|0(?:\.0+)?\s*(?:美元|美金|USD))\s*[。.!]*\s*$", question, re.I):
        return 0.0
    label = r"(?:研究預算|研究预算|本[輪轮題题]預算|本[轮轮题題]预算|預算|预算|research budget|task budget)"
    amount = r"(?:US\$\s*|USD\s*|\$\s*)(\d+(?:\.\d+)?)|(\d+(?:\.\d+)?)\s*(?:美元|美金|USD)"
    matches = re.finditer(label + r"\s*(?:(?:最多|上限|不超過|不超过|控制在|限於|限于|是|為|为|of|is|at most|limit|up to)\s*)*[:：=]?\s*(?:" + amount + ")", question, re.I)
    values = [float(m[1] or m[2]) for m in matches]
    if re.search(r"(?:^|[，,；;。\s])(?:US\$\s*0(?:\.0+)?|0(?:\.0+)?\s*(?:美元|USD))\s*(?:研究|預算|预算|research)", question, re.I):
        values.append(0.0)
    return min(values) if values else None


def _file(root):
    if root is None and os.environ.get("WINTER_BUDGET_DB"):
        return Path(os.environ["WINTER_BUDGET_DB"])
    return Path(root or DEFAULT_ROOT) / "winter_a5.sqlite3"


def task_limit(data_root=None):
    return task_limit_for_path(_file(data_root))


def task_limit_for_path(path):
    if not path.is_file():
        return DEFAULT_LIMIT
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='research_settings'").fetchone():
            return current_limit(db)
    return DEFAULT_LIMIT


def daily_budget_summary(data_root=None, *, daily_limit_usd: float = DAILY_LIMIT_USD, now: datetime | None = None) -> dict:
    """Read-only daily budget snapshot for UI and status views."""
    path = _file(data_root)
    if not path.is_file():
        return {
            "hk_date": hk_today(now),
            "daily_limit_usd": daily_limit_usd,
            "settled_usd": 0.0,
            "reserved_usd": 0.0,
            "available_usd": round(float(daily_limit_usd), 6),
            "conservative_estimated_usd": 0.0,
        }
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return daily_budget_status(db, daily_limit_usd=daily_limit_usd, now=now)


def current_limit(db):
    row = db.execute("SELECT cap FROM research_settings WHERE id=1").fetchone()
    return float(row[0]) if row else DEFAULT_LIMIT


def set_task_limit(value, data_root=None):
    cap = checked(value)
    path = _file(data_root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute(SETTINGS_SCHEMA)
        db.execute("INSERT INTO research_settings(id,cap) VALUES(1,?) ON CONFLICT(id) DO UPDATE SET cap=excluded.cap", (cap,))
    return cap


def summary(limit, routing, stages):
    rows = list(stages)
    routing_cost = routing.get("cost_usd", 0)
    if routing_cost:
        settled = routing.get("source") != "classifying"
        rows.insert(0, dict(stage="routing", ceiling=routing_cost, charged=routing_cost if settled else None))
    charged = round(sum(row["charged"] for row in rows if row["charged"] is not None), 8)
    reserved = round(sum(row["ceiling"] for row in rows if row["charged"] is None), 8)
    return dict(limit_usd=limit, charged_upper_usd=charged, reserved_usd=reserved,
                remaining_usd=max(0, round(limit - charged - reserved, 8)), stages=rows)


def reserve(db, job, stage):
    """Called inside the ownership-checked write transaction. An interrupted call is never repeated."""
    rows = [dict(row) for row in db.execute("SELECT stage,ceiling,charged FROM research_stage_budget WHERE job_id=?", (job["id"],))]
    if any(row["stage"] == stage for row in rows):
        return None
    limit = job["options"]["task_budget_usd"]
    available = summary(limit, job["routing"], rows)["remaining_usd"]
    ceiling = min(available, job["options"].get("max_usd", limit))
    if stage == "a1" and job["options"].get("research_mode") == "weekly_research":
        ceiling = min(3.0, ceiling)
    db.execute("INSERT INTO research_stage_budget(job_id,stage,ceiling) VALUES(?,?,?)", (job["id"], stage, ceiling))
    return ceiling


def charge(artifact, ceiling, *, stage=None, offline=False):
    if offline or artifact.get("budget_gap"):
        return 0.0
    for key in ("costs", "cost", "model_usage"):
        receipt = artifact.get(key)
        if not isinstance(receipt, dict):
            continue
        for field in ("estimated_upper_usd", "cost_usd", "estimate_ceiling_usd"):
            value = receipt.get(field)
            if type(value) in (float, int) and math.isfinite(value) and value >= 0:
                return value
        # Missing or unknown token usage retains the whole reservation.
        return ceiling
    return ceiling if stage == "a1" or artifact.get("draft_source") == "model" else 0.0
