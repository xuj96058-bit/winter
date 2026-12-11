"""Owner-managed channel IDs and delivery hours. Bot tokens stay in the worker environment."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import os
import re
import sqlite3

from .paths import data_dir


def _defaults():
    from . import env  # load the same local environment as the receiver and sender
    return dict(source=os.getenv("TELEGRAM_CHAT_ID", "").strip(),
                destination=os.getenv("TELEGRAM_NOTIFY_CHAT_ID", "").strip(),
                mode="immediate", start=8 * 60, end=9 * 60)


def _read(db):
    if db.execute("SELECT 1 FROM sqlite_master WHERE name='delivery_settings'").fetchone():
        row = db.execute("SELECT source,destination,mode,start,end FROM delivery_settings WHERE id=1").fetchone()
        if row:
            return dict(zip(("source", "destination", "mode", "start", "end"), row))
    return _defaults()


def current(root=None):
    path = data_dir(root) / "delivery_settings.sqlite3"
    if not path.exists():
        return _defaults()
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        return _read(db)


def save(source, destination, mode, start, end, *, expected, root=None):
    source, destination = source.strip(), destination.strip()
    for channel in (source, destination):
        if channel and (not re.fullmatch(r"-[0-9]{13}", channel)
                        or not -1997852516352 <= int(channel) <= -1000000000001):
            raise ValueError("請輸入有效的 Telegram 頻道數字 ID。 / Enter a numeric Telegram channel ID.")
    if source and source == destination:
        raise ValueError("接收與推送須使用不同頻道。 / Use distinct receiving and delivery channels.")
    if (mode not in {"immediate", "window", "paused"}
            or any(type(v) is not int or not 0 <= v < 1440 for v in (start, end))
            or (mode == "window" and start == end)):
        raise ValueError("請指定有效的推送時段。 / Choose a valid delivery window.")
    path = data_dir(root) / "delivery_settings.sqlite3"
    path.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(path, timeout=10)) as db, db:
        db.execute("BEGIN IMMEDIATE")
        if _read(db) != expected:
            raise ValueError("推送設定已更新，請重新載入。 / Settings changed. Reload before saving.")
        db.execute("""CREATE TABLE IF NOT EXISTS delivery_settings(id INTEGER PRIMARY KEY CHECK(id=1),
                      source TEXT NOT NULL, destination TEXT NOT NULL, mode TEXT NOT NULL,
                      start INTEGER NOT NULL, end INTEGER NOT NULL)""")
        db.execute("INSERT OR REPLACE INTO delivery_settings VALUES(1,?,?,?,?,?)",
                   (source, destination, mode, start, end))
    return dict(source=source, destination=destination, mode=mode, start=start, end=end)


def within_delivery_hours(settings, now=None):
    if settings["mode"] != "window":
        return settings["mode"] == "immediate"
    hk = timezone(timedelta(hours=8))
    stamp = (now or datetime.now(hk)).astimezone(hk)
    minute = stamp.hour * 60 + stamp.minute
    start, end = settings["start"], settings["end"]
    return start <= minute < end if start < end else minute >= start or minute < end
