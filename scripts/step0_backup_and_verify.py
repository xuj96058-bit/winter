"""Step 0: Back up all live Winter SQLite stores with sqlite3.backup() and verify restore."""
from __future__ import annotations

import argparse
from contextlib import closing, ExitStack
from datetime import datetime
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3
import sys
import zlib

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from runtime import SERVICE_LOCK, try_file_lock

LIVE_DB_GLOBS = (
    "data/*.sqlite3",
    "data/commander/*.sqlite3",
    "data/strategy_rsi/*.sqlite3",
    "data/strategy_rsi/alpha_lab/*.sqlite3",
    "data/strategy_rsi/fusion/*.sqlite3",
    "engine/.local/*.sqlite3",
    "engine/modules/news/data/*.sqlite3",
    "engine/modules/news/data/*.db",
    "engine/memory_training/private/*.sqlite3",
    "engine/memory_training/private/*.db",
)

LOCK_PATTERNS = (
    "data/*.auto.lock",
    "data/commander/*.auto.lock",
    "data/strategy_rsi/runs/*/job.lock",
    "engine/memory_training/private/*.auto.lock",
)

# The first standalone run may not have created the lock file yet.
SERVICE_LOCKS = (
    SERVICE_LOCK,
    "data/strategy_rsi/alpha_lab/worker.lock",
    "data/strategy_rsi/continuous/compute.lock",
    "data/strategy_rsi/fusion/worker.lock",
    "engine/modules/news/data/news-service.lock",
    "data/commander/news_signal_intents.auto.lock",
)


def discover_live_dbs(root: Path) -> list[Path]:
    found: set[Path] = set()
    for pattern in LIVE_DB_GLOBS:
        for path in root.glob(pattern):
            if path.is_file():
                if not path.resolve().is_relative_to(root.resolve()):
                    raise ValueError(f"Database is outside the selected root: {path}")
                if path.stat().st_size == 0:
                    raise ValueError(f"Empty database file: {path}")
                found.add(path.resolve())
    return sorted(found)


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def sqlite_backup(src: Path, dst: Path, *, base_root: Path = ROOT) -> dict:
    dst.parent.mkdir(parents=True, exist_ok=True)
    if dst.exists():
        raise FileExistsError(dst)
    with closing(sqlite3.connect(src.resolve().as_uri() + "?mode=ro", uri=True, timeout=30)) as s_con:
        with closing(sqlite3.connect(dst, timeout=30)) as d_con:
            s_con.backup(d_con)
            check = d_con.execute("PRAGMA integrity_check").fetchone()[0]
    if check != "ok":
        raise RuntimeError(f"Integrity check failed for {dst}: {check}")
    return {
        "relpath": str(src.resolve().relative_to(base_root.resolve())).replace("\\", "/"),
        "size_bytes": dst.stat().st_size,
        "sha256": sha256_file(dst),
        "integrity": check,
    }


def verify_restored_samples(restore_root: Path) -> dict:
    """Read a known news item, conversation, and paper ledger from the restored copy."""
    checks: dict[str, object] = {}
    from scripts import research_snapshot
    for rel in research_snapshot.CORE + research_snapshot.OPT:
        copy = restore_root / rel
        if copy.is_file():
            checks[rel] = research_snapshot.inspect_db(copy)

    news_db = restore_root / "engine/modules/news/data/news.sqlite3"
    if news_db.is_file():
        with closing(sqlite3.connect(news_db.resolve().as_uri() + "?mode=ro", uri=True)) as con:
            article_count = con.execute("SELECT COUNT(*) FROM articles").fetchone()[0]
            src_count = con.execute("SELECT COUNT(*) FROM article_sources").fetchone()[0]
            sample = con.execute(
                "SELECT id, canonical_url, status, first_seen FROM articles ORDER BY first_seen ASC LIMIT 1"
            ).fetchone()
        checks["known_news"] = {
            "articles_count": article_count,
            "article_sources_count": src_count,
            "sample_article_id": sample[0] if sample else None,
            "sample_status": sample[2] if sample else None,
        }

    a5_db = restore_root / "data/commander/winter_a5.sqlite3"
    if a5_db.is_file():
        with closing(sqlite3.connect(a5_db.resolve().as_uri() + "?mode=ro", uri=True)) as con:
            tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            # Running just the news service can initialize the shared ledger
            # before the desktop Coordinator has ever created conversations.
            if "daily_budget_ledger" in tables:
                count = con.execute("SELECT COUNT(reservation_id) FROM daily_budget_ledger").fetchone()[0]
                checks["daily_budget_reservations"] = count
            if "research_settings" in tables:
                checks["budget_settings"] = con.execute("SELECT COUNT(cap) FROM research_settings").fetchone()[0]
            if not tables or not tables.issubset({"daily_budget_ledger", "research_settings"}):
                conv_count = con.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
                msg_count = con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
                sample_conv = con.execute(
                    "SELECT id FROM conversations ORDER BY created_at ASC LIMIT 1"
                ).fetchone()
                checks["known_conversation"] = {
                    "conversations_count": conv_count,
                    "messages_count": msg_count,
                    "sample_conversation_id": sample_conv[0] if sample_conv else None,
                }

    paper_db = restore_root / "engine/memory_training/private/vibe_paper_desk.sqlite3"
    if paper_db.is_file():
        with closing(sqlite3.connect(paper_db.resolve().as_uri() + "?mode=ro", uri=True)) as con:
            desks = con.execute("SELECT id, digest FROM desks ORDER BY id ASC").fetchall()
            plans = con.execute("SELECT COUNT(*) FROM plans").fetchone()[0]
            for table in ("desks", "plans"):
                for key, body, digest in con.execute(f"SELECT id, body, digest FROM {table}"):
                    if hashlib.sha256(zlib.decompress(body)).hexdigest() != digest:
                        raise ValueError(f"Invalid paper ledger digest: {table}/{key}")
        checks["known_paper_ledger"] = {
            "desks_count": len(desks),
            "plans_count": plans,
            "sample_desk_id": desks[0][0] if desks else None,
            "sample_digest": desks[0][1] if desks else None,
        }

    kb_db = restore_root / "engine/memory_training/private/knowledge.db"
    wb_db = restore_root / "engine/.local/workbench.sqlite3"
    kb_notes = None
    wb_chats = None
    if kb_db.is_file():
        with closing(sqlite3.connect(kb_db.resolve().as_uri() + "?mode=ro", uri=True)) as con:
            kb_notes = con.execute("SELECT COUNT(*) FROM notes").fetchone()[0]
    if wb_db.is_file():
        with closing(sqlite3.connect(wb_db.resolve().as_uri() + "?mode=ro", uri=True)) as con:
            wb_chats = con.execute("SELECT COUNT(*) FROM chats").fetchone()[0]
    checks["knowledge_and_workbench"] = {
        "knowledge_notes_count": kb_notes,
        "workbench_chats_count": wb_chats,
    }
    return checks


def restore_verified(backup_dir: Path, restore_dir: Path, entries: list[dict]) -> dict:
    """Only restore listed SQLite files into a brand-new directory."""
    if not entries:
        raise ValueError("Backup contains no databases")
    source = (backup_dir / "dbs").resolve()
    if not source.is_relative_to(backup_dir.resolve()):
        raise ValueError("Invalid database root")
    paths = {}
    for entry in entries:
        rel = Path(entry["relpath"])
        src = source / rel
        if (rel.anchor or ".." in rel.parts or ":" in str(rel) or rel in paths
                or not any(rel.parent == Path(pattern).parent and rel.match(pattern) for pattern in LIVE_DB_GLOBS)
                or not src.resolve().is_relative_to(source)):
            raise ValueError(f"Invalid database path: {rel}")
        if not src.is_file() or src.stat().st_size != entry["size_bytes"] or sha256_file(src) != entry["sha256"]:
            raise ValueError(f"Backup size or SHA-256 mismatch: {rel}")
        paths[rel] = entry["sha256"]
    restore_dir.mkdir(parents=True, exist_ok=False)
    for rel, digest in paths.items():
        dst = restore_dir / rel
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source / rel, dst)
        if sha256_file(dst) != digest:
            raise ValueError(f"Restored database SHA-256 mismatch: {rel}")
        with closing(sqlite3.connect(dst.resolve().as_uri() + "?mode=ro", uri=True)) as db:
            if db.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
                raise ValueError(f"Restored database integrity check failed: {rel}")
    return verify_restored_samples(restore_dir)


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", type=Path, default=ROOT)
    parser.add_argument("--restore-from", type=Path, help="Verify a backup and restore it into a new --out-dir")
    parser.add_argument(
        "--out-dir",
        type=Path,
        help="New backup or restore destination. Existing directories are never overwritten.",
    )
    parser.add_argument("--allow-active-locks", action="store_true")
    args = parser.parse_args(argv)
    if args.restore_from:
        if not args.out_dir:
            parser.error("--restore-from requires a new --out-dir")
        backup_dir = args.restore_from.resolve()
        manifest = json.loads((backup_dir / "manifest.json").read_text(encoding="utf-8"))
        extra = manifest.get("research_objects")
        if extra:
            from scripts import research_snapshot
            import re
            if not re.fullmatch(r"\d{8}-\d{6}-[a-f0-9]{64}\.json", extra["file"]):
                raise ValueError("Invalid research snapshot reference")
            ref = research_snapshot.safe(backup_dir.parent,"winter-research-backup/"+extra["file"])
            if research_snapshot.verify(ref) != extra["check"]:
                raise ValueError("Inconsistent research snapshot")
        restored = restore_verified(backup_dir, args.out_dir.resolve(), manifest["databases"])
        if extra:
            restored["research_objects"] = research_snapshot.verify(ref,args.out_dir.resolve(),existing_sqlite=True)
        print(json.dumps(restored, ensure_ascii=False, indent=2))
        print(f"Verified restore: {args.out_dir.resolve()}")
        return 0
    source_root = args.source_root.resolve()
    backup_dir = (args.out_dir or source_root.parent / f"winter-backup-{datetime.now():%Y%m%d-%H%M%S}").resolve()
    db_root = backup_dir / "dbs"
    restore_dir = backup_dir / "restore_test"
    manifest = {"created_at": datetime.now().isoformat(), "source_root": str(source_root),
                "allow_active_locks": args.allow_active_locks, "databases": []}
    with ExitStack() as locks:
        if not args.allow_active_locks:
            if not (source_root / "data").exists() and discover_live_dbs(source_root):
                (source_root / "data").mkdir(exist_ok=True)
            candidates = [source_root / name for name in SERVICE_LOCKS if (source_root / name).parent.is_dir()]
            candidates.extend(p for pattern in LOCK_PATTERNS for p in source_root.glob(pattern))
            for path in dict.fromkeys(candidates):
                if not path.resolve().is_relative_to(source_root):
                    raise ValueError(f"Lock file outside the selected root: {path}")
                if not locks.enter_context(try_file_lock(path)):
                    print(f"Active Winter lock: {path.name}. Stop Winter before backing up.", file=sys.stderr)
                    return 2
        else:
            print("Warning: individual databases may represent different times.", file=sys.stderr)
        # A concurrent startup may create databases. Only enumerate the final
        # list after acquiring the same locks as the writers.
        dbs = discover_live_dbs(source_root)
        if not dbs:
            print("No Winter databases found. Check --source-root.", file=sys.stderr)
            return 2
        backup_dir.mkdir(parents=True, exist_ok=False)
        for src in dbs:
            entry = sqlite_backup(src, db_root / src.relative_to(source_root), base_root=source_root)
            manifest["databases"].append(entry)
            print(f"[BACKUP OK] {entry['relpath']} ({entry['size_bytes']:,} bytes)")
        from scripts import research_snapshot
        if (source_root / research_snapshot.FUSION / "manifest.json").is_file():
            obj = research_snapshot.store_snapshot(
                source_root,backup_dir.parent / "winter-research-backup",sqlite_copies=db_root)
            manifest["research_objects"] = {"file":obj.name,"check":research_snapshot.verify(obj)}
    manifest["restore_verification"] = restore_verified(backup_dir, restore_dir, manifest["databases"])
    (backup_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(manifest["restore_verification"], ensure_ascii=False, indent=2))
    print(f"Manifest saved: {backup_dir / 'manifest.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
