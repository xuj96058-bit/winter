"""Resolve the published report a reader asks the strategy manager to use."""
import json
import re
from datetime import date, time, timedelta
from zoneinfo import ZoneInfo

from .output_language import wording


_REFERENCE = re.compile(
    r"(?:這|这|那|此|該|该|剛才|刚才|上面|上述|前面|剛剛|刚刚|上一[份輪轮])[\w\s]{0,12}"
    r"(?:想法|論點|论点|研[報报]|[報报]告|分析|建[議议]|假[設设])|"
    r"\b(?:this|that|the|above|last|previous|your)\s+(?:(?:investment|research|equity|previous|above|latest)\s+)*"
    r"(?:idea|thesis|report|analysis|recommendation)\b|"
    r"(?:把|將|将)(?:它|這個|这个)(?:轉|转|變|变|寫|写|做)|"
    r"\b(?:turn|convert|translate|make)\s+(?:it|this|that)\s+into\b", re.I)
_DEVELOP = re.compile(
    r"(?:轉[成化為为]|转[成化为]|變成|变成|寫成|写成|整理成|建立|做成|[擬拟]定|制定|設計|设计|開發|开发)|"
    r"\b(?:turn|convert|translate|develop|formulate|design|build|make|draft|create)\b", re.I)
_STRATEGY = re.compile(r"策略|[規规][則则]|\b(?:strateg(?:y|ies)|trading rules?)\b", re.I)
_PUBLIC_CONDITIONS = re.compile(
    r"^(?:### [1-9]\d*\. |\*\*(?:參與條件|改判條件|什麼會讓我改判？|Entry conditions|Invalidation|"
    r"What would change the view\?)\*\*)[^\n]{1,300}", re.M)
_SIZING = re.compile(
    r"倉位|仓位|注碼|注码|小[倉仓注]|[輕轻][倉仓]|[分首][段批]|試[倉仓]|试[仓倉]|資金的?\s*\d|资金的?\s*\d|"
    r"\b(?:position siz(?:e|ing)|sizing|tranches?|starter position|probe position|small position|"
    r"half(?:[- ]size[d]?)? position|scale (?:in|into)|allocation of \d|\d+(?:\.\d+)?\s*%\s*(?:allocation|position|of (?:the |my |a )?(?:capital|portfolio)))", re.I)


def conversion(question):
    return bool(_REFERENCE.search(question) and _DEVELOP.search(question) and _STRATEGY.search(question))


def _nearby_report(db, conversation_id):
    # Do not search the whole chat for the newest research: a newer, unrelated
    # turn can make "this idea" refer to something else.
    rows = db.execute("""SELECT id, question, route, status, report_job_id,
            json_extract(routing,'$.reference_job_id') AS lookup_id,
            json_extract(routing,'$.intent') AS intent
        FROM jobs WHERE conversation_id=? ORDER BY rowid DESC LIMIT 2""", (conversation_id,)).fetchall()
    if not rows:
        return None
    last = rows[0]
    if last["route"] in ("a1", "a1_a3"):
        return last["id"]
    if last["route"] == "chat" and last["status"] == "completed" and last["intent"] in ("sources", "result"):
        return last["lookup_id"]
    if last["intent"] in ("strategy_draft", "strategy_confirm"):
        if last["report_job_id"]:
            return last["report_job_id"]
        # Older Winter versions saved the conversion request as a generic draft.
        if (last["route"] == "strategy_draft" and conversion(last["question"]) and
                len(rows) == 2 and rows[1]["route"] in ("a1", "a1_a3")):
            return rows[1]["id"]
    return None


def _completed_report(db, conversation_id, job_id, language):
    t = wording(language)
    row = db.execute("""SELECT question, json_extract(result,'$.a1') AS artifact
        FROM jobs WHERE conversation_id=? AND id=? AND route IN ('a1','a1_a3')""",
        (conversation_id, job_id)).fetchone()
    if not row:
        raise ValueError(t("請在這段對話選擇要轉成策略的研報，或先請投資分析部完成研究。",
                           "Select the report to use in this conversation, or ask Investment Analysis to complete one."))
    if not row["artifact"]:
        raise ValueError(t("該研究尚無可用的研報。請在研報完成後再擬定策略。",
                           "This research has no finished report yet. Draft a strategy after the report is ready."))
    report = json.loads(row["artifact"])
    revision = report.get("revision_id") or ""
    if (report.get("type") != "report" or not re.fullmatch(r"[0-9a-f]{64}", revision)
            or report.get("id") != "A1-" + revision[:20]
            or report.get("status") in ("incomplete", "insufficient_evidence", "failed")):
        raise ValueError(t("這份研報尚無可引用的完整版本或投資判斷。請選擇其他研報。",
                           "This report has no usable published version or investment assessment. Select another report."))
    return report, row["question"]


def _market_day(cutoff):
    if len(cutoff) == 10:
        return date.fromisoformat(cutoff).isoformat()
    from .equity import _cutoff
    # The local custom engine uses US daily bars labelled by New York date.
    local = _cutoff(cutoff).astimezone(ZoneInfo("America/New_York"))
    day = local.date()
    if local.time() < time(16):
        day -= timedelta(days=1)
    return day.isoformat()


def _public(report, project, language):
    from .a1 import _digest
    t = wording(language)
    if report.get("source_mode") != "investment_research":
        if _digest({k: v for k, v in report.items() if k not in {"id", "revision_id"}}) != report["revision_id"]:
            raise ValueError(t("研報內容與草案引用的版本不一致，請重新選擇研報。",
                               "The source no longer matches the selected report revision. Select the report again."))
    else:
        report = project(report)
        if report.get("status") != "completed":
            raise ValueError(t("這份研報的公開內容或證據已無法讀取，請選擇可引用的研報。",
                               "This report or its sources are no longer readable. Select an available report."))
    if not report.get("summary"):
        raise ValueError(t("研報缺少可用的投資判斷。", "The report contains no investment assessment."))
    return report


def _instrument_symbol(instrument):
    from .equity import equity_candidates
    value = instrument.strip()
    if re.fullmatch(r"\^?[A-Z]{1,8}(?:[.=\-][A-Z]{1,4})?|\d{4,6}\.[A-Z]{1,3}", value):
        return value
    candidates = equity_candidates(value)
    return next(iter(candidates)) if len(candidates) == 1 else ""


def _ideas(report):
    ideas = []
    for item in report.get("recommendations", []):
        instrument = item.get("instrument") or ""
        direction = item.get("direction") or ""
        action = item.get("action") or ""
        compatible = (action in {"enter_probe", "enter", "wait"}
                      and not re.search(r"看[空跌淡]|做空|沽空|反向|\b(?:short(?![- ](?:term|run))|bearish|inverse)\b",
                                        direction, re.I))
        entry = item.get("entry_condition") or ""
        idea = {"instrument": instrument[:240], "symbol": _instrument_symbol(instrument) if instrument else "",
                "action": action, "direction": direction[:300], "long_compatible": compatible,
                "entry": entry, "exit": item.get("invalidation") or ""}
        sizing = [line.strip() for line in re.split(r"[。！？\n]|(?<=[.!?])\s+",
                 "\n".join([direction, entry, item.get("reason") or ""])) if _SIZING.search(line)]
        if sizing or action == "enter_probe":
            idea["size_instruction"] = " ".join(sizing)[:500] or action
        ideas.append(idea)
    return ideas


def bind(db, conversation_id, custom, explicit_id, is_conversion, language, project):
    """Pin the exact research job and revision before the worker can claim the draft."""
    parent = custom.get("previous_draft_id") or custom.get("draft_job_id")
    inherited_revision = None
    if parent:
        from .strategy_drafts import _DRAFT_ROW
        row = db.execute(f"""SELECT report_job_id, json_extract(routing,'$.report_revision_id') AS revision_id
            FROM jobs j WHERE conversation_id=? AND id=? AND {_DRAFT_ROW}""",
            (conversation_id, parent)).fetchone()
        if not row or not row["report_job_id"] or not row["revision_id"]:
            return None
        job_id, inherited_revision = row
    elif is_conversion:
        job_id = explicit_id or _nearby_report(db, conversation_id)
    else:
        return None
    report, _ = _completed_report(db, conversation_id, job_id, language)
    report = _public(report, project, language)
    t = wording(language)
    try:
        source_date = _market_day(str(report.get("as_of") or ""))
    except (ValueError, OverflowError):
        raise ValueError(t("來源研報缺少有效的資料截止日。請核對來源研報的日期並列明樣本起訖日期。",
                           "Check the source report’s cutoff and specify the sample’s start and end dates.")) from None
    if inherited_revision and inherited_revision != report["revision_id"]:
        raise ValueError(t("來源研報版本已改變。請從新版本重新擬定策略。",
                           "The source report revision changed. Start a new draft from the current version."))
    if custom.get("as_of") and custom["as_of"] < source_date:
        raise ValueError(t("回測資料截止日早於這份研報的資料日期。請選擇較早版本的研報。",
                           "The backtest cutoff predates this report. Select an earlier report version."))
    custom["as_of"] = custom.get("as_of") or source_date
    custom["report_revision_id"] = report["revision_id"]
    return job_id


def _comparison_context(db, job, report, language):
    """Join the exact public sources signed into the report to this job's saved news."""
    t = wording(language)
    row = db.execute("""SELECT json_extract(routing,'$.comparison_symbols'), json_extract(result,'$.news')
        FROM jobs WHERE conversation_id=? AND id=? AND route='a1'
        AND json_extract(routing,'$.intent')='disclosure_comparison'""",
        (job["conversation_id"], job["report_job_id"])).fetchone()
    symbols, news = (json.loads(row[0] or "[]"), json.loads(row[1] or "{}")) if row else ([], {})
    if (not isinstance(symbols, list) or len(symbols) != 2
            or not all(isinstance(s, str) and s and _instrument_symbol(s) == s for s in symbols)
            or symbols[0] == symbols[1]):
        raise ValueError(t("未能核實這次公告比較的兩家公司。", "The two companies for this disclosure comparison could not be verified."))
    fields = ("id", "symbol", "title", "date", "url", "excerpt")
    cited = set(report.get("evidence_ids") or ())
    originals = {s["id"]: s for s in news.get("evidence", []) if isinstance(s, dict) and isinstance(s.get("id"), str)}
    evidence, by_symbol = [], {s: [] for s in symbols}
    for item in report.get("evidence", []):
        if not isinstance(item, dict) or item.get("id") not in cited or item.get("symbol") not in by_symbol:
            continue
        saved = originals.get(item["id"])
        if not saved or any(saved.get(k) != item.get(k) for k in fields):
            raise ValueError(t("本輪公告來源或正文版本已改變，請重新比較後再擬定草案。",
                               "A disclosure or its text revision changed. Compare the sources again before drafting."))
        if all(isinstance(item.get(k), str) and item[k].strip() for k in fields):
            evidence.append({k: item[k] for k in fields})
            by_symbol[item["symbol"]].append(item["id"])
    def both_issuers(ids):
        return isinstance(ids, list) and all(any(eid in ids for eid in group) for group in by_symbol.values())
    ideas = []
    for recommendation in report.get("recommendations") or []:
        if isinstance(recommendation, dict) and both_issuers(recommendation.get("key_evidence")):
            idea, = _ideas({"recommendations": [recommendation]})
            if idea["symbol"] in by_symbol:
                ideas.append(idea)
    hypothesis = report.get("hypothesis") or {}
    source = {"job_id": job["report_job_id"], "report_id": report["id"], "revision_id": report["revision_id"],
              "as_of": report["as_of"], "title": report.get("title") or "", "thesis": report["summary"][:900],
              "symbol": ideas[0]["symbol"] if len(ideas) == 1 else "", "ideas": ideas, "evidence": evidence,
              "comparison_symbols": symbols, "evidence_by_symbol": by_symbol}
    if (isinstance(hypothesis, dict) and hypothesis.get("method") == "disclosure_event_study"
            and both_issuers(hypothesis.get("evidence_ids"))):
        source["hypothesis"] = {k: hypothesis[k].strip() for k in ("method", "symbol", "signal", "entry", "exit")
                                if isinstance(hypothesis.get(k), str)}
        source["hypothesis"]["evidence_ids"] = [e["id"] for e in evidence if e["id"] in hypothesis["evidence_ids"]]
    return source


def context(db, job, project):
    """Only read source content through the same public projection as the reader."""
    language = job["options"].get("output_language")
    report, question = _completed_report(db, job["conversation_id"], job["report_job_id"], language)
    t = wording(language)
    revision = job["routing"]["report_revision_id"]
    native = report.get("source_mode") == "investment_research"
    if report["revision_id"] != revision:
        raise ValueError(t("研報內容與草案引用的版本不一致，請重新選擇研報。",
                           "The source no longer matches the selected report revision. Select the report again."))
    report = _public(report, project, language)
    if report.get("source_mode") == "announcement_comparison":
        return _comparison_context(db, job, report, language)
    hypothesis = report.get("hypothesis") or {}
    symbol = report.get("symbol") or hypothesis.get("symbol") or ""
    ideas = _ideas(report) if native else []
    if ideas:
        symbol = ideas[0]["symbol"] if len(ideas) == 1 else ""
    elif not symbol and native:
        symbol = _instrument_symbol(question)
    cited = set(report.get("evidence_ids") or ())
    evidence = [{"id": item["id"][:128], "title": str(item.get("title") or "")[:200]}
                for item in (report.get("evidence") or []) if isinstance(item, dict)
                and isinstance(item.get("id"), str) and item["id"] in cited][:8]
    thesis = report["summary"].strip()[:900]
    conditions = [] if ideas else _PUBLIC_CONDITIONS.findall(report.get("markdown") or "")[:8]
    if conditions:
        thesis += "\n" + "\n".join(conditions)[:900]
    source = {"job_id": job["report_job_id"], "report_id": report["id"], "revision_id": revision,
              "as_of": report["as_of"], "symbol": symbol, "title": str(report.get("title") or question)[:240],
              "thesis": thesis, "evidence": evidence}
    if native:
        source["native_run_id"] = report["native_run_id"]
    if ideas:
        source["ideas"] = ideas
        if len(ideas) == 1 and ideas[0]["long_compatible"]:
            source["trade_conditions"] = {k: ideas[0][k] for k in ("entry", "exit")}
    if hypothesis.get("method") == "sector_relative_strength_v1":
        source["hypothesis"] = {k: hypothesis[k] for k in
            ("method", "symbol", "benchmark", "lookback_sessions", "description") if k in hypothesis}
    return source
