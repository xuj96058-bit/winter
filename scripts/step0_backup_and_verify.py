"""Step 0: Back up all live Winter SQLite stores with sqlite3.backup() and verify restore."""
from __future__ import annotations

import argparse
from contextlib import closing
from datetime import datetime
import hashlib
import json
from pathlib import Path
import shutil
import sqlite3

ROOT = Path(__file__).resolve().parents[1]

LIVE_DB_GLOBS = (
    "data/*.sqlite3",
    "data/commander/*.sqlite3",
    "engine/.local/*.sqlite3",
    "engine/modules/news/data/*.sqlite3",
    "engine/modules/news/data/*.db",
    "engine/memory_training/private/*.sqlite3",
    "engine/memory_training/private/*.db",
)

LOCK_CANDIDATES = (
    "data/ndxbots_agent_scan.auto.lock",
    "engine/modules/news/data/news-service.lock",
    "engine/memory_training/private/macro_history_jobs.auto.lock",
    "engine/memory_training/private/macro_news.auto.lock",
    "engine/memory_training/private/macro_research.auto.lock",
)


def discover_live_dbs(root: Path) -> list[Path]:
    found: set[Path] = set()
    for pattern in LIVE_DB_GLOBS:
        for path in root.glob(pattern):
            if path.is_file() and path.stat().st_size > 0:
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
        dst.unlink()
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
            "sample_url": sample[1] if sample else None,
            "sample_status": sample[2] if sample else None,
        }

    a5_db = restore_root / "data/commander/winter_a5.sqlite3"
    if a5_db.is_file():
        with closing(sqlite3.connect(a5_db.resolve().as_uri() + "?mode=ro", uri=True)) as con:
            conv_count = con.execute("SELECT COUNT(*) FROM conversations").fetchone()[0]
            msg_count = con.execute("SELECT COUNT(*) FROM messages").fetchone()[0]
            sample_conv = con.execute(
                "SELECT id, title, created_at FROM conversations ORDER BY created_at ASC LIMIT 1"
            ).fetchone()
        checks["known_conversation"] = {
            "conversations_count": conv_count,
            "messages_count": msg_count,
            "sample_conversation_id": sample_conv[0] if sample_conv else None,
            "sample_title": sample_conv[1] if sample_conv else None,
        }

    paper_db = restore_root / "engine/memory_training/private/vibe_paper_desk.sqlite3"
    if paper_db.is_file():
        with closing(sqlite3.connect(paper_db.resolve().as_uri() + "?mode=ro", uri=True)) as con:
            desks = con.execute("SELECT id, digest FROM desks ORDER BY id ASC").fetchall()
            plans = con.execute("SELECT COUNT(*) FROM plans").fetchone()[0]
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


def main(argv=None) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source-root", type=Path, default=ROOT)
    parser.add_argument(
        "--out-dir",
        type=Path,
        default=ROOT.parent / f"winter-backup-{datetime.now():%Y%m%d-%H%M%S}",
    )
    parser.add_argument("--allow-active-locks", action="store_true")
    args = parser.parse_args(argv)
    source_root = args.source_root.resolve()

    existing_locks = [rel for rel in LOCK_CANDIDATES if (source_root / rel).exists()]
    if existing_locks and not args.allow_active_locks:
        print("Active Winter locks detected (stop Winter first or pass --allow-active-locks):")
        for rel in existing_locks:
            print("  -", rel)
        return 2

    backup_dir = args.out_dir.resolve()
    db_root = backup_dir / "dbs"
    restore_dir = backup_dir / "restore_test"
    backup_dir.mkdir(parents=True, exist_ok=False)

    dbs = discover_live_dbs(source_root)
    manifest = {"created_at": datetime.now().isoformat(), "source_root": str(source_root), "databases": []}
    for src in dbs:
        rel = src.relative_to(source_root)
        entry = sqlite_backup(src, db_root / rel, base_root=source_root)
        manifest["databases"].append(entry)
        print(f"[BACKUP OK] {entry['relpath']} ({entry['size_bytes']:,} bytes)")

    if db_root.exists():
        shutil.copytree(db_root, restore_dir)
    else:
        restore_dir.mkdir(parents=True, exist_ok=True)
    manifest["restore_verification"] = verify_restored_samples(restore_dir)
    (backup_dir / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps(manifest["restore_verification"], ensure_ascii=False, indent=2))
    print(f"Manifest saved: {backup_dir / 'manifest.json'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
