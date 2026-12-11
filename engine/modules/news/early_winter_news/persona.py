"""Ground the optional upstream reviewer in the same evidence as the news desk."""
from __future__ import annotations

from datetime import datetime, time, timezone
import re
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


PROFILE = "ai-hedge-fund/buffett@2.7.2/news-v2"


class Application(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)
    disposition: Literal["adopted", "qualified", "rejected"]
    reason: str = Field(min_length=1, max_length=1000)
    source_ids: list[str] = Field(min_length=1, max_length=20)


def replay_evidence(articles, sources, cutoff, replay):
    for article in articles:
        moment = evidence_time(article)
        if (replay and moment is None) or (moment is not None and moment > cutoff):
            raise ValueError("新聞須在本次決策截止前已可取得，並附可核對的時間。")
    for source in sources:
        match = next((a for a in articles if str(a.get("article_id") or a.get("id") or "") == str(source.get("article_id") or "")
                      and str(a.get("content") or a.get("summary") or "").strip().startswith(source["content"])), None)
        source["available_at"] = (evidence_time(match or source) or cutoff).isoformat()

PLAN_RULE = """
除以上規劃欄位，每次都填 persona_task。若新聞有可從正文識別的公司，而且問題涉及其盈利質素、會員經濟、
現金流、資本配置、定價、成本或持久競爭優勢，須把這個問題交給基本面覆核。宏觀、行業或純價格問題填 null。適用時填
{"company":"正文出現的公司原名","question":"關於該公司的具體基本面問題","source_id":"S1","quote":"含該公司名稱的原文節錄"}。
公司和 quote 必須逐字出現在當期來源；若引文在公司名稱後以括號註明股票代碼，可另給 ticker 欄位。
不推測代碼，不以 ETF 或指數代稱公司。
"""
WRITING_RULE = """
persona_review 是上游巴菲特風格模型對該公司的意見，並非獨立證據、新聞事實或交易指示。
請在同一 sources 逐項核對，遇到不同結論應指出原因，同一來源只算一次。
回報 persona_application，包含 disposition（adopted / qualified / rejected）、reason（一句具體理由）
和 source_ids（源自原文的 S 編號）。只採納有證據且適合事件時間範圍的推論；長期公司觀點不能直接當成行業 ETF 訊號。
"""
_LENS = re.compile(
    r"earnings|profits?|cash.?flow|margins?|capital|pricing power|competitive|moat|unit economics|"
    r"revenue|membership|renewal|buyback|dividend|reinvestment|business economics|capital expenditure|"
    r"盈利|獲利|获利|利潤|利润|毛利|現金|现金|資本|资本|回購|回购|股息|"
    r"定價|定价|護城河|护城河|競爭|竞争|成本|收入|營收|营收|會員|会员|續約|续约|資產回報|资产回报", re.I)


LIMITATION_RULE = """
persona_limitation 是人物根據所引原文保留判斷的理由。核對對應 sources，只有當它實際限制某項判斷時，
才在該判斷、反方解釋或待補證據中交代。不要把保留意見視為額外事實、看淡或中性訊號、信心分數或調倉建議。
這次人物沒有給方向，不輸出 persona_application。撰稿及覆核須保留原文仍能支持的獨立判斷。
"""


def limitation(review, source_ids):
    """Expose a cited observation only when all references belong to this edition."""
    if not isinstance(review, dict) or review.get("status") != "abstained":
        return None
    try:
        from early_winter.hedge_analyst import supported_abstention
    except ModuleNotFoundError as exc:
        if exc.name not in {"early_winter", "early_winter.hedge_analyst"}:
            raise
        return None
    if not supported_abstention(review) or not set(review["evidence_ids"]).issubset(source_ids):
        return None
    return {k: review.get(k) for k in ("company", "question", "reasoning", "evidence_ids")}


def timestamp(value):
    """Date-only disclosure becomes usable at the end of that UTC day."""
    if not isinstance(value, str) or not value.strip():
        raise ValueError("請提供附時區的 ISO 日期時間。")
    raw = value.strip()
    if re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw):
        return datetime.combine(datetime.fromisoformat(raw).date(), time.max, timezone.utc)
    dt = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    if dt.utcoffset() is None:
        raise ValueError("資料時間須附時區。")
    return dt.astimezone(timezone.utc)


def evidence_time(article):
    stamps = [timestamp(article[k]) for k in ("published_at", "available_at") if article.get(k)]
    return max(stamps) if stamps else None


def identify_task(raw, sources, current_ids):
    if not isinstance(raw, dict):
        return None
    company, question, quote = [raw.get(k) for k in ("company", "question", "quote")]
    if not all(isinstance(x, str) and x.strip() for x in (company, question, quote)):
        return None
    company, question, quote = company.strip(), question.strip(), quote.strip()
    source = next((s for s in sources if s["id"] == raw.get("source_id") and s["id"] in current_ids), None)
    if (source is None or len(company) > 120 or len(question) > 500 or len(quote) > 1500
            or source.get("content_scope") == "search_summary" or company.casefold() not in quote.casefold()
            or quote not in source["content"] or not _LENS.search(question + " " + quote)
            or re.search(r"\bETF\b|\bindex\b|產業|行業|板塊|行业|板块|指數|指数", company, re.I)
            or company.casefold() in {"the company", "company", "the group", "公司", "該公司", "该公司", "本公司"}):
        return None
    task = {"company": company, "question": question, "source_id": source["id"], "quote": quote}
    symbol = raw.get("ticker")
    if isinstance(symbol, str) and re.fullmatch(r"[A-Z0-9][A-Z0-9.-]{0,14}", symbol):
        match = re.escape(company) + r"\s*[（(]\s*(?:(?:NASDAQ|NYSE|HKEX)\s*[:：]\s*)?" + re.escape(symbol) + r"\s*[)）]"
        if re.search(match, quote, re.I):
            task["ticker"] = symbol
    return task


def consult(task, sources, *, as_of, model, completion, budget_available, output_language="zh-Hant"):
    receipt = {"profile": PROFILE, "status": "not_applicable", "analyst": "buffett",
               "as_of": as_of, "evidence_ids": []}
    if not task:
        return receipt
    receipt.update(company=task["company"], question=task["question"], requested_by_source=task["source_id"])
    if not budget_available:
        return dict(receipt, status="abstained", reason="call_budget")
    try:
        from early_winter.hedge_analyst import review_with_buffett
    except ModuleNotFoundError as exc:
        if exc.name not in {"early_winter", "early_winter.hedge_analyst"}:
            raise
        return dict(receipt, status="failed", reason="upstream_unavailable")
    packet = {"topic": task["question"], "company": task["company"], "as_of": as_of,
              "sources": [s for s in sources if s.get("content_scope") != "search_summary"]}
    if task.get("ticker"):
        packet["ticker"] = task["ticker"]
    result = review_with_buffett(packet, completion=completion, model=model, output_language=output_language)
    receipt.update(result)
    if task.get("ticker"):
        receipt["ticker"] = task["ticker"]
    else:
        receipt.pop("ticker", None)
    return receipt
