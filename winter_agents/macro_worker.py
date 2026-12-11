"""Local background department handoffs for an active macro paper account."""
import json
from pathlib import Path

from . import news_signal_auto, vibe_paper_desk as desk


NEWS_DB = Path(__file__).resolve().parents[1] / "engine/modules/news/data/news.sqlite3"
_SCHEMA = """CREATE TABLE IF NOT EXISTS macro_news_status (
    account_id TEXT PRIMARY KEY, checked_at TEXT NOT NULL, channels TEXT NOT NULL)"""


def news_status(account_id):
    if not desk._db().is_file():
        return {}
    with desk._conn() as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE name='macro_news_status'").fetchone():
            return {}
        row = db.execute("SELECT checked_at,channels FROM macro_news_status WHERE account_id=?", (account_id,)).fetchone()
    return {"checked_at": row[0], "channels": json.loads(row[1])} if row else {}


def run_department(kind, account_id):
    if kind == "macro_research":
        from . import macro_research
        macro_research.tick(account_id, NEWS_DB)
        return
    # Several local launchers may share this installation. OS releases the lock on exit.
    with news_signal_auto._machine_lock(desk._db().with_name("macro_news.db")) as acquired:
        if not acquired:
            return
        record = desk.get(account_id)
        if record["state"] != "active" or record.get("deleted_at") or record.get("strategy_kind") != "macro":
            return
        from . import macro_news, macro_research
        result = macro_news.refresh(NEWS_DB, investat_token=macro_research.investat_connection())
        fields = ("status", "added", "completed", "selected", "symbol", "provider")
        channels = {source: {key: part[key] for key in fields if key in part}
                    for source, part in result.items() if isinstance(part, dict)}
        with desk._conn(True) as db:
            db.execute(_SCHEMA)
            db.execute("INSERT OR REPLACE INTO macro_news_status VALUES(?,?,?)",
                       (account_id, desk._now().isoformat(), json.dumps(channels, ensure_ascii=False)))
