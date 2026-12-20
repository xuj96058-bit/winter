"""Read public news observations and verified Yahoo receipts without loading a provider."""

from __future__ import annotations

from collections import defaultdict
from contextlib import closing
from datetime import UTC, date, datetime, time, timedelta, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import json
import math
from pathlib import Path
import re
import sqlite3
from time import sleep
from urllib.parse import parse_qsl, urlsplit

from .. import qqq_holdings


KEYS = {
    "hk_announcements": "港交所公告及摘錄",
    "news": "公開新聞及披露",
    "yahoo_estimates": "盈利與營收預期",
    "analyst_ratings": "分析師評級及目標價",
    "fund_data": "Yahoo 基金主要持倉",
    "qqq_holdings": "Invesco QQQ 股票及存託憑證持倉",
}
_NOTES = {
    "hk_announcements": "只含已收錄的公告，按香港發布日。部分附 PDF 或 OCR 摘錄，須核對原件。",
    "news": "只含有公開連結的來源，港交所公告另列。按明示代號或公司來源篩選，可能漏查。以最後收到該版本的時間篩選。",
    "yahoo_estimates": "按取得日與預測期間列出。歷史趨勢欄來自同一快照，不能當作當時已知的共識。",
    "analyst_ratings": "只顯示已取得的評級分布、目標價或升降級快照。空白不代表沒有修訂。",
    "fund_data": "只列快照的主要持倉，權重為小數。取得日期未必是基金披露日期。",
    "qqq_holdings": "只列有本機回執的 Invesco 持倉日股票及存託憑證。排除現金與期貨，沿用基金淨資產權重，未重新歸一。",
}
_TOOLS = {
    "get_estimates": "yahoo_estimates", "get_fund_data": "fund_data",
    "get_recommendations": "analyst_ratings", "get_upgrades_downgrades": "analyst_ratings",
}
_HK = timezone(timedelta(hours=8))
_HK_DOC = re.compile(r"https://www1\.hkexnews\.hk/listedco/listconews/(?:sehk|gem)/"
                     r"[0-9]{4}/[0-9]{4}/[0-9]{12,17}\.(?:pdf|htm|xlsx?)", re.I)
_SCOPES = {
    "issuer_pdf_excerpt": "公司 PDF 摘錄", "issuer_ocr_excerpt": "公司 OCR 摘錄，須核對原文",
    "summary": "摘要", "attributed_summary": "來源摘要", "partial_text": "部分段落",
    "sec_filing_financials": "申報財務摘錄", "feed_content": "來源正文節錄",
    "provided_text": "已提供文字節錄",
}
_ISSUERS = {"apple": ("AAPL", "apple.com"), "nvidia": ("NVDA", "nvidia.com"),
            "costco_ir": ("COST", "costco.com")}


def _stamp(raw, *, published=False):
    if published and isinstance(raw, str) and len(raw) == 10:
        return datetime.combine(date.fromisoformat(raw), time.max, UTC)
    dt = raw if isinstance(raw, datetime) else datetime.fromisoformat(raw)
    if dt.utcoffset() is None:
        raise ValueError("需要附時區的時間")
    return dt.astimezone(UTC)


def _text(value, size=200):
    return " ".join(value.split())[:size] if isinstance(value, str) else ""


def _public(item):
    return (isinstance(item, dict) and not item.get("private") and not item.get("is_private")
            and item.get("visibility", "public") in ("public", "shared_public")
            and item.get("access", "public") in ("public", "open"))


def _link(url):
    if not isinstance(url, str) or len(url) > 3000 or re.search(r"""[\s<>"'\\\x00-\x1f]""", url):
        return ""
    u = urlsplit(url)
    host = u.hostname or ""
    if (u.scheme not in ("https", "http") or u.username is not None or u.port not in (None, 80, 443)
            or not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", host)
            or host.endswith((".local", ".internal", ".localhost"))
            or any(re.search(r"token|secret|signature|passw|key|auth|session|credential|^sig$", k, re.I)
                   for k, _ in parse_qsl(u.query, keep_blank_values=True))):
        return ""
    return u._replace(fragment="").geturl()


def _symbol(raw):
    text = _text(raw).upper().removeprefix("US.")
    if hk := re.fullmatch(r"(?:HK\.([0-9]{1,5})|([0-9]{1,5})(?:\.HK)?)", text):
        code = int(hk[1] or hk[2])
        return f"{code:04d}.HK" if code else ""
    return text if re.fullmatch(r"[A-Z]{1,6}(?:[.-][A-Z])?", text) else ""


def _tags(item, sid, host, title):
    tags = item.get("tickers", [])
    found = set(filter(None, map(_symbol, tags))) if isinstance(tags, list) else set()
    if sid == "hkex_announcements":
        # The exchange feed prefixes one or several codes, sometimes with no tickers array.
        codes = set()
        for word in title.split():
            if not re.fullmatch("[0-9]{4,5}", word):
                break
            if code := _symbol(word):
                codes.add(code)
        tagged = {s for s in found if s.endswith(".HK")}
        if tagged and codes and not tagged.issubset(codes):
            return set()
        return codes or tagged
    if sid in _ISSUERS:
        sym, domain = _ISSUERS[sid]
        if host == domain or host.endswith("." + domain):
            found.add(sym)
    if host in ("www.sec.gov", "sec.gov") and sid.startswith("sec_") and sid != "sec_press":
        if (sym := _symbol(sid[4:])) and title.startswith(sym + " · SEC "):
            found.add(sym)
    for sym in re.findall(r"(?:\b(?:NASDAQ|NYSE|NYSEARCA)\s*:\s*|(?<!\w)\$)"
                          r"([A-Z]{1,6}(?:[.-][A-Z])?)(?![\w-]|\.[A-Za-z])", title):
        found.add(sym)
    return found


def _read_records(path, query):
    """Use an immutable handle only on a stable checkpoint. Do not copy unrelated private tables."""
    if not path.is_file() or path.resolve() != path:
        return []

    def signature():
        for ext in ("-wal", "-journal"):
            sidecar = path.with_name(path.name + ext)
            if sidecar.is_symlink() or (sidecar.exists() and sidecar.stat().st_size):
                return None
        st = path.stat()
        return st.st_ino, st.st_size, st.st_mtime_ns

    for delay in (0, 0.04, 0.12):
        if delay:
            sleep(delay)
        before = signature()
        if before is None:
            continue
        with closing(sqlite3.connect(path.as_uri() + "?mode=ro&immutable=1", uri=True)) as db:
            db.execute("PRAGMA trusted_schema=OFF")
            db.execute("PRAGMA temp_store=MEMORY")
            records = db.execute(query).fetchall()
        if before == signature():
            return records
    raise sqlite3.OperationalError("資料庫正在更新或尚未完成寫入，請稍後重試。")


def _articles(root, cutoff):
    # Last observation is conservative: metadata may have been enriched since first_seen.
    records = _read_records(root / "engine/modules/news/data/news.sqlite3",
                            """SELECT source_id, metadata_json, last_seen FROM article_sources
                               WHERE length(metadata_json) <= 250000""")
    for sid, raw, observed in records:
        try:
            received = _stamp(observed)
            if received > cutoff:
                continue
            item = json.loads(raw)
            if not isinstance(sid, str) or not sid or not _public(item) or item.get("source_id") != sid:
                continue
            pub = _stamp(item.get("published_at"), published=True)
            url = _link(item.get("url"))
            title = _text(item.get("title"), 1000)
            if pub > cutoff or not url or not title:
                continue
            hk = sid == "hkex_announcements"
            if hk and (not _HK_DOC.fullmatch(url) or item.get("source_kind") != "official"):
                continue
            host = urlsplit(url).hostname
            tags = _tags(item, sid, host, title)
            scope = item.get("content_scope")
            excerpt = _text(item.get("content") or item.get("summary"), 600) if scope in _SCOPES else ""
            basis = _SCOPES[scope] if excerpt else ("公告目錄，未擷取正文" if hk else "只有標題及連結")
            day_only = len(item["published_at"]) == 10
            yield ("hk_announcements" if hk else "news"), tags, dict(
                day=item["published_at"] if day_only else pub.astimezone(_HK if hk else UTC).date().isoformat(),
                published_at=item["published_at"] if day_only else pub.isoformat(),
                provider="HKEXnews" if hk else _text(item.get("source_name")) or host,
                received_at=received.isoformat(), basis=basis, title=title, url=url, excerpt=excerpt,
                source_id=sid, content_scope=_text(scope, 50))
        except (TypeError, ValueError, RecursionError, OverflowError):
            continue


def _number(v):
    return v if type(v) in (float, int) and math.isfinite(v) else None


def _records(data, key):
    rows = data.get(key)
    return [r for r in rows if _public(r)] if isinstance(rows, list) else []


def _details(tool, data, captured):
    if tool == "get_estimates":
        for key, basis in (("earnings_estimate", "每股盈利預期"), ("revenue_estimate", "營收預期")):
            for row in _records(data, key):
                period = _text(row.get("period"), 20)
                if not period or _number(row.get("avg")) is None:
                    continue
                yield dict(basis=basis + "，期間相對於取得日", period=period, mean=row["avg"],
                           currency=_text(row.get("currency"), 10), methodology=_text(row.get("methodology"), 32),
                           analysts=_number(row.get("numberOfAnalysts")),
                           low=_number(row.get("low")), high=_number(row.get("high")))
        for row in _records(data, "eps_revisions"):
            up, down = _number(row.get("upLast30days")), _number(row.get("downLast30days"))
            if row.get("period") and (up is not None or down is not None):
                yield dict(basis="每股盈利預期修訂，快照所列近 30 日", period=_text(row["period"], 20),
                           methodology=_text(row.get("methodology"), 32), up_30d=up, down_30d=down)
    elif tool == "get_fund_data":
        for row in _records(data, "top_holdings"):
            weight = _number(row.get("Holding Percent"))
            if weight is not None and (holding := _text(row.get("symbol"), 32)):
                yield dict(basis="基金主要持倉快照，權重為小數", holding=holding, name=_text(row.get("Name")), weight=weight)
    elif tool == "get_recommendations":
        targets = data.get("price_targets")
        if _public(targets):
            values = {k: _number(targets.get(k)) for k in ("low", "mean", "median", "high")}
            if any(v is not None for v in values.values()):
                yield dict(basis="目標價快照，幣別須核實", **values)
        for row in _records(data, "recommendation_trend"):
            values = {k: _number(row.get(k)) for k in ("strongBuy", "buy", "hold", "sell", "strongSell")}
            if row.get("period") and any(v is not None for v in values.values()):
                yield dict(basis="評級分布快照", period=_text(row["period"], 20), **values)
    elif tool == "get_upgrades_downgrades":
        for row in _records(data, "changes"):
            when = _text(row.get("date"), 50)
            try:
                if len(when) == 10:
                    day = date.fromisoformat(when)
                else:
                    # The installed yfinance converts epochGradeDate with pd.to_datetime(unit='s').
                    # Its zone-less values still represent UTC. Only this field gets that conversion.
                    change = datetime.fromisoformat(when)
                    change = change.replace(tzinfo=UTC) if change.tzinfo is None else change.astimezone(UTC)
                    if change > captured:
                        continue
                    day = change.date()
            except ValueError:
                continue
            if day <= captured.date() and _text(row.get("Firm")) and _text(row.get("ToGrade")):
                yield dict(basis="券商評級修訂快照，修訂日另列", changed_on=day.isoformat(),
                           firm=_text(row["Firm"]), previous_grade=_text(row.get("FromGrade")),
                           new_grade=_text(row["ToGrade"]), action=_text(row.get("Action")))


def _receipts(root, cutoff, key):
    folder = root / "engine/memory_training/private/yahoo_mcp_cache/receipts"
    if not folder.is_dir() or folder.resolve() != folder:
        return
    for path in sorted(folder.glob("*.json")):
        try:
            if (not re.fullmatch("[a-f0-9]{64}", path.stem) or path.resolve() != path
                    or path.stat().st_size > 3_000_000):
                continue
            raw = path.read_bytes()
            if sha256(raw).hexdigest() != path.stem:
                continue
            item = json.loads(raw)
            if not _public(item) or item.get("status") != "ok":
                continue
            tool = item.get("tool")
            kind = _TOOLS.get(tool)
            if not kind or (key and key != kind):
                continue
            args, data, diag = item.get("arguments"), item.get("data"), item.get("diagnostics")
            if not all(map(_public, (args, data, diag))) or diag.get("mcp_handshake_verified") is not True:
                continue
            sym = _symbol(args.get("symbol"))
            captured = _stamp(item.get("captured_at"))
            if not sym or sym != _symbol(data.get("symbol")) or captured > cutoff:
                continue
            url = _link(item.get("source_url"))
            if not url.startswith("https://finance.yahoo.com/quote/" + args["symbol"] + "/"):
                continue
            for detail in _details(tool, data, captured):
                yield kind, {sym}, dict(day=captured.date().isoformat(), provider="Yahoo Finance",
                    received_at=captured.isoformat(), url=url, receipt=path.stem, **detail)
        except (OSError, TypeError, ValueError, RecursionError, OverflowError):
            continue


def _qqq(root, cutoff):
    """Join public issuer evidence to its exact roster. File timestamps do not establish receipt."""
    path = root / "engine/memory_training/private/vibe_exposure_research.sqlite3"
    records = _read_records(path, """SELECT id,created,body FROM evidence WHERE kind='ETF'
        AND length(body)<=100000 AND json_extract(cast(body AS TEXT),'$.origin')='issuer_qqq'
        AND json_extract(cast(body AS TEXT),'$.fund')='QQQ' ORDER BY created DESC""")
    seen = set()
    for key, stamp, raw in records:
        captured = _stamp(stamp)
        if captured > cutoff:
            continue
        receipt = json.loads(raw)
        if not _public(receipt):
            continue
        digest = receipt.get("source_sha256")
        if (not isinstance(raw, bytes) or "ETF-" + sha256(raw).hexdigest() != key
                or receipt.get("source") != qqq_holdings.URL or not isinstance(digest, str)
                or not re.fullmatch("[a-f0-9]{64}", digest)
                or receipt.get("available") != captured.date().isoformat()):
            raise ValueError("QQQ 回執校驗失敗。")
        source = root / "data/qqq_holdings" / (digest + ".json")
        if source.resolve() != source or not source.is_file() or source.stat().st_size > 1_000_000:
            raise ValueError("找不到對應的 QQQ 持倉檔案。")
        body = source.read_bytes()
        if sha256(body).hexdigest() != digest:
            raise ValueError("QQQ 持倉檔案校驗失敗。")
        roster = qqq_holdings._decode(body)
        day = roster["as_of"]
        if day != receipt.get("holdings_date") or day > receipt["available"]:
            raise ValueError("QQQ 持倉日期與回執不符。")
        if day in seen:
            continue
        seen.add(day)
        holdings = {r["ticker"].replace(".", "-"): r for r in json.loads(body, parse_float=Decimal)["holdings"]
                    if r["securityTypeName"] in qqq_holdings.EQUITIES}
        try:
            weights = {s: Decimal(str(r["percentageOfTotalNetAssets"])) for s, r in holdings.items()}
            expected = {s: Decimal(str(v)) for s, v in receipt["weights"].items()}
        except (AttributeError, InvalidOperation, KeyError) as exc:
            raise ValueError("QQQ 持倉權重格式異常。") from exc
        if (any(not w.is_finite() or w <= 0 or w > 100 for w in weights.values())
                or sum(weights.values()) > 100 or weights != expected):
            raise ValueError("QQQ 持倉權重與回執不符。")
        for sym in sorted(holdings, key=weights.get, reverse=True):
            r = holdings[sym]
            yield "qqq_holdings", {sym}, dict(
                day=day, provider="Invesco QQQ", fund="QQQ", holding=sym, name=roster["names"][sym],
                weight=float(weights[sym] / 100), weight_pct=float(weights[sym]), shares=float(r["units"]),
                security_type=r["securityTypeName"], currency=r["currency"], received_at=captured.isoformat(),
                basis="持倉日佔基金淨資產比重，weight 為小數，weight_pct 為百分比。僅股票及存託憑證。",
                url=qqq_holdings.URL, source_sha256=digest, receipt=key)


def inventory(root: Path) -> list[dict]:
    root = Path(root).resolve()
    now = datetime.now(UTC)
    groups = defaultdict(list)
    notes = dict(_NOTES)
    for keys, stream in ((("news", "hk_announcements"), _articles(root, now)),
                         (("qqq_holdings",), _qqq(root, now)),
                         (set(_TOOLS.values()), _receipts(root, now, None))):
        try:
            for key, tags, row in stream:
                groups[key].append((tags, row))
        except (OSError, sqlite3.Error, TypeError, KeyError, ValueError, OverflowError):
            for key in keys:
                groups[key] = []
                notes[key] = "本機來源暫不可讀，請稍後重試。" + notes[key]
    out = []
    for key, label in KEYS.items():
        pairs = groups[key]
        days = [row["day"] for _, row in pairs]
        provider = {"news": "Winter", "hk_announcements": "HKEXnews",
                    "qqq_holdings": "Invesco QQQ"}.get(key, "Yahoo Finance")
        out.append(dict(key=key, label=label, provider=provider, rows=len(pairs),
                        symbols=len({s for tags, _ in pairs for s in tags}),
                        start=min(days, default=""), end=max(days, default=""), note=notes[key],
                        as_of=max((row["received_at"] for _, row in pairs), default="")))
    return out


def fetch(root: Path, key, symbol, cutoff, limit) -> list[dict]:
    if key not in KEYS or type(limit) is not int or limit < 1:
        raise ValueError("無效的資料來源或筆數")
    if not isinstance(cutoff, datetime) or cutoff.utcoffset() is None:
        raise ValueError("查詢時間須包含時區。")
    root = Path(root).resolve()
    deadline = min(_stamp(cutoff), datetime.now(UTC))
    wanted = _symbol(symbol)
    if symbol not in ("", None) and not wanted:
        raise ValueError("無效的股票代號")
    if key == "qqq_holdings":
        stream = _qqq(root, deadline)
        wanted = wanted.replace(".", "-")
    elif key in ("news", "hk_announcements"):
        stream = _articles(root, deadline)
    else:
        stream = _receipts(root, deadline, key)
    rows = []
    for kind, tags, row in stream:
        if kind == key and (not wanted or wanted in tags or (key == "qqq_holdings" and wanted == "QQQ")):
            rows.append(dict(symbol=wanted or ", ".join(sorted(tags)), **row))
    rows.sort(key=lambda r: (r["day"], r.get("published_at", r["received_at"]), r["received_at"]), reverse=True)
    return rows[:limit]
