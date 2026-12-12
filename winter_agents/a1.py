"""A1 prepares a question-specific report from a versioned Earlywinter edition."""
from __future__ import annotations

from contextlib import closing
from datetime import date, datetime, time, timezone
import hashlib
import json
import math
from pathlib import Path
import re
import sqlite3
import sys

from runtime import storage_root
from .output_language import source_quote, wording

INSTALL = Path(__file__).resolve().parents[1]
ENGINE = INSTALL / "engine"
PRIVATE = storage_root() / "engine" / "memory_training" / "private"
WEEKLY_DB = PRIVATE / "weekly_market.sqlite3"

SECTORS = {
    "XLE": ("能源", "energy"), "XLF": ("金融", "financials"),
    "XLK": ("資訊科技", "科技板塊", "科技板块", "technology"),
    "XLI": ("工業", "工业", "industrials"), "XLV": ("醫療", "医疗", "healthcare"),
    "XLP": ("必需消費", "必需消费", "staples"), "XLY": ("非必需消費", "非必需消费", "discretionary"),
    "XLC": ("通訊", "通信", "communications"), "XLU": ("公用事業", "公用事业", "utilities"),
    "XLB": ("原材料", "materials"), "XLRE": ("房地產", "房地产", "real estate"),
}
TOPICS = ("通脹", "通胀", "油價", "估值", "利率", "盈利", "收益率", "美債", "信用", "利差",
          "黃金", "美元", "財報", "財政", "貨幣", "日圓", "原油", "現金流", "政策", "金價",
          "inflation", "rates", "oil", "earnings", "valuation", "credit", "美元")
PRICE_TERMS = ("價格", "价格", "價量", "相對強弱", "相对强弱", "動能", "动能", "momentum",
               "relative strength", "price", "相對表現", "相对表现")


def _read_db():
    if not WEEKLY_DB.is_file():
        raise ValueError("Winter 尚未匯入週報資料庫。")
    db = sqlite3.connect(WEEKLY_DB.as_uri() + "?mode=ro", uri=True)
    db.row_factory = sqlite3.Row
    return closing(db)


def list_editions(as_of=None):
    cutoff = date.fromisoformat(str(as_of)[:10]).isoformat() if as_of else "9999-12-31"
    saved_by = None
    if as_of:
        value = str(as_of)
        stamp = (datetime.combine(date.fromisoformat(cutoff), time.max, timezone.utc)
                 if len(value) == 10 else datetime.fromisoformat(value.replace("Z", "+00:00")))
        if stamp.tzinfo is None:
            raise ValueError("精確的研究截止時間必須包括時區。")
        saved_by = stamp.isoformat()
    with _read_db() as db:
        return [dict(row) for row in db.execute(
            "SELECT id,week_end,title,created_at FROM weekly_reports WHERE week_end<=? "
            "AND (? IS NULL OR julianday(created_at)<=julianday(?)) "
            "ORDER BY week_end DESC,created_at DESC,id DESC", (cutoff, saved_by, saved_by))]


def _report(identifier):
    with _read_db() as db:
        row = db.execute("SELECT id,created_at,body FROM weekly_reports WHERE id=?", (identifier,)).fetchone()
    if not row:
        raise ValueError("找不到指定版本的週報。")
    return dict(json.loads(row["body"]), id=row["id"], created_at=row["created_at"])


def _digest(obj):
    raw = json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))
    return hashlib.sha256(raw.encode()).hexdigest()


def _tokens(question):
    q = question.casefold()
    tickers = {symbol for symbol in SECTORS if re.search(r"(?<![a-z])" + symbol.lower() + r"(?![a-z])", q)}
    for symbol, aliases in SECTORS.items():
        if any(alias in q for alias in aliases) and not (
            symbol == "XLP" and any(term in q for term in SECTORS["XLY"])):
            tickers.add(symbol)
    terms = set(tickers)
    for symbol in tickers:
        terms.update(SECTORS[symbol])
    terms.update(term for term in TOPICS if term in q)
    terms.update(t for t in re.findall(r"(?<![A-Za-z])[A-Z][A-Z0-9.^-]{1,8}(?![A-Za-z])", question)
                 if t not in {"ETF", "AI", "A1", "A3", "A5", "USD"})
    return tickers, terms


def _open_terms(question):
    """Retrieve topics beyond the common financial aliases without using boilerplate as evidence."""
    generic = re.sub(
        r"幫我|帮我|麻煩|麻烦|請|请|根據|根据|使用|用|封存|最新|近期|最近|本週|本周|這週|这周|本期|"
        r"這份|这份|一份|寫|写|生成|提供|分析|介紹|介绍|研究|報告|报告|研報|研报|週報|周报|"
        r"市場|市场|重點|重点|投資|投资|機會|机会|方向|觀點|观点|總結|总结|建議|建议|"
        r"可回測|可回测|回測|回测|假設|假设|驗證|验证|如何|目前|一下|哪些|值得關注|值得关注|什麼|什么|有沒有|有没有|"
        r"給我|给我|給出|给出|能否|策略|新聞|新闻|摘要", " ", question.casefold())
    words = re.findall(r"[a-z]{3,}|[\u3400-\u9fff]{2,}", generic)
    stop = {"market", "weekly", "review", "latest", "write", "give", "summary", "report", "research",
            "investment", "this", "week", "and", "the", "analyze", "analysis", "please", "ideas",
            "backtest", "test", "then", "strategy", "with", "from", "what", "提出", "以及"}
    return {w.strip("的跟與和有") for w in words if w not in stop and len(w.strip("的跟與和有")) > 1}


def _sources(evidence, ids):
    index = {e["id"]: e for e in evidence}
    selected = list(dict.fromkeys(ids))
    for eid in selected:
        for child in index.get(eid, {}).get("evidence_ids", []):
            if child not in selected:
                selected.append(child)
    result = []
    for eid in selected:
        item = index.get(eid)
        if item:
            result.append({
                "id": eid, "title": item.get("title") or item.get("label") or eid,
                "url": item.get("url") or item.get("source_url") or "",
                "date": item.get("published_at") or item.get("end_date") or "",
                "captured_at": item.get("captured_at") or "",
                "sha256": _digest(item),
            })
    return result


def _sections(report):
    editorial = report.get("weekly_editorial") or {}
    if editorial.get("sections"):
        return editorial["sections"]
    return [dict(heading=t["title"], analysis=t.get("judgment", ""), alternative=t.get("alternative", ""),
                 review_condition=t.get("next_check", ""), evidence_ids=t.get("evidence_ids", []))
            for t in report.get("themes", [])]


def price_rule(symbol, output_language="zh-Hant"):
    t = wording(output_language)
    return {
        "method": "sector_relative_strength_v1", "symbol": symbol, "benchmark": "SPY",
        "lookback_sessions": 10,
        "description": t(f"每個完整交易週最後一個交易日收市，比較 {symbol} 與 SPY 的十個交易日價格回報。"
                       f"{symbol} 較強則下一交易日開市持有 {symbol}，否則持有現金；下週重新判斷。",
                         f"At the final close of each complete trading week, compare the ten-session price returns of {symbol} and SPY. "
                         f"Hold {symbol} from the next session’s open if it outperforms SPY. Otherwise hold cash until the next weekly decision."),
    }


def _price_hypothesis(symbol, report, output_language="zh-Hant"):
    t = wording(output_language)
    needed = ["W-" + symbol, "W-SPY"]
    if not all(eid in {e["id"] for e in report["evidence"]} for eid in needed):
        return None
    return dict(price_rule(symbol, output_language), evidence_ids=needed,
                scope=t("A1 就週報的相對價格觀察另立此規則，驗證價格訊號；盈利修訂、估值及公告因果需另取資料。", "A1 defined this rule to test relative prices observed in the weekly report. Earnings revisions, valuation and the effect of announcements require separate evidence."))


def _paid_report(task, report, question, progress):
    options = task["options"]
    language = options.get("output_language", "zh-Hant")
    t = wording(language)
    cap = options.get("max_usd")
    if (options.get("allow_paid") is not True or type(cap) not in (float, int)
            or not math.isfinite(cap) or not 0.05 <= cap <= 3):
        raise ValueError(t("完整研報需要明確啟用本次付費，預算為 0.05 至 3.00 美元。", "Enable paid research for this request and set a budget between US$0.05 and US$3.00."))
    if not options.get("report_id") or not task.get("job_id") or not (0 < len(question) <= 320):
        raise ValueError(t("請指定一個已保存的週報版本、任務及 1 至 320 字的研究問題。", "Select a saved weekly report and a job, and enter a question of 1 to 320 characters."))
    if str(ENGINE / "src") not in sys.path:
        sys.path.insert(0, str(ENGINE / "src"))
    from early_winter.weekly_workflow import generate_researched_week
    from early_winter.workbench.providers import provider_environment_key

    # A committed reservation precedes any model call. A job whose outcome is
    # unknown can be inspected, but restarting its worker cannot resubmit it.
    path = Path(task["data_root"]) / "winter_a1_writing.sqlite3"
    job_id = task["job_id"]
    identity = [task.get("conversation_id"), report["id"], question, float(cap)]
    if language == "en":
        identity.append(language)
    fingerprint = _digest(identity)
    with closing(sqlite3.connect(path, timeout=15)) as db:
        db.execute("CREATE TABLE IF NOT EXISTS writing_jobs "
                   "(job_id TEXT PRIMARY KEY, fingerprint TEXT NOT NULL, state TEXT NOT NULL, edition_id TEXT, ledger TEXT)")
        with db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT fingerprint,state,edition_id,ledger FROM writing_jobs WHERE job_id=?", (job_id,)).fetchone()
            if row:
                if row[0] != fingerprint:
                    raise ValueError(t("同一個撰稿任務不可更換資料版本、問題或預算。", "The source edition, language, question and budget must match the original writing job."))
                if row[1] == "completed":
                    return _report(row[2]), json.loads(row[3])
                raise ValueError(t("此任務已預留過一次模型請求，結果尚待核對；保留原有紀錄並停止重送。", "A model request has already been reserved for this job. Review the existing record before submitting another request."))
            key = task.get("research_api_key") or provider_environment_key("openai")
            if not key:
                raise ValueError(t("A1 需要工作台伺服器已設定的 OpenAI 連線。", "A1 requires an OpenAI connection configured in the workbench."))
            db.execute("INSERT INTO writing_jobs(job_id,fingerprint,state) VALUES (?,?,'reserved')", (job_id, fingerprint))
        progress(t("A1 已預留單次撰稿請求，正在根據指定週報版本核對來源並撰寫", "A1 reserved one request to verify sources and draft the selected weekly report."))
        try:
            edition, ledger = generate_researched_week(
                report["week_end"], api_key=key, focus=question, max_usd=float(cap), db_path=WEEKLY_DB,
                allow_network=False, report=report, archived_only=True, output_language=language)
            costs = {"max_usd": float(cap), **{k: ledger[k] for k in
                     ("requests", "estimated_upper_usd", "unknown_requests", "input_tokens", "output_tokens") if k in ledger}}
            with db:
                db.execute("UPDATE writing_jobs SET state='completed',edition_id=?,ledger=? WHERE job_id=?",
                           (edition["id"], json.dumps(costs, allow_nan=False), job_id))
            return edition, costs
        except Exception as exc:
            with db:
                db.execute("UPDATE writing_jobs SET state='needs_review' WHERE job_id=?", (job_id,))
            raise ValueError(t(f"A1 完整研報未完成（{type(exc).__name__}）。已保留任務，請核對撰稿紀錄。",
                               f"A1 could not finish the report ({type(exc).__name__}). The job was retained for review.")) from None


def _nonstandard_rule(question):
    words = ("rsi", "macd", "ema", "bollinger", "均線", "均线", "交叉", "公告", "財報事件",
             "财报事件", "盈利因子", "估值因子", "做空", "槓桿", "杠杆", "期權", "期权",
             "止損", "止损", "止盈", "財報公布", "财报公布", "golden cross", "breakout")
    q = question.casefold()
    if any(word in q for word in words):
        return True
    windows = re.findall(r"([0-9]+|[一二三四五六七八九十百]+)\s*(?:個?交易日|个?交易日|日動能|日动能|天動能|天动能|[- ]?day)", q)
    return any(w not in ("10", "十") for w in windows)


def run_report(task, progress):
    options = task.get("options") or {}
    language = options.get("output_language", "zh-Hant")
    t = wording(language)
    question = str(task.get("question") or "").strip()
    cutoff = task.get("as_of") or date.today().isoformat()
    if options.get("research_provider") == "local_qwen":
        if options.get("research_mode") == "weekly_research":
            raise ValueError(t("所選封存週報的付費改寫需要使用 OpenAI。", "Paid redrafting of a weekly edition requires OpenAI."))
        options = dict(options, allow_paid=False, max_usd=0.0)
        options.setdefault("research_mode", "archive" if options.get("report_id") or options.get("week_end") else "investment_research")
        task = {k: v for k, v in task.items() if k not in ("research_api_key", "strategy_api_key")}
        task["options"] = options
    daily = task.get("news_handoff") or {}
    if daily.get("origin") == "daily_news" and (options.get("research_mode") == "archive" or daily.get("local_scope_gap")):
        from .daily_news_retrieval import local_brief
        return local_brief(daily, question, language)
    if options.get("research_mode") == "investment_research":
        from .native_research import run_native_research
        return run_native_research(task, progress)
    from .equity import company_report, equity_candidates, equity_subject, is_investment_question, short_subject
    pinned_week = (options.get("report_id") or options.get("week_end") or
                   options.get("research_mode", "archive") != "archive" or
                   re.search(r"週報|周报|封存|weekly\s+report", question, re.I))
    if not pinned_week:
        from .market_research import is_market_outlook, is_stock_discovery, run_market_research
        candidates = equity_candidates(question)
        if not candidates and is_stock_discovery(question):
            from .stock_watchlist import local_stock_report
            return local_stock_report(question, cutoff, language)
        if not candidates and is_market_outlook(question):
            return run_market_research(task, progress)
        symbol = next(iter(candidates)) if len(candidates) == 1 else None
        if not candidates and task.get("prior_research_question"):
            symbol = equity_subject(task["prior_research_question"])
        sectors, _ = _tokens(question)
        if (candidates or symbol or (not sectors and (is_investment_question(question) or
                (task.get("invited_role") == "a1" and short_subject(question))))):
            for library in (ENGINE, ENGINE / "src", ENGINE / "vendor/ndxbots/src"):
                if str(library) not in sys.path:
                    sys.path.insert(0, str(library))
            return company_report(question, symbol, cutoff, progress, output_language=language,
                                  news_handoff=task.get("news_handoff"))
    progress(t("A1 正在讀取封存週報版本及原始證據", "A1 is reading the archived weekly report and its original evidence."))
    requested_week = options.get("week_end")
    if not requested_week and not options.get("report_id"):
        mention = re.search(r"(?<![\d-])(20\d\d-\d\d-\d\d)(?![\d-])", question)
        requested_week = mention.group(1) if mention else None
    may_collect = (
        options.get("autonomous_research") and options.get("collect_weekly_baseline") is True
        and requested_week and not options.get("report_id")
        and str(cutoff)[:10] >= datetime.now(timezone.utc).date().isoformat()
    )
    editions = list_editions(cutoff) if WEEKLY_DB.is_file() or not may_collect else []
    selected = next((e for e in editions
                     if (not options.get("report_id") or e["id"] == options["report_id"])
                     and (not requested_week or e["week_end"] == requested_week)), None)
    if selected:
        report = _report(selected["id"])
    elif may_collect:
        from early_winter.weekly_workflow import generate_week
        progress(t("正在整理所選週的行情與有日期的公開資料。", "Collecting the selected week's market data and dated public releases."))
        report = generate_week(requested_week, db_path=WEEKLY_DB, news_db=storage_root() / "engine/modules/news/data/news.sqlite3",
                               output_language=language)
    else:
        raise ValueError(t("此截止時間前沒有已保存且符合條件的週報版本。可使用較後的研究截止時間，再選擇所需的歷史週報。", "No matching archived weekly edition was available by this cutoff. Select a later research cutoff or a different report."))
    mode = options.get("research_mode", "archive")
    source_id = report["id"]
    writing_costs = None
    study = None
    if mode == "weekly_research":
        if options.get("autonomous_research") and not options.get("report_id"):
            task = dict(task, options=dict(options, report_id=report["id"]))
        edition, writing_costs = _paid_report(task, report, question, progress)
        study = next((s for s in edition.get("studies", []) if s.get("question") == question and s.get("output_language", edition.get("output_language", "zh-Hant")) == language), None)
        if not study or not study.get("sections"):
            raise ValueError(t("撰稿版本已保存，但缺少本次研究問題的正文。", "The edition was saved but does not contain the requested study in the selected language."))
        # A newly saved edition can also contain unrelated historical studies.
        # Publish only this study, anchored to the exact input edition's evidence.
        report = dict(report, id=edition["id"], created_at=edition["created_at"], title=study["title"],
                      weekly_editorial=study, opportunities=study.get("opportunities", []))
    elif mode != "archive":
        raise ValueError(t("研究模式需為封存分析或完整研報。", "Select archived analysis or full report writing."))
    sectors, terms = _tokens(question)
    opportunity = next((o for o in report.get("opportunities", []) if o.get("symbol") in SECTORS
                        and (not sectors or o["symbol"] in sectors)), None)
    sections = _sections(report)
    if not terms:
        terms.update(_open_terms(question))
    ranked = []
    for section in sections:
        heading = section.get("heading", "").casefold()
        body = (section.get("analysis", "") + " " + " ".join(section.get("evidence_ids", []))).casefold()
        score = sum(3 * (t.casefold() in heading) + (t.casefold() in body) for t in terms)
        if score or not terms:
            ranked.append((score, section))
    ranked.sort(key=lambda pair: -pair[0])
    chosen = sections if study else [s for _, s in ranked[:3]]
    ids = [eid for section in chosen for eid in section.get("evidence_ids", [])]
    fragments = []
    original_language = (study or report.get("weekly_editorial") or {}).get("output_language", report.get("output_language", "zh-Hant"))
    quoted_archive = not study and language != original_language
    for section in chosen:
        block = [f"### {section['heading']}", section["analysis"]]
        if study and section.get("alternative"):
            block.append(t("另一種解釋：", "Alternative explanation: ") + section["alternative"])
        if section.get("review_condition"):
            block.append(t("覆核條件：", "Review condition: ") + section["review_condition"])
        if section.get("evidence_ids"):
            block.append(t("來源代號：", "Source IDs: ") + t("、", ", ").join(section["evidence_ids"]))
        passage = "\n\n".join(block)
        fragments.append(source_quote(passage) if quoted_archive else passage)
    relevant_opportunity = opportunity and (not terms or opportunity["symbol"] in sectors)
    if relevant_opportunity:
        passage = "\n\n".join(x for x in (f"### {opportunity['title']}", opportunity.get("thesis"),
                         opportunity.get("pricing"), opportunity.get("invalidation")) if x)
        fragments.append(source_quote(passage) if quoted_archive else passage)
        ids.extend(opportunity.get("evidence_ids", []))
    symbol = next(iter(sectors)) if len(sectors) == 1 else None
    if not sectors and not terms and opportunity:
        symbol = opportunity["symbol"]
    price_requested = any(term in question.casefold() for term in PRICE_TERMS)
    hypothesis = _price_hypothesis(symbol, report, language) if symbol and not _nonstandard_rule(question) and (
        price_requested or relevant_opportunity) else None
    if hypothesis:
        observations = {e["id"]: e for e in report["evidence"]}
        market_rows = [observations[eid] for eid in hypothesis["evidence_ids"]]
        facts = [t(f"{e['symbol']} 於 {e['start_date']} 至 {e['end_date']} 的價格回報為 {e['change']:+.2f}%。",
                   f"{e['symbol']} returned {e['change']:+.2f}% from {e['start_date']} to {e['end_date']}.")
                 for e in market_rows if e.get("change_unit") == "%"]
        fragments.append(t("### 可交給 A3 驗證的價格假設\n\n", "### Price hypothesis for A3 to test\n\n") + " ".join(facts) + "\n\n" +
                         hypothesis["description"] + "\n\n" + hypothesis["scope"])
        ids.extend(hypothesis["evidence_ids"])
    if not fragments:
        fragments = [t("此封存版本缺少足以回答指定標的或主題的證據。可改選週報，或在研究工作台補查。", "This archived edition does not contain enough evidence about the requested subject. Select another edition or investigate in the research workbench.")]
    summary = chosen[0]["analysis"].split("\n")[0] if chosen else fragments[0]
    if quoted_archive and (chosen or relevant_opportunity):
        summary = t(f"以下摘錄自截至 {report['week_end']} 的封存週報，保留原文。", f"The following excerpts come from the weekly report for {report['week_end']} and are quoted in their original language.")
        facts = []
        for item in report["evidence"]:
            if item["id"] not in ids or not item.get("symbol") or not isinstance(item.get("change"), (int, float)):
                continue
            unit = item.get("change_unit")
            if unit not in ("%", "基點", "bps"):
                continue
            end = item.get("end_date") or report["week_end"]
            period = f"{item['start_date']} – {end}" if item.get("start_date") else end
            unit = "%" if unit == "%" else t(" 基點", " bps")
            facts.append(f"- {item['symbol']} ({period}): {item['change']:+.2f}{unit} [{item['id']}]")
        first = [summary]
        if facts:
            first.append(t("### 封存市場數據", "### Market evidence from the archive") + "\n\n" + "\n".join(facts))
        first.append(t("### 原文摘錄", "### Original excerpts"))
        fragments.insert(0, "\n\n".join(first))
    evidence = _sources(report["evidence"], ids)
    result = {
        "type": "report", "title": (t(f"封存週報 · {report['week_end']}", f"Archived weekly report · {report['week_end']}") if quoted_archive else report["title"]), "summary": summary, "question": question, "source_report_id": report["id"],
        "as_of": report["week_end"], "source_created_at": report["created_at"],
        "evidence": evidence, "evidence_ids": [e["id"] for e in evidence], "hypothesis": hypothesis,
        "source_mode": mode, "input_report_id": source_id,
        "markdown": "\n\n".join(fragments) + t(f"\n\n週報版本 `{report['id']}` · 市場資料截至 {report['week_end']}。 行情為事後取得的歷史序列。",
                    f"\n\nWeekly edition `{report['id']}`. Market data through {report['week_end']}. Historical prices were retrieved retrospectively."),
    }
    if language == "en":
        result["output_language"] = language
    if writing_costs is not None:
        result["costs"] = writing_costs
    if not result["evidence"]:
        result["status"] = "insufficient_evidence"
    result["revision_id"] = _digest(result)
    result["id"] = "A1-" + result["revision_id"][:20]
    progress(t("A1 已固定研報內容、版本、引文及可驗證條件", "A1 saved the report version, sources and testable conditions."))
    return result
