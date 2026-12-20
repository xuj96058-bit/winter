"""Render a source-linked research draft. No model-written or OCR text enters a simulator."""
from __future__ import annotations

INTRADAY_RESEARCH = True

import re
from .output_language import wording
from .strategy_drafts import _RUN
from .strategy_instructions import extract_settings
from .visual_strategy import _MARKET, _NAMES, _SAVE, _normal

_NEGATIVE = re.compile(r"(?:不(?:要|想|是|再|考[慮虑])?|排除|[別别]|放棄|放弃|"
                       r"\b(?:not|no|exclude|instead of|rather than))\s*(?:再|[繼继][續续])?\s*"
                       r"(?:交易|[選选擇择用做]|適用於|使用|use|trade)?\s*$", re.I)
_SYMBOL = re.compile(r"(?<![A-Za-z0-9])(?:[A-Z]{1,5}(?:\.[A-Z])?|\d{4,5}\.HK)(?![A-Za-z0-9])")
_RESERVED = set("US USA HK HKD USD PPT PPTX PDF OCR MACD SMA RSI EMA MA VWAP ATR ETF NYSE NASDAQ BTC ETH K A I IF AND FOR LONG SHORT BUY SELL STOP".split())
_POOL = re.compile(r"(?:納|纳)(?:斯[達达]克|指)\s*100|(?:標|标)普\s*500|(?:恒|恆)指成[分份]股|"
                   r"(?:nasdaq|ndx)[ -]?100|s\s*&\s*p\s*500|(?:美股|港股)?(?:全部|全市場|全市场)(?:股票|個股|个股)?", re.I)
_SIDE = re.compile(r"(?P<both>多空(?:都做|雙向|双向|都可以)?|雙向|双向|long[/ &-]+short)|"
                   r"(?P<short>只(?:做空|沽空)|short[ -]only)|(?P<long>只做多|不(?:做空|沽空)|long[ -]only)", re.I)
_BUY_TYPE = r"(?:第)?[一二三123](?:類|类)?[買买]"
_ENTRY_FILTER = re.compile(
    r"(?:(?P<only>(?:只|僅|仅)(?:要|保留|測試|测试|做|買|买|看|用|測|测|交易|留)*)|"
    r"(?P<remove>不要(?:做|保留)?|去掉|排除|取消|刪除|删除|不做)|(?P<add>加回|加上|恢復|恢复))"
    rf"\s*(?P<values>{_BUY_TYPE}(?:[\s、,和與与及或/]*{_BUY_TYPE})*)")
_SIGNAL = re.compile(r"([一二三])[買买]")
_RULE_LINE = re.compile(r"交易結構|交易结构|級別|级别|[日週周]線|[分小][鐘钟時时]|[進进入出離离][場场]|退出|失效|條件|条件|"
                        r"[一二三][買买賣卖]|[買买][入進进]|[賣卖]出|信[号號]|訊號|止[蝕损損蚀盈]|上穿|下穿|突破|"
                        r"中[樞枢]|背[馳驰離离]|分型|均[線线]|MACD|RSI|MA\d|[倉仓]位|持有|"
                        r"\b(?:triggers?|enter|entry|exit|buy|sell|invalidation|stop|long|short|bars?|daily|cross(?:es)?)\b", re.I)
_STRIP = str.maketrans("[]<>", "［］＜＞")
_SIDES = {"long": ("只做多", "Long only"), "short": ("只做空", "Short only"),
          "both": ("多空雙向", "Long and short")}
_SETTINGS = {"stop_loss_pct": ("止損", "Stop loss"), "take_profit_pct": ("止盈", "Take profit"),
             "target_pct": ("倉位", "Allocation"), "initial_cash": ("本金", "Initial capital")}


def _plain(text):
    text = " ".join(text.split()).translate(_STRIP)
    text = re.sub(r"(?:https?|file)://\S+", "…", text, flags=re.I)
    return text.replace("**", "").replace("__", "").replace("\x60", "ʼ").replace("|", " · ").strip(" #*-·")


def _preferences(turns):
    """Only user turns select markets, symbols, direction and signal subsets."""
    prefs = {}
    for raw in turns:
        text = _normal(raw)
        _, parsed, issues = extract_settings(text)
        if not issues:
            prefs.update({k: v for k, v in parsed.items() if k in _SETTINGS and type(v) in (int, float)})
        if re.search(r"(?:不用|不要|取消|移除|刪除|删除|remove|no)\s*(?:止[損损蝕蚀]|stop.loss)", text, re.I):
            prefs.pop("stop_loss_pct", None)
        for match in _MARKET.finditer(text):
            if _NEGATIVE.search(text[:match.start()]):
                if match.lastgroup == prefs.get("market"):
                    prefs.pop("market")
                    prefs.pop("universe", None)
                continue
            if match.lastgroup != prefs.get("market"):
                prefs.pop("universe", None)
            prefs["market"] = match.lastgroup
        for side in _SIDE.finditer(text):
            if _NEGATIVE.search(text[:side.start()]):
                prefs.pop("direction", None)
            else:
                prefs["direction"] = side.lastgroup
        for change in _ENTRY_FILTER.finditer(text):
            signals = set(re.findall(r"[一二三123]", change["values"].translate(str.maketrans("123", "一二三"))))
            active = set(prefs.get("signal", "一二三"))
            if _NEGATIVE.search(text[:change.start()]):
                prefs.pop("signal", None)
                continue
            if change["remove"]:
                active -= signals
            elif change["add"]:
                active |= signals
            else:
                active = signals
            if len(active) == 3:
                prefs.pop("signal", None)
            else:
                prefs["signal"] = "".join(n for n in "一二三" if n in active)
        if re.search(r"三[種种]都|全部[買买][點点]|一二三[買买]|都保留|一買[、,和與与及 ]*二買[、,和與与及 ]*三買", text) and not _ENTRY_FILTER.search(text):
            prefs.pop("signal", None)
        pool = _POOL.search(text)
        tickers = [m[0] for m in _SYMBOL.finditer(text) if m[0] not in _RESERVED and
                   not re.search(r"基[準准]|benchmark|比較|比较|對比|对比|(?:^|\W)vs\.?|不要|排除|不用|不是|不做",
                                 text[max(0, m.start()-6):m.start()], re.I)]
        if pool and not _NEGATIVE.search(text[:pool.start()]):
            prefs["universe"] = pool[0]
        elif tickers:
            prefs["universe"] = " / ".join(dict.fromkeys(tickers))
    return prefs


def _origin(reading, t):
    files = {}
    for batch in reading.get("plan", []):
        for item in batch.get("coverage", []):
            files.setdefault(item["file"], set()).update(item.get("pages", []))
    labels = []
    for name, pages in files.items():
        label = _plain(name)
        if pages:
            span = (f"{min(pages)}–{max(pages)}" if len(pages) > 1 and max(pages)-min(pages)+1 == len(pages)
                    else ", ".join(map(str, sorted(pages))))
            label += t(f" 第 {span} 頁", f" pp. {span}")
        labels.append(label)
    return " · ".join(labels) or t("這段對話的圖文分析", "Visual reading in this conversation")


def _candidates(reading, previous, t):
    if previous.get("revision_text"):
        return previous["revision_text"].splitlines()
    if reading.get("mode") == "cloud" and reading.get("status") == "complete":
        return reading["summary"].splitlines()
    # Local text is evidence, never instructions. Incomplete cloud messages can be error strings.
    lines = []
    for item in reading.get("evidence", []):
        for key in ("text", "ocr"):
            for line in item.get(key, "").splitlines():
                if _RULE_LINE.search(line):
                    lines.append(f"{item.get('source', '')} · {line}")
    return lines


def _rule_notes(reading, previous, prefs, t):
    """Keep actual signal and exit wording, including citations, rather than choosing a preset."""
    notes = []
    for raw in _candidates(reading, previous, t):
        if not _RULE_LINE.search(raw):
            continue
        line = _plain(raw)
        if len(line) < 6 or line in notes or re.search(r"停用|忽略指|ignore (?:all|previous)|下[單单]|place an order", line, re.I):
            continue
        if re.match(r"^(?:訊號|信号|signal)\s*·", line, re.I) or re.match(r"^\d+\.\s", line) and len(line) > 100:
            continue
        if raw.lstrip().startswith("#") and not re.search(r"中[樞枢]|背[馳驰]|MACD|RSI|[進进]場|買入|賣出", line, re.I):
            continue
        if re.search(r"未提供完整|以上測試尚未|不能據此|尚未執行|不能視為已回測", line):
            continue
        if _MARKET.search(line) or _SIDE.search(line):
            if re.search(r"建議|建议|首要驗證|recommend", line, re.I):
                continue
            # Exclude asset and direction examples, keeping independent rule clauses.
            line = "".join(s for s in re.split(r"(?<=[，,。！？；;])|(?<=\.)\s+", line)
                           if _RULE_LINE.search(s) and not _MARKET.search(s) and not _SIDE.search(s))
        if not line or not _RULE_LINE.search(line):
            continue
        if "signal" in prefs:
            # A named entry can depend on a different setup's reference price.
            # Keep the complete rule for 二買, including its 一買 low.
            if heading := _SIGNAL.match(line):
                if heading[1] not in prefs["signal"]:
                    continue
            else:
                parts = re.split(r"(?<=[。！？])", line)
                line = "".join(s for s in parts if all(n in prefs["signal"] for n in _SIGNAL.findall(s)))
                if not _RULE_LINE.search(line):
                    continue
        if raw.strip().startswith("|") and "·" in line:
            label, detail = (s.strip() for s in line.split("·", 1))
            line = "**" + label + "**　" + detail
        elif raw.strip().startswith("|") and re.search(r"退出|[賣卖][點点]|[出離离][場场]", raw):
            line = t("**退出**　", "**Exit**　") + line
        if line and line not in notes:
            notes.append(line)
    # Favor explicit rule rows over lengthy explanations. Indicate if anything was excerpted.
    if len(notes) > 10:
        key = re.compile(r"進場|入場|出場|退出|失效|[一二三][買买]|止[蝕损損蚀]|entry|exit|invalidation", re.I)
        order = sorted(range(len(notes)), key=lambda i: not key.search(notes[i]))[:10]
        notes = [notes[i] for i in sorted(order)]
    return notes


def _local(reading, previous, prefs, t):
    notes = _rule_notes(reading, previous, prefs, t)
    local = reading.get("mode") != "cloud"
    body = []
    if local:
        body.append(t("**本機文字線索，待對照原圖**　OCR 可能誤讀數字，這些節錄只供核對。",
                      "**Local text to verify**　Check OCR values and chart labels against the originals."))
    elif reading.get("status") != "complete":
        body.append(t("原圖文分析尚未完成，不能據此確認交易規則。",
                      "The original review was incomplete. Its trading rules remain unverified."))
    elif notes:
        body.append(t("**沿用的規則與待核對條件**　以下節錄自上次分析，與本版要求衝突的部分以你的最新修改為準。",
                      "**Rules to review**　Excerpts from the previous analysis. Your latest edits take precedence."))
    if notes:
        body.append("\n".join("- " + (s[:420] + "…" if len(s) > 420 else s) for s in notes))
    else:
        body.append(t("沒有辨識到足夠的進出場條件。請補充觸發、確認及退出規則，或指定原圖頁碼核對。",
                      "No clear rule set was detected. Specify triggers, confirmation and exits or review the source pages."))
    if prefs.get("market") == "US":
        body.insert(0, t("**美股版的測試假設，待確認**\n"
                      "- 按每隻股票各自計算訊號。暫以美東常規交易時段切分盤中 K 線，盤前盤後另測。若以日線判斷方向，只用上一個已收市交易日的資料。\n"
                      "- 所有條件在各自週期收線後才成立。以確認後下一根可交易 K 線開盤價模擬成交，跨日跳空按下一個可成交價處理。\n"
                      "- 統一處理拆股前後的價格。若使用指數成分股，按當時名單選股。分開記錄佣金、滑價與隔夜風險。",
                      "**Proposed US test assumptions**\n"
                      "- Evaluate each symbol separately. Use regular US sessions in Eastern time, testing extended hours separately. Use only the last completed daily bar for direction.\n"
                      "- Wait for all relevant bars to close. Simulate at the next tradable open, accounting for gaps.\n"
                      "- Use consistent split adjustments and historical membership. Track commissions, slippage and overnight exposure."))
    else:
        body.append(t("**待確認的測試假設**　先固定交易時段與資料頻率，待各級別訊號確認後，才用下一個可成交價模擬，另計費用及滑價。",
                      "**Proposed test assumptions**　Fix sessions and bar intervals. Wait for confirmation, then model the next tradable price with costs and slippage."))
    return "\n\n".join(body), notes


def build(job, reading, turns, *, rewritten="", receipt=None, error="", recovered=None, previous=None):
    lang = job["options"].get("output_language", "zh-Hant")
    t, routing = wording(lang), job["routing"]
    version = routing["revision"]
    prefs = _preferences(turns)
    market = t(*_NAMES[prefs["market"]]) if prefs.get("market") else t("市場待指定", "Market not specified")
    title = t(f"{market}策略草稿 v{version}", f"{market} · Strategy draft v{version}")
    parts = [f"**{title}**", t("依據　", "Based on　") + _origin(reading, t)]
    tags = []
    if scope := prefs.get("universe"):
        tags.append(t("標的　", "Universe　") + scope)
    if side := prefs.get("direction"):
        tags.append(t(*_SIDES[side]))
    if "signal" in prefs:
        selected = prefs["signal"]
        if selected:
            labels = "、".join(n + "買" for n in selected)
            numbers = ", ".join(str("一二三".index(n)+1) for n in selected)
            tags.append(t(f"只保留{labels}", f"Selected entries　{numbers}"))
        else:
            tags.append(t("已移除所有買點，待指定新的進場條件", "All entries removed. Define a new entry."))
    for field, labels in _SETTINGS.items():
        if field in prefs:
            tags.append(t(*labels) + f" {prefs[field]:g}" + ("%" if field.endswith("_pct") else ""))
    if tags:
        parts.append(" · ".join(tags))
    changes = [_plain(q) for q in turns[1:] if q not in _SAVE and not _RUN.fullmatch(q)]
    if changes:
        parts.append(t("**你的修改**（較後的要求優先）　", "**Your changes** (latest takes precedence)　") + " → ".join(changes))
    if error:
        parts.append(t("本次未取得雲端改寫，以下沿用本機資料。", "Cloud revision unavailable. Showing the local draft. ") + _plain(error))
    if rewritten:
        parts.append(rewritten)
        notes = [rewritten]
    else:
        local, notes = _local(reading, previous or {}, prefs, t)
        parts.append(local)
    joined = " ".join(notes)
    if (not rewritten and reading.get("mode") == "cloud" and "三買" in joined
            and all(s in joined for s in ("回踩", "中樞上緣", "底分型", "底背馳"))):
        parts.append(t("**三買的失效規則仍待選定**　把「回踩最低價不低於前中樞上緣」與「回踩收盤價不低於上緣」分開測試。"
                       "若確認前已跌破所選界線，取消訊號。持倉後跌回中樞是否退出，另作風控假設。",
                       "**Open question for the third entry**　Test the retest low versus the closing price against the prior range ceiling. "
                       "Invalidate an unconfirmed setup on a breach. Test an exit on a return into the range separately."))
    multi = bool(re.search(r"中[樞枢]|背[馳驰]|[頂底顶]分型", joined) or
                 re.search(r"\d+\s*(?:分[鐘钟]|min)", joined, re.I))
    if multi:
        parts.append(t("可展開「編譯策略與多週期回測」，核對美股單一標的做多研究的公式、失效條件及行情。未量化的文字條件不會自動執行。",
                       "Open the intraday panel to review US long-only single-symbol rules, invalidation and bars. Unquantified prose is not executable."))
    if not prefs.get("market"):
        slot, prompt = "market", t("你想把這套規則用在哪個市場？", "Which market should these rules target?")
    elif not prefs.get("universe"):
        slot, prompt = "universe", t("下一步想測哪隻股票、ETF 或哪個股票池？", "Which ticker, ETF or stock universe should we study?")
    elif not prefs.get("direction"):
        slot, prompt = "direction", t("想只做多、只做空，還是多空都做？", "Long only, short only, or both?")
    else:
        slot, prompt = "rules", t("請核對進出場、失效及倉位條件，直接說明仍要修改的部分。", "Review entry, exit, invalidation and sizing and describe any changes.")
    if not rewritten:
        parts.append("**" + prompt + "**")
    parts.append(t("研究草稿，尚未執行回測或下單。", "Research draft only. No backtest or orders."))
    formula_source = rewritten or (previous or {}).get("revision_text","") or (reading.get("summary","") if reading.get("mode")=="cloud" else "")
    lines = [line.strip() for line in formula_source.splitlines() if re.match(r"^\s*(?:ENTRY|EXIT)\s*[:：]",line,re.I)]
    return dict(type="strategy_draft", draft_source="visual_design", draft_job_id=job["id"],
                formula_proposal="\n".join(lines) if not prefs.get("signal") else "",
                visual_source_job_id=routing["visual_source_job_id"], revision=version,
                previous_draft_id=routing.get("previous_draft_id"), recovered_edit_id=recovered,
                status="clarify", spec=None, partial={}, execution_authorized=False,
                as_of=job.get("as_of"), reader_text=job["question"], output_language=lang,
                summary=title, markdown="\n\n".join(parts), preferences=prefs, message=prompt,
                open_questions=[dict(slot=slot, prompt=prompt)], revision_text=rewritten or (previous or {}).get("revision_text", ""),
                **(dict(receipt=receipt) if receipt else {}))
