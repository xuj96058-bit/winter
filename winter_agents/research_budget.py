"""Persistent task limits and reservations shared by departments on a Commander job."""
import math
import re
import sqlite3
from contextlib import closing
from pathlib import Path

DEFAULT_LIMIT = 3.0
DEFAULT_ROOT = Path(__file__).resolve().parents[1] / "data" / "commander"
SETTINGS_SCHEMA = "CREATE TABLE IF NOT EXISTS research_settings (id INTEGER PRIMARY KEY CHECK(id=1), cap REAL NOT NULL)"
STAGE_SCHEMA = """CREATE TABLE IF NOT EXISTS research_stage_budget (
    job_id TEXT NOT NULL REFERENCES jobs(id), stage TEXT NOT NULL, ceiling REAL NOT NULL,
    charged REAL, PRIMARY KEY(job_id,stage))"""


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
    return Path(root or DEFAULT_ROOT) / "winter_a5.sqlite3"


def task_limit(data_root=None):
    path = _file(data_root)
    if not path.is_file():
        return DEFAULT_LIMIT
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='research_settings'").fetchone():
            return current_limit(db)
    return DEFAULT_LIMIT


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
