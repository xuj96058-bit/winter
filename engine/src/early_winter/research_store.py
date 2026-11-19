"""Append-only research evidence, registered hypotheses, and dated reviews.

This store performs no network or model work. ``as_of`` is the information
cutoff, while server-generated ``registered_at`` records when a hypothesis
was actually saved. Historical replays can never become prospective records.
"""
from __future__ import annotations

import hashlib
import json
import math
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit
from uuid import uuid4


SECTORS = ("ai_infrastructure", "consumer_retail")
MODES = ("historical_replay", "prospective")
MAX_JSON_CHARS = 2_000_000


class ResearchStoreError(ValueError):
    """Safe validation/storage error suitable for the local UI."""


def utc_now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _timestamp(value, field="時間") -> datetime:
    if not isinstance(value, str):
        raise ResearchStoreError(f"{field}必須包含日期、時間與時區。")
    try:
        result = datetime.fromisoformat(value.replace("Z", "+00:00"))
        if result.tzinfo is None or result.utcoffset() is None:
            raise ValueError
        return result.astimezone(timezone.utc)
    except (ValueError, OverflowError):
        raise ResearchStoreError(f"{field}必須是有效且包含時區的 ISO 8601 時間。") from None


def _iso(value, field="時間"):
    return _timestamp(value, field).isoformat(timespec="microseconds")


def _text(value, field, limit=10000):
    if not isinstance(value, str) or not value.strip() or len(value) > limit:
        raise ResearchStoreError(f"{field}必須是非空文字，且不超過 {limit} 字元。")
    return value.strip()


def _strings(value, field, limit=100):
    if not isinstance(value, list) or len(value) > limit:
        raise ResearchStoreError(f"{field}必須是最多 {limit} 項的清單。")
    return list(dict.fromkeys(_text(item, field, 500) for item in value))


def _json(value):
    try:
        result = json.dumps(value, ensure_ascii=False, sort_keys=True,
                            separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError, OverflowError, RecursionError):
        raise ResearchStoreError("研究資料必須是有效 JSON，不能包含 NaN 或無限大。") from None
    if len(result) > MAX_JSON_CHARS:
        raise ResearchStoreError("研究資料超過大小上限。")
    return result


def _copy(value):
    return json.loads(_json(value))


def _hash(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _url(value, field="來源網址"):
    value = _text(value, field, 4000)
    try:
        parsed = urlsplit(value)
        if parsed.scheme not in ("http", "https") or not parsed.netloc or parsed.username or parsed.password:
            raise ValueError
        return value
    except ValueError:
        raise ResearchStoreError(f"{field}必須是沒有登入資料的 HTTP(S) 網址。") from None


def _number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _attachments(items):
    if not isinstance(items, list) or len(items) > 100:
        raise ResearchStoreError("圖片與附件必須是最多 100 項的清單。")
    result = []
    for item in items:
        if not isinstance(item, dict):
            raise ResearchStoreError("圖片與附件資料必須是物件。")
        entry = _copy(item)
        path = Path(_text(entry.get("path"), "附件路徑", 4000)).expanduser().resolve()
        supplied_hash = _text(entry.get("sha256"), "附件 SHA256", 64).lower()
        if len(supplied_hash) != 64 or any(c not in "0123456789abcdef" for c in supplied_hash):
            raise ResearchStoreError("附件 SHA256 格式不正確。")
        try:
            actual_hash = hashlib.sha256(path.read_bytes()).hexdigest()
        except OSError:
            raise ResearchStoreError("來源圖片或附件無法讀取；請先恢復原始檔案。") from None
        if supplied_hash != actual_hash:
            raise ResearchStoreError("來源圖片或附件的 SHA256 已改變，不能沿用原追溯記錄。")
        entry.update(path=str(path), sha256=actual_hash)
        entry["caption"] = str(entry.get("caption") or "")[:10000]
        entry["review_status"] = _text(entry.get("review_status", "unread"), "圖片閱讀狀態", 100)
        if entry.get("source_url"):
            entry["source_url"] = _url(entry["source_url"], "圖片來源網址")
        result.append(entry)
    return result


def _independent_count(sources):
    """Count connected origin/text groups, never syndicated copies as votes."""
    roots = list(range(len(sources)))

    def root(i):
        while roots[i] != i:
            roots[i] = roots[roots[i]]
            i = roots[i]
        return i

    origins, texts = {}, {}
    for i, source in enumerate(sources):
        for groups, key in ((origins, source["origin_id"]), (texts, source["sha256"])):
            if key in groups:
                roots[root(i)] = root(groups[key])
            groups[key] = i
    return len({root(i) for i in roots})


class ResearchStore:
    def __init__(self, path):
        self.path = path if str(path) == ":memory:" else Path(path)
        if str(path) != ":memory:":
            self.path.parent.mkdir(parents=True, exist_ok=True)
        self.connection = sqlite3.connect(str(path), timeout=30)
        self.connection.row_factory = sqlite3.Row
        self.connection.execute("PRAGMA foreign_keys=ON")
        self.connection.executescript("""
            CREATE TABLE IF NOT EXISTS research_sources (
                id TEXT PRIMARY KEY, sector TEXT NOT NULL,
                available_at TEXT NOT NULL, published_at TEXT NOT NULL,
                content_hash TEXT NOT NULL, body_json TEXT NOT NULL
            );
            CREATE TABLE IF NOT EXISTS research_cases (
                id TEXT NOT NULL, version INTEGER NOT NULL CHECK(version > 0),
                sector TEXT NOT NULL, created_at TEXT NOT NULL,
                input_hash TEXT NOT NULL, body_json TEXT NOT NULL,
                PRIMARY KEY(id, version)
            );
            CREATE TABLE IF NOT EXISTS research_reviews (
                id TEXT PRIMARY KEY, case_id TEXT NOT NULL, version INTEGER NOT NULL,
                created_at TEXT NOT NULL, input_hash TEXT NOT NULL, body_json TEXT NOT NULL,
                FOREIGN KEY(case_id,version) REFERENCES research_cases(id,version),
                UNIQUE(case_id,version,input_hash)
            );
            CREATE INDEX IF NOT EXISTS research_source_time ON research_sources(sector,available_at);
            CREATE INDEX IF NOT EXISTS research_case_sector ON research_cases(sector,created_at);
            CREATE INDEX IF NOT EXISTS research_review_case ON research_reviews(case_id,version,created_at);
        """)
        for table in ("research_sources", "research_cases", "research_reviews"):
            for operation in ("UPDATE", "DELETE"):
                self.connection.execute(f"""CREATE TRIGGER IF NOT EXISTS {table}_no_{operation.lower()}
                    BEFORE {operation} ON {table} BEGIN
                    SELECT RAISE(ABORT, 'research records are append-only'); END""")
        self.connection.commit()

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    def close(self):
        self.connection.close()

    def add_source(self, source):
        if not isinstance(source, dict):
            raise ResearchStoreError("來源必須是物件。")
        result = _copy(source)
        for name in ("ingested_at", "content_hash"):
            result.pop(name, None)
        result["title"] = _text(result.get("title"), "來源標題", 1000)
        result["text"] = _text(result.get("text"), "來源內容", 500000)
        result["url"] = _url(result.get("url"))
        result["sector"] = _text(result.get("sector"), "行業", 100)
        if result["sector"] not in SECTORS:
            raise ResearchStoreError("目前支援 AI 基礎設施及消費零售。")
        result["published_at"] = _iso(result.get("published_at"), "發布時間")
        result["available_at"] = _iso(result.get("available_at", result["published_at"]), "可用時間")
        if result["available_at"] < result["published_at"]:
            raise ResearchStoreError("可用時間不能早於發布時間。")
        result["captured_at"] = _iso(result.get("captured_at", utc_now()), "擷取時間")
        if _timestamp(result["captured_at"]) > _timestamp(utc_now()):
            raise ResearchStoreError("擷取時間不能在未來。")
        result["origin_id"] = _text(result.get("origin_id") or result["url"], "原始來源識別", 4000)
        result["entities"] = _strings(result.get("entities", []), "公司／實體")
        result["drivers"] = _strings(result.get("drivers", []), "研究變量")
        result["attachments"] = _attachments(result.get("attachments", []))
        actual_hash = hashlib.sha256(result["text"].encode("utf-8")).hexdigest()
        if result.get("sha256") and result["sha256"] != actual_hash:
            raise ResearchStoreError("來源文字 SHA256 不符。")
        result["sha256"] = actual_hash
        identity = {key: value for key, value in result.items() if key not in ("id", "captured_at")}
        content_hash = _hash(identity)
        result["id"] = _text(result.get("id") or "source:" + content_hash, "來源 ID", 500)
        old = self.connection.execute("SELECT content_hash,body_json FROM research_sources WHERE id=?",
                                      (result["id"],)).fetchone()
        if old:
            if old["content_hash"] != content_hash:
                raise ResearchStoreError("相同來源 ID 已有不同內容；請使用新版本 ID，不能覆寫。")
            return self.get_source(result["id"])
        result["ingested_at"] = utc_now()
        result["content_hash"] = content_hash
        with self.connection:
            self.connection.execute("INSERT INTO research_sources VALUES(?,?,?,?,?,?)",
                                    (result["id"], result["sector"], result["available_at"],
                                     result["published_at"], content_hash, _json(result)))
        return result

    def get_source(self, source_id):
        row = self.connection.execute("SELECT body_json FROM research_sources WHERE id=?", (source_id,)).fetchone()
        if not row:
            return None
        result = json.loads(row["body_json"])
        _attachments(result.get("attachments", []))
        return result

    def list_sources(self, sector=None, as_of=None):
        query, values = "SELECT id FROM research_sources WHERE 1=1", []
        if sector is not None:
            query += " AND sector=?"
            values.append(sector)
        if as_of is not None:
            cutoff = _iso(as_of)
            query += " AND available_at<=? AND published_at<=?"
            values += [cutoff, cutoff]
        query += " ORDER BY available_at,id"
        return [self.get_source(row["id"]) for row in self.connection.execute(query, values).fetchall()]

    def _evidence(self, source_ids, as_of):
        ids = _strings(source_ids, "證據來源", 100)
        if not ids:
            raise ResearchStoreError("至少需要一個已保存的證據來源。")
        sources = []
        for source_id in ids:
            source = self.get_source(source_id)
            if source is None:
                raise ResearchStoreError("引用的證據來源不存在。")
            if max(source["published_at"], source["available_at"]) > as_of:
                raise ResearchStoreError("引用的證據在截止時間之後才可用。")
            sources.append(source)
        return ids, sources

    def save_case(self, case):
        if not isinstance(case, dict):
            raise ResearchStoreError("研究假說必須是物件。")
        result = _copy(case)
        expected_version = result.pop("expected_version", None)
        for name in ("version", "previous_version", "created_at", "registered_at", "source_snapshots",
                     "source_fingerprint", "independent_source_count", "input_hash"):
            result.pop(name, None)
        result["id"] = _text(result.get("id") or "case:" + str(uuid4()), "研究 ID", 500)
        result["sector"] = _text(result.get("sector"), "行業", 100)
        result["mode"] = _text(result.get("mode"), "研究模式", 100)
        if result["sector"] not in SECTORS or result["mode"] not in MODES:
            raise ResearchStoreError("研究行業或模式不受支援。")
        for name in ("title", "hypothesis", "counterargument", "invalidation"):
            result[name] = _text(result.get(name), name)
        result["as_of"] = _iso(result.get("as_of"), "證據截止時間")
        now = _timestamp(utc_now())
        cutoff = _timestamp(result["as_of"])
        if cutoff > now:
            raise ResearchStoreError("證據截止時間不能在未來。")
        try:
            deadline = date.fromisoformat(result.get("deadline"))
        except (TypeError, ValueError):
            raise ResearchStoreError("驗證期限必須是 ISO 日期。") from None
        result["deadline"] = deadline.isoformat()
        if deadline < cutoff.date():
            raise ResearchStoreError("驗證期限不能早於證據截止日。")
        if result["mode"] == "prospective":
            if now - cutoff > timedelta(hours=24) or deadline < now.date():
                raise ResearchStoreError("事前研究不得回填舊日期；請使用歷史重播模式。")
        result["source_ids"], sources = self._evidence(result.get("source_ids"), result["as_of"])
        result["method_ids"] = _strings(result.get("method_ids", []), "方法 ID")
        result["status"] = result.get("status", "research_lead")
        if result["status"] not in ("research_lead", "watch", "rejected"):
            raise ResearchStoreError("研究狀態不受支援。")
        if not isinstance(result.get("model", {}), dict):
            raise ResearchStoreError("數量模型必須是物件。")
        result.setdefault("model", {})
        metrics = result.get("metrics", [])
        if not isinstance(metrics, list) or len(metrics) > 50:
            raise ResearchStoreError("驗證指標必須是最多 50 項的清單。")
        for metric in metrics:
            if not isinstance(metric, dict):
                raise ResearchStoreError("驗證指標必須是物件。")
            for field in ("target", "metric", "unit", "period"):
                _text(metric.get(field), "指標 " + field, 500)
            operator = metric.get("operator")
            if operator not in ("gte", "lte", "between"):
                raise ResearchStoreError("驗證指標必須指定 gte、lte 或 between。")
            fields = ("low", "high") if operator == "between" else ("value",)
            if any(not _number(metric.get(field)) for field in fields):
                raise ResearchStoreError("驗證門檻必須是有限數字。")
            if operator == "between" and metric["low"] > metric["high"]:
                raise ResearchStoreError("驗證門檻的下限不能高於上限。")
        result["metrics"] = metrics
        result["source_snapshots"] = sources
        result["source_fingerprint"] = _hash(sources)
        result["independent_source_count"] = _independent_count(sources)
        input_hash = _hash(result)
        with self.connection:
            self.connection.execute("BEGIN IMMEDIATE")
            row = self.connection.execute("SELECT version,input_hash,body_json FROM research_cases WHERE id=? ORDER BY version DESC LIMIT 1",
                                          (result["id"],)).fetchone()
            previous = json.loads(row["body_json"]) if row else None
            previous_version = row["version"] if row else 0
            if expected_version is not None and expected_version != previous_version:
                raise ResearchStoreError("研究已有新版本，請重新載入後再保存。")
            if previous and (previous["mode"] != result["mode"] or previous["sector"] != result["sector"]):
                raise ResearchStoreError("同一研究不能改變行業或把歷史重播改成事前研究。")
            if previous and result["as_of"] < previous["as_of"]:
                raise ResearchStoreError("後續研究版本的證據截止時間不能倒退。")
            if row and row["input_hash"] == input_hash:
                return previous
            result.update(version=previous_version + 1, previous_version=previous_version or None,
                          created_at=now.isoformat(timespec="microseconds"),
                          registered_at=now.isoformat(timespec="microseconds"), input_hash=input_hash)
            self.connection.execute("INSERT INTO research_cases VALUES(?,?,?,?,?,?)",
                                    (result["id"], result["version"], result["sector"], result["created_at"], input_hash, _json(result)))
        return result

    def get_case(self, case_id, version=None):
        query, values = "SELECT body_json FROM research_cases WHERE id=?", [case_id]
        if version is not None:
            query += " AND version=?"
            values.append(version)
        row = self.connection.execute(query + " ORDER BY version DESC LIMIT 1", values).fetchone()
        if not row:
            return None
        result = json.loads(row["body_json"])
        for source in result["source_snapshots"]:
            _attachments(source.get("attachments", []))
        return result

    def list_cases(self, sector=None):
        query = "SELECT c.id,c.version FROM research_cases c WHERE c.version=(SELECT MAX(n.version) FROM research_cases n WHERE n.id=c.id)"
        values = []
        if sector is not None:
            query += " AND c.sector=?"
            values.append(sector)
        query += " ORDER BY c.created_at DESC,c.id"
        return [self.get_case(row["id"], row["version"]) for row in self.connection.execute(query, values).fetchall()]

    def add_review(self, case_id, version, review):
        case = self.get_case(case_id, version)
        if not case:
            raise ResearchStoreError("找不到指定的研究版本。")
        if not isinstance(review, dict):
            raise ResearchStoreError("覆盤必須是物件。")
        result = _copy(review)
        for name in ("id", "created_at", "case_id", "version", "mode", "source_snapshots", "source_fingerprint", "input_hash"):
            result.pop(name, None)
        result["observed_at"] = _iso(result.get("observed_at"), "覆盤證據截止時間")
        observed = _timestamp(result["observed_at"])
        now = _timestamp(utc_now())
        if observed < _timestamp(case["as_of"]) or observed > now:
            raise ResearchStoreError("覆盤時間必須介於原研究截止時間和現在之間。")
        if case["mode"] == "prospective" and observed < _timestamp(case["registered_at"]):
            raise ResearchStoreError("事前研究的覆盤不能早於實際登記時間。")
        result["source_ids"], sources = self._evidence(result.get("source_ids"), result["observed_at"])
        deadline_end = datetime.combine(date.fromisoformat(case["deadline"]), time.max, timezone.utc)
        result["status"] = "final" if observed >= deadline_end else "provisional"
        result["mode"] = case["mode"]
        result["source_snapshots"] = sources
        result["source_fingerprint"] = _hash(sources)
        result["case_id"], result["version"] = case_id, version
        input_hash = _hash(result)
        old = self.connection.execute("SELECT body_json FROM research_reviews WHERE case_id=? AND version=? AND input_hash=?",
                                      (case_id, version, input_hash)).fetchone()
        if old:
            return json.loads(old["body_json"])
        result.update(id="review:" + str(uuid4()), created_at=now.isoformat(timespec="microseconds"), input_hash=input_hash)
        with self.connection:
            self.connection.execute("INSERT INTO research_reviews VALUES(?,?,?,?,?,?)",
                                    (result["id"], case_id, version, result["created_at"], input_hash, _json(result)))
        return result

    def list_reviews(self, case_id, version=None):
        query, values = "SELECT body_json FROM research_reviews WHERE case_id=?", [case_id]
        if version is not None:
            query += " AND version=?"
            values.append(version)
        rows = self.connection.execute(query + " ORDER BY created_at,id", values).fetchall()
        result = [json.loads(row["body_json"]) for row in rows]
        for review in result:
            for source in review["source_snapshots"]:
                _attachments(source.get("attachments", []))
        return result
