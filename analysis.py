"""Create attributable news records from an article, with optional event research."""

from __future__ import annotations

from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from hashlib import sha256
import operator
import os
from pathlib import Path
import re
from urllib.parse import urlsplit


PRIMARY = {"primary", "press_release", "official_release", "company_disclosure",
           "filing", "earnings_release"}
COMPARISONS = {
    "lt": ("<", operator.lt), "lte": ("≤", operator.le), "eq": ("=", operator.eq),
    "gte": ("≥", operator.ge), "gt": (">", operator.gt),
}
SYMBOLS = {"<": "lt", "<=": "lte", "≤": "lte", "=": "eq", ">=": "gte", "≥": "gte", ">": "gt"}
METRIC_NAMES = {
    "operating_margin": ("operating margin", "營業利潤率", "營業利益率", "營運利潤率", "营业利润率"),
    "gross_margin": ("gross margin", "gross profit margin", "毛利率"),
    "revenue": ("revenue", "營收", "營業收入", "收入", "营收"),
}
# A comparison needs a disclosed level. Forecasts, deltas and comparatives have
# a different meaning even when their number and unit happen to match.
CONDITIONAL = re.compile(
    r"\b(?:if|forecasts?|expects?|expected|projected|targets?|outlook|guidance|aims?|could|would|might)\b"
    r"|預計|預測|預期|目標|展望|假如|假設|预计|预期|目标|预测", re.I)
VALUE = r"(?P<amount>[-+−]?(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)"
LEVEL = (r"\s*(?:(?:for\s+(?:the\s+)?(?:quarter|year)|was|is|stood\s+at|reached|"
         r"came\s+in\s+at|fell\s+to|rose\s+to|increased\s+to|decreased\s+to|reported\s+at|"
         r"為|为|達到|达到|達|达|降至|升至|錄得|录得|：|:)\s*){0,3}")
SPLIT = re.compile(r"(?<=[。！？])|(?<=[.!?])\s+|[\r\n]+")


def _field(obj, key, limit, *, required=False):
    value = obj.get(key, "")
    if not isinstance(value, str) or len(value) > limit or (required and not value.strip()):
        raise ValueError(f"請檢查欄位 {key} 的內容與長度。")
    return value.strip()


def _source(payload):
    source = {key: _field(payload, key, size, required=True) for key, size in
              (("title", 500), ("body", 120000), ("publisher", 240), ("url", 2048), ("published_at", 100))}
    kind = _field(payload, "kind", 40).lower() or "report"
    source["kind"] = "primary" if kind in PRIMARY else "report" if kind == "news" else kind
    if source["kind"] not in {"primary", "report", "repost"}:
        raise ValueError("來源類型須為 primary、report 或 repost。")
    for key, size in (("ticker", 30), ("origin_url", 2048), ("event_key", 180), ("topic", 300)):
        if payload.get(key):
            source[key] = _field(payload, key, size)
    for key in ("url", "origin_url"):
        if key in source:
            parsed = urlsplit(source[key])
            if parsed.scheme.lower() not in {"http", "https"} or not parsed.hostname or parsed.username or parsed.password:
                raise ValueError("來源網址須為有效的 HTTP 或 HTTPS 網址。")
    try:
        stamp = datetime.fromisoformat(source["published_at"].replace("Z", "+00:00"))
    except ValueError:
        raise ValueError("發布時間須為附時區的 ISO 8601 格式。") from None
    if stamp.utcoffset() is None:
        raise ValueError("發布時間須附時區。")
    return source


def _excerpts(body):
    # Exact excerpts retain the publisher's attribution and original qualifiers.
    excerpts = []
    for sentence in SPLIT.split(body):
        sentence = sentence.strip()
        if not sentence:
            continue
        if len(sentence) > 680:
            sentence = sentence[:680].rstrip() + "…"
        if sentence not in excerpts:
            excerpts.append(sentence)
        if len(excerpts) == 3:
            break
    return excerpts


def _decimal(value):
    if not isinstance(value, (str, float, int)) or isinstance(value, bool):
        raise ValueError("門檻與觀察值須為有限數字。")
    try:
        result = Decimal(str(value).replace("−", "-").replace(",", ""))
    except InvalidOperation:
        raise ValueError("門檻與觀察值須為有限數字。") from None
    if not result.is_finite():
        raise ValueError("門檻與觀察值須為有限數字。")
    return result


def _supported_level(sentence, quote, metric, unit, value):
    if CONDITIONAL.search(sentence):
        return False
    names = METRIC_NAMES.get(metric.lower().replace(" ", "_"), (metric.replace("_", " "),))
    label = "(?:" + "|".join(re.escape(name) for name in names) + ")"
    if unit in {"%", "％", "percent", "percentage", "百分比"}:
        amount_with_unit = VALUE + r"\s*(?:%|％|percent\b)(?!\s*(?:point|點|点))"
    else:
        literal = re.escape(unit)
        amount_with_unit = VALUE + r"\s*" + literal + r"(?![a-zA-Z0-9])"
        if unit in {"USD", "HKD", "CNY", "EUR", "$", "€"}:
            amount_with_unit = (r"(?:" + literal + r"\s*" + VALUE + ")")
            # Accept both "USD 50" and "50 USD" for currency figures.
            if not re.search(label + LEVEL + amount_with_unit, quote, re.I):
                amount_with_unit = VALUE + r"\s*" + literal
    match = re.search(r"(?<![A-Za-z0-9_])" + label + LEVEL + amount_with_unit, quote, re.I)
    if not match:
        return False
    # "USD 4 million" cannot be interpreted as "USD 4".
    tail = sentence[sentence.index(quote) + match.end():]
    if re.match(r"(?:[\d.,]\d|\s*(?:thousand|million|billion|trillion|bps|basis points|percentage points|points|千|萬|万|億|亿|個百分點|个百分点))", tail, re.I):
        return False
    return _decimal(match.group("amount")) == value


def _handoff(source, monitor, observations):
    if not monitor:
        return None, None
    if not isinstance(monitor, dict) or not isinstance(observations, list) or len(observations) > 30:
        raise ValueError("研究監測條件或觀察值格式有誤。")
    reference = _field(monitor, "reference", 240, required=True)
    metric = _field(monitor, "metric", 100, required=True)
    unit = _field(monitor, "unit", 30, required=True)
    op = _field(monitor, "operator", 10, required=True)
    op = SYMBOLS.get(op, op)
    if op not in COMPARISONS:
        raise ValueError("門檻方向須為 lt、lte、eq、gte 或 gt。")
    threshold = _decimal(monitor.get("threshold"))
    kind = _field(monitor, "kind", 40) or "thesis_update"
    question = _field(monitor, "question", 420) or f"{metric} 的新披露如何影響「{reference}」的既有假設？"
    if kind not in {"thesis_update", "invalidation", "new_opportunity"}:
        raise ValueError("交接類型無效。")
    if source["kind"] != "primary":
        return None, "監測條件需要可歸屬的一手披露；這篇材料只作事件記錄。"
    if datetime.fromisoformat(source["published_at"].replace("Z", "+00:00")) > datetime.now(timezone.utc):
        return None, "所填發布時間尚未到達，暫不觸發研究條件。"
    symbol, compare = COMPARISONS[op]
    matched = {}
    for row in observations:
        if not isinstance(row, dict):
            raise ValueError("個別觀察值格式有誤。")
        if (row.get("metric"), row.get("unit")) != (metric, unit):
            continue
        quote = _field(row, "quote", 1800, required=True)
        value = _decimal(row.get("value"))
        sentences = [s for s in SPLIT.split(source["body"]) if quote in s]
        if not sentences or not all(_supported_level(s, quote, metric, unit, value) for s in sentences):
            continue
        matched[value] = quote
    if len(matched) > 1:
        return None, "同一條件收到多個不同的披露值；請核對適用的對象及期間。"
    if matched:
        value, quote = next(iter(matched.items()))
        if compare(value, threshold):
            return {"kind": kind, "reference": reference, "question": question,
                    "trigger": f"{metric} {value} {unit}，符合 {symbol} {threshold} {unit}。"
                               f"{source['publisher']} 原文：「{quote}」"}, None
        return None, None
    return None, "提交的觀察值未能按原文核對指標、數值與單位；研究條件暫未觸發。"


def _ai_analysis(source, data_dir, *, news_db=None):
    provider_name = os.getenv("WINTER_NEWS_PROVIDER", "").strip().lower() or "deepseek"
    # Resolve from this process only. The optional package uses winter's own
    # provider configuration. No old checkout, key file or runtime is searched.
    key_names = {"deepseek": "DEEPSEEK_API_KEY", "openai": "OPENAI_API_KEY", "xai": "XAI_API_KEY",
                 "anthropic": "ANTHROPIC_API_KEY", "gemini": "GEMINI_API_KEY", "openrouter": "OPENROUTER_API_KEY"}
    if provider_name not in key_names:
        raise ValueError("WINTER_NEWS_PROVIDER 沒有對應的服務商。")
    try:
        from early_winter_news.llm_providers import provider_environment_key
        api_key = provider_environment_key(provider_name)
    except ImportError:
        # Keep key-free lightweight installations usable and diagnostics specific.
        if not os.getenv(key_names[provider_name], "").strip():
            raise ValueError(f"啟用 AI 分析需要 {key_names[provider_name]}。") from None
        raise RuntimeError("AI 分析需要 winter 的進階新聞分析依賴。") from None
    if not api_key:
        raise ValueError(f"啟用 AI 分析需要 {key_names[provider_name]}。")
    try:
        from early_winter_news.event_analysis import analyze_event
        from early_winter_news.event_store import EventStore
        from early_winter_news.analysis_errors import analysis_error_message
    except ImportError:
        raise RuntimeError("AI 分析需要 winter 的進階新聞分析依賴。") from None
    article = {**source, "id": sha256(source["url"].encode()).hexdigest(),
               "content": source["body"], "source_kind": source["kind"], "content_scope": "provided_text",
               "tickers": [source["ticker"]] if source.get("ticker") else []}
    try:
        with EventStore(news_db or Path(data_dir) / "news.sqlite3") as store:
            revision = analyze_event([article], topic=source.get("topic") or source["title"], store=store,
                                     provider=provider_name, api_key=api_key,
                                     model=os.getenv("WINTER_NEWS_MODEL", "").strip() or None)
    except Exception as error:
        raise ValueError(analysis_error_message(error)) from None
    brief, metadata = revision["brief"], revision["metadata"]
    caveats = list(dict.fromkeys([*brief["missing_evidence"], *metadata.get("review_findings", []),
                                  *metadata.get("validation_warnings", [])]))
    if metadata.get("review_status") == "failed":
        caveats.append("此 AI 稿件仍需覆核。")
    if any(row.get("content_truncated") for row in revision.get("sources", [])):
        caveats.append("AI 取得的來源文字經截短；可核對本條新聞保存的完整輸入。")
    judgement = brief["judgement_reason"]["text"]
    specialist = metadata.get("persona_review", {})
    application = brief.get("persona_application")
    if specialist.get("status") == "reviewed" and application:
        label = {"adopted": "採納", "qualified": "部分採納", "rejected": "未採納"}[application["disposition"]]
        references = " ".join("[" + sid + "]" for sid in application["source_ids"])
        judgement += f"\n巴菲特風格研究 · {specialist['company']} · {label}。{application['reason']} {references}"
    elif specialist.get("status") == "abstained":
        from early_winter_news.persona import limitation
        observed = limitation(specialist, {s["id"] for s in revision.get("sources", [])})
        if observed:
            judgement += "\n人物保留判斷的理由 · " + observed["reasoning"]
    return {"title": brief["headline"], "summary": brief["summary"]["text"],
            "analysis": judgement, "facts": [
                statement["text"] for statement in brief["facts"]], "caveats": caveats,
            "research_trace": {"event_id": revision["event_id"], "revision_id": revision["id"],
                               "stage": metadata["review_status"], "provider": provider_name,
                               "source_ids": brief["summary"]["source_ids"]}}


def analyze_article(payload, data_dir, *, news_db=None):
    """Return a flat Journal.publish payload. Only explicit ai mode uses a provider."""
    if not isinstance(payload, dict):
        raise ValueError("新聞輸入須為物件。")
    source = _source(payload)
    mode = _field(payload, "mode", 20) or "extractive"
    if mode not in {"extractive", "ai"}:
        raise ValueError("分析模式須為 extractive 或 ai。")
    handoff, caveat = _handoff(source, payload.get("monitor"), payload.get("observations", []))
    if mode == "ai":
        record = _ai_analysis(source, data_dir, news_db=news_db)
    else:
        facts = _excerpts(source["body"])
        record = {"title": source["title"], "summary": facts[0], "facts": facts, "caveats": []}
    if caveat:
        record["caveats"].append(caveat)
    if handoff:
        record["handoff"] = handoff
    return {**source, **record, "source": source, "source_title": source["title"], "analysis_mode": mode}
