"""Offline research directory and point-in-time views on Winter's existing stores."""
from __future__ import annotations

from datetime import UTC, date, datetime, time
import hashlib
import json
import re
import sqlite3

from . import client, local_disclosures, local_evidence, supplement
from .labels import LABELS

SPECIAL = {"source_catalog", "research_overview"}
CORE = {"price_sources": "各來源報價", "fundamentals": "單季營收", "insiders": "內部人申報"}
ADAPTERS = (local_evidence, local_disclosures, supplement)
KEYS = {**local_evidence.KEYS, **local_disclosures.KEYS, **supplement.KEYS,
        "guidance_review": "管理層指引核對"}
EXTRA = set(KEYS) | SPECIAL
HK_ONLY = {"hk_fulltext", "hk_announcements"}
BOTH = {"news", "fund_data", "analyst_ratings", "yahoo_estimates"}
SEARCHABLE = {"news", "hk_announcements", "transcript", "fund_letters", "hk_fulltext"}
SAFE_ERRORS = (ValueError, OSError, sqlite3.Error, KeyError, TypeError, OverflowError, RuntimeError)


def ticker(value):
    if not isinstance(value, str):
        raise ValueError("請提供一個美股或港股代號。")
    value = value.strip().upper()
    if m := re.fullmatch(r"(?:HK\.([0-9]{1,5})|([0-9]{1,5})\.HK)", value):
        if n := int(m[1] or m[2]):
            return f"{n:04d}.HK"
    if re.fullmatch(r"(?:US\.)?[A-Z]{1,6}(?:[.-][A-Z])?", value):
        return value.removeprefix("US.")
    raise ValueError("請提供一個美股或港股代號，例如 NVDA 或 0700.HK。")


def supports(key, symbol):
    return key in BOTH or (key in HK_ONLY) == symbol.endswith(".HK")


def institution(symbol, manager, cutoff):
    """Resolve the security separately. Never infer a manager from a fund letter."""
    symbol = ticker(symbol)
    if symbol.endswith(".HK") or not re.fullmatch(r"[0-9]{1,10}", manager) or not int(manager):
        raise ValueError("請輸入美股代號和機構的 CIK。")
    ref = client.query("cusip_reference", symbol=symbol, cutoff=cutoff, limit=2)
    if (len(ref["rows"]) != 1 or ref["truncated"] or ref["rows"][0].get("alternatives") != 1
            or not re.fullmatch(r"[A-Z0-9]{9}", ref["rows"][0].get("cusip",""))):
        raise ValueError("未找到唯一的證券對照。請在「資料查詢」按 CUSIP 核實。")
    cusip = ref["rows"][0]["cusip"]
    manager = manager.zfill(10)
    firm = client.query("manager_lookup",symbol=manager,cutoff=cutoff,limit=2)
    if len(firm["rows"]) != 1 or firm["rows"][0]["cik"] != manager:
        raise ValueError("請核對機構 CIK 及截止日。")
    block = client.query("holdings13f",symbol=manager,cusip=cusip,cutoff=cutoff,limit=60)
    return dict(manager=firm["rows"][0]["manager"], cik=manager, symbol=symbol, cusip=cusip,
                mapping_day=ref["rows"][0]["day"], holdings=block,
                source_ids=[ref["id"], firm["id"], block["id"]], execution_approved=False)


def _adapters():
    from . import guidance_review
    return (*ADAPTERS, guidance_review)


def directory():
    """The catalog describes current coverage, never historical availability."""
    import runtime
    root = runtime.storage_root()
    rows = []
    for key, meta in client.inventory()["tables"].items():
        label = LABELS.get(key, (key, key))[0]
        rows.append(dict(key=key, label=label, provider=meta["provider"], rows=meta["rows"],
                         symbols=None, start=meta["start"], end=meta["end"], as_of=meta["recorded_at"],
                         note=meta["basis"], section="金融數據中心", version=meta["version"],
                         status="可查" if meta["rows"] else "未收錄", credits=0))
    for adapter in _adapters():
        try:
            entries = adapter.inventory(root)
        except SAFE_ERRORS:
            entries = [dict(key=key, label=name, rows=0, provider="", start="", end="", symbols=None,
                            as_of="", note="來源暫不可讀。") for key, name in adapter.KEYS.items()]
        for item in entries:
            key = item["key"]
            remote = adapter is supplement
            state = "可查" if item["rows"] else "未收錄"
            if not item["rows"] and re.search("失敗|不可讀|異常|損壞", item["note"]):
                state = "待檢查"
            elif remote and not item["rows"]:
                state = "可按需補查"
            rows.append(dict(item, section="Firecrawl 快照" if remote else "本機研究資料",
                             version="", status=state,
                             credits=supplement.tools.TOOLS[key]["cost"] if remote else 0))
    return rows


def _read(root, key, symbol, deadline, limit):
    if symbol and not supports(key, symbol):
        raise ValueError("這項資料不適用於所選市場。")
    module = next(a for a in _adapters() if key in a.KEYS)
    try:
        return module.fetch(root, key, symbol, deadline, limit)
    except (OSError, sqlite3.Error, KeyError, TypeError, OverflowError) as ex:
        raise ValueError("目前無法讀取此來源。請稍後重試。") from ex


def describe(row):
    """Concise preview for mixed-source results and the department chat receipt."""
    parts = []
    for k, label in (("label",""), ("status",""), ("title",""), ("period","期間"),
                     ("metric","指標"), ("quoted_price","報價"), ("currency",""), ("amount","數值"),
                     ("unit",""), ("annual_bps","年化基點"), ("short_shares","沽空股數"),
                     ("shares","股數"), ("code","代碼"), ("eps_usd","預期 EPS"),
                     ("actual_eps_usd","實際 EPS"), ("mean","均值"), ("average","平均"),
                     ("holding","持倉"), ("weight","比重"), ("actual","實績"), ("excerpt","")):
        if row.get(k) is not None and row[k] != "":
            parts.append((label + " " + str(row[k])).strip())
    return " · ".join(parts or [row.get("basis","")])[:200]


def overview(symbol, deadline, known=None):
    """One comparable, attributed preview per source. Never backfill during a read."""
    import runtime
    root = runtime.storage_root()
    result = []
    for key, label in {**CORE, **KEYS}.items():
        if key in CORE:
            if symbol.endswith(".HK") and key != "price_sources":
                continue
        elif not supports(key, symbol):
            continue
        remote = key in supplement.KEYS
        state = "未見紀錄"
        note = "該代號在截止時間前沒有可用資料。"
        if remote:
            state = "可按需補查"
            note = supplement.tools.TOOLS[key]["note"]
        row, ref = {}, ""
        try:
            if key in CORE:
                args = dict(symbol=symbol, cutoff=deadline.date().isoformat(), limit=1)
                if known:
                    args["known_at"] = deadline.isoformat()
                if key == "fundamentals":
                    args.update(metric="revenue", quarters=1)
                block = client.query(key, **args)
                samples = block["rows"]
                ref = block["id"]
            else:
                samples = _read(root, key, symbol, deadline, 1)
            if samples:
                row = samples[0]
                state = "已收錄"
                note = row.get("basis") or "按原數據中心口徑，須核對版本和可用日。"
                ref = ref or row.get("evidence_id") or _hash(row)
        except SAFE_ERRORS:
            state = "待檢查"
            note = "該來源暫不可讀、欠缺必要快照或驗證失敗，不能判定為缺漏。"
        result.append(dict(key=key, label=label, symbol=symbol, day=row.get("day",""),
                           provider=row.get("provider") or (supplement.tools.TOOLS[key]["provider"]
                                    if remote else ("Winter" if row else "")), received_at=row.get("received_at",""),
                           status=state, preview=describe(row), basis=note, evidence_id=ref))
    return result


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False, allow_nan=False,
                                     separators=(",", ":")).encode()).hexdigest()


def _passages(data):
    if isinstance(data,str):
        yield data
    elif isinstance(data,list):
        for item in data:
            yield from _passages(item)
    elif isinstance(data,dict):
        for name,value in data.items():
            if name not in ("url","source_url","link","id"):
                yield from _passages(value)


def _search(root, table, symbol, deadline, keyword, limit, notices):
    """Extract a short matching passage, never send a question to a provider."""
    if (table not in SEARCHABLE or not symbol or not isinstance(keyword,str)
            or not 1 <= len(keyword.strip()) <= 80 or re.search(r"(?i)\b(?:fc|sk)-[\w-]{8,}", keyword)):
        raise ValueError("請選擇新聞、公告、投資信或逐字稿，提供一個代號及 1 至 80 字公開關鍵字。")
    pattern = re.compile(re.escape(keyword.strip()),re.I)
    depth = 40 if table in supplement.KEYS else 1500
    source = _read(root, table, symbol, deadline, depth+1)
    if len(source)>depth:
        notices.append(f"僅檢索最近 {depth} 筆紀錄。")
    result = []
    for row in source[:depth]:
        data = (supplement.load(root,row["evidence_id"])["data"] if table in supplement.KEYS
                else [row.get("title",""),row.get("excerpt","")])
        for text in _passages(data):
            hit = pattern.search(text)
            if hit:
                result.append(dict(row, excerpt=text[max(0,hit.start()-100):hit.end()+350]))
                break
        if len(result)>limit:
            break
    return result


def query(table, **filters):
    import runtime
    if table not in EXTRA or set(filters) - {"symbol","limit","cutoff","known_at","end","start","keyword"}:
        raise ValueError("不支援的研究資料篩選條件。")
    bound = 200 if table == "qqq_holdings" else 100
    limit = filters.get("limit",bound)
    if type(limit) is not int or not 1 <= limit <= bound:
        raise ValueError(f"本機研究查詢只接受 1 至 {bound} 筆。")
    now = datetime.now(UTC)
    stamp = filters.get("known_at")
    if stamp is not None:
        known = datetime.fromisoformat(stamp)
        if known.utcoffset() is None or known > now:
            raise ValueError("請使用附時區且不晚於現在的研究時間。")
        now = known.astimezone(UTC)
    cut = date.fromisoformat(filters.get("cutoff", filters.get("end", now.date().isoformat())))
    if cut > now.date():
        raise ValueError("超出可用時間。")
    deadline = min(now, datetime.combine(cut, time.max, UTC))
    symbol = ticker(filters["symbol"]) if filters.get("symbol") else ""
    if filters.get("start") or (filters.get("end") and filters["end"] != cut.isoformat()):
        raise ValueError("延伸研究資料請指定單一截止日。")
    notices = ["僅供研究。保留發佈、取得及財務期間的區別。不得直接用於成交或當作即時訊號。"]
    if "keyword" in filters:
        rows = _search(runtime.storage_root(),table,symbol,deadline,filters["keyword"],limit,notices)
    elif table == "source_catalog":
        if symbol or stamp or cut != datetime.now(UTC).date():
            raise ValueError("此目錄只反映現在的整體覆蓋。指定股票請使用研究總覽。")
        rows = directory()
        notices.append("本機資料查詢免費。credits 只表示按需補查單次標價。")
    elif table == "research_overview":
        if not symbol:
            raise ValueError("請提供一個代號。")
        rows = overview(symbol, deadline, stamp)
    else:
        rows = _read(runtime.storage_root(), table, symbol, deadline, limit+1)
        if table in supplement.KEYS and not rows:
            notices.append("未取得相符快照。可至設定的金融數據中心選擇按需補查。")
    rows = rows[:limit+1]
    inputs = {table: {"version":_hash(rows[:limit]), "rows":min(len(rows),limit)}}
    result = dict(table=table, rows=rows[:limit], inputs=inputs, request=dict(filters, table=table),
                  cutoff=cut.isoformat(), truncated=len(rows)>limit, execution_approved=False,
                  point_in_time_verified=False, notices=notices,
                  mode="current_inventory" if table=="source_catalog" else "local_research")
    result["id"] = _hash(result)
    return result


def parse_extra(text):
    if re.fullmatch(r"\s*(?:資料目錄|数据目录|來源目錄|本機目錄|統一目錄|source catalog)\s*", text, re.I):
        return dict(table="source_catalog")
    term = re.search(r'「([^」\n]{1,80})」\s*$', text)
    if term:
        text = text[:term.start()]
    rules = [
        ("research_overview",r"研究總覽|研究总览|資料總覽|本機總覽|研究概覽|overview"),
        ("guidance_review",r"指引核對|承諾追蹤|承诺追踪|guidance review"),
        ("transcript",r"業績會逐字稿|业绩会逐字稿|逐字稿|transcripts?"),
        ("fund_letters",r"基金(?:經理)?投資信|基金信|fund letters?"),
        ("short_interest",r"(?:空頭|空头|淡倉)未平倉|未平倉(?:淡倉|空頭|空倉)|空头未平仓|short interest"),
        ("ats_weekly",r"暗池(?:成交)?|(?<![A-Za-z])ATS(?: weekly)?(?![A-Za-z])|dark pools?"),
        ("off_exchange",r"場外(?:沽空|賣空)?(?:成交)?(?:量)?|沽空(?:成交)?量?|卖空成交量|short volume"),
        ("borrow",r"借券(?:費率)?|borrow(?: fee)?"),
        ("hk_fulltext",r"(?:港股)?公告全文|披露易全文|HK fulltext"),
        ("hk_announcements",r"(?:港股|港交所|披露易)公告|披露易|公告|HK announcements?"),
        ("news",r"(?:本機)?新聞|新闻|news"),
        ("yahoo_estimates",r"Yahoo\s*(?:預期|盈利預期|estimates?)"),
        ("consensus_archive",r"共識存檔|共识存档|consensus archive"),
        ("estimates",r"(?:Nasdaq\s*)?(?:盈利預期|盈利預測|盈利预期|EPS\s*預期|estimates?)"),
        ("earnings",r"業績日曆|已公布業績|盈利驚喜|earnings calendar"),
        ("ratings_consensus",r"評級共識|券商共識|目标价共识|目標價共識|ratings consensus"),
        ("analyst_ratings",r"分析師評級|券商評級|分析师评级|analyst ratings?"),
        ("qqq_holdings",r"QQQ\s*成分持倉|QQQ\s*權重|QQQ\s*持倉|QQQ holdings?"),
        ("fund_data",r"(?:ETF|基金)\s*持倉|fund holdings?"),
        ("execution_spreads",r"執行價差|交易價差|execution spreads?"),
    ]
    for key, pattern in rules:
        if not re.search(pattern, text, re.I):
            continue
        rest = re.sub(pattern, " ", text, flags=re.I)
        dates = re.findall(r"\d{4}-\d\d-\d\d", rest)
        if len(dates)>1:
            raise ValueError("請指定單一截止日。")
        rest = re.sub(r"\d{4}-\d\d-\d\d|最新|截至|查詢|查看|資料|latest|as of", " ", rest, flags=re.I)
        symbol = ticker(rest.strip(" ，。,:：\n\t") or ("QQQ" if key == "qqq_holdings" else ""))
        return dict(table=key, symbol=symbol, **({"end":dates[0]} if dates else {}),
                    **({"keyword":term[1]} if term else {}))
    return None
