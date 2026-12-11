"""Local, source-backed knowledge relations; no model calls or automatic forgetting.

Confirmed means that a user accepted the relation, not that its claim is true.
Inferred means an Agent proposed a sufficiently strong, quote-backed relation;
the model's confidence is a self-rating, not an empirical probability of truth.
The graph is a projection over current managed memories. ``as_of`` filters what
was available; it does not reconstruct deleted text or earlier memory versions.
Read helpers accept an existing transaction and never write, commit or migrate.
"""
from contextlib import closing
import hashlib
import json
import math
import re
import sqlite3
import unicodedata

from . import memory_agent as memory


EDITABLE_KINDS = ("related", "supports", "contradicts", "qualifies", "supersedes")
RELATION_KINDS = EDITABLE_KINDS + ("derived_from",)
SYMMETRIC_KINDS = ("related", "contradicts")
ACTIVE_STATUSES = ("candidate", "inferred", "confirmed")
RETRIEVABLE_STATUSES = ("inferred", "confirmed")
SEMANTIC_KINDS = ("related", "supports", "contradicts", "qualifies")
_STOP = {"the", "and", "for", "with", "this", "that", "from", "have", "into",
         "可以", "如果", "因此", "需要", "這個", "記憶", "知識", "研究", "我們"}


def initialize_schema(db):
    """Called only by the knowledge store's explicit schema initialization."""
    schema = """CREATE TABLE IF NOT EXISTS {table} (
        id INTEGER PRIMARY KEY, from_id INTEGER NOT NULL REFERENCES notes(id),
        to_id INTEGER NOT NULL REFERENCES notes(id), from_revision INTEGER NOT NULL,
        to_revision INTEGER NOT NULL, kind TEXT NOT NULL, reason TEXT NOT NULL,
        origin TEXT NOT NULL, status TEXT NOT NULL, known_at TEXT NOT NULL,
        confirmed_at TEXT, updated_at TEXT NOT NULL,
        inference_json TEXT NOT NULL DEFAULT '{{}}',
        CHECK(from_id != to_id),
        CHECK(kind IN ('related','supports','contradicts','qualifies','supersedes')),
        CHECK(origin IN ('user','keyword','agent')),
        CHECK(status IN ('candidate','inferred','confirmed','invalidated','deleted')))
    """
    previous = db.execute("SELECT sql FROM sqlite_master WHERE type='table' AND name='knowledge_relations'").fetchone()
    if previous and "'agent'" not in previous[0]:
        # SQLite CHECK constraints require rebuilding the table. Preserve IDs
        # and source links together, with foreign keys enabled throughout.
        db.execute("SAVEPOINT semantic_graph_migration")
        try:
            sources = db.execute("SELECT relation_id,source_id FROM knowledge_relation_sources").fetchall()
            db.execute(schema.format(table="knowledge_relations_v2"))
            columns = "id,from_id,to_id,from_revision,to_revision,kind,reason,origin,status,known_at,confirmed_at,updated_at"
            db.execute(f"INSERT INTO knowledge_relations_v2({columns}) SELECT {columns} FROM knowledge_relations")
            db.execute("DROP TABLE knowledge_relation_sources")
            db.execute("DROP TABLE knowledge_relations")
            db.execute("ALTER TABLE knowledge_relations_v2 RENAME TO knowledge_relations")
            _source_schema(db)
            db.executemany("INSERT INTO knowledge_relation_sources VALUES(?,?)", sources)
            db.execute("RELEASE SAVEPOINT semantic_graph_migration")
        except Exception:
            db.execute("ROLLBACK TO SAVEPOINT semantic_graph_migration")
            db.execute("RELEASE SAVEPOINT semantic_graph_migration")
            raise
    else:
        db.execute(schema.format(table="knowledge_relations"))
    db.execute("""CREATE UNIQUE INDEX IF NOT EXISTS knowledge_relations_active
        ON knowledge_relations(from_id,to_id,kind) WHERE status IN ('candidate','inferred','confirmed')""")
    _source_schema(db)
    db.execute("CREATE INDEX IF NOT EXISTS knowledge_relations_to ON knowledge_relations(to_id)")
    db.execute("CREATE INDEX IF NOT EXISTS knowledge_relation_sources_source ON knowledge_relation_sources(source_id,relation_id)")


def _source_schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS knowledge_relation_sources (
        relation_id INTEGER NOT NULL REFERENCES knowledge_relations(id),
        source_id TEXT NOT NULL REFERENCES knowledge_sources(id),
        PRIMARY KEY(relation_id,source_id))""")


def _has_table(db, name):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (name,)).fetchone() is not None


def _identifier(value, label="記憶"):
    if type(value) is not int or value < 1:
        raise ValueError(f"{label}識別碼無效。")
    return value


def _scope(source_ids):
    if source_ids is None:
        return None
    if not isinstance(source_ids, (list, tuple, set)) or any(
            not isinstance(value, str) or not value or len(value) > 200 for value in source_ids):
        raise ValueError("知識來源範圍無效。")
    return set(source_ids)


def _endpoint(db, note_id, cache, *, source_metadata=None):
    if note_id in cache:
        return cache[note_id]
    row = db.execute("""SELECT n.id,n.created,n.deleted_at,
        COALESCE(s.revision,1) revision,COALESCE(s.stale,0) stale,s.updated_at
        FROM notes n JOIN knowledge_memories k ON k.note_id=n.id
        LEFT JOIN knowledge_memory_state s ON s.note_id=n.id WHERE n.id=?""", (note_id,)).fetchone()
    if row is None:
        cache[note_id] = None
        return None
    item = dict(row)
    if source_metadata is None:
        sources = db.execute("""SELECT s.id,s.status,s.created_at FROM knowledge_memory_sources m
            JOIN knowledge_sources s ON s.id=m.source_id WHERE m.note_id=? ORDER BY s.id""", (note_id,)).fetchall()
    else:
        # The caller read this metadata in the same transaction. Avoid repeatedly
        # visiting source rows, which also hold large original-document BLOBs.
        sources = [source_metadata[row[0]] for row in db.execute(
            "SELECT source_id FROM knowledge_memory_sources WHERE note_id=? ORDER BY source_id", (note_id,))
            if row[0] in source_metadata]
    item["source_ids"] = [source["id"] for source in sources]
    item["active"] = not item["deleted_at"] and not item["stale"] and bool(sources) and all(
        source["status"] == "ready" for source in sources)
    item["deleted"] = bool(item["deleted_at"]) or any(source["status"] == "deleted" for source in sources)
    times = [memory.timestamp(item["created"], legacy=True)]
    times.extend(memory.timestamp(source["created_at"], legacy=True) for source in sources)
    if item["revision"] > 1 and item["updated_at"]:
        times.append(memory.timestamp(item["updated_at"], legacy=True))
    event = db.execute("SELECT imported_at,available_at FROM event_imports WHERE note_id=?", (note_id,)).fetchone()
    if event:
        times.extend(memory.timestamp(value, legacy=True) for value in event)
    item["visible_at"] = max(times)
    cache[note_id] = item
    return item


def _relations(db, source_ids=None, *, memory_id=None, as_of=None, include_inactive=False,
               endpoint_cache=None, source_metadata=None, relation_ids=None):
    """Read relations; optional lookup data belongs to this unchanged transaction only."""
    scope = _scope(source_ids)
    cutoff = memory.timestamp(as_of if as_of is not None else memory.utc_now())
    if scope == set() or relation_ids == set() or not _has_table(db, "knowledge_memories"):
        return []
    cache = endpoint_cache if endpoint_cache is not None else {}
    result, rows = [], []
    if _has_table(db, "knowledge_relations"):
        sql, params = "SELECT * FROM knowledge_relations", ()
        if memory_id is not None:
            sql += " WHERE from_id=? OR to_id=?"
            params = (memory_id, memory_id)
        for row in db.execute(sql + " ORDER BY id", params):
            if relation_ids is not None and row["id"] not in relation_ids:
                continue
            item = dict(row)
            item["inference"] = json.loads(item.pop("inference_json", "{}"))
            item["synthetic"] = False
            item["source_ids"] = [value[0] for value in db.execute(
                "SELECT source_id FROM knowledge_relation_sources WHERE relation_id=? ORDER BY source_id", (item["id"],))]
            rows.append(item)
    sql, params = "SELECT note_id,parent_note_id FROM knowledge_parents", ()
    if memory_id is not None:
        sql += " WHERE note_id=? OR parent_note_id=?"
        params = (memory_id, memory_id)
    for row in db.execute(sql + " ORDER BY note_id,parent_note_id", params):
        parent_id = f"parent:{row[0]}:{row[1]}"
        if relation_ids is not None and parent_id not in relation_ids:
            continue
        left, right = (_endpoint(db, ident, cache, source_metadata=source_metadata) for ident in row)
        if not left or not right:
            continue
        known_at = max(left["visible_at"], right["visible_at"]).isoformat()
        rows.append({"id": parent_id, "from_id": row[0], "to_id": row[1],
                     "from_revision": left["revision"], "to_revision": right["revision"],
                     "kind": "derived_from", "reason": "既有記憶的來源依賴；不代表研究主張已被驗證。",
                     "origin": "provenance", "status": "confirmed", "known_at": known_at,
                     "confirmed_at": known_at, "updated_at": known_at, "synthetic": True,
                     "source_ids": sorted(set(left["source_ids"]) | set(right["source_ids"]))})
    for item in rows:
        left, right = (_endpoint(db, item[key], cache, source_metadata=source_metadata)
                       for key in ("from_id", "to_id"))
        actual_sources = set(left["source_ids"] if left else ()) | set(right["source_ids"] if right else ())
        all_sources = actual_sources | set(item["source_ids"])
        if scope is not None and not all_sources.issubset(scope):
            continue
        if memory.timestamp(item["known_at"], legacy=True) > cutoff:
            continue
        if item["confirmed_at"] and memory.timestamp(item["confirmed_at"], legacy=True) > cutoff:
            continue
        if any(endpoint and endpoint["visible_at"] > cutoff for endpoint in (left, right)):
            continue
        if not left or not right or left["deleted"] or right["deleted"]:
            item["status"] = "deleted"
        elif item["status"] in ACTIVE_STATUSES and (
                not left["active"] or not right["active"] or
                left["revision"] != item["from_revision"] or right["revision"] != item["to_revision"] or
                actual_sources != set(item["source_ids"])):
            item["status"] = "invalidated"
        if item["status"] == "deleted":
            item["reason"] = ""
        if item["status"] in ("deleted", "invalidated"):
            item["inference"] = {}
            if item["origin"] == "agent":
                item["reason"] = ""
        if item["status"] not in ACTIVE_STATUSES and not include_inactive:
            continue
        item["source_ids"] = sorted(all_sources)
        result.append(item)
    return result


def scoped_relations(db, source_ids, *, as_of=None, relation_ids=None):
    """Check current provenance and eligibility for all or the specified relations."""
    if source_ids is None:
        raise ValueError("召回知識關係必須指定來源範圍。")
    selected = None if relation_ids is None else set(relation_ids)
    return [item for item in _relations(db, source_ids, as_of=as_of, relation_ids=selected)
            if item["status"] in RETRIEVABLE_STATUSES]


def graph_fingerprint(db, source_ids):
    """Content-free fence of retrievable edges, unaffected by pending candidates."""
    if source_ids is None:
        raise ValueError("關係快照必須指定來源範圍。")
    keys = ("id", "from_id", "to_id", "from_revision", "to_revision", "kind", "origin",
            "status", "known_at", "confirmed_at", "updated_at", "source_ids", "synthetic")
    values = [{**{key: item[key] for key in keys},
               **({"inference": item["inference"]} if item.get("inference") else {})}
              for item in scoped_relations(db, source_ids)]
    encoded = json.dumps(values, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
    return hashlib.sha256(encoded.encode()).hexdigest()


def invalidate_relations(db, note_ids, now, *, deleted=False):
    """Participate in the caller's edit/delete transaction; never commit it."""
    if not note_ids or not _has_table(db, "knowledge_relations"):
        return
    marks = ",".join("?" for _ in note_ids)
    where = f"from_id IN ({marks}) OR to_id IN ({marks})"
    params = list(note_ids) * 2
    if deleted:
        db.execute(f"UPDATE knowledge_relations SET status='deleted',reason='',inference_json='{{}}',updated_at=? WHERE {where}", [now] + params)
    else:
        db.execute(f"UPDATE knowledge_relations SET status='invalidated',inference_json='{{}}',"
                   "reason=CASE WHEN origin='agent' THEN '' ELSE reason END,updated_at=? "
                   f"WHERE ({where}) "
                   "AND status IN ('candidate','inferred','confirmed')", [now] + params)


def _terms(text):
    text = unicodedata.normalize("NFKC", text).casefold()
    terms = set(re.findall(r"[a-z][a-z0-9_]{2,}", text))
    for phrase in re.findall(r"[\u3400-\u9fff]+", text):
        terms.update(phrase[i:i + width] for width in (2, 3) for i in range(len(phrase) - width + 1))
    return terms - _STOP


class KnowledgeGraph:
    def __init__(self, store):
        self.store = store

    def _read(self):
        # A read must not invoke KnowledgeStore._open(), whose legacy adoption
        # intentionally commits migrations. This URI cannot create a database.
        db = sqlite3.connect(self.store.path.resolve().as_uri() + "?mode=ro", uri=True, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        return db

    def list_relations(self, memory_id=None, *, source_ids=None, as_of=None, include_inactive=False):
        if memory_id is not None:
            _identifier(memory_id)
        with closing(self._read()) as db:
            return _relations(db, source_ids, memory_id=memory_id, as_of=as_of, include_inactive=include_inactive)

    @staticmethod
    def _check_endpoint(db, note_id, expected_revision=None):
        item = _endpoint(db, _identifier(note_id), {})
        if not item or not item["active"]:
            raise ValueError("關係兩端都必須是仍有效的記憶。")
        if item["visible_at"] > memory.timestamp(memory.utc_now()):
            raise ValueError("記憶尚未到可用時間，不能建立或建議關係。")
        if expected_revision is not None and (type(expected_revision) is not int or expected_revision != item["revision"]):
            raise ValueError("記憶已被其他操作修改，請重新載入後建立關係。")
        return item

    @staticmethod
    def _cycle(db, from_id, to_id, ignore=None):
        adjacency = {}
        for item in _relations(db):
            if item["kind"] == "supersedes" and item["id"] != ignore and item["status"] == "confirmed":
                adjacency.setdefault(item["from_id"], []).append(item["to_id"])
        pending, visited = [to_id], set()
        while pending:
            current = pending.pop()
            if current == from_id:
                raise ValueError("取代關係不能形成循環。")
            if current not in visited:
                visited.add(current)
                pending.extend(adjacency.get(current, ()))

    def _changed(self, db, source_ids, now):
        """Invalidate graph-aware chat only; original knowledge has not changed.

        Research/API logs and their retrieval policy have independent lifetimes.
        Legacy chats did not receive graph content. Current chats whose full
        source scope cannot see the changed edge remain valid too.
        """
        if not source_ids:
            return
        marks = ",".join("?" for _ in source_ids)
        rows = db.execute("SELECT DISTINCT r.id,r.body FROM runs r JOIN knowledge_run_sources s ON s.run_id=r.id "
                          f"WHERE r.kind='book_chat' AND s.source_id IN ({marks})", source_ids).fetchall()
        for row in rows:
            try:
                body = json.loads(row["body"])
                snapshot = body.get("snapshot") if isinstance(body, dict) else None
                if (not isinstance(snapshot, dict) or snapshot.get("version") != 2 or
                        not isinstance(snapshot.get("graph_fingerprint"), str)):
                    continue
                scope = [source["id"] for source in snapshot["sources"]]
                current = graph_fingerprint(db, scope)
            except (ValueError, TypeError, KeyError):
                # Invalid snapshots are already rejected/scrubbed by the chat
                # loader. A graph edit must not touch unrelated legacy records.
                continue
            if current != snapshot["graph_fingerprint"]:
                db.execute("UPDATE runs SET body=? WHERE id=?", (memory.dump({"memory_changed": True,
                    "reason": "knowledge_relation_changed", "changed_at": now}), row["id"]))

    def add_relation(self, from_id, to_id, kind, reason, *, status="confirmed", origin="user",
                     expected_from_revision=None, expected_to_revision=None):
        _identifier(from_id); _identifier(to_id)
        if from_id == to_id:
            raise ValueError("不能將記憶連結到自己。")
        if kind not in EDITABLE_KINDS:
            raise ValueError("關係類型無效；衍生來源由既有記憶自動提供。")
        if status not in ("candidate", "confirmed") or origin not in ("user", "keyword"):
            raise ValueError("關係狀態或來源無效。")
        if origin == "keyword" and (kind != "related" or status != "candidate"):
            raise ValueError("詞語建議只能先保存為待確認的相關關係。")
        if not isinstance(reason, str) or not reason.strip() or len(reason) > 2000:
            raise ValueError("請提供 1 至 2000 字元的關係理由。")
        with closing(self.store._open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            left = self._check_endpoint(db, from_id, expected_from_revision)
            right = self._check_endpoint(db, to_id, expected_to_revision)
            if kind in SYMMETRIC_KINDS and from_id > to_id:
                from_id, to_id, left, right = to_id, from_id, right, left
            for old in _relations(db, memory_id=from_id, include_inactive=True):
                if old["from_id"] == from_id and old["to_id"] == to_id and old["kind"] == kind and not old["synthetic"]:
                    if old["status"] in ACTIVE_STATUSES:
                        return old
                    # Repair stale active flags if a previous lifecycle hook
                    # was skipped; the current read has already checked versions.
                    db.execute("UPDATE knowledge_relations SET status=?,inference_json='{}',"
                               "reason=CASE WHEN origin='agent' THEN '' ELSE reason END "
                               "WHERE id=? AND status IN ('candidate','inferred','confirmed')",
                               (old["status"], old["id"]))
            if kind == "supersedes" and status == "confirmed":
                self._cycle(db, from_id, to_id)
            now = memory.utc_now()
            sources = sorted(set(left["source_ids"]) | set(right["source_ids"]))
            relation_id = db.execute("""INSERT INTO knowledge_relations
                (from_id,to_id,from_revision,to_revision,kind,reason,origin,status,known_at,confirmed_at,updated_at)
                VALUES(?,?,?,?,?,?,?,?,?,?,?)""", (from_id, to_id, left["revision"], right["revision"],
                kind, reason.strip(), origin, status, now, now if status == "confirmed" else None, now)).lastrowid
            db.executemany("INSERT INTO knowledge_relation_sources VALUES(?,?)", [(relation_id, source) for source in sources])
            if status == "confirmed":
                self._changed(db, sources, now)
            return next(item for item in _relations(db, memory_id=from_id) if item["id"] == relation_id)

    def add_inferred_relations(self, items, *, provider, model, auto_link=True,
                               source_ids=None, expected_fingerprint=None,
                               expected_memories=None, prompt_version="semantic-relations-v1"):
        """Atomically persist quote-backed model judgments over a fixed input set.

        Confidence is a model self-rating, never proof. >= .85 may be inferred;
        .5 to .85 remains a candidate. Existing decisions and same-version
        tombstones win over repeated model output. No text is restored or sent.
        ``expected_memories`` fences every input even when ``items`` is empty.
        """
        if not isinstance(items, list) or len(items) > 64 or type(auto_link) is not bool:
            raise ValueError("語義關係批次格式或數量無效。")
        for label in (provider, model):
            if (not isinstance(label, str) or not label.strip() or len(label) > 200 or
                    any(ord(char) < 32 for char in label)):
                raise ValueError("語義關係的模型來源無效。")
        if not isinstance(prompt_version, str) or not re.fullmatch(r"[A-Za-z0-9_.:-]{1,80}", prompt_version):
            raise ValueError("語義關係的提示版本無效。")
        scope = _scope(source_ids)
        if expected_fingerprint is not None and (scope is None or not isinstance(expected_fingerprint, str)
                or not re.fullmatch(r"[0-9a-f]{64}", expected_fingerprint)):
            raise ValueError("語義關係快照無效。")
        if expected_memories is not None and (not isinstance(expected_memories, list) or len(expected_memories) > 65):
            raise ValueError("語義記憶快照無效。")
        fields = {"from_id", "to_id", "from_revision", "to_revision", "kind", "reason",
                  "from_quote", "to_quote", "conditions", "confidence"}
        with closing(self.store._open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if expected_fingerprint is not None and graph_fingerprint(db, source_ids) != expected_fingerprint:
                raise ValueError("知識關係已變更，請重新分析。")
            checked = {}
            for expected in expected_memories or ():
                if not isinstance(expected, dict) or set(expected) != {"id", "revision", "source_ids", "text_hash"}:
                    raise ValueError("語義記憶快照無效。")
                ident = _identifier(expected["id"])
                _identifier(expected["revision"])
                if ident in checked:
                    raise ValueError("語義記憶快照包含重複項目。")
                current = self._check_endpoint(db, ident, expected["revision"])
                current_sources = set(current["source_ids"])
                expected_sources = _scope(expected["source_ids"])
                raw = db.execute("SELECT raw FROM notes WHERE id=?", (ident,)).fetchone()[0]
                if (expected_sources != current_sources or
                        (scope is not None and not current_sources.issubset(scope)) or
                        hashlib.sha256(raw.encode("utf-8")).hexdigest() != expected["text_hash"]):
                    raise ValueError("語義分析的記憶或來源已變更，請重新分析。")
                checked[ident] = (current, raw)
            prepared = []
            for row in items:
                if not isinstance(row, dict) or set(row) != fields:
                    raise ValueError("語義關係欄位無效。")
                item = dict(row)
                for name in ("from_id", "to_id", "from_revision", "to_revision"):
                    _identifier(item[name])
                if item["from_id"] == item["to_id"] or item["kind"] not in SEMANTIC_KINDS:
                    raise ValueError("語義關係類型或端點無效；取代關係需由使用者建立。")
                for name, limit in (("reason", 2000), ("conditions", 1200), ("from_quote", 1200), ("to_quote", 1200)):
                    if not isinstance(item[name], str) or not item[name].strip() or len(item[name]) > limit:
                        raise ValueError("語義關係的理由、條件或引文無效。")
                    if name in ("reason", "conditions"):
                        item[name] = item[name].strip()
                confidence = item["confidence"]
                if type(confidence) not in (int, float) or not math.isfinite(confidence) or not 0 <= confidence <= 1:
                    raise ValueError("語義關係的模型自評分數無效。")
                endpoints = []
                for side in ("from", "to"):
                    ident = item[f"{side}_id"]
                    if expected_memories is not None and ident not in checked:
                        raise ValueError("語義關係引用了未提供的記憶。")
                    endpoint = self._check_endpoint(db, ident, item[f"{side}_revision"])
                    raw = db.execute("SELECT raw FROM notes WHERE id=?", (ident,)).fetchone()[0]
                    if item[f"{side}_quote"] not in raw:
                        raise ValueError("語義關係引文不符合目前記憶原文。")
                    endpoints.append(endpoint)
                sources = sorted(set(endpoints[0]["source_ids"]) | set(endpoints[1]["source_ids"]))
                if scope is not None and not set(sources).issubset(scope):
                    raise ValueError("語義關係超出本次選取的來源範圍。")
                if item["kind"] in SYMMETRIC_KINDS and item["from_id"] > item["to_id"]:
                    for suffix in ("id", "revision", "quote"):
                        item[f"from_{suffix}"], item[f"to_{suffix}"] = item[f"to_{suffix}"], item[f"from_{suffix}"]
                prepared.append((item, sources))
            result_ids, changed_sources = [], set()
            now = memory.utc_now()
            for item, sources in prepared:
                if item["confidence"] < .5:
                    continue
                old_rows = [edge for edge in _relations(db, memory_id=item["from_id"], include_inactive=True)
                            if not edge["synthetic"] and edge["from_id"] == item["from_id"] and
                            edge["to_id"] == item["to_id"] and edge["kind"] == item["kind"]]
                # A user removal remains a decision for this exact pair/version.
                if any(edge["status"] == "deleted" and edge["from_revision"] == item["from_revision"]
                       and edge["to_revision"] == item["to_revision"] for edge in old_rows):
                    continue
                active = next((edge for edge in old_rows if edge["status"] in ACTIVE_STATUSES), None)
                if active:
                    result_ids.append(active["id"])
                    continue
                for edge in old_rows:
                    db.execute("UPDATE knowledge_relations SET status=?,inference_json='{}',"
                               "reason=CASE WHEN origin='agent' THEN '' ELSE reason END WHERE id=? "
                               "AND status IN ('candidate','inferred','confirmed')", (edge["status"], edge["id"]))
                status = "inferred" if auto_link and item["confidence"] >= .85 else "candidate"
                inference = {key: item[key] for key in ("confidence", "from_quote", "to_quote", "conditions")}
                inference.update(provider=provider.strip(), model=model.strip(), prompt_version=prompt_version)
                ident = db.execute("""INSERT INTO knowledge_relations
                    (from_id,to_id,from_revision,to_revision,kind,reason,origin,status,known_at,confirmed_at,updated_at,inference_json)
                    VALUES(?,?,?,?,?,?,'agent',?,?,NULL,?,?)""", (
                    item["from_id"], item["to_id"], item["from_revision"], item["to_revision"], item["kind"],
                    item["reason"], status, now, now, memory.dump(inference))).lastrowid
                db.executemany("INSERT INTO knowledge_relation_sources VALUES(?,?)", [(ident, source) for source in sources])
                result_ids.append(ident)
                if status == "inferred":
                    changed_sources.update(sources)
            if changed_sources:
                self._changed(db, sorted(changed_sources), now)
            by_id = {edge["id"]: edge for edge in _relations(db)}
            return [by_id[ident] for ident in dict.fromkeys(result_ids)]

    def confirm_relation(self, relation_id):
        _identifier(relation_id, "關係")
        with closing(self.store._open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            found = next((item for item in _relations(db, include_inactive=True) if item["id"] == relation_id), None)
            if not found or found["status"] not in ACTIVE_STATUSES:
                raise ValueError("關係已失效或不存在，請重新檢查來源。")
            if found["status"] == "confirmed":
                return found
            if found["kind"] == "supersedes":
                self._cycle(db, found["from_id"], found["to_id"], relation_id)
            now = memory.utc_now()
            db.execute("UPDATE knowledge_relations SET status='confirmed',confirmed_at=?,updated_at=? WHERE id=?", (now, now, relation_id))
            self._changed(db, found["source_ids"], now)
            return {**found, "status": "confirmed", "confirmed_at": now, "updated_at": now}

    def remove_relation(self, relation_id):
        _identifier(relation_id, "關係")
        with closing(self.store._open()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT * FROM knowledge_relations WHERE id=?", (relation_id,)).fetchone()
            if row is None:
                raise ValueError("找不到這個關係。")
            sources = [value[0] for value in db.execute("SELECT source_id FROM knowledge_relation_sources WHERE relation_id=?", (relation_id,))]
            if row["status"] == "deleted":
                return {"id": relation_id, "status": "deleted", "already_deleted": True}
            now = memory.utc_now()
            db.execute("UPDATE knowledge_relations SET status='deleted',reason='',inference_json='{}',updated_at=? WHERE id=?", (now, relation_id))
            if row["status"] in RETRIEVABLE_STATUSES:
                self._changed(db, sources, now)
            return {"id": relation_id, "status": "deleted", "already_deleted": False}

    def suggest_relations(self, memory_id, *, source_ids=None, limit=5):
        _identifier(memory_id)
        scope = _scope(source_ids)
        if type(limit) is not int or not 1 <= limit <= 20:
            raise ValueError("候選關係數量需介於 1 與 20。")
        with closing(self._read()) as db:
            anchor = self._check_endpoint(db, memory_id)
            if scope is not None and not set(anchor["source_ids"]).issubset(scope):
                return []
            content = lambda ident: db.execute("SELECT raw FROM notes WHERE id=?", (ident,)).fetchone()[0]
            query = _terms(content(memory_id))
            existing = {item["to_id"] if item["from_id"] == memory_id else item["from_id"]
                        for item in _relations(db, source_ids, memory_id=memory_id) if item["kind"] == "related"}
            results, cache, now = [], {}, memory.timestamp(memory.utc_now())
            for row in db.execute("SELECT note_id FROM knowledge_memories ORDER BY note_id"):
                target_id = row[0]
                if target_id == memory_id or target_id in existing:
                    continue
                target = _endpoint(db, target_id, cache)
                sources = set(anchor["source_ids"]) | set(target["source_ids"])
                if not target["active"] or target["visible_at"] > now or (scope is not None and not sources.issubset(scope)):
                    continue
                terms = _terms(content(target_id))
                shared = query & terms
                if not shared:
                    continue
                overlap = sorted(shared, key=lambda value: (-len(value), value))[:8]
                results.append({"from_id": memory_id, "to_id": target_id,
                    "from_revision": anchor["revision"], "to_revision": target["revision"],
                    "kind": "related", "reason": "共同詞語：" + "、".join(overlap) + "。詞語重疊僅表示可能相關，尚未確認。",
                    "origin": "keyword", "status": "candidate", "source_ids": sorted(sources),
                    "shared_terms": overlap, "score": len(shared) / math.sqrt(len(query) * len(terms))})
            return sorted(results, key=lambda item: (-item["score"], item["to_id"]))[:limit]
