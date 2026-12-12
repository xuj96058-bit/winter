"""Offline research orchestration. No credentials, network, or remote model calls.

The research ledger and the canonical book are separate stores. A saved ledger
entry survives a failed book sync; retrying the explicit sync is idempotent.
"""
from __future__ import annotations

import copy
from contextlib import closing
from datetime import datetime, timezone
from datetime import date, time
from zoneinfo import ZoneInfo
import hashlib
import json
import os
from pathlib import Path
import sqlite3
from urllib.parse import urlsplit
from uuid import uuid4

from .research_store import ResearchStore
from .research_engine import calculate_model, discover_candidates, evaluate_metrics

ROOT = Path(__file__).resolve().parents[2]
SECTORS = {"ai_infrastructure": "AI 基礎設施", "consumer_retail": "消費零售"}


def research_path():
    return Path(os.environ.get("EARLY_WINTER_RESEARCH_DB", ROOT / "memory_training/private/research.sqlite3"))


def knowledge_path():
    return Path(os.environ.get("EARLY_WINTER_KNOWLEDGE_DB", ROOT / "memory_training/private/knowledge.db"))


def now():
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def register_case(store, draft, *, knowledge_store=None, knowledge_db_path=None,
                  knowledge_source_ids=(), knowledge_context=None, retrieval_mode=None):
    """Calculate, then freeze the exact inputs and source versions used."""
    payload = copy.deepcopy(draft)
    sources = [store.get_source(sid) for sid in payload["source_ids"]]
    if payload.get("model"):
        # Recalculate every time; ignore a caller's claimed computed results.
        spec = payload["model"].get("spec", payload["model"])
        payload["model"] = {"spec": spec, "result": calculate_model(spec, sources, payload["as_of"])}
    if payload.get("analyst_profile") == "william_ape_v2":
        payload = analyze_case(payload, sources, knowledge_store=knowledge_store,
            knowledge_db_path=knowledge_db_path, knowledge_source_ids=knowledge_source_ids,
            knowledge_context=knowledge_context, retrieval_mode=retrieval_mode)
    # Transient source prose must never be persisted by the independent ledger.
    payload.pop("knowledge_context", None)
    if not payload.get("metrics"):
        raise ValueError("至少設定一項有期間、單位及門檻的驗證指標。")
    return store.save_case(payload)


def analyze_case(draft, sources, *, knowledge_store=None, knowledge_db_path=None,
                 knowledge_source_ids=(), knowledge_context=None, retrieval_mode=None):
    """Run documented methods and calculations; discard caller-supplied results."""
    from .research_methods import select_method_plan, execute_method_plan
    from .research_valuation import analyze_company, compare_expectations
    payload = copy.deepcopy(draft)
    cutoff = datetime.fromisoformat(payload["as_of"].replace("Z", "+00:00"))
    if cutoff.tzinfo is None:
        raise ValueError("研究截止時間必須包含時區。")
    payload["as_of"] = cutoff.astimezone(timezone.utc).isoformat(timespec="microseconds")
    payload.pop("knowledge_context", None)
    for source in sources:
        if source is None:
            raise ValueError("研究引用了不存在的來源。")
    if payload.get("company_model"):
        packet = payload["company_model"]
        spec = packet.get("spec", packet)
        payload["company_model"] = {"spec": spec, "result": analyze_company(spec, sources, payload["as_of"])}
    comparisons = []
    for packet in payload.get("expectations", []):
        spec = packet.get("spec", packet)
        comparisons.append({"spec": spec, "result": compare_expectations(spec, sources, payload["as_of"])})
    payload["expectations"] = comparisons
    if payload.get("peer_comparison"):
        from .research_peers import compare_peers
        packet = payload["peer_comparison"]
        spec = packet.get("spec", packet)
        payload["peer_comparison"] = {"spec": spec, "result": compare_peers(spec, sources, payload["as_of"])}
    from .research_knowledge import (build_research_context, knowledge_receipt,
        research_query, validate_research_receipt, replay_method_plan, bind_method_plan_receipt)
    previous = payload.get("knowledge_retrieval")
    if previous and not knowledge_source_ids and knowledge_context is None:
        if not validate_research_receipt(previous, knowledge_store=knowledge_store,
                                        knowledge_db_path=knowledge_db_path):
            raise ValueError("保存的知識來源已更新、移除或無法驗證；請傳入原知識庫並重新檢索。")
        plan = replay_method_plan(payload, sources, previous)
    else:
        query = research_query(payload, sources)
        context = build_research_context(query, as_of=payload["as_of"],
            knowledge_store=knowledge_store, knowledge_db_path=knowledge_db_path,
            knowledge_source_ids=knowledge_source_ids, knowledge_context=knowledge_context,
            retrieval_mode=retrieval_mode)
        plan = select_method_plan(sources, payload["sector"], payload["as_of"],
            requested_method_ids=payload.get("analyst_method_ids"), retrieval_mode=retrieval_mode,
            knowledge_context=context)
        receipt = knowledge_receipt(context)
        if receipt:
            payload["knowledge_retrieval"] = bind_method_plan_receipt(receipt, plan)
            plan["knowledge_retrieval"] = copy.deepcopy(payload["knowledge_retrieval"])
        else:
            payload.pop("knowledge_retrieval", None)
    payload["analyst_methods"] = {"plan": plan}
    payload["analyst_methods"]["result"] = execute_method_plan(plan, sources, payload, payload["as_of"])
    return payload


def review_case(store, case_id, version, *, observations, observed_at, lesson="", error_type="none", price_evidence=None):
    case = store.get_case(case_id, version)
    if not case:
        raise ValueError("研究版本不存在。")
    if error_type not in {"none", "data", "mechanism", "magnitude", "timing", "expectations"}:
        raise ValueError("未知的修正類型。")
    observed = datetime.fromisoformat(observed_at.replace("Z", "+00:00"))
    if observed.tzinfo is None:
        raise ValueError("覆盤時間必須包含時區。")
    observed_at = observed.astimezone(timezone.utc).isoformat(timespec="microseconds")
    ids = sorted({sid for item in observations for sid in item.get("source_ids", [])})
    sources = [store.get_source(sid) for sid in ids]
    evaluation = evaluate_metrics(case, observations, sources, observed_at)
    review = {
        "observed_at": observed_at, "source_ids": ids or case["source_ids"], "observations": observations,
        "evaluation": evaluation, "lesson": lesson, "error_type": error_type,
        "status": evaluation["status"], "verdict": evaluation["verdict"],
    }
    if price_evidence:
        from .research_prices import evaluate_price_windows
        packet = copy.deepcopy(price_evidence)
        inputs = packet["inputs"]
        earliest = datetime.fromisoformat(case["as_of"]).astimezone(ZoneInfo("America/New_York")).date()
        if date.fromisoformat(inputs["publication_date"]) < earliest:
            raise ValueError("價格觀察起算事件日不能早於研究資料截止日。")
        inputs["as_of"] = observed_at
        for provenance in packet.get("provenance", {}).values():
            parsed = urlsplit(provenance.get("source_url", ""))
            if parsed.scheme not in {"https", "http"} or not parsed.netloc or parsed.username or parsed.password:
                raise ValueError("行情資料必須保留沒有登入資訊的原始來源網址。")
        packet["result"] = evaluate_price_windows(**inputs)
        review["price_evaluation"] = packet
    return store.add_review(case_id, version, review)


def price_csv_rows(frame):
    """Admit supplied adjusted daily close; execution prices are never inferred."""
    if not {"date", "close"}.issubset(frame.columns):
        raise ValueError("行情CSV需要 date、close 欄；close應使用同口徑調整後收盤價。")
    result = []
    for row in frame.to_dict("records"):
        day = date.fromisoformat(str(row["date"]))
        published = datetime.combine(day, time(16), ZoneInfo("America/New_York")).isoformat()
        result.append({"date": day.isoformat(), "close": row["close"], "available_at": row.get("available_at", published)})
    return result


def _snapshot(db_path, target):
    with closing(sqlite3.connect(str(db_path))) as source, closing(sqlite3.connect(str(target))) as dest:
        source.backup(dest)


def _digest(db_path):
    digest = hashlib.sha256()
    with closing(sqlite3.connect(Path(db_path).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for line in db.iterdump():
            digest.update(line.encode("utf-8"))
    return digest.hexdigest()


def sync_to_book(store, case_id, version=None, *, db_path=None):
    """Stage, verify replay, back up, and append to the user's existing book."""
    from .research_book import import_methods, sync_research_case, refresh_book_summary
    path = Path(db_path or knowledge_path())
    if not path.is_file():
        raise ValueError("找不到既有知識庫；研究已保存，可稍後重試同步。")
    case = store.get_case(case_id, version)
    if not case:
        raise ValueError("研究版本不存在。")
    reviews = store.list_reviews(case_id, case["version"])
    directory = path.parent / "research_book_updates" / "research_workflow"
    directory.mkdir(parents=True, exist_ok=True)
    token = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S") + "-" + uuid4().hex[:8]
    baseline = _digest(path)
    stage = directory / f"stage-{token}.db"
    _snapshot(path, stage)
    import_methods(stage)
    if case.get("analyst_profile") == "william_ape_v2":
        from .research_analyst_book import import_analyst_methods
        import_analyst_methods(stage)
    staged = sync_research_case(stage, case, reviews)
    refresh_book_summary(stage)
    stage_digest = _digest(stage)
    import_methods(stage)
    if case.get("analyst_profile") == "william_ape_v2":
        import_analyst_methods(stage)
    sync_research_case(stage, case, reviews)
    refresh_book_summary(stage)
    if _digest(stage) != stage_digest:
        raise ValueError("同本同步未通過重播檢查，正式知識庫未修改。")
    if _digest(path) != baseline:
        raise ValueError("知識庫已在其他工作更新；請重試同步。")
    backup = directory / f"before-{token}.db"
    _snapshot(path, backup)
    methods = import_methods(path)
    if case.get("analyst_profile") == "william_ape_v2":
        methods["analyst_methods"] = import_analyst_methods(path)
    result = sync_research_case(path, case, reviews)
    summary = refresh_book_summary(path)
    return {"methods": methods, "case": result, "stage_verified": True,
            "backup": str(backup), "summary": summary, "summary_needs_refresh": False}


_DRIVER_WORDS = {
    "demand": ("demand", "需求", "azure", "cloud revenue", "雲收入"),
    "capacity": ("capacity", "產能", "供給", "data center", "資料中心", "datacenter"),
    "capex": ("capital expenditure", "capex", "資本開支", "資本支出"),
    "cash_conversion": ("cash flow", "cashflow", "現金流", "應收", "receivable", "working capital"),
    "traffic": ("traffic", "transaction", "客流", "交易次數"),
    "ticket": ("ticket", "basket", "客單", "售價", "price"),
    "inventory": ("inventory", "inventories", "庫存"),
    "margin": ("margin", "毛利", "利潤率", "markdown", "折扣"),
    "sales": ("sales", "revenue", "銷售", "營收"),
}


def infer_drivers(text):
    folded = text.casefold()
    return [key for key, words in _DRIVER_WORDS.items() if any(w in folded for w in words)]


def read_saved_news(news_db, sector, limit=100):
    """Read existing inbox through SQLite RO; never start collection or AI work."""
    path = Path(news_db)
    if not path.exists():
        return []
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        rows = db.execute("SELECT id, metadata_json, canonical_url, first_seen, updated_at FROM articles ORDER BY published_sort DESC LIMIT ?",
                          (min(max(int(limit), 1), 500),)).fetchall()
    result = []
    for row in rows:
        article = json.loads(row["metadata_json"])
        text = str(article.get("content") or article.get("summary") or "")
        title = str(article.get("title") or "")
        publication = article.get("published_at")
        if not text or not publication:
            continue
        # Preserve uncertainty: timezone-less or missing publication is not admitted.
        try:
            parsed = datetime.fromisoformat(str(publication).replace("Z", "+00:00"))
            if parsed.tzinfo is None:
                continue
        except ValueError:
            continue
        try:
            captured = datetime.fromisoformat(str(row["updated_at"] or row["first_seen"]).replace("Z", "+00:00"))
            if captured.tzinfo is None:
                continue
        except ValueError:
            continue
        available_at = max(parsed, captured).isoformat()
        entities = article.get("tickers") or []
        if isinstance(entities, str):
            entities = [entities]
        revision = hashlib.sha256(json.dumps({"article": article, "sector": sector}, sort_keys=True, ensure_ascii=False).encode()).hexdigest()[:20]
        source = {"id": "news-" + row["id"] + "-" + revision, "title": title, "url": row["canonical_url"],
                  "published_at": publication, "available_at": available_at,
                  "captured_at": captured.isoformat(), "origin_id": row["canonical_url"],
                  "sector": sector, "entities": entities, "drivers": infer_drivers(title + " " + text),
                  "text": text, "attachments": [], "content_scope": article.get("content_scope", "unknown"),
                  "classification_note": "使用者選擇行業；驅動因素為關鍵詞初篩，來源獨立性仍需核對。"}
        result.append(source)
    return result


def candidate_list(store, sector, as_of, *, knowledge_store=None, knowledge_db_path=None,
                   knowledge_source_ids=(), knowledge_context=None, retrieval_mode=None, diagnostics=None):
    sources = store.list_sources(sector=sector, as_of=as_of)
    candidates = discover_candidates(sources, sector, as_of, retrieval_mode=retrieval_mode, diagnostics=diagnostics)
    from .research_methods import select_method_plan
    from .research_knowledge import (build_research_context, knowledge_receipt,
                                     knowledge_review_actions, research_query)
    by_id = {s["id"]: s for s in sources}
    for candidate in candidates:
        selected = [by_id[sid] for sid in candidate["source_ids"]]
        context = build_research_context(research_query(candidate, selected), as_of=as_of,
            knowledge_store=knowledge_store, knowledge_db_path=knowledge_db_path,
            knowledge_source_ids=knowledge_source_ids, knowledge_context=knowledge_context,
            retrieval_mode=retrieval_mode)
        candidate["method_plan"] = select_method_plan(selected, sector, as_of,
            retrieval_mode=retrieval_mode, knowledge_context=context)
        if context:
            candidate["knowledge_retrieval"] = knowledge_receipt(context)
            candidate["knowledge_review_actions"] = knowledge_review_actions(candidate["knowledge_retrieval"])
    return candidates


def export_case(store, case_id, version=None):
    case = store.get_case(case_id, version)
    if not case:
        raise ValueError("研究版本不存在。")
    return {"schema_version": 1, "case": case,
            "reviews": store.list_reviews(case_id, case["version"]),
            "notice": "歷史重播為開發驗證；規則線索與財務情境不是交易建議或已驗證超額收益。"}
