"""Small, allowlisted online SQLite backups for the independent Winter supervisor."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timedelta, timezone
from hashlib import file_digest, sha256
from pathlib import Path
import json
import os
import shutil
import sqlite3
import tempfile
import time
from zipfile import ZipFile, ZIP_DEFLATED
import zlib

from runtime import try_file_lock

UTC = timezone.utc
HK = timezone(timedelta(hours=8))
FORMAT = "winter-online-v1"
PRIVATE = "engine/memory_training/private/"
COMMANDER = "data/commander/"
# Deliberately do not walk config, secrets, user documents, model or key folders.
STORES = {
    "strategy_rsi": "data/strategy_rsi/research.sqlite3",
    "alpha_lab": "data/strategy_rsi/alpha_lab/jobs.sqlite3",
    "paper": PRIVATE + "vibe_paper_desk.sqlite3",
    "research": PRIVATE + "macro_research.sqlite3",
    "automation": COMMANDER + "automation.sqlite3",
    "strategies": COMMANDER + "departments.sqlite3",
    "intents": COMMANDER + "news_signal_intents.sqlite3",
    "news_schedule": COMMANDER + "daily_news_schedule.sqlite3",
    "news": "engine/modules/news/data/news.sqlite3",
    "commander": COMMANDER + "winter_a5.sqlite3",
}


def within(root, name):
    """Refuse redirected paths, including links that resolve to another store."""
    root = Path(root).resolve()
    path = root / name
    if path.resolve() != path or not path.is_relative_to(root):
        raise ValueError("Untrusted Winter path")
    return path


def atomic_json(path: Path, value):
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(dir=path.parent, prefix="tmp-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as out:
            json.dump(value, out, ensure_ascii=False, allow_nan=False, indent=2)
            out.flush()
            os.fsync(out.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


def _hash(path):
    with path.open("rb") as stream:
        return file_digest(stream, "sha256").hexdigest()


def _copy(src, dst):
    # Incremental read snapshots release locks between batches, including WAL writers.
    deadline = time.monotonic() + 120
    def guard(*_):
        if time.monotonic() > deadline:
            raise TimeoutError("Online backup exceeded its database time limit")
    with closing(sqlite3.connect(src.as_uri() + "?mode=ro", uri=True, timeout=4)) as source:
        with closing(sqlite3.connect(dst)) as target:
            source.backup(target, pages=128, progress=guard, sleep=0.05)
            # A restored file must not depend on sidecar journals.
            target.execute("PRAGMA journal_mode=DELETE")
    return {"bytes": dst.stat().st_size, "sha256": _hash(dst)}


def _check(path, name):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
        db.execute("PRAGMA trusted_schema=OFF")
        if db.execute("PRAGMA integrity_check").fetchall() != [("ok",)]:
            raise ValueError("SQLite integrity check failed")
        if name == "automation":
            from . import automation_book
            db.row_factory = sqlite3.Row
            if db.execute("SELECT 1 FROM journal j LEFT JOIN books b ON j.account=b.account "
                          "WHERE b.account IS NULL LIMIT 1").fetchone():
                raise ValueError("Orphaned paper journal")
            for row in db.execute("SELECT account FROM books"):
                automation_book.reconcile(db, automation_book.read(db, row["account"]))
        if name == "paper":
            tables = {r[0] for r in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            if "desks" not in tables:
                raise ValueError("Missing paper ledger")
            for table in ("desks", "plans", "macro_daily"):
                if table not in tables:
                    continue
                for body, digest in db.execute(f"SELECT body,digest FROM {table}"):
                    if sha256(zlib.decompress(body)).hexdigest() != digest:
                        raise ValueError("Paper ledger digest mismatch")
        if name in {"strategy_rsi","alpha_lab"}:
            tables = {row[0] for row in db.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            expected = {"tasks"} if name == "strategy_rsi" else {"jobs","stages"}
            if not expected <= tables:
                raise ValueError("Incomplete research ledger")


def _index(bundle):
    if bundle.getinfo("manifest.json").file_size > 32768:
        raise ValueError("Invalid manifest size")
    doc = json.loads(bundle.read("manifest.json"))
    names = doc["files"]
    expected = {"manifest.json", *(name + ".sqlite3" for name in names)}
    if (doc.get("format") != FORMAT or not isinstance(names, dict) or not names
            or not names.keys() <= STORES.keys() or set(bundle.namelist()) != expected
            or len(bundle.namelist()) != len(expected)):
        raise ValueError("Unknown Winter backup layout")
    for key, item in names.items():
        if (item.get("path") != STORES[key] or not 0 < item["bytes"] <= 32 * 1024**3
                or bundle.getinfo(key + ".sqlite3").file_size != item["bytes"]):
            raise ValueError("Invalid backup store")
    return doc


def restore(archive, destination):
    """Verify every byte, ledger digest and database in a new, non-live directory."""
    archive, destination = Path(archive).resolve(strict=True), Path(destination).absolute()
    if destination.exists() or destination.resolve() != destination:
        raise ValueError("Choose a new restore directory without links")
    with ZipFile(archive) as bundle:
        doc = _index(bundle)
        destination.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=destination.parent, prefix="verify-") as tmp:
            staged = Path(tmp) / "ok"
            staged.mkdir(mode=0o700)
            for key, item in doc["files"].items():
                target = staged / STORES[key]
                target.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                with bundle.open(key + ".sqlite3") as src, target.open("xb") as dst:
                    shutil.copyfileobj(src, dst, 1024 * 1024)
                if target.stat().st_size != item["bytes"] or _hash(target) != item["sha256"]:
                    raise ValueError("Restored store fingerprint changed")
                _check(target, key)
            if destination.exists():
                raise FileExistsError("Restore destination already exists")
            staged.rename(destination)
    return doc


def backup(root, now=None):
    """Publish only after trial restore. Keep seven local calendar slots."""
    root = Path(root).resolve()
    day = (now or datetime.now(UTC)).astimezone(HK).date()
    base = within(root, "data/ops/backups")
    base.mkdir(mode=0o700, parents=True, exist_ok=True)
    slot = within(base, f"winter-{day.toordinal() % 7}.zip")
    with try_file_lock(within(base, "backup.lock")) as held:
        if not held:
            raise BlockingIOError("Another backup is running")
        sources = {k: within(root, rel) for k, rel in STORES.items()}
        sources = {k: p for k, p in sources.items() if p.is_file()}
        if not sources or any(p.stat().st_size == 0 or p.stat().st_nlink != 1 for p in sources.values()):
            raise ValueError("Missing, empty or redirected store")
        if slot.exists():
            with ZipFile(slot) as old:
                prev = _index(old)
                if not prev["files"].keys() <= sources.keys():
                    raise ValueError("A previously backed up database is missing")
        latest = within(base, "latest.json")
        if latest.is_file():
            covered = json.loads(latest.read_text(encoding="utf-8")).get("covered", [])
            if not set(covered) <= sources.keys():
                raise ValueError("A previously backed up database is missing")
        required = 64 * 1024**2 + sum(p.stat().st_size for p in sources.values()) * 3
        if shutil.disk_usage(base).free < required:
            raise OSError("Insufficient backup space")
        with tempfile.TemporaryDirectory(dir=base, prefix="snap-") as tmp:
            temp = Path(tmp)
            archive = temp / "w.zip"
            doc = {"format": FORMAT, "day": day.isoformat(), "files": {}, "consistency": "per-database"}
            with ZipFile(archive, "x", compression=ZIP_DEFLATED, compresslevel=2, allowZip64=True) as bundle:
                for key, src in sources.items():
                    copy = temp / (key + ".sqlite3")
                    entry = _copy(src, copy)
                    doc["files"][key] = dict(entry, path=STORES[key], utc=datetime.now(UTC).isoformat())
                    bundle.write(copy, copy.name)
                    copy.unlink()
                bundle.writestr("manifest.json", json.dumps(doc))
            restore(archive, temp / "test")
            # The online ZIP stays small. Its companion manifest uses the exact verified
            # SQLite bytes plus the release files. Equal objects are written only once.
            companion = None
            if within(root,"data/market_hub/fusion/manifest.json").is_file():
                from scripts import research_snapshot as snapshot
                if not {"strategy_rsi","alpha_lab"} <= sources.keys():
                    raise ValueError("Missing research stores")
                target = within(root.parent,"winter-research-backup")
                index = snapshot.store_snapshot(root,target,sqlite_copies=temp/"test")
                companion = dict(manifest=index.name, sha256=_hash(index), **snapshot.verify(index))
            fingerprint = _hash(archive)
            os.replace(archive, slot)
        receipt = dict(day=day.isoformat(), verified_at=datetime.now(UTC).isoformat(),
                       stores=len(sources), covered=sorted(sources), file=slot.name, sha256=fingerprint)
        if companion is not None:
            receipt["research_snapshot"] = companion
        atomic_json(latest, receipt)
        return receipt
