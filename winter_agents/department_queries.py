"""Deterministic assistant lookups against the news journal and saved department records."""
import re

from .announcement_comparison import (
    announcement_comparison, announcement_draft_intent, announcement_symbols, announcement_urls,
)
from .output_language import wording


_NEWS = re.compile(r"新聞|新闻|公告|報道|报道|事件|news|press release|announcement|article|headline", re.I)
_ORIGIN = re.compile(r"原文|來源|来源|最[早初]|誰[發发]布|谁[發发]布|出處|出处|時間線|时间线|連結|链接|source|original|published|publisher|timeline|link", re.I)
_FIND = re.compile(r"^(?:請|请|幫我|帮我|給我|给我|please\s+)?\s*(?:查[找看]?|搜[尋寻索]?|找|列出|顯示|显示|收集|find|list|show|search|latest|最新|最近)", re.I)
_INTERPRET = re.compile(r"分析|研判|解[釋释]|影[響响]|看法|展望|值得|怎[樣样麼么麽]看|outlook|analy[sz]|impact|implica|affect|backtest|回[測测]", re.I)
_METRIC = re.compile(r"最大回撤|最大跌幅|[淨净]?回[報报]|[報报]酬|收益率|成交[數数]|drawdown|return|fills?", re.I)
_PAST = re.compile(r"上[一次輪轮]|剛才|刚才|最新|先前|歷次|历次|最近|已[有存]|那[次個个版]|這[次個个版]|这[次個个版]|previous|latest|last|saved|that backtest|job-[a-f0-9]+", re.I)
_RISK = re.compile(r"風控|风控|被拒|未[獲获]批|策略.{0,10}(?:獲批|获批|審批|审批)|risk review|risk decision|risk limit|rejected|approved version", re.I)
_EXECUTION = re.compile(r"模[擬拟](?:交易|執行|执行|帳戶|账户)|執行部|执行部|futu|paper trading|simulation|execution agent", re.I)
_STATUS = re.compile(r"上[一次輪轮]|剛才|刚才|查|看|狀態|状态|紀錄|记录|記錄|紀錄|結果|结果|決定|决定|哪|甚麼|什么|為[什甚]麼|為何|为何|原因|是否|目前|現在|现在|啟用中|運行中|运行中|清單|有哪些|status|record|reason|why|which|show|list|active|last|latest", re.I)
_SYMBOL = re.compile(r"(?<![A-Za-z0-9])([A-Z]{1,6}(?:[.-][A-Z]{1,2})?)(?![A-Za-z0-9])")
_NON_SYMBOLS = {"ETF", "SPY", "FUTU", "US", "A", "I", "HK", "USD", "RAG"}
_NEWS_EVENT = re.compile(r"\bevt_[a-f0-9]{32}\b", re.I)
_NEWS_ANALYSIS = re.compile(r"這[則条條篇宗件個个]|这[则条篇宗件个]|剛才|刚才|上述|它|其影[響响]|對.{0,8}有[何甚什]|對.{0,8}影[響响]|\b(?:it|this|that|those|these|its|their)\b", re.I)
_DIRECT_NEWS_REF = re.compile(r"這[則条條篇宗件]|这[则条篇宗件]|剛才.{0,6}新[聞闻]|\b(?:this|that) (?:news|article|announcement|event)\b", re.I)
_ORG = re.compile(r"(?:公司|你(?:們|们)?|Winter|目前|有)?.{0,9}(?:[哪那]些|幾[個个]|几个|有[什甚][麼么麽]).{0,5}部[門门]|部[門门].{0,8}(?:分工|架[構构]|配置)|which departments|list (?:your |the )?departments", re.I)


def asks_about_departments(question):
    return bool(_ORG.search(question) and not _INTERPRET.search(question))


def handoff_department(question):
    if re.search(r"^(?:查|查看|顯示|显示|為何|為甚麼|為什麼|上[一次輪轮]|剛才|刚才|what|why|which|show|list)", question, re.I):
        return None
    if re.search(r"(?:請|请|交給|交给|提交|送交|送|安排|讓|让).{0,24}(?:風控|风控)|(?:風控|风控).{0,12}(?:審查|审查|審批|审批)|提交審批|送審|送审|send.{0,30}risk|submit.{0,30}review", question, re.I):
        return "risk"
    if re.search(r"(?:請|请|交給|交给|送交|安排|讓|让).{0,30}(?:模[擬拟]交易|[執执]行部)|(?:send|hand off|submit).{0,60}(?:simulation|execution|paper trading)", question, re.I):
        return "execution"
    return None


def handoff(workflow, question, department, language):
    t = wording(language)
    risk = department == "risk"
    eligible = "selected" if risk else "approved"
    rows = [v for v in workflow.snapshot()["versions"] if v["state"] == eligible]
    ids = {s.casefold() for s in re.findall(r"[A-Za-z0-9_.-]+-v\d+\b", question, re.I)}
    symbols = requested_symbols(question)
    if ids:
        rows = [v for v in rows if v["id"].casefold() in ids]
    elif symbols:
        rows = [v for v in rows if v["symbol"] in symbols]
    if risk:
        title = t("風控經理收到交接", "Risk Manager received the handoff")
        info = t("所列候選版本仍待審，這次查詢不會批准策略。兩個固定 ETF 策略的長期風控複核可在風控部查看。", "The listed candidates remain pending. This lookup does not approve a strategy. Risk Control lists the long-history reviews for the two fixed ETF strategies.")
        missing = t("目前沒有符合的待審版本。兩個固定 ETF 策略的長期風控複核可在風控部查看。", "No matching candidate is pending. Risk Control lists the long-history reviews for the two fixed ETF strategies.")
    else:
        title = t("執行經理接手模擬交易交接", "Execution Manager received a simulation handoff")
        info = t("請在策略執行核對獲批版本及其模擬執行授權。", "Open Strategy execution to check the approved version and its simulation authorization.")
        missing = t("尚無符合的獲批版本。請先完成候選版本的風控審查。", "No matching approved version. Complete its risk review first.")
    summary = f"{title}。{info if rows else missing}" if language != "en" else f"{title}. {info if rows else missing}"
    items = [{"id": v["id"], "symbol": v["symbol"], "state": v["state"], "target_pct": v["target_pct"]} for v in rows]
    lines = [f"- {v['id']} · {t('目標倉位','target allocation')} {v['target_pct']:g}%" for v in items]
    return {"type": "department_handoff", "department": department, "title": title, "summary": summary,
            "workspace": "策略審批" if risk else "策略執行", "versions": items,
            "markdown": "\n\n".join([summary, *lines])}


def record_intent(question):
    if _RISK.search(question) and _STATUS.search(question):
        return "risk_status"
    if _EXECUTION.search(question) and _STATUS.search(question):
        return "execution_status"
    if _METRIC.search(question) and _PAST.search(question) and re.search(r"回[測测]|策略|backtest|strategy|job-[a-f0-9]+", question, re.I):
        return "backtest_metrics"
    return None


def is_news_lookup(question):
    if _INTERPRET.search(question):
        return False
    if _NEWS_EVENT.search(question):
        return True
    return bool(_NEWS.search(question) and (_ORIGIN.search(question) or _FIND.search(question)
                or re.fullmatch(r"(?:latest )?(?:news|headlines)|(?:最新)?新[聞闻][？?。]?", question, re.I)))


def research_uses_news(question, options):
    from .equity import equity_subject
    from early_winter.stock_discovery import is_stock_discovery
    from .analyst_acceptance import ACCEPTANCE_REQUEST
    if options.get("report_id") or options.get("week_end") or re.search(r"週報|周报|封存|weekly\s+report", question, re.I):
        return False
    if options.get("research_mode") == "investment_research":
        return question != ACCEPTANCE_REQUEST
    from .daily_news_retrieval import scoped_question
    return bool(options.get("research_mode") == "archive" and (
        is_stock_discovery(question) or scoped_question(question) or (_NEWS.search(question) and equity_subject(question))))


def follows_news(question):
    return bool(_NEWS_ANALYSIS.search(question) and _INTERPRET.search(question))


def refers_to_news(question, news):
    from .equity import equity_candidates
    if _DIRECT_NEWS_REF.search(question):
        return True
    subjects = equity_candidates(question) | set(requested_symbols(question))
    packet_symbols = {row.get("symbol") for row in news.get("evidence", [])}
    packet_symbols.update(requested_symbols(news.get("query", "")))
    return not subjects or subjects.issubset(packet_symbols)


def requested_symbols(text):
    return [symbol for symbol in _SYMBOL.findall(text) if symbol not in _NON_SYMBOLS]


def news_sources(journal, question, options, cutoff, previous=None, workbench_sources=None):
    from .equity import _cutoff
    t = wording(options.get("output_language"))
    deadline = _cutoff(cutoff)
    title = t("新聞來源與發布時間", "News sources and publication times")
    query = options.get("news_query")
    if query is not None and (not isinstance(query, str) or len(query) > 300):
        raise ValueError(t("新聞關鍵字最多 300 字。", "News searches accept up to 300 characters."))
    event_id = _NEWS_EVENT.search(question)
    event_id = event_id.group() if event_id else None
    if query is None:
        matches = re.findall(r"[「『“\"]([^」』”\"\n]{2,200})[」』”\"]", question)
        symbols = requested_symbols(question)
        if matches or symbols:
            query = (matches or symbols)[0]
        else:
            # Strip common request wording but retain the user's topic in both languages.
            query = re.sub(r"(?:請問|请问|幫我|帮我|給我|给我|請|请|查找|查詢|查询|查看|搜尋|搜索|列出|顯示|显示|找出|找|這[篇則条條宗件]|这[篇则条宗件]|所有|最新|最近|已收錄|已收录|關於|关于|新聞|新闻|報道|报道|公告|事件|的?原始|的?原文|的?來源|的?来源|發布時間|发布时间|在哪[裏裡里]|是誰|是谁|最初|[連鏈链]結|链接|[時时][間间][線线]|\b(?:please|find|search|show|give|me|list|the|today.s|latest|news|for|of|on|about|where|is|are|original|sources?|announcements?|articles?|timeline|links?|this|that|release)\b)", " ", question, flags=re.I)
            query = " ".join(query.strip(" 。!?！？的？").split())
            if _DIRECT_NEWS_REF.search(question) and not event_id:
                ids = list(dict.fromkeys(row["event_id"] for row in (previous or {}).get("evidence", [])))
                if len(ids) != 1:
                    clarification = t("請提供該則新聞的標題或公司代號，讓新聞收集經理查閱對應的原始來源。",
                                      "Provide the headline or ticker so the News Collection Manager can locate the source.")
                    return {"type": "news_sources", "title": title, "summary": clarification, "markdown": clarification,
                            "query": "", "evidence": [], "evidence_ids": []}
                if not ids[0].startswith("evt_"):
                    return previous
                event_id = ids[0]
    events = []
    if journal is not None:
        if event_id:
            event = journal.get(event_id)
            events = [event] if event else []
        else:
            events = journal.events(query or "", limit=80)
    evidence = []
    for event in events:
        if options.get("research_mode") == "archive" and _cutoff(event["updated_at"]) > deadline:
            continue
        sources = sorted(event["sources"], key=lambda source: source["published_at"])
        eligible = [s for s in sources if _cutoff(s["published_at"]) <= deadline]
        for s in eligible:
            evidence.append({"id": s["evidence_id"], "event_id": event["id"], "title": s["source_title"] or s["title"],
                             "symbol": s["ticker"], "publisher": s["publisher"], "date": s["published_at"],
                             "url": s["origin_url"] or s["url"], "kind": s["kind"]})
        if len({row["event_id"] for row in evidence}) >= 8:
            break
    if workbench_sources and not event_id:
        seen = {r["url"] for r in evidence}
        for article in workbench_sources.search(query or "", cutoff, historical=options.get("research_mode") == "archive"):
            if article.get("origin") == "official_pdf":
                original = article["url"].rsplit("#page=", 1)[0]
                existing = next((r for r in evidence if r["url"] == original
                                 and _cutoff(r["date"]) == _cutoff(article["date"])), None)
                if existing:
                    existing.update(url=article["url"], doc_id=article["doc_id"], page=article["page"])
                    seen.add(article["url"])
                    continue
            if article["url"] not in seen:
                seen.add(article["url"])
                evidence.append(article)
        evidence.sort(key=lambda row: row["date"][:10], reverse=True)
        evidence = evidence[:24]
    return _news_artifact(title, query or "", evidence, t)


def _news_artifact(title, query, evidence, t):
    count = len({row["event_id"] for row in evidence})
    summary = t(f"本機紀錄找到 {count} 宗相符項目，共 {len(evidence)} 份來源。", f"Local records matched {count} items and {len(evidence)} sources.")
    if not evidence:
        summary += t(" 可到新聞收集部收集或加入來源，再以公司代號或標題關鍵字查詢。", " Collect or add sources in the news department, then search by ticker or headline keyword.")
    labels = {"primary": t("原始發布", "Primary source"), "report": t("報道", "Report"), "repost": t("轉載", "Repost"),
              "archive": t("研究檔案保存的原文連結", "Original link from the research archive")}
    lines = [f"- {r['date']} · {r['publisher']} · {labels[r['kind']]} · [{r['title']}]({r['url']})" for r in evidence]
    return {"type": "news_sources", "title": title, "summary": summary, "markdown": "\n\n".join((summary, "\n".join(lines))).strip(),
            "query": query or "", "evidence": evidence, "evidence_ids": [r["id"] for r in evidence]}


def research_news(journal, question, options, cutoff, workbench_sources):
    """Retrieve local source leads for the analyst, retaining coverage of comparison subjects."""
    from itertools import zip_longest
    from early_winter_news.analyzer import ENTITY_TO_TICKER
    from .a1 import _tokens
    from .equity import equity_candidates
    from .market_research import is_market_outlook, is_stock_discovery

    if options.get("news_query") is not None or _NEWS_EVENT.search(question):
        item = news_sources(journal, question, options, cutoff, workbench_sources=workbench_sources)
        return dict(item, queries=[item["query"]], as_of=cutoff)
    if articles_path := getattr(workbench_sources, "articles_path", None):
        from .daily_news_retrieval import daily_packet
        packet = daily_packet(question, cutoff, options.get("output_language", "zh-Hant"), articles_path)
        if packet is not None:
            return packet
    quoted = re.findall(r'[「『“"]([^」』”"\n]{2,200})[」』”"]', question)
    symbols = sorted(equity_candidates(question))
    if not quoted and not symbols and is_stock_discovery(question):
        from .stock_watchlist import discover
        language = options.get("output_language", "zh-Hant")
        candidates = discover(question, cutoff, language)
        leads = []
        for candidate in candidates:
            source = candidate["sources"][0]
            leads.append(dict(source, kind="primary", event_id=source["id"]))
        t = wording(language)
        queries = [r["symbol"] for r in candidates]
        title = t("個股篩選採用的公司公告", "Issuer disclosures for equity screening")
        packet = _news_artifact(title, " / ".join(queries), leads, t)
        return dict(packet, queries=queries, as_of=cutoff)
    _, terms = _tokens(question)
    if symbols:
        terms = [name for name, symbol in ENTITY_TO_TICKER.items() if symbol in symbols]
    queries = list(dict.fromkeys([*quoted, *symbols, *sorted(terms)]))[:12]
    if not queries:
        # A broad market consultation can use the latest locally collected news.
        # For a specific unfamiliar topic keep the reader's wording as the filter.
        queries = [""] if is_market_outlook(question) else [question[:300]]
    groups = [news_sources(journal, question, dict(options, news_query=query), cutoff,
                           workbench_sources=workbench_sources)["evidence"] for query in queries]
    seen, evidence = set(), []
    for batch in zip_longest(*groups):
        for row in batch:
            if row and row["url"] not in seen:
                seen.add(row["url"])
                evidence.append(row)
    t = wording(options.get("output_language"))
    artifact = _news_artifact(t("新聞收集經理交給投資分析部的來源", "Source leads for the Investment Analysis Manager"),
                              " / ".join(queries), evidence[:12], t)
    return dict(artifact, queries=queries, as_of=cutoff)


def news_context(artifact):
    return "\n".join(f"{r['title']} [{r['publisher']}, {r['date']}] {r['url']}" for r in artifact.get("evidence", [])[:5])[:1180]


def research_handoff(news, job_id, cutoff, disclosure=False):
    base = ("id", "title", "publisher", "date", "url", "kind")
    disclosure_fields = ("symbol", "excerpt", "excerpt_kind")
    daily_fields = ("origin", "event_id", "available_at", "processed_at", "event_type", "period", "facts", "source_sha256")
    sources = []
    for row in news["evidence"][:12]:
        fields = base
        if row.get("origin") == "daily_news":
            fields += disclosure_fields + daily_fields
        elif disclosure:
            fields += disclosure_fields
        sources.append({k: row[k] for k in fields if k in row})
    packet = {"job_id": job_id, "as_of": cutoff, "sources": sources,
              "queries": news.get("queries", [news["query"]])}
    if news.get("origin") == "daily_news":
        packet.update(origin="daily_news", coverage=news["summary"], local_scope_gap=bool(news.get("local_scope_gap")))
    if exposure := news.get("portfolio_exposure"):
        packet["portfolio_exposure"] = {k: exposure[k] for k in ("status", "affected_weight_pct", "weights_as_of") if k in exposure}
    return packet


def workflow_status(workflow, question, intent, language):
    t = wording(language)
    saved = workflow.snapshot()
    execution = intent == "execution_status"
    if execution:
        rows = saved["executors"]
        if re.search(r"成交|委[託托]|訂單|订单|執行紀錄|执行记录|fills?|orders?|execution history", question, re.I):
            rows = saved.get("paper_cycles", [])
    else:
        rows = sorted((v for v in saved["versions"] if v.get("review")), reverse=True,
                      key=lambda v: v["review"].get("reviewed_at", ""))
        if re.search(r"拒|未[獲获]批|rejected|denied", question, re.I):
            rows = [v for v in rows if v["review"]["decision"] == "rejected"]
    version_ids = re.findall(r"[A-Za-z0-9_.-]+-v\d+\b", question, re.I)
    symbols = set(requested_symbols(question))
    if version_ids:
        ids = {i.casefold() for i in version_ids}
        rows = [r for r in rows if str(r["version_id"] if execution else r["id"]).casefold() in ids]
    elif symbols:
        rows = [r for r in rows if r["strategy_id"].split("-", 1)[0].upper() in symbols]
    if not execution and _PAST.search(question) and not re.search(r"歷次|历次|所有|全部|all", question, re.I):
        rows = rows[:1]
    if not rows:
        return t("沒有符合的模擬執行紀錄。", "No matching simulation execution records.") if execution else t("沒有符合的風控審批紀錄。", "No matching risk reviews.")
    lines = []
    for row in rows:
        if execution:
            state = row.get("state")
            if state == "awaiting_futu_connection":
                detail = t("已授權，尚無模擬執行紀錄", "Authorized, no simulation cycle recorded")
            else:
                signal = row.get("last_signal_date", row.get("signal_date", ""))
                status = row.get("last_cycle_status", row.get("status", ""))
                detail = t(f"訊號日期 {signal} · 執行狀態 {status} · 已成交 {row.get('filled_qty', 0):g} 股",
                           f"Signal date {signal} · execution status {status} · {row.get('filled_qty', 0):g} shares filled")
            lines.append(" · ".join([row["strategy_id"], row["version_id"], detail]))
            continue
        review = row["review"]
        state = t("已批准", "approved") if review["decision"] == "approved" else t("已拒絕", "rejected")
        reasons = []
        for reason in review["reasons"]:
            label = {"position": t("倉位", "position"), "drawdown": t("回撤", "drawdown"), "account": t("帳戶合計", "account total")}[reason["code"]]
            reasons.append(t(f"{label} {reason['actual_pct']:g}% 超過上限 {reason['limit_pct']:g}%", f"{label} {reason['actual_pct']:g}% exceeds the {reason['limit_pct']:g}% limit"))
        lines.append(" · ".join([row["id"], state, *reasons]))
    return "\n\n".join(lines)
