"""Isolated, revocable research fixtures and complete public execution traces.

Origin databases are opened read-only, backed up into RAM, then projected into
new allowlisted databases. No historical runs, credentials or global settings
are copied. A snapshot is a current-version fixture, not a historical archive.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3

from memory_training.knowledge_store import KnowledgeStore
from .knowledge_chat import _source_snapshot, _valid_snapshot
from .task_store import clean


VERSION = 1
_SENSITIVE = {"api_key", "apikey", "authorization", "credentials", "credential",
              "password", "secret", "token", "provider_state", "continuation",
              "encrypted_content", "reasoning", "access_token", "refresh_token"}
_COLUMNS = {
    "knowledge_sources": "id,title,filename,kind,media_type,content,content_hash,status,warnings,created_at,deleted_at",
    "notes": "id,raw,created,deleted_at",
    "knowledge_sections": "id,source_id,note_id,ordinal,locator",
    "knowledge_memories": "note_id,kind",
    "knowledge_memory_sources": "note_id,source_id",
    "knowledge_original_sections": "note_id,text",
    "knowledge_memory_state": "note_id,title,revision,updated_at,edited,stale",
    "knowledge_memory_learning": "note_id,revision,status,body,updated_at",
    "knowledge_source_learning": "source_id,status,body,fingerprint,updated_at",
    "cards": "id,note_id,body,approved,created,approved_at,invalidated_at",
    "knowledge_parents": "note_id,parent_note_id",
    "knowledge_relations": "id,from_id,to_id,from_revision,to_revision,kind,reason,origin,status,known_at,confirmed_at,updated_at",
    "knowledge_relation_sources": "relation_id,source_id",
}


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False,
                      separators=(",", ":"))


def _hash(value):
    def default(item):
        if isinstance(item, bytes):
            return {"bytes_sha256": hashlib.sha256(item).hexdigest(), "bytes": len(item)}
        raise TypeError("Unsupported fingerprint value")
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
        allow_nan=False, separators=(",", ":"), default=default).encode()).hexdigest()


def _file_hash(path):
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _path(value, *, existing=False):
    path = Path(value).absolute()
    if ".." in path.parts:
        raise ValueError("Parent traversal is not permitted.")
    for part in (path, *path.parents):
        if part.is_symlink() or getattr(part, "is_junction", lambda: False)():
            raise ValueError("Symbolic links and junctions are not permitted.")
    if existing and not path.is_file():
        raise ValueError("Required file is unavailable.")
    return path.resolve()


def _time(value):
    if not isinstance(value, str):
        raise ValueError("as_of must be an ISO timestamp with timezone.")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("as_of must include a timezone.")
    return result.astimezone(timezone.utc)


def _before(value, cutoff):
    try:
        date = datetime.fromisoformat(value.replace("Z", "+00:00"))
        return date.replace(tzinfo=timezone.utc) <= cutoff if date.tzinfo is None else date <= cutoff
    except (ValueError, TypeError, AttributeError):
        return False


def _readonly(path):
    db = sqlite3.connect(_path(path, existing=True).as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA query_only=ON")
    return db


def _backup(path):
    """Take one SQLite-consistent snapshot without a sensitive on-disk copy."""
    result = sqlite3.connect(":memory:")
    result.row_factory = sqlite3.Row
    try:
        with closing(_readonly(path)) as source:
            source.backup(result)
        return result
    except Exception:
        result.close()
        raise


def _scrub(value, secrets=()):
    if isinstance(value, dict):
        return {str(k): _scrub(v, secrets) for k, v in value.items()
                if str(k).casefold().replace("-", "_") not in _SENSITIVE
                and not str(k).casefold().replace("-", "_").endswith(("_api_key", "_access_token", "_secret"))}
    if isinstance(value, (tuple, list)):
        return [_scrub(item, secrets) for item in value]
    if isinstance(value, str):
        cleaned = re.sub(r"(?i)\bBearer\s+[A-Za-z0-9._~-]+", "Bearer [redacted]", clean(value, secrets))
        # Tool arguments such as inputs_json can contain another JSON document.
        if cleaned.lstrip().startswith(("{", "[")):
            try:
                parsed = json.loads(cleaned)
                redacted = _scrub(parsed, secrets)
                if redacted != parsed:
                    return _json(redacted)
            except (ValueError, TypeError):
                pass
        return cleaned
    return value


def _knowledge_rows(db, source_ids, cutoff):
    selected = set(source_ids)
    source_rows = [dict(r) for r in db.execute("SELECT " + _COLUMNS["knowledge_sources"] +
        " FROM knowledge_sources ORDER BY id") if r["id"] in selected]
    if len(source_rows) != len(selected) or any(r["status"] != "ready" for r in source_rows):
        raise ValueError("A selected source has been removed or is unavailable.")
    # Record origin versions even for memories that are too recent to expose.
    fingerprints = _source_snapshot(db, source_ids) if source_ids else []
    rows = {name: [] for name in _COLUMNS}
    rows["knowledge_sources"] = source_rows
    if any(not _before(r["created_at"], cutoff) for r in source_rows):
        raise ValueError("A source was unavailable at the requested cutoff.")
    links = {}
    for row in db.execute("SELECT note_id,source_id FROM knowledge_memory_sources ORDER BY note_id,source_id"):
        links.setdefault(row["note_id"], set()).add(row["source_id"])
    states = {r["note_id"]: dict(r) for r in db.execute("SELECT * FROM knowledge_memory_state")}
    note_ids = set()
    for row in db.execute("SELECT " + _COLUMNS["notes"] + " FROM notes ORDER BY id"):
        state = states.get(row["id"], {})
        scope = links.get(row["id"], set())
        if (scope and scope <= selected and row["deleted_at"] is None and not state.get("stale")
                and _before(row["created"], cutoff)
                and _before(state.get("updated_at", row["created"]), cutoff)):
            note_ids.add(row["id"])
            rows["notes"].append(dict(row))
    # Relation provenance must be fully scoped, as well as both endpoints.
    relation_sources = {}
    for row in db.execute("SELECT relation_id,source_id FROM knowledge_relation_sources"):
        relation_sources.setdefault(row["relation_id"], set()).add(row["source_id"])
    relation_ids = set()
    for table, columns in _COLUMNS.items():
        if table in {"notes", "knowledge_sources", "knowledge_relation_sources"}:
            continue
        for record in db.execute("SELECT " + columns + " FROM " + table + " ORDER BY 1"):
            row = dict(record)
            if table == "knowledge_relations":
                if (row["from_id"] not in note_ids or row["to_id"] not in note_ids
                    or not relation_sources.get(row["id"], set()) <= selected
                    or not _before(row["updated_at"], cutoff)):
                    continue
                relation_ids.add(row["id"])
            elif table == "knowledge_source_learning":
                if row["source_id"] not in selected:
                    continue
            elif row.get("note_id") not in note_ids:
                continue
            if "source_id" in row and row["source_id"] not in selected:
                continue
            if table == "knowledge_parents" and row["parent_note_id"] not in note_ids:
                continue
            if table == "cards" and (row["invalidated_at"] or not _before(row["created"], cutoff)):
                continue
            if table.endswith("_learning") and not _before(row["updated_at"], cutoff):
                row.update(status="pending", body="{}", updated_at=cutoff.isoformat())
                if "fingerprint" in row:
                    row["fingerprint"] = ""
            if "body" in row:
                row["body"] = _json(_scrub(json.loads(row["body"])))
            rows[table].append(row)
    rows["knowledge_relation_sources"] = [dict(r) for r in db.execute(
        "SELECT relation_id,source_id FROM knowledge_relation_sources ORDER BY relation_id,source_id")
        if r["relation_id"] in relation_ids]
    return rows, fingerprints


def _news_rows(db, cutoff):
    result = []
    for row in db.execute("SELECT id,metadata_json,canonical_url,first_seen,updated_at,published_sort FROM articles ORDER BY id"):
        item = dict(row)
        data = json.loads(item["metadata_json"])
        if (not _before(data.get("published_at"), cutoff)
                or not _before(item["updated_at"] or item["first_seen"], cutoff)):
            continue
        # News connector metadata can contain collection credentials/settings.
        item["metadata_json"] = _json(_scrub({k: data[k] for k in
            ("title", "content", "summary", "published_at", "content_scope", "author", "source") if k in data}))
        result.append(item)
    return result


def _projection(knowledge_path, source_ids, as_of, news_path=None):
    cutoff = _time(as_of)
    with closing(_backup(knowledge_path)) as db:
        rows, fingerprints = _knowledge_rows(db, source_ids, cutoff)
    news = None
    if news_path:
        with closing(_backup(news_path)) as db:
            news = _news_rows(db, cutoff)
    return rows, news, {"knowledge_sha256": _hash(rows), "source_fingerprints": fingerprints,
                        "news_sha256": _hash(news) if news is not None else None}


def _write_json(path, value):
    with path.open("x", encoding="utf-8", newline="\n") as stream:
        stream.write(_json(value) + "\n")


def create_snapshot(root, knowledge_store, source_ids, *, news_db_path=None,
                    as_of, case_id, objective):
    """Create root/case_id exclusively and return its integrity manifest.

    Passing a news database authorizes all eligible saved articles in that DB.
    Attachment image tables are excluded from this text research fixture.
    """
    if not isinstance(case_id, str) or not re.fullmatch(r"[A-Za-z0-9_-]{1,80}", case_id):
        raise ValueError("case_id must be a plain identifier.")
    if (not isinstance(source_ids, (list, tuple)) or len(source_ids) > 8
            or any(not isinstance(s, str) or not s for s in source_ids)
            or len(set(source_ids)) != len(source_ids)):
        raise ValueError("Select up to eight distinct knowledge sources.")
    if not isinstance(objective, str) or not 1 <= len(objective.strip()) <= 4000:
        raise ValueError("An objective of 1–4000 characters is required.")
    if _scrub(objective) != objective:
        raise ValueError("The objective must not contain credentials.")
    cutoff = _time(as_of)
    if cutoff > datetime.now(timezone.utc):
        raise ValueError("The cutoff cannot be in the future.")
    selected = sorted(source_ids)
    origin_path = _path(knowledge_store.path, existing=True)
    news_path = _path(news_db_path, existing=True) if news_db_path else None
    rows, news, origin_fingerprints = _projection(origin_path, selected, cutoff.isoformat(), news_path)
    destination = _path(root) / case_id
    _path(destination)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.mkdir(exist_ok=False)
    knowledge_file = destination / "knowledge.sqlite3"
    KnowledgeStore(knowledge_file)
    with closing(sqlite3.connect(knowledge_file)) as target, target:
        target.execute("PRAGMA foreign_keys=OFF")
        # Only freshly initialized empty tables are modified here.
        for table, records in rows.items():
            columns = _COLUMNS[table]
            target.executemany("INSERT INTO " + table + "(" + columns + ") VALUES(" +
                ",".join("?" for _ in columns.split(",")) + ")",
                [tuple(row[key] for key in columns.split(",")) for row in records])
        if target.execute("PRAGMA foreign_key_check").fetchall():
            raise ValueError("The isolated source projection is inconsistent.")
    news_file = None
    if news is not None:
        news_file = destination / "news.sqlite3"
        with closing(sqlite3.connect(news_file)) as target, target:
            target.execute("CREATE TABLE articles (id TEXT PRIMARY KEY, metadata_json TEXT, canonical_url TEXT, first_seen TEXT, updated_at TEXT, published_sort TEXT)")
            target.executemany("INSERT INTO articles VALUES(?,?,?,?,?,?)", [tuple(row[key] for key in
                ("id", "metadata_json", "canonical_url", "first_seen", "updated_at", "published_sort")) for row in news])
    manifest = {"version": VERSION, "snapshot_dir": str(destination), "case_id": case_id,
        "objective": objective.strip(), "source_ids": selected, "as_of": cutoff.isoformat(),
        "retrieval_mode": "bm25", "search_enabled": False, "include_x": False,
        "knowledge_file": knowledge_file.name, "news_file": news_file.name if news_file else None,
        "knowledge_sha256": _file_hash(knowledge_file), "news_sha256": _file_hash(news_file) if news_file else None,
        "origin": {"knowledge_path": str(origin_path), "news_path": str(news_path) if news_path else None,
                   **origin_fingerprints},
        "limitations": ["Current versions only; overwritten history is not reconstructed.",
                        "Text research fixture; attachment image tables, historical runs and connector settings are excluded."]}
    manifest["fingerprint"] = _hash(manifest)
    _write_json(destination / "manifest.json", manifest)
    # Concurrent revocation during projection must prevent accepting the fixture.
    return load_manifest(destination)


def load_manifest(snapshot_dir, *, validate_origin=True):
    directory = _path(snapshot_dir)
    path = _path(directory / "manifest.json", existing=True)
    manifest = json.loads(path.read_text(encoding="utf-8"))
    if (not isinstance(manifest, dict) or manifest.get("version") != VERSION
            or manifest.get("fingerprint") != _hash({k: v for k, v in manifest.items() if k != "fingerprint"})
            or manifest.get("snapshot_dir") != str(directory)
            or manifest.get("knowledge_file") != "knowledge.sqlite3"
            or manifest.get("news_file") not in (None, "news.sqlite3")
            or manifest.get("retrieval_mode") != "bm25" or manifest.get("search_enabled") is not False):
        raise ValueError("Invalid experiment snapshot manifest.")
    for prefix in ("knowledge", "news"):
        if manifest[prefix + "_file"]:
            data_path = _path(directory / manifest[prefix + "_file"], existing=True)
            if _file_hash(data_path) != manifest[prefix + "_sha256"]:
                raise ValueError("Experiment snapshot contents have changed.")
    if validate_origin:
        origin = manifest["origin"]
        _, _, current = _projection(origin["knowledge_path"], manifest["source_ids"], manifest["as_of"], origin["news_path"])
        if any(current[key] != origin[key] for key in current):
            raise ValueError("Experiment sources have changed or been revoked.")
    # Public alias is derived only after validating the sealed on-disk fields.
    # It is deliberately absent from manifest.json to avoid a circular hash.
    return {**manifest, "snapshot_id": manifest["fingerprint"]}


def validate_origin(snapshot_dir):
    """Return False on missing, modified, inaccessible or revoked provenance."""
    try:
        load_manifest(snapshot_dir)
        return True
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        return False


def clone_rollout(snapshot_dir, run_dir):
    """Create an independent writable copy; never reuse a prior run directory."""
    manifest = load_manifest(snapshot_dir)
    target = _path(run_dir)
    source = _path(snapshot_dir)
    if target == source or source in target.parents:
        raise ValueError("Rollouts must be outside the immutable snapshot directory.")
    target.parent.mkdir(parents=True, exist_ok=True)
    target.mkdir(exist_ok=False)
    for prefix in ("knowledge", "news"):
        filename = manifest[prefix + "_file"]
        if filename:
            with closing(_backup(source / filename)) as db, closing(sqlite3.connect(target / filename)) as copy:
                db.backup(copy)
    _write_json(target / "lineage.json", {"version": VERSION, "snapshot_dir": str(source),
        "snapshot_fingerprint": manifest["fingerprint"], "case_id": manifest["case_id"],
        "source_ids": manifest["source_ids"], "as_of": manifest["as_of"],
        "origin_fingerprints": {k: v for k, v in manifest["origin"].items() if not k.endswith("_path")}})
    return KnowledgeStore(target / manifest["knowledge_file"]), target / manifest["news_file"] if manifest["news_file"] else None


def export_trace(knowledge, task_id, secrets=()):
    """Export full stored actions/observations, excluding opaque provider state.

    Explicit upstream tool truncation remains visible; this exporter does not
    impose another character limit. Reads neither mutate nor initialize the DB.
    """
    path = _path(knowledge.path, existing=True)
    lineage_file = path.parent / "lineage.json"
    lineage = None
    if lineage_file.exists():
        lineage = json.loads(_path(lineage_file, existing=True).read_text(encoding="utf-8"))
        manifest = load_manifest(lineage["snapshot_dir"])
        if lineage["snapshot_fingerprint"] != manifest["fingerprint"]:
            raise ValueError("Rollout provenance has changed.")
    with closing(_readonly(path)) as db:
        db.execute("BEGIN")
        row = db.execute("SELECT t.*,r.body FROM knowledge_research_tasks t JOIN runs r ON r.id=t.run_id WHERE t.id=? AND r.kind='research_task'", (task_id,)).fetchone()
        if row is None:
            raise ValueError("Research task is unavailable.")
        record = dict(row)
        body = json.loads(record.pop("body"))
        if body.get("version") != 1 or (body.get("snapshot") is not None and not _valid_snapshot(db, body["snapshot"])):
            raise ValueError("Research task sources have been revoked.")
        if lineage and (sorted(body.get("source_ids", [])) != lineage["source_ids"] or body.get("as_of") != lineage["as_of"]
                        or body.get("search_enabled") or body.get("retrieval_mode") != "bm25"):
            raise ValueError("Research task does not match its isolated fixture.")
        sources = _source_snapshot(db, sorted(body.get("source_ids", [])))
    calls, observations, assistant_text = [], {}, []
    for message in body.get("messages", []):
        if message.get("role") == "assistant":
            if message.get("content"):
                assistant_text.append(message["content"])
            for call in message.get("tool_calls", []):
                function = call["function"]
                arguments = function["arguments"]
                calls.append({"call_id": call["id"], "action": function["name"],
                    "arguments": json.loads(arguments) if isinstance(arguments, str) else arguments})
        elif message.get("role") == "tool":
            content = message.get("content")
            try:
                content = json.loads(content) if isinstance(content, str) else content
            except ValueError:
                pass
            observations.setdefault(message["tool_call_id"], []).append(content)
    for call in calls:
        call["observations"] = observations.get(call["call_id"], [])
    events = [{k: event[k] for k in ("step", "kind", "name", "status", "summary", "usage", "remote") if k in event}
              for event in body.get("events", [])]
    usage = {}
    for event in events:
        for key, value in event.get("usage", {}).items():
            if type(value) is int and value >= 0:
                usage[key] = usage.get(key, 0) + value
    evidence = body.get("tool_state") or {}
    result = body.get("result")
    trace = {"version": VERSION, "task_id": task_id, "objective": body.get("objective"),
        "status": record["status"], "provider": record["provider"], "model": record["model"],
        "as_of": body.get("as_of"), "source_ids": body.get("source_ids", []),
        "lineage": lineage or {"source_fingerprints": sources}, "actions": calls,
        "assistant_text": assistant_text, "events": events, "usage": usage,
        "errors": {"code": record["error_code"], "uncertain_request": bool(body.get("uncertain_request")),
                   "events": [e for e in events if e.get("status") in {"failed", "unknown", "unavailable", "interrupted"}]},
        "deliverable": result, "citations": result.get("citations", []) if result else [],
        "evidence": evidence.get("evidence", {}), "method_runs": evidence.get("method_runs", []),
        "steps_used": record["steps_used"], "search_calls": record["search_calls"],
        "elapsed_seconds": record["elapsed_seconds"], "export_truncated": False}
    return _scrub(trace, secrets)
