"""Versioned news events with attributable evidence and deduplicated research handoffs."""

from contextlib import closing, nullcontext
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from threading import RLock
import uuid

from .news_store import canonicalize_url


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


def _id(prefix, *parts):
    digest = hashlib.sha256(_json(parts).encode("utf-8")).hexdigest()
    return f"{prefix}_{digest[:32]}"


def _text(value, name, required=False):
    if value is None and not required:
        return ""
    if not isinstance(value, str) or (required and not value.strip()):
        raise ValueError(f"{name} must be text" + (" and cannot be blank" if required else ""))
    return value.strip()


def _lines(value, name):
    if value is None:
        return []
    if not isinstance(value, list):
        raise ValueError(f"{name} must be a list")
    return [_text(line, name, True) for line in value]


def _trace(value):
    if not isinstance(value, dict):
        raise ValueError("research_trace must be an object")
    fields = ("event_id", "revision_id", "stage", "provider")
    result = {name: _text(value.get(name), name, True) for name in fields}
    result["source_ids"] = _lines(value.get("source_ids"), "source_ids")
    tokens = [result[name] for name in fields] + result["source_ids"]
    if len(result["source_ids"]) > 100 or any(not re.fullmatch(r"[a-zA-Z0-9_.:-]{1,128}", v) for v in tokens):
        raise ValueError("invalid research_trace identifier")
    return result


def _source(payload):
    if not isinstance(payload, dict):
        raise ValueError("payload must be an object")
    required = ("title", "summary", "publisher", "url", "published_at", "body", "kind")
    source = {name: _text(payload.get(name), name, True) for name in required}
    if source["kind"] not in {"primary", "report", "repost"}:
        raise ValueError("unknown source kind")
    source["url"] = canonicalize_url(source["url"])
    origin = _text(payload.get("origin_url"), "origin_url")
    source["origin_url"] = canonicalize_url(origin) if origin else (
        "" if source["kind"] == "repost" else source["url"])
    when = datetime.fromisoformat(source["published_at"].replace("Z", "+00:00"))
    if when.tzinfo is None:
        raise ValueError("published_at requires a timezone")
    source["published_at"] = when.astimezone(timezone.utc).isoformat()
    for name in ("event_key", "ticker", "topic", "analysis_mode", "analysis", "source_title"):
        source[name] = _text(payload.get(name), name)
    source["ticker"] = source["ticker"].upper()
    for name in ("facts", "caveats"):
        source[name] = _lines(payload.get(name), name)
    if payload.get("research_trace") is not None:
        source["research_trace"] = _trace(payload["research_trace"])
    return source


def _handoff(value):
    if value is None:
        return None
    if not isinstance(value, dict):
        raise ValueError("handoff must be an object")
    kind = _text(value.get("kind"), "handoff kind", True)
    if kind not in {"thesis_update", "invalidation", "new_opportunity"}:
        raise ValueError("unknown handoff kind")
    return {"kind": kind, "question": _text(value.get("question"), "question", True),
            "trigger": _text(value.get("trigger"), "trigger", True),
            "reference": _text(value.get("reference"), "reference", kind != "new_opportunity")}


def _specific(trigger):
    normalized = " ".join(trigger.casefold().strip("。.!！?？").split())
    generic = {"news", "new news", "new information", "update", "new update", "follow up", "review",
               "market update", "price change", "material change", "tbd", "n/a", "待定",
               "有新聞", "新消息", "新聞", "更新", "跟進", "待確認", "有變化", "市場波動", "價格變動"}
    return len(normalized) >= 4 and normalized not in generic


_SCHEMA = """
CREATE TABLE IF NOT EXISTS journal_events(
 id TEXT PRIMARY KEY, lead TEXT NOT NULL, revision INTEGER NOT NULL, updated TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS journal_aliases(
 alias TEXT PRIMARY KEY, event TEXT NOT NULL REFERENCES journal_events(id));
CREATE TABLE IF NOT EXISTS journal_sources(
 event TEXT NOT NULL REFERENCES journal_events(id), id TEXT NOT NULL, evidence TEXT NOT NULL,
 PRIMARY KEY(event,id));
CREATE TABLE IF NOT EXISTS journal_evidence(
 id TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS journal_proofs(
 id TEXT PRIMARY KEY, data TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS journal_revisions(
 event TEXT NOT NULL REFERENCES journal_events(id), revision INTEGER NOT NULL,
 data TEXT NOT NULL, PRIMARY KEY(event,revision));
CREATE TABLE IF NOT EXISTS journal_handoffs(
 id TEXT PRIMARY KEY, event TEXT NOT NULL REFERENCES journal_events(id), data TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS journal_handoffs_event ON journal_handoffs(event);
"""


class Journal:
    def __init__(self, path):
        self._anchor = None
        self._memory = str(path) == ":memory:"
        self._lock = RLock() if self._memory else nullcontext()
        if self._memory:
            self.path = f"file:winter-journal-{uuid.uuid4().hex}?mode=memory&cache=shared"
            self._anchor = self._connect()
        else:
            location = Path(path)
            location.parent.mkdir(parents=True, exist_ok=True)
            self.path = str(location)
        with closing(self._connect()) as db:
            db.executescript(_SCHEMA)

    def close(self):
        if self._anchor is not None:
            self._anchor.close()
            self._anchor = None

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=30, uri=self._memory)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def publish(self, payload):
        incoming = _source(payload)
        proposed = _handoff(payload.get("handoff"))
        explicit = incoming.pop("event_key")
        aliases = ["url:" + url for url in (incoming["origin_url"], incoming["url"]) if url]
        canonical = explicit.startswith("evt_")
        if explicit and not canonical:
            aliases.insert(0, "key:" + explicit)
        source_id = _id("src", incoming["url"])
        proof = {k: incoming[k] for k in ("url", "origin_url", "publisher", "published_at", "body", "source_title")}
        evidence_id = _id("evd", proof)
        version_id = _id("source_version", incoming)
        source = dict(incoming, id=source_id, evidence_id=evidence_id, source_id=source_id)
        now = datetime.now(timezone.utc).isoformat()
        with self._lock, closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            matches = {row["event"] for alias in aliases for row in db.execute(
                "SELECT event FROM journal_aliases WHERE alias=?", (alias,))}
            if canonical:
                if not db.execute("SELECT 1 FROM journal_events WHERE id=?", (explicit,)).fetchone():
                    raise ValueError("unknown canonical event ID")
                matches.add(explicit)
            if len(matches) > 1:
                raise ValueError("event key and source URLs belong to different events")
            event = next(iter(matches), _id("evt", aliases[0]))
            current = db.execute("SELECT * FROM journal_events WHERE id=?", (event,)).fetchone()
            if current is None:
                db.execute("INSERT INTO journal_events VALUES(?,?,0,?)", (event, source_id, now))
            for alias in aliases:
                db.execute("INSERT OR IGNORE INTO journal_aliases VALUES(?,?)", (alias, event))
            previous = db.execute("SELECT s.evidence,e.data FROM journal_sources s JOIN journal_evidence e "
                                  "ON e.id=s.evidence WHERE s.event=? AND s.id=?",
                                  (event, source_id)).fetchone()
            seen = db.execute("SELECT 1 FROM journal_evidence WHERE id=?", (version_id,)).fetchone()
            downgrade = previous and incoming["kind"] == "repost" and json.loads(previous["data"])["kind"] != "repost"
            changed = not previous or (not seen and not downgrade)
            if changed:
                db.execute("INSERT OR IGNORE INTO journal_proofs VALUES(?,?)",
                           (evidence_id, _json(dict(proof, evidence_id=evidence_id, source_id=source_id))))
                db.execute("INSERT OR IGNORE INTO journal_evidence VALUES(?,?)", (version_id, _json(source)))
                db.execute("INSERT INTO journal_sources VALUES(?,?,?) ON CONFLICT(event,id) "
                           "DO UPDATE SET evidence=excluded.evidence", (event, source_id, version_id))
                lead = current["lead"] if current else source_id
                sources = self._sources(db, event)
                old_lead = next(item for item in sources if item["id"] == lead)
                ranks = {"repost": 0, "report": 1, "primary": 2}
                if (incoming["kind"] != "repost" and source_id != lead and
                    (ranks[incoming["kind"]], incoming["published_at"]) >
                    (ranks[old_lead["kind"]], old_lead["published_at"])):
                    lead = source_id
                selected = next(item for item in sources if item["id"] == lead)
                revision = current["revision"] + 1 if current else 1
                reason = "opened" if not current else ("source_amended" if previous else "source_added")
                snapshot = {k: selected[k] for k in ("title","summary","ticker","topic","analysis_mode",
                                                     "analysis","facts","caveats","published_at")}
                if "research_trace" in selected:
                    snapshot["research_trace"] = selected["research_trace"]
                snapshot.update(revision=revision, created_at=now, reason=reason, source_id=source_id,
                                evidence_id=evidence_id, lead_source_id=lead, lead_evidence_id=selected["evidence_id"],
                                sources=[{"id": s["id"], "evidence_id": s["evidence_id"]} for s in sources])
                db.execute("UPDATE journal_events SET lead=?,revision=?,updated=? WHERE id=?",
                           (lead, revision, now, event))
                db.execute("INSERT INTO journal_revisions VALUES(?,?,?)", (event, revision, _json(snapshot)))
            else:
                revision = current["revision"]
            is_current = changed or previous["evidence"] == version_id
            if (is_current and proposed and source["kind"] != "repost" and source["facts"]
                    and _specific(proposed["trigger"])):
                normalized = lambda s: " ".join(s.casefold().split())
                key = _id("handoff", event, proposed["kind"], normalized(proposed["reference"]),
                          normalized(proposed["trigger"]))
                handoff = dict(proposed, id=key, event_id=event, revision=revision,
                               evidence_id=evidence_id, source_id=source_id, created_at=now,
                               ticker=source["ticker"], title=source["title"], status="queued")
                db.execute("INSERT OR IGNORE INTO journal_handoffs VALUES(?,?,?)", (key, event, _json(handoff)))
            return dict(self._detail(db, event), created=current is None)

    @staticmethod
    def _sources(db, event):
        rows = db.execute("SELECT e.data FROM journal_sources s JOIN journal_evidence e ON e.id=s.evidence "
                          "WHERE s.event=? ORDER BY s.rowid", (event,))
        return [json.loads(row["data"]) for row in rows]

    def _detail(self, db, event_id):
        rows = db.execute("SELECT data FROM journal_revisions WHERE event=? ORDER BY revision DESC", (event_id,))
        history = [json.loads(row["data"]) for row in rows]
        if not history:
            return None
        result = dict(history[0], id=event_id, event_id=event_id, history=history,
                      sources=self._sources(db, event_id), updated_at=history[0]["created_at"])
        handoff = db.execute("SELECT data FROM journal_handoffs WHERE event=? ORDER BY rowid DESC LIMIT 1",
                             (event_id,)).fetchone()
        result["handoff"] = json.loads(handoff["data"]) if handoff else None
        return result

    def get(self, event_id):
        with self._lock, closing(self._connect()) as db:
            db.execute("BEGIN")
            return self._detail(db, _text(event_id, "event_id", True))

    def evidence(self, evidence_id):
        with self._lock, closing(self._connect()) as db:
            row = db.execute("SELECT data FROM journal_proofs WHERE id=?",
                             (_text(evidence_id, "evidence_id", True),)).fetchone()
            return json.loads(row["data"]) if row else None

    @staticmethod
    def _limit(value):
        if type(value) is not int or value < 1 or value > 1000:
            raise ValueError("limit must be between 1 and 1000")
        return value

    def events(self, query="", limit=50):
        needle = _text(query, "query").casefold()
        limit = self._limit(limit)
        with self._lock, closing(self._connect()) as db:
            db.execute("BEGIN")
            found = []
            rows = db.execute("SELECT j.id,r.data FROM journal_events j JOIN journal_revisions r "
                              "ON r.event=j.id AND r.revision=j.revision ORDER BY j.updated DESC, j.id")
            for row in rows:
                event = json.loads(row["data"])
                corpus = [event[key] for key in ("title", "summary", "ticker", "topic")]
                if needle and not any(needle in term.casefold() for term in corpus):
                    if not any(needle in s["publisher"].casefold() for s in self._sources(db, row["id"])):
                        continue
                found.append(self._detail(db, row["id"]))
                if len(found) == limit:
                    break
            return found

    def handoffs(self, limit=50):
        with self._lock, closing(self._connect()) as db:
            rows = db.execute("SELECT data FROM journal_handoffs ORDER BY rowid DESC LIMIT ?", (self._limit(limit),))
            return [json.loads(row["data"]) for row in rows]
