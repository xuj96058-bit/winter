"""Append-only manual guidance excerpts. Read-only comparison to exact fiscal periods."""
from __future__ import annotations

from collections import defaultdict
from contextlib import closing, contextmanager
from datetime import UTC, date, datetime
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import sqlite3

from . import client, supplement


KEYS = {"guidance_review": "管理層指引與單季實績"}
METRICS = {
    "revenue": "營收", "gross_profit": "毛利", "operating_income": "營業利潤",
    "net_income": "淨利潤", "diluted_eps": "攤薄每股盈利", "basic_eps": "基本每股盈利",
}
UNITS = {m: "USD/shares" if m.endswith("_eps") else "USD" for m in METRICS}
MAX_QUERIES = 4
_NOTE = ("按指引目標財季末列示。人工指定單季 US GAAP 指標、數值與單位，須核對原文。"
         "逐字稿收取時間不代表發言時間。僅供事後研究。")
_SCHEMA = """
CREATE TABLE IF NOT EXISTS guidance (
    id TEXT PRIMARY KEY, symbol TEXT NOT NULL, day TEXT NOT NULL,
    received TEXT NOT NULL, recorded TEXT NOT NULL, body TEXT NOT NULL, seal TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS guidance_read ON guidance(symbol, day, recorded);
CREATE TRIGGER IF NOT EXISTS guidance_no_change BEFORE UPDATE ON guidance
    BEGIN SELECT RAISE(ABORT,'append only'); END;
CREATE TRIGGER IF NOT EXISTS guidance_no_delete BEFORE DELETE ON guidance
    BEGIN SELECT RAISE(ABORT,'append only'); END;
"""


def _hash(text):
    return sha256(text.encode("utf-8")).hexdigest()


def _utc(value):
    if isinstance(value, str):
        value = datetime.fromisoformat(value)
    if not isinstance(value, datetime) or value.utcoffset() is None:
        raise ValueError("時間須含時區。")
    return value.astimezone(UTC)


def _ticker(raw):
    value = raw.strip().upper().removeprefix("US.") if isinstance(raw, str) else ""
    if not re.fullmatch(r"[A-Z]{1,6}(?:[.-][A-Z])?", value):
        raise ValueError("請指定一個美股代號。")
    return value


def _number(value):
    if type(value) not in (int, float, str):
        raise ValueError("指引上下限須為數值。")
    try:
        n = float(value)
        if math.isfinite(n):
            return n
    except (ValueError, OverflowError):
        pass
    raise ValueError("請輸入有限數值，以美元或每股美元為單位。")


def _has_quote(value, quote):
    # Only search transcript text fields. Titles, metadata and summaries are not speech.
    if isinstance(value, str):
        return quote in value
    if isinstance(value, list):
        return any(_has_quote(item, quote) for item in value)
    if isinstance(value, dict):
        return any(_has_quote(value.get(k), quote) for k in
                   ("transcript", "sections", "paragraphs", "text", "content", "segments"))
    return False


def _source(root, symbol, evidence_id, quote):
    if not isinstance(evidence_id, str) or not re.fullmatch("[a-f0-9]{64}", evidence_id):
        raise ValueError("需要原逐字稿的完整資料指紋。")
    obj = supplement.load(root, evidence_id)
    if (obj.get("id") != evidence_id or obj.get("key") != "transcript" or obj.get("symbol") != symbol
            or not _has_quote(obj.get("data"), quote)):
        raise ValueError("請核對美股代號，並逐字複製該筆業績電話會議的連續原文。")
    return obj


@contextmanager
def _db(root, *, write=False):
    root = Path(root).resolve()
    path = root / "data/market_hub/guidance_review.sqlite3"
    if path.is_symlink() or not path.resolve().is_relative_to(root):
        raise ValueError("指引資料庫路徑有誤。")
    if not write and not path.is_file():
        yield None
        return
    try:
        if write:
            path.parent.mkdir(parents=True, exist_ok=True)
        uri = path.as_uri() + ("?mode=rwc" if write else "?mode=ro")
        with closing(sqlite3.connect(uri, uri=True, timeout=3)) as db, db:
            db.execute("PRAGMA trusted_schema=OFF")
            if write:
                db.executescript(_SCHEMA)
            else:
                db.execute("PRAGMA query_only=ON")
            yield db
    except (sqlite3.Error, OSError):
        raise ValueError("無法讀寫本機指引紀錄，請檢查資料庫。") from None


def record(root, symbol, *, quote, evidence_id, target_day, metric, low, high, unit):
    """A human chooses the fiscal end and normalizes amounts. Never infer an issue date."""
    symbol = _ticker(symbol)
    if not isinstance(quote, str) or not 12 <= len(quote.strip()) <= 1500 or not re.search(r"\d", quote):
        raise ValueError("請貼上 12 至 1,500 字、含數值的逐字稿原文。")
    if re.search(r"(?i)\b(?:non[\s‐‑–-]*gaap|adjusted|pro\s+forma)\b|經調整|经调整|非公認|非公认", quote):
        raise ValueError("調整後或非 GAAP 指引不能與法定單季實績直接比對。")
    if not isinstance(metric, str) or metric not in METRICS or UNITS[metric] != unit:
        raise ValueError("請核對指標與單位，金額以美元原值表示，每股盈利以每股美元表示。")
    if isinstance(target_day, date) and not isinstance(target_day, datetime):
        target_day = target_day.isoformat()
    if not isinstance(target_day, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", target_day):
        raise ValueError("請填寫目標財季最後一天（YYYY-MM-DD）。")
    date.fromisoformat(target_day)
    low, high = _number(low), _number(high)
    if high < low:
        raise ValueError("指引下限不能高於上限。")
    source = _source(root, symbol, evidence_id, quote)
    received, now = _utc(source.get("received_at")), datetime.now(UTC)
    if received > now:
        raise ValueError("逐字稿的收取時間晚於現在。")
    received = received.isoformat(timespec="microseconds")
    recorded = now.isoformat(timespec="microseconds")
    row = dict(symbol=symbol, quote=quote, evidence_id=evidence_id, target_day=target_day,
               metric=metric, low=low, high=high, unit=unit, provider=source["provider"], received_at=received)
    body = json.dumps(row, allow_nan=False, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
    ident = _hash(body)
    with _db(root, write=True) as db:
        db.execute("INSERT INTO guidance VALUES (?,?,?,?,?,?,?) ON CONFLICT(id) DO NOTHING",
                   (ident, symbol, target_day, received, recorded, body, _hash(recorded + body)))
    return ident


def inventory(root):
    with _db(root) as db:
        stats = db and db.execute("""SELECT count(*),count(DISTINCT symbol),min(day),max(day),
                                      max(recorded) FROM guidance""").fetchone()
    count, symbols, start, end, stamp = stats or (0, 0, "", "", "")
    return [dict(key="guidance_review", label=KEYS["guidance_review"], provider="逐字稿 / SEC XBRL",
                 rows=count, symbols=symbols, start=start or "", end=end or "", as_of=stamp or "",
                 note=_NOTE)]


def _rows(root, symbol, stamp, limit):
    with _db(root) as db:
        if db is None:
            return []
        items = db.execute("""SELECT id,symbol,day,received,recorded,body,seal FROM guidance
                              WHERE (symbol=? OR ?='') AND recorded<=? AND received<=?
                              ORDER BY day DESC,recorded DESC,id LIMIT ?""", (symbol, symbol, stamp, stamp, limit))
        out = []
        for ident, ticker, day, received, recorded, body, seal in items:
            row = json.loads(body)
            if (_hash(body) != ident or _hash(recorded + body) != seal or recorded < received
                    or (ticker, day, received) != (row["symbol"], row["target_day"], row["received_at"])):
                raise ValueError("指引紀錄校驗失敗。")
            _source(root, ticker, row["evidence_id"], row["quote"])
            out.append(dict(**row, id=ident, day=day, recorded_at=recorded, basis=_NOTE, actual=None,
                            retrospective_only=True, execution_approved=False, point_in_time_verified=False,
                            status="待公布"))
        return out


def _compare(row, result, cutoff_day):
    row["fundamentals_id"] = result.get("id")
    candidates = [r for r in result["rows"] if r.get("symbol") == row["symbol"].replace(".", "-")
                  and r.get("day") == row["day"] and r.get("metric") == row["metric"]
                  and r.get("quarters") == 1 and r.get("unit") == row["unit"]]
    if result.get("truncated") or len(candidates) > 1:
        return "待核對（資料截斷或有多個財期／發行人）"
    if not candidates:
        return "待核對（缺同一財季末及單位的單季數據）"
    actual = candidates[0]
    if (actual.get("form") not in ("10-Q", "10-Q/A", "10-K", "10-K/A")
            or actual.get("status") not in ("matched", "month_rounding", "no_pair")
            or actual.get("amount") is None or not actual.get("available_on")
            or not row["day"] <= actual["available_on"] <= cutoff_day):
        return "待核對（披露日期、申報口徑或數值有疑問）"
    n = _number(actual["amount"])
    row.update(actual=n, actual_provider="SEC XBRL", actual_available_on=actual["available_on"],
               accession=actual.get("accession"), cik=actual.get("cik"), xbrl_status=actual["status"],
               period_start=actual.get("period_start"), filed_at=actual.get("filed_at"), tag=actual.get("tag"))
    if actual["status"] == "no_pair":
        row["basis"] += "此實績僅有單一來源。"
    return "低於指引" if n < row["low"] else "高於指引" if n > row["high"] else "符合指引"


def fetch(root, key, symbol, cutoff, limit):
    """Respect receipt time for both the annotation and the underlying SEC snapshot."""
    if key not in KEYS or type(limit) is not int or not 1 <= limit <= 10000:
        raise ValueError("查詢類別或筆數上限有誤。")
    at = min(_utc(cutoff), datetime.now(UTC))
    stamp, end = at.isoformat(timespec="microseconds"), at.date().isoformat()
    rows = _rows(root, _ticker(symbol) if symbol else "", stamp, limit)
    groups = defaultdict(list)
    for row in rows:
        if row["day"] < end:
            groups[row["symbol"], row["metric"]].append(row)
    for index, ((ticker, metric), entries) in enumerate(groups.items()):
        if index >= MAX_QUERIES:
            for row in entries:
                row["status"] = "待核對（請縮小查詢範圍）"
            continue
        days = [r["day"] for r in entries]
        try:
            if client.data_dir().resolve() != (Path(root) / "data/market_hub").resolve():
                raise ValueError("資料庫不屬於同一安裝。")
            result = client.query("fundamentals", symbol=ticker, metric=metric, quarters=1,
                                  start=min(days), end=max(days), cutoff=end, known_at=stamp, limit=1000)
            for row in entries:
                row["status"] = _compare(row, result, end)
        except (ValueError, OSError, KeyError, TypeError):
            for row in entries:
                row.update(status="待核對（截止時間前無可用財報快照或查詢失敗）", actual=None)
    return rows
