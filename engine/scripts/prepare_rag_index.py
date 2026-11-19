"""Prepare local semantic search without modifying the authoritative SQLite DB."""
from __future__ import annotations

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]


def read_current_documents(path):
    from memory_training.knowledge_store import KnowledgeStore
    from early_winter.workbench.knowledge_chat import _understanding_text, _learning_version
    documents, identities, source_cache = {}, {}, {}
    with sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        ready = {row[0] for row in db.execute("SELECT id FROM knowledge_sources WHERE status='ready'")}
        ids = [row[0] for row in db.execute("SELECT k.note_id FROM knowledge_memories k JOIN notes n ON n.id=k.note_id WHERE n.deleted_at IS NULL ORDER BY k.note_id")]
        for note_id in ids:
            item = KnowledgeStore._memory(db, note_id, source_cache)
            if item["status"] != "active" or not item["source_ids"] or not set(item["source_ids"]).issubset(ready):
                continue
            documents[note_id] = (item["title"], item["text"], _understanding_text(item, None))
            identities[note_id] = {"revision": item["revision"], "learning_version": _learning_version(item)}
    return documents, identities


def main():
    from early_winter.workbench import knowledge_vectors as vectors
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, default=ROOT / "memory_training/private/knowledge.db")
    parser.add_argument("--download-model", action="store_true", help="Explicitly allow public model downloads; no private text is uploaded.")
    parser.add_argument("--model", default=vectors.DEFAULT_MODEL)
    parser.add_argument("--min-similarity", type=float, default=None)
    parser.add_argument("--rrf-k", type=int, default=None)
    parser.add_argument("--disable", action="store_true")
    parser.add_argument("--status", action="store_true")
    parser.add_argument("--keep-disabled", action="store_true")
    args = parser.parse_args()
    if args.status:
        print(json.dumps(vectors.status(), ensure_ascii=False, indent=2)); return
    if args.disable:
        settings = vectors.load_settings()
        vectors.configure(settings, enabled=False)
        print(json.dumps({"enabled": False, "mode": "bm25"})); return
    if not args.db.is_file():
        parser.error("The SQLite knowledge database does not exist.")
    os.environ.setdefault("HF_HOME", str(vectors.RAG_ROOT / "hf"))
    os.environ.setdefault("HF_HUB_DISABLE_TELEMETRY", "1")
    from fastembed import TextEmbedding
    model = TextEmbedding(args.model, cache_dir=str(vectors.RAG_ROOT / "models"),
                          threads=4, providers=["CPUExecutionProvider"],
                          local_files_only=not args.download_model)
    fingerprint = vectors.artifact_fingerprint(model.model._model_dir)
    del model
    try:
        previous = vectors.load_settings()
    except vectors.VectorUnavailable:
        previous = {}
    threshold = args.min_similarity if args.min_similarity is not None else previous.get("min_similarity", .35)
    settings = {"version": 1, "enabled": True, "model_name": args.model,
                "model_fingerprint": fingerprint, "min_similarity": threshold,
                "chunk_tokens": 120, "overlap_tokens": 24, "threads": 4,
                "rrf_k": args.rrf_k if args.rrf_k is not None else previous.get("rrf_k", 60)}
    # The source database is read-only; full refresh may prune only this index namespace.
    documents, identities = read_current_documents(args.db)
    print(json.dumps({"stage": "indexing", "documents": len(documents), "model": args.model}), flush=True)
    try:
        receipt = vectors.prepare_index(documents, namespace=str(args.db.resolve()), identities=identities,
                                        settings=settings, prune=True)
        vectors.configure(settings, enabled=not args.keep_disabled)
    finally:
        vectors.close_indexes()
    receipt.update(created_at=datetime.now(timezone.utc).isoformat(),
                   enabled=not args.keep_disabled, sqlite_mode="read_only", min_similarity=threshold)
    target = vectors.RAG_ROOT / "preparation_receipt.json"
    target.write_text(json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(receipt, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
