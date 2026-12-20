"""On-demand Alexandria reads. Only the owner UI imports the online entry point.
No background fetch, arbitrary routes, persistent keys, automatic retry or order access.
"""
from __future__ import annotations

import hashlib
import http.client
import json
import os
import re
import sqlite3
import uuid
from contextlib import closing, contextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path

from . import finance_tools as tools

KEYS = {key: spec["label"] for key, spec in tools.TOOLS.items()}
MAX_FREE = 1000
# A fiscal quarter is immutable for lookup purposes. Current observations can be
# refreshed after a day. Reuse prior weekly and bi-monthly queries for at least a week.
REUSE = {"transcript": None, "short_interest": 7, "ats_weekly": 7, "fund_letters": 7,
         "hk_fulltext": 1, "ratings_consensus": 1}
MAX_BYTES = 4_000_000
SCHEMA = """
CREATE TABLE IF NOT EXISTS reservations(
 request_id TEXT PRIMARY KEY, stamp TEXT NOT NULL, fingerprint TEXT NOT NULL,
 tool TEXT NOT NULL, credits INTEGER NOT NULL, status TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS snapshots(
 id TEXT PRIMARY KEY, tool TEXT NOT NULL, symbol TEXT NOT NULL, fingerprint TEXT NOT NULL,
 received TEXT NOT NULL, body TEXT NOT NULL);
CREATE INDEX IF NOT EXISTS snapshot_read ON snapshots(tool, symbol, received);
"""


def _json(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _digest(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def _path(root):
    root = Path(root).resolve()
    path = root / "data/market_hub/supplement.sqlite3"
    if not path.resolve().is_relative_to(root) or path.is_symlink():
        raise ValueError("補充資料庫路徑異常。")
    return path


@contextmanager
def _db(root, *, write=False):
    path = _path(root)
    if write:
        path.parent.mkdir(parents=True, exist_ok=True)
    elif not path.is_file():
        yield None
        return
    try:
        with closing(sqlite3.connect(path.as_uri() + ("?mode=rwc" if write else "?mode=ro"),
                                     uri=True, timeout=3)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            if write:
                db.executescript(SCHEMA)
            else:
                db.execute("PRAGMA query_only=ON")
            yield db
    except sqlite3.Error:
        raise ValueError("補充資料庫無法讀取或已鎖定。請先核對本機紀錄及額度。") from None


def _checked(ident, body):
    if _digest(body) != ident:
        raise ValueError("補充資料指紋不符。")
    return dict(json.loads(body), id=ident)


def load(root, evidence_id):
    with _db(root) as db:
        row = db and db.execute("SELECT id,body FROM snapshots WHERE id=?", (evidence_id,)).fetchone()
    if not row:
        raise ValueError("找不到該筆本機補充資料。")
    return _checked(*row)


def inventory(root):
    with _db(root) as db:
        stats = {} if db is None else {k: values for k, *values in db.execute(
            "SELECT tool,count(*),count(distinct symbol),min(received),max(received) FROM snapshots GROUP BY tool")}
    result = []
    for key, meta in tools.TOOLS.items():
        n, count, first, last = stats.get(key, (0, 0, "", ""))
        result.append(dict(key=key, label=KEYS[key], provider=meta["provider"], rows=n,
                           symbols=count, start=first[:10], end=last[:10], as_of=last,
                           note="按本機取得時間統計查詢快照，僅供研究。"+meta["note"]))
    return result


def _sample(data, length=550):
    if isinstance(data, dict):
        for name in ("transcript", "text", "summary", "theses", "items", "results", "rows", "data", "records"):
            if data.get(name):
                return _sample(data[name], length)
    if isinstance(data, list) and data:
        return _sample(data[0], length)
    return (data if isinstance(data, str) else _json(data))[:length]


def _validate_scope(key, symbol, data):
    """Reject explicit issuer contradictions before associating a result with a security."""
    if key == "hk_fulltext":
        return  # This is a keyword match, not an issuer identity assertion.
    items = [data] if isinstance(data, dict) else data
    if isinstance(data, dict):
        if isinstance(data.get("company"),dict):
            items.append(data["company"])
        if key in ("short_interest", "ats_weekly"):
            for name in ("data","results","rows","items","records"):
                if isinstance(data.get(name),list):
                    items.extend(data[name])
    if not isinstance(items, list):
        raise ValueError("供應商資料格式未能核對。")
    for row in items:
        if not isinstance(row,dict):
            raise ValueError("供應商回傳的紀錄格式有誤。")
        for name in ("ticker","symbol","symbolCode","issueSymbolIdentifier"):
            value = row.get(name)
            if (isinstance(value,str) and value.strip() and
                    value.strip().upper().replace(".","-") != symbol.replace(".","-")):
                raise ValueError("回應中的股票代號不符。尚未保存，請核對額度。")


def fetch(root, key, symbol, cutoff, limit):
    if key not in KEYS or cutoff.utcoffset() is None or not 1 <= limit <= 10000:
        raise ValueError("查詢條件有誤。")
    with _db(root) as db:
        if db is None:
            return []
        rows = db.execute("""SELECT id, body FROM snapshots WHERE tool=? AND (symbol=? OR ?='')
              AND received<=? ORDER BY received DESC LIMIT ?""",
              (key, symbol or "", symbol or "", cutoff.astimezone(UTC).isoformat(), limit))
        out = []
        for ident, body in rows:
            obj = _checked(ident, body)
            if obj["key"] != key or (symbol and obj["symbol"] != symbol) or datetime.fromisoformat(obj["received_at"]) > cutoff:
                raise ValueError("補充資料與索引不符。")
            out.append(dict(symbol=obj["symbol"], day=obj["received_at"][:10], received_at=obj["received_at"],
                            provider=obj["provider"], capability=obj["capability"], options=_json(obj["options"]),
                            evidence_id=ident, excerpt=_sample(obj["data"]),
                            basis=("關鍵字命中，須逐份核對發行人。" if key=="hk_fulltext" else "") +
                            "日期是取得日。外部資料只供研究，未核實歷史可用時間。",
                            point_in_time_verified=False, execution_approved=False))
        return out


def _check_failure(obj, status=200):
    if status == 200 and isinstance(obj, dict) and not obj.get("error") and obj.get("success", True) is True:
        return
    msg = _json(obj).lower()[:2000]
    if "third_party_data_terms_required" in msg:
        raise ValueError("供應商要求另閱條款。已停止。Winter 不會代為接受。")
    if status == 402 or "paid_plan_required" in msg:
        raise ValueError("額度不足或此工具要求付費。已停止，沒有升級或充值。")
    raise ValueError("Firecrawl 拒絕查詢或連線失敗，請檢查免費帳戶的 Alexandria 權限及額度。")


def _request(secret, call=None, request_id=None):
    # Fixed host and HTTPS. Never follow redirects, send cookies, propagate a
    # server error body, or expose the key to a child process.
    if os.environ.get("WINTER_ISOLATED_TEST") == "1":
        raise ValueError("測試環境不允許連線。")
    headers = {"Authorization": "Bearer " + secret, "Content-Type": "application/json",
               "x-request-id": request_id or str(uuid.uuid4())}
    try:
        with closing(http.client.HTTPSConnection("api.firecrawl.dev", timeout=35)) as con:
            if call is None:
                con.request("GET", "/v2/team/credit-usage", headers=headers)
            else:
                con.request("POST", "/v2/scrape", _json({"alexandria": call}).encode(), headers)
            response = con.getresponse()
            raw = response.read(MAX_BYTES + 1)
            if len(raw) > MAX_BYTES or secret.encode() in raw:
                raise ValueError
            obj = json.loads(raw)
            if secret in _json(obj):
                raise ValueError
    except (OSError, http.client.HTTPException, ValueError, RecursionError):
        raise ValueError("無法確認 Firecrawl 回應。請先核對餘額，不會自動重試。") from None
    _check_failure(obj, response.status)
    if obj.get("success") is not True or not isinstance(obj.get("data"), dict):
        raise ValueError("無法確認 Firecrawl 回應。")
    return obj["data"]


def _credits(secret, confirmed):
    if confirmed is not True or not isinstance(secret, str) or not re.fullmatch(r"fc-[A-Za-z0-9_-]{12,220}", secret):
        raise ValueError("僅可使用本人確認的 Firecrawl 免費團隊金鑰，不可綁定付款或開啟增購。")
    info = _request(secret)
    balance = info.get("remainingCredits")
    if (info.get("planCredits") != MAX_FREE or type(balance) not in (float, int) or
            not 0 <= balance <= MAX_FREE or any(info.get(k) for k in (
                "autoRecharge", "payAsYouGo", "autoTopUp", "overageEnabled", "isPaid")) or
            any(str(info[k]).lower() != "free" for k in ("plan", "planName", "tier") if k in info)):
        raise ValueError("無法核對免費方案或餘額。已停止，未請求金融資料。")
    return int(balance)


def _single(data, provider, capability, cost):
    rows = data.get("alexandria")
    if not isinstance(rows, list) or len(rows) != 1:
        raise ValueError("無法確認唯一回應。")
    row = rows[0]
    _check_failure(row)
    if (row.get("provider") != provider or row.get("capability") != capability or
            type(row.get("creditsCost")) is not int or row["creditsCost"] != cost or
            type(data.get("creditsCost")) is not int or data["creditsCost"] != cost or row.get("data") is None):
        raise ValueError("來源、定價或資料不符，請核對用量。")
    return row["data"]


def _inspect(secret, key, options):
    spec = tools.TOOLS[key]
    p, cap, cost = spec["provider"], spec["capability"], spec["cost"]
    call = dict(provider="firecrawl", capability="find-tools",
                options=dict(providers=[p], capabilities=[cap], level="tools", expand=["options"], limit=1))
    page = _single(_request(secret, call), "firecrawl", "find-tools", 0)
    items = page.get("items") if isinstance(page, dict) else None
    if not isinstance(items, list) or len(items) != 1 or not isinstance(items[0], dict):
        raise ValueError("未找到唯一對應工具。")
    item = items[0]
    if (item.get("provider") != p or item.get("capability") != cap or
            type(item.get("creditsCost")) is not int or item["creditsCost"] != cost or
            item.get("perRecord") is not False or item.get("paidPlanRequired") or
            item.get("requiresPaidPlan") or not isinstance(item.get("options"), list)):
        raise ValueError("工具價格、計費方式或輸入欄位未通過核對。未調用資料來源。")
    return dict(provider=p, capability=cap, options=tools.resolve_options(key, options, item["options"]))


def _budget(db, now):
    # One installation-wide budget, even with multiple team keys or NULL
    # billing-period dates. A rolling 31-day window is conservative at month-end.
    cutoff = (now - timedelta(days=31)).isoformat()
    spent, unresolved = db.execute("""SELECT coalesce(sum(credits),0),
        coalesce(sum(status='pending'),0) FROM reservations WHERE stamp>=?""", (cutoff,)).fetchone()
    return dict(reserved=spent, unresolved=unresolved, remaining=max(0, MAX_FREE-spent))


def budget(root):
    with _db(root) as db:
        return _budget(db, datetime.now(UTC)) if db else dict(reserved=0, unresolved=0, remaining=MAX_FREE)


def plan(root, key, symbol, fields):
    """Free, local prerequisite. An unrelated source cannot fill the requested gap."""
    from .unified import ticker
    symbol = ticker(symbol)
    options = tools.make_options(key, symbol, fields)
    fp = _digest(_json([symbol, key, options]))
    with _db(root) as db:
        row = db and db.execute("SELECT id,body FROM snapshots WHERE fingerprint=? ORDER BY received DESC LIMIT 1",
                                (fp,)).fetchone()
    existing = None
    if row:
        obj = _checked(*row)
        if obj["key"] != key or obj["symbol"] != symbol or obj["requested"] != options:
            raise ValueError("本機索引與內容不符。")
        ttl = REUSE[key]
        received = datetime.fromisoformat(obj["received_at"])
        if received.utcoffset() is None or received > datetime.now(UTC):
            raise ValueError("本機快照時間有誤。")
        if ttl is None or received + timedelta(days=ttl) > datetime.now(UTC):
            existing = obj
    matches = []
    if not existing and key in ("ratings_consensus", "hk_fulltext"):
        from . import local_disclosures
        now = datetime.now(UTC)
        if key == "ratings_consensus":
            local = local_disclosures.fetch(root, "analyst_ratings", symbol, now, 100)
            matches = [r for r in local if datetime.fromisoformat(r["received_at"]) > now-timedelta(days=1)
                       and r.get("mean") is not None and "目標價" in r["basis"]]
        else:
            local = local_disclosures.fetch(root, "hk_announcements", symbol, now, 1000)
            term = fields["keyword"].strip().casefold()
            matches = [r for r in local if term in r.get("excerpt", "").casefold()]
    return dict(key=key, symbol=symbol, options=options, fingerprint=fp, cached=existing,
                local=matches, cost=0 if existing or matches else tools.TOOLS[key]["cost"])


def acquire(root, key, symbol, fields, *, secret, confirmed=False, allow_storage=False):
    """Serialize check→reserve→single attempt; timeout or malformed data never releases credits."""
    from runtime import try_file_lock
    path = _path(root)
    path.parent.mkdir(parents=True, exist_ok=True)
    with try_file_lock(path.with_suffix(".lock")) as locked:
        if not locked:
            raise ValueError("已有查詢在處理中，請稍後查看本機結果。")
        req = plan(root, key, symbol, fields)
        if req["cached"]:
            return req["cached"]
        if req["local"]:
            raise ValueError("本機已有符合條件的內容，已停止外部查詢。")
        if allow_storage is not True:
            raise ValueError("請確認供應商允許本機研究保存後才查詢。")
        secret = secret.strip() if isinstance(secret, str) else ""
        cost, fp = req["cost"], req["fingerprint"]
        if budget(root)["remaining"] < cost or _credits(secret, confirmed) < cost:
            raise ValueError("免費額度不足，已停止。")
        call = _inspect(secret, key, req["options"])
        remaining = _credits(secret, confirmed)
        if remaining < cost:
            raise ValueError("最新免費餘額不足。")
        ident = str(uuid.uuid4())
        now = datetime.now(UTC)
        with _db(root, write=True) as db, db:
            db.execute("BEGIN IMMEDIATE")
            if _budget(db, now)["remaining"] < cost:
                raise ValueError("本機預算不足。")
            if db.execute("SELECT 1 FROM reservations WHERE fingerprint=? AND stamp>=?",
                          (fp, (now-timedelta(minutes=30)).isoformat())).fetchone():
                raise ValueError("最近已請求相同資料，請先核對餘額，半小時內不重複查詢。")
            db.execute("INSERT INTO reservations VALUES (?,?,?,?,?,?)",
                       (ident, now.isoformat(), fp, key, cost, "pending"))
        raw = _request(secret, call, ident)
        data = _single(raw, call["provider"], call["capability"], cost)
        if not data or (isinstance(data, dict) and (data.get("error") or data.get("success") is False)):
            raise ValueError("上游沒有可用結果。已保留本次額度，不自動重試。")
        _validate_scope(key,req["symbol"],data)
        obj = dict(key=key, symbol=req["symbol"], requested=req["options"], **call, data=data,
                   credits=cost, received_at=datetime.now(UTC).isoformat(), request_id=ident,
                   balance_before=remaining, execution_approved=False, point_in_time_verified=False)
        body = _json(obj)
        evidence_id = _digest(body)
        with _db(root, write=True) as db, db:
            db.execute("INSERT INTO snapshots VALUES(?,?,?,?,?,?)",
                       (evidence_id, key, req["symbol"], fp, obj["received_at"], body))
            db.execute("UPDATE reservations SET status='received' WHERE request_id=?", (ident,))
        return dict(obj, id=evidence_id)
