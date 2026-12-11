"""Convert a pinned research revision into a reader-reviewed strategy draft."""
import re

from . import strategy_rules
from .output_language import wording


_PUNCT = " \n\t，,。.!！?？;；：:"
_PRICE = re.compile(r"^(?:(?:我想|我|請)?(?:選擇|选择|選|选|改用|採用|采用|使用|用)?(?:純|纯)?"
                    r"(?:價格|价格|價量|价量)(?:代理|替代(?:指標)?|訊號|信號|信号)|"
                    r"(?:(?:i (?:choose|select)|choose|use|select) (?:the |a )?)?price(?:[- ]trend)? proxy)\s*", re.I)
_SUBSTITUTE = re.compile(r"^(?:改用|換成|换成|改為|改为|標的設為|标的设为|"
                         r"(?:switch to|substitute|use|choose)\s+)\s*([A-Z]{1,6})(?:\s+instead)?"
                         r"(?=$|[\s，,。.!！；;])", re.I)
_PERIOD = re.compile(r"(?:(?:用|採用|采用|使用|設為|設成|改成|use|using|a|the)\s*)*"
                     r"(\d{1,4})\s*(?:(?:個|个)?(?:交易)?[日天](?:的)?(?:簡單|简单)?(?:移動|移动)?均[線线綫]|"
                     r"[- ]?(?:day|session)s? (?:simple moving average|moving average|sma))", re.I)
_NUMBER_DAYS = re.compile(r"(\d{1,4})\s*(?:(?:個|个)?(?:交易)?[日天]|(?:trading )?(?:sessions?|days?))?", re.I)
_CONVERT = re.compile(
    r"^(?:(?:那|請|请|可否|可以|幫我|帮我|我想|我想要|直接|接著|接着|再|把|將|将|就|按|用|基於|基于|根據|根据)\s*)*"
    r"(?:上述|以上|上面|前面|上一|上個|刚才|剛才|這|这|那|此|剛剛|刚刚)(?:一)?(?:個|个|份|篇|次|版)?"
    r"(?:投資|投资|研究|公司|分析|的|報告|报告|研報|研报|觀點|观点|結論|结论|想法|建議|建议|假設|假设)*"
    r"\s*(?:變成|变成|轉[為为成]|转[为成]|改[寫写]?成|整理成|寫成|写成|做成|生成|開發成|开发成|設計成|设计成)"
    r"(?:一個|一个|一套|一份|個|个)?(?:可以|可供|可用[於于]|能|可)?(?:回[測测])?(?:驗證|验证)?(?:的)?"
    r"(?:交易|投資|投资)?(?:策略|規則|规则)(?:吧|嗎|吗)?|"
    r"^(?:please )?(?:turn|convert|translate|make|develop) (?:this|that|the|the above|the previous) "
    r"(?:investment idea|research report|analysis|research|idea|report|thesis|hypothesis) into (?:a |an )?"
    r"(?:backtestable |testable |trading )*(?:strategy|rules?)(?: i can backtest)?", re.I)
_TOPICS = (
    (r"同店|同店銷售|淨銷售|銷售|销售|comparable sales|same.store|net sales|monthly sales", "銷售", "sales"),
    (r"估值|本益比|市盈率|valuation|p/e\b", "估值", "valuation"),
    (r"營收|营收|收入|revenue", "營收", "revenue"),
    (r"毛利|利潤率|利润率|margins?", "利潤率", "margins"),
    (r"盈利|獲利|获利|每股盈|eps\b|earnings", "盈利", "earnings"),
    (r"公告|發布|发布|財報|财报|新聞|新闻|披露|filings?|releases?|announcements?|news", "公告", "announcements"),
)
_ORIGINAL = re.compile(r"原(?:本|始)?(?:的)?(?:假[設设]|想法|論點|论点|指標|指标)|"
                       r"(?:original|report.s) (?:hypothesis|idea|indicator|thesis)", re.I)
_ALLOCATION = re.compile(r"(?:目標倉位|倉位|仓位|持倉比例|配置比例|position size|allocation)\s*"
                         r"(?:(?:改|設|设)(?:為|为|成)|為|为|是|=|:|of|to)?\s*(\d+(?:\.\d+)?)\s*%", re.I)
_REQUEST_WORDS = re.compile(
    r"投資|投资|研究|交易|研[報报]|[報报]告|分析|[觀观][點点]|想法|策略|建[議议]|[規规][則则]|"
    r"假[設设]|[結结][論论]|[論论][點点]|回[測测]|[驗验][證证]|[開开][發发]|制[訂定]|[設设][計计]|"
    r"[擬拟]定|制定|建立|[寫写]成|[轉转](?:化|[為为]|成)?|[變变]成|生成|做成|改[寫写]成?|整理成?|"
    r"上一|上面|前面|上述|以上|[剛刚]才|[剛刚][剛刚]|[根依][據据]|基[於于]|可以|用[來来]|幫我|帮我|"
    r"[我想請请跟依按用就那這这它該该此份個个篇一套把將将為为成能可供的著着再嗎吗吧]|"
    r"\b(?:please|can|could|you|i|we|would|like|to|help|me|use|using|based|on|in|from|this|that|the|"
    r"above|last|previous|latest|your|it|its|a|an|into|turn|convert|translate|make|develop|formulate|design|"
    r"build|draft|create|investment|equity|research|analysis|report|idea|thesis|hypothesis|recommendation|"
    r"backtestable|backtest|testable|trading|strategy|rules?)\b|[\s.,!?:;\-，。！？：；]+", re.I)


def _reader_conditions(text):
    # Strip only the conversion request. Any qualifier or condition left over still needs review.
    from .report_strategy import conversion
    if conversion(text) and not _REQUEST_WORDS.sub("", text):
        return ""
    text = _CONVERT.sub("", text, count=1).strip(_PUNCT)
    for part in re.split(r"([，,。;；：:\n])", text):
        if conversion(part) and not _REQUEST_WORDS.sub("", part):
            text = text.replace(part, "", 1)
    return text.strip(_PUNCT)


def _topics(text, t):
    return [t(zh, en) for pattern, zh, en in _TOPICS if re.search(pattern, text, re.I)]


def _ask(draft, basis, slot, prompt):
    return dict(draft, status="clarify", spec=None, report_basis=basis, message=prompt,
                open_questions=[*draft.get("open_questions", []),
                                {"side": "strategy", "slot": slot, "prompt": prompt}])


def _price_offer(t):
    return t("也可以另測一個價格代理：空倉時，收市價由下向上穿越簡單移動平均線便買入；持倉時，收市價向下穿越同一均線便賣出。"
             "這個測試衡量價格趨勢。若選這個版本，請回覆「選價格代理」和均線的交易日數，或提出自己的價量條件。",
             "You can also test a price proxy: when flat, buy when the close crosses above its simple moving average; "
             "when holding, sell when the close crosses below the same average. This tests the price trend. "
             "To choose it, reply “use the price proxy” and specify the number of trading sessions, or describe your own price or volume rules.")


def _data_question(source, reader_text, t):
    topics = _topics(reader_text, t) or _topics(f"{source.get('title', '')} {source.get('thesis', '')}", t)
    if not topics:
        titles = " ".join(item.get("title", "") for item in source.get("evidence", []) if isinstance(item, dict))
        topics = _topics(titles, t)
    label = t("、", ", ").join(topics[:3])
    if label:
        return t(f"要直接檢驗{label}，需要每次披露的數值或事件、當時可得的日期，以及甚麼變化觸發買入和賣出。"
                 "這份報告提供研究依據；本機回測目前只有日線，缺少逐期歷史資料。你想保留哪項指標或事件？",
                 f"Testing {label} directly needs historical observations with their release dates, plus an entry and exit trigger. "
                 "The report supplies research evidence. The local backtester currently has daily bars and lacks that point-in-time series. "
                 "Which reported metric or event do you want to retain?")
    return t("報告的觀點要用甚麼數值或事件判斷成立，又在甚麼情況下失效？若採用報告中的事件或基本面指標，"
             "回測還需要當時已公開的歷史資料和時間。", "Which observable change would support the report’s thesis, "
             "and which would invalidate it? An event or fundamental signal also needs historical values and their publication times.")


def _local(previous, text, ticker, language):
    # Conversation choices are tracked separately from the rule compiler's typed questions.
    inputs = dict(previous or {})
    inputs["open_questions"] = [q for q in inputs.get("open_questions", [])
                                if not q.get("slot", "").startswith("report_") and q.get("slot") != "model"]
    if ticker and inputs.get("partial"):
        inputs["partial"] = dict(inputs["partial"], symbol=ticker)
    return strategy_rules.draft_strategy(text, previous=inputs, output_language=language, initial_symbol=ticker)


def draft_from_report(source, question, previous, language):
    """Return a reviewable interpretation or a targeted question about this exact revision."""
    t = wording(language)
    previous = previous or {}
    text = question.strip(_PUNCT)
    if not previous:
        text = _reader_conditions(text)
    ideas = source.get("ideas") or []
    index = previous.get("report_idea")
    if ideas:
        choice = re.match(r"^(?:(?:選擇?|选择?|第|choose|use|option|idea)\s*)*(\d+)(?:項|項目|个|個)?(?=$|[\s,，。;；])", text, re.I)
        choosing = index is None or bool(re.match(r"^(?:選|选|第|choose|option|idea)", text, re.I))
        if choice and choosing and 1 <= int(choice[1]) <= len(ideas):
            index, text = int(choice[1]), text[choice.end():].strip(_PUNCT)
        elif index is None:
            if len(ideas) == 1:
                index = 1
            else:
                match = re.match(r"^(?:(?:選擇?|选择?|用|choose|use)\s*)?([A-Z]{1,6})(?=$|[\s,，。;；])", text, re.I)
                matches = [n for n, item in enumerate(ideas, 1) if match and item.get("symbol") == match[1].upper()]
                if len(matches) == 1:
                    index, text = matches[0], text[match.end():].strip(_PUNCT)
        if index is None:
            listing = "\n".join(f"{n}. {item.get('instrument') or item.get('symbol')} ({item.get('action')})"
                                for n, item in enumerate(ideas, 1))
            draft = _ask(_local(None, "", None, language), "pending", "report_idea",
                         t("報告列出多項建議，想驗證哪一項？請回覆編號或標的。", "Which recommendation do you want to test? Reply with its number or ticker.") +
                         "\n\n" + listing)
            draft["report_deferred_rules"] = "，".join(filter(None, (previous.get("report_deferred_rules"), text)))
            return draft
        idea = ideas[index - 1]
        source = dict(source, symbol=idea.get("symbol"), selected_idea=idea,
                      trade_conditions={s: idea.get(s) or "" for s in ("entry", "exit")} if idea.get("long_compatible") else {})
        if previous.get("report_idea") != index:
            text = "，".join(filter(None, (previous.get("report_deferred_rules"), text)))
            previous = {}
    size = (source.get("selected_idea") or {}).get("size_instruction")
    allocation = previous.get("report_allocation_pct")
    if size:
        asked_size = any(q.get("slot") == "report_size" for q in previous.get("open_questions", []))
        if asked_size and re.fullmatch(r"\d+(?:\.\d+)?\s*%", text):
            text = "倉位 " + text
        text = re.sub(r"(?:改[為为]|選擇|采用|採用|use (?:a )?)?(?:固定倉位|固定仓位|fixed allocation)", "倉位", text, flags=re.I)
        declared = _ALLOCATION.search(text)
        if declared:
            allocation = float(declared[1])
    draft = _draft(source, text, previous, language)
    if index is not None:
        draft["report_idea"] = index
    if size and allocation is not None:
        draft["report_allocation_pct"] = allocation
    return draft


def _draft(source, text, previous, language):
    t = wording(language)
    comparison = bool(source.get("comparison_symbols"))
    alternative = "" if comparison else "\n\n" + _price_offer(t)
    prior_basis = previous.get("report_basis", "pending")
    prices = set(strategy_rules.available_symbols())
    ticker = previous.get("partial", {}).get("symbol") or source.get("symbol")
    substitute = _SUBSTITUTE.match(text)
    if not comparison and substitute and substitute[1].upper() in prices:
        ticker = substitute[1].upper()
        text = text[substitute.end():].strip(_PUNCT)
    elif not ticker and text.upper() in prices:
        ticker, text = text.upper(), ""
    proxy = None if comparison else _PRICE.match(text)
    if proxy:
        text = text[proxy.end():].strip(_PUNCT)
    idea = source.get("selected_idea") or {}
    if idea and not idea.get("long_compatible") and not (proxy or prior_basis in ("price_trend", "reader_rules")):
        action = idea.get("action", "")
        prompt = t(f"報告對 {ticker or idea.get('instrument')} 的建議是「{action}」。現有回測只模擬持有多倉或現金；"
                   "這項建議沒有提供開多倉的依據。",
                   f"The report's action for {ticker or idea.get('instrument')} is “{action}”. The engine supports long or cash positions; "
                   "this recommendation does not specify a long entry.")
        if ticker and ticker not in prices:
            prompt += t(f" 本機也缺少 {ticker} 的歷史日線。", f" Local daily prices for {ticker} are also unavailable.")
        if comparison:
            prompt += t(" 請指定這兩份公告中可觀察的開倉條件，或保留觀察。", "Which observable condition in the disclosures would justify a long entry, or should this remain under observation?")
        return _ask(_local(previous, "", ticker, language), "original", "report_direction", prompt + alternative)
    period = None if comparison else _PERIOD.fullmatch(text)
    if not period and (proxy or prior_basis == "price_trend"):
        period = _NUMBER_DAYS.fullmatch(text)
    if period and (not previous.get("unparsed") or proxy):
        days = int(period[1])
        if 2 <= days <= 250:
            text = f"收市價上穿{days}日均線買入，收市價下穿{days}日均線賣出"
    published = source.get("trade_conditions") or {}
    source_ticker = source.get("symbol")
    use_published = bool(published and not proxy and (not source_ticker or source_ticker == ticker))
    unresolved = previous.get("report_missing_conditions", [])
    if use_published and not previous.get("report_basis") and ticker in prices:
        seeded = _local(None, "", ticker, language)
        unresolved = []
        for side in ("entry", "exit"):
            rule = strategy_rules.report_condition(published.get(side, ""), side, seeded["context"])
            if rule:
                seeded["partial"][side] = rule
            else:
                unresolved.append(side)
        previous = seeded
    if proxy and prior_basis in ("original", "pending"):
        # Choosing the offered price-only alternative explicitly replaces the source triggers.
        previous = dict(previous, partial={k: v for k, v in previous.get("partial", {}).items() if k not in ("entry", "exit")},
                        open_questions=[], context={}, unparsed=[], issues=[])
        unresolved = []
    old_rules = previous.get("partial", {})
    has_rules = any(s in old_rules for s in ("entry", "exit"))
    draft = _local(previous, text, ticker, language)
    ticker = ticker or draft["partial"].get("symbol")
    if ticker and draft["partial"].get("symbol") != ticker:
        draft["partial"]["symbol"] = ticker
        return _ask(draft, prior_basis, "report_ticker",
                    t(f"這份草案沿用 {ticker}。若要更換回測標的，請明確指定「改用」哪個代號。",
                      f"This draft uses {ticker}. To change the instrument, specify which ticker to use instead."))
    if ticker not in prices:
        symbol_issue = (t(f"本機沒有 {ticker} 的歷史日線。要驗證 {ticker}，需要先補齊其日線。",
                          f"Local history does not include {ticker}. Testing {ticker} requires its daily bars.")
                        if ticker else t("這份報告未指定單一交易標的。", "This report does not identify one traded instrument."))
        if comparison:
            return _ask(draft, prior_basis, "report_ticker", symbol_issue + "\n\n" +
                        t("請提供這個標的在研究期間的歷史日線和日期範圍。", "Please provide daily prices and their date range for this instrument."))
        return _ask(draft, prior_basis, "report_ticker", symbol_issue + "\n\n" +
                    t("若想測另一個標的，請明確指定「改用」哪個代號。本機可用：",
                      "To test another instrument, specify “use” and its ticker. Local prices are available for: ") +
                    ", ".join(sorted(prices)) + "\n\n" + _data_question(source, text, t))

    if use_published:
        unresolved = [side for side in unresolved if side not in draft["partial"]]
        if unresolved:
            labels = {"entry": t("參與條件", "Entry condition"), "exit": t("改判條件", "Invalidation")}
            clauses = "\n".join(f"• {labels[side]}: {published.get(side) or t('未列明', 'unspecified')}" for side in unresolved)
            for side in ("entry", "exit"):
                if side not in unresolved and published.get(side):
                    clauses += "\n" + t("已保留的", "Retained ") + labels[side] + " · " + published[side]
            draft["report_missing_conditions"] = unresolved
            return _ask(draft, "pending", "report_conditions", clauses + "\n\n" +
                        _data_question(source, " ".join(published.get(s, "") for s in unresolved), t) + "\n\n" +
                        (t("請說明尚缺的一側應觀察哪個數值、門檻和時間。", "Which value, threshold and time should the unresolved condition use?")
                         if comparison else t("如要改寫上述條件，可直接說出該側的價量觸發規則；已可執行的一側會沿用。", "You can replace an unresolved side with a market-data trigger. Any executable side is retained.")) +
                        alternative)
        if not text and draft.get("spec"):
            return dict(draft, report_basis=prior_basis if prior_basis != "pending" else "report_price")

    hypothesis = source.get("hypothesis") or {}
    if (not text and not previous and not proxy and ticker == hypothesis.get("symbol") and
            hypothesis.get("method") == "sector_relative_strength_v1" and hypothesis.get("benchmark") == "SPY" and
            hypothesis.get("lookback_sessions") == 10 and "SPY" in prices):
        rule = {"kind": "relative_return", "lookback": 10, "benchmark": "SPY", "threshold_pp": 0.0}
        spec = strategy_rules.validate_spec(dict(draft["partial"], frequency="weekly",
                                                 entry=dict(rule, op="gt"), exit=dict(rule, op="lte")))
        return dict(draft, status="ready", spec=spec, partial=spec, missing=[], report_basis="report_price",
                    message=strategy_rules.describe_spec(spec, language))

    if _topics(text, t) or _ORIGINAL.search(text) or (prior_basis == "original" and not proxy):
        return _ask(draft, "original", "report_data", _data_question(source, text, t) + alternative)

    if ((period and not 2 <= int(period[1]) <= 250) or
            ((proxy or prior_basis == "price_trend") and not text and not has_rules)):
        if period:
            draft = _local(previous, "", ticker, language)
        return _ask(draft, "price_trend", "report_period",
                    t("價格代理的買入條件是收市價上穿簡單均線，賣出條件是下穿同一均線。均線用多少個交易日（2 至 250）？",
                      "The price proxy enters on a close crossing above its simple moving average and exits on a cross below it. "
                      "How many trading sessions should the average use (2 to 250)?"))
    if not text and not has_rules:
        return _ask(draft, "pending", "report_basis", _data_question(source, "", t) + alternative)
    if period:
        draft["report_basis"] = "price_trend"
    elif text:
        same_rules = has_rules and all(old_rules.get(s) == draft["partial"].get(s) for s in ("entry", "exit"))
        draft["report_basis"] = prior_basis if same_rules and prior_basis != "pending" else "reader_rules"
    else:
        draft["report_basis"] = prior_basis
    return draft


def label_report_draft(draft, source, language):
    t = wording(language)
    if draft.get("report_idea") and draft.get("spec"):
        size = source["ideas"][draft["report_idea"] - 1].get("size_instruction")
        allocation = draft.get("report_allocation_pct")
        if size and allocation != draft["spec"]["target_pct"]:
            prompt = t(f"原建議的倉位說明為「{size}」。這次回測每次進場只建立一個固定比例的倉位。請指定要測試的固定倉位百分比。",
                       f"The recommendation’s sizing instruction is “{size}”. This backtest opens one fixed allocation per entry. "
                       "Which percentage should it test?")
            draft = _ask(draft, draft["report_basis"], "report_size", prompt)
        elif size:
            draft["message"] += t(f"\n\n原倉位說明為「{size}」。這次依讀者選擇，每次進場使用固定倉位 {allocation:g}%。",
                                  f"\n\nThe report’s sizing instruction is “{size}”. This version uses the reader’s fixed {allocation:g}% allocation per entry.")
    title = source.get("title") or source.get("report_id")
    lead = t(f"沿用投資分析《{title}》。", f"Based on the investment report “{title}”.")
    if source.get("symbol"):
        lead += t(f" 報告標的為 {source['symbol']}。", f" The report covers {source['symbol']}.")
    if source.get("thesis"):
        summary = source["thesis"].strip()
        lead += t(" 報告觀點：", " Report thesis: ") + (summary if len(summary) <= 420 else summary[:420] + "…")
    if draft.get("report_basis") in ("price_trend", "reader_rules"):
        lead += t(" 這版測試讀者選定的價量規則。", " This version tests the reader’s selected market-data rules.")
    if any(q.get("slot") in ("report_ticker", "report_direction") for q in draft.get("open_questions", [])):
        idea = source.get("trade_conditions") or {}
        if draft.get("report_idea"):
            idea = source["ideas"][draft["report_idea"] - 1]
        for side, label in (("entry", t("報告參與條件", "Report entry condition")),
                            ("exit", t("報告改判條件", "Report invalidation"))):
            if idea.get(side):
                lead += f"\n\n{label} · {idea[side]}"
    return dict(draft, report_context=source, message=lead + "\n\n" + draft["message"])
