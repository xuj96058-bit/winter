"""Allowlisted Alexandria lookups for a single public US or HK security.

These definitions describe the expected price *per call*. The caller must
check the live free-plan allowance, price and Find Tools contract before use.
This module only builds options and never contacts a provider.
"""

from __future__ import annotations

import re


# Provider catalogue at https://alexandria.firecrawl.dev/providers/<provider>.
# FINRA groups its equity capabilities under "bond-quotes" in Alexandria.
TOOLS = {
    "transcript": {
        "label": "業績電話會議逐字稿",
        "provider": "fiscal-ai",
        "capability": "events/transcript",
        "cost": 30,
        "note": "輸入美股交易所和公司財季。核對會議日期、發言人及問答，財季可能與曆季不同。",
    },
    "short_interest": {
        "label": "未平倉淡倉",
        "provider": "finra-org",
        "capability": "bond-quotes/short_interest",
        "cost": 5,
        "note": "美股每月兩次結算快照，與每日場外沽空成交量分開。請核對實際公布日。",
    },
    "ats_weekly": {
        "label": "ATS 暗池每週成交",
        "provider": "finra-org",
        "capability": "bond-quotes/ats_weekly_volume",
        "cost": 5,
        "note": "按美股代號查已公布週報。一般延遲兩至四週，無法據此判斷機構買賣方向。",
    },
    "hk_fulltext": {
        "label": "披露易公告全文檢索",
        "provider": "hkexnews-hk",
        "capability": "filings/search_fulltext",
        "cost": 5,
        "note": "以五位港股代號及主題搜尋全部文件。命中可能只提及該股，請查閱原文核實發行人。",
    },
    "fund_letters": {
        "label": "基金投資信中的公司觀點",
        "provider": "fiscal-ai",
        "capability": "fund-letters/company",
        "cost": 15,
        "note": "按美股公司查基金投資信提及的論點。覆蓋有限，須另核對基金身份、日期及持倉。",
    },
    "ratings_consensus": {
        "label": "券商評級與目標價共識",
        "provider": "benzinga",
        "capability": "calendar/consensus-ratings",
        "cost": 30,
        "note": "只補查美股最新共識。先核對 Yahoo 評級快照。各機構口徑不同，不能回填歷史評級。",
    },
}

_EXCHANGE = "上市交易所（NASDAQ 或 NYSE）"
UI_FIELDS = {
    "ratings_consensus": {},
    "transcript": {"exchange": _EXCHANGE, "quarter": "公司財季（例 q3-2026）"},
    "short_interest": {},
    "ats_weekly": {},
    "hk_fulltext": {"keyword": "公告主題（例 回購，只輸入公開關鍵字）"},
    "fund_letters": {"exchange": _EXCHANGE},
}


def make_options(key: str, symbol: str, fields: dict[str, str]) -> dict[str, str]:
    """Validate only fields shown on the selected form. Never relay arbitrary options."""
    if not isinstance(key, str) or key not in TOOLS:
        raise ValueError("未支援的金融查詢。")
    if not isinstance(symbol, str) or not isinstance(fields, dict) or fields.keys() != UI_FIELDS[key].keys():
        raise ValueError("請核對代號及所需查詢欄位。")
    if any(not isinstance(value, str) or not value.strip() for value in fields.values()):
        raise ValueError("請填寫所需查詢欄位。")
    if key == "hk_fulltext":
        if not re.fullmatch(r"[0-9]{4,5}\.HK", symbol) or not int(symbol[:-3]):
            raise ValueError("請輸入港股代號，例如 0700.HK。")
        topic = fields["keyword"].strip()
        if not re.fullmatch(r"[A-Za-z0-9一-鿿][A-Za-z0-9一-鿿 ()（）&，、.\-]{0,47}", topic):
            raise ValueError("請輸入不超過 48 字的公開公告主題，不要輸入網址或私人資料。")
        if re.search(r"(?i)\b(?:fc|sk)-[a-z0-9_-]{6,}", topic):
            raise ValueError("請勿輸入金鑰。")
        # This is a full-text search, not a verified stock_id filter.
        return {"keyword": f"{symbol[:-3].zfill(5)} {topic}"}

    if not re.fullmatch(r"[A-Z]{1,6}(?:[.-][A-Z])?", symbol):
        raise ValueError("請輸入美股代號，例如 NVDA。")
    if key in ("short_interest", "ats_weekly"):
        return {"symbol": symbol}
    if key == "ratings_consensus":
        return {"parameters[tickers]": symbol}

    exchange = fields["exchange"].strip().upper()
    if exchange not in ("NASDAQ", "NYSE"):
        raise ValueError("請確認上市交易所並填寫 NASDAQ 或 NYSE。")
    options = {"ticker": symbol, "exchange": exchange}
    if key == "transcript":
        quarter = fields["quarter"].strip().lower()
        if not re.fullmatch(r"q[1-4]-(?:19|20)[0-9]{2}", quarter):
            raise ValueError("請按公司財季填寫，例如 q3-2026。")
        options["eventKey"] = quarter
    return options


def resolve_options(key: str, options: dict[str, str], contract: list[dict]) -> dict[str, str]:
    """Check the free Find Tools options schema before a priced data call.

    The public FINRA descriptions do not pin the name of the symbol field.
    Select only a declared exact name. Never send an unfiltered venue query
    or adopt arbitrary example data or defaults from a remote contract.
    """
    if not isinstance(contract, list) or not contract or key not in TOOLS:
        raise ValueError("無法核實供應商輸入欄位，已停止查詢。")
    declared = {}
    for field in contract:
        name = field.get("name") if isinstance(field, dict) else None
        if not isinstance(name, str) or not name or name in declared:
            raise ValueError("供應商欄位定義不清楚，已停止查詢。")
        declared[name] = field
    result = dict(options)
    if key in ("short_interest", "ats_weekly"):
        if set(result) != {"symbol"}:
            raise ValueError("FINRA 查詢必須指定一個美股代號。")
        if "symbol" not in declared and "ticker" in declared:
            result["ticker"] = result.pop("symbol")
    if any(
        name not in declared or declared[name].get("type", "string") != "string"
        for name in result
    ) or any(field.get("required") and name not in result for name, field in declared.items()):
        raise ValueError("供應商查詢格式已變更，已停止查詢。")
    return result
