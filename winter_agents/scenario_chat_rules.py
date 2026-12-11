"""Compile a constrained, reviewable chat request for Winter's scenario comparison."""
from copy import deepcopy
from datetime import date
import calendar
import re
import unicodedata

from . import portfolio_draft
from .output_language import wording
from .qlib_ranking import normalize_strategy


METHOD = "qlib_comparison_v1"
_FIELDS = ("name", "start_date", "end_date", "commission_bps", "slippage_bps", "strategy")
_DATE = r"\d{4}[-/.]\d{1,2}[-/.]\d{1,2}|\d{4}年\d{1,2}月\d{1,2}[日號]?"
_RANGE = r"\s*(?:到|至|直至|~|–|—|-|to|through|until|and)\s*"
_N = r"(?:\d+|[一二兩三四五六七八九十]+|one|two|three|four|five|six|seven|eight|nine|ten|eleven)"
_CN = {"一":1, "二":2, "兩":2, "三":3, "四":4, "五":5, "六":6, "七":7, "八":8, "九":9}
_SCOPE = r"qlib|板塊|板块|行業\s*ETF|sector\s+(?:etf|rotation|fund)|分段|情境|scenario|雙倍成本|double[d]?\s+cost"
_PERF = r"回報|報酬|表現|結果|回撤|成績|利潤|收益|return|drawdown|result|performance"
_READ = r"查[看詢]?|讀取|顯示|列出|上次|之前|早前|已存|儲存|保存|剛才|哪(?:一)?(?:組|個|種|個策略)|誰|多少|哪個贏|較好|較佳|最好|剩多|which|show|retrieve|lookup|saved|previous|how (?:much|did)|what (?:was|were|is)"
_EDIT = r"改(?:成|為|用|到)?|換(?:成|一個|個|用)?|切換|重跑|再跑|調整|設定為|設為|測試一下|新增|change|switch|rerun|re-run|instead|set |replace"
_FEE = r"佣金|手續費|滑價|滑點|slippage|commission|fee\b"
_SECURITY = re.compile(r"(?a:\b(?:NVDA|AAPL|TSLA|MSFT|GOOG[L]?|AMZN|META|SPY|QQQ|XL[BCEFILPUVY]|XLRE)\b)", re.I)
_HALF = re.compile(r"(前後|前|後)\s*(\d+)?\s*(?:週|周)|(?:前半|上半|後半|下半)(?:段|期|部)?|"
                   r"\b(first|last|second|both)\s+(?:(\d+)\s+weeks?|hal(?:f|ves))\b", re.I)
_DOUBLE = r"(?:雙倍|兩倍|2\s*倍)(?:交易)?成本|(?:交易)?成本(?:翻倍|加倍|雙倍)|(?:double[d]?|twice)\s+(?:the\s+)?(?:trading\s+)?costs?"
_FULL = r"原(?:本|來)?成本|原始成本|標準成本|一般成本|正常成本|基準成本|全期|整段期間|全期間|original costs?|base(?:line)? costs?|standard costs?|full (?:period|window)"
_SEPARATE = r"\bvs\.?\b|對比|比較|與|和|及|以及|\band\b|[,、]"
_MAP = str.maketrans(dict(zip("帮块轮动国对权后测实强涨选与较个费门开过间资买请择换调设从为两仅汇查阅数处总获赢亏输历记档则组周减",
                               "幫塊輪動國對權後測實強漲選與較個費門開過間資買請擇換調設從為兩僅匯查閱數處總獲贏虧輸歷記檔則組週減")))


def _text(text):
    return unicodedata.normalize("NFKC", text).translate(_MAP).strip().lower()


def classify(question, *, in_context=False):
    s = _text(question)
    archive_query = bool(re.search(r"比較|comparisons?|策略開發(?:部|頁)",s) and
                         re.search(r"已存|保存|儲存|上次|之前|剛才|previous|last saved|saved|look up",s))
    explicit_scope = bool(re.search(_SCOPE, s, re.I) or archive_query or
                          (_HALF.search(s) and re.search(_READ,s,re.I)))
    if not explicit_scope and (
        _SECURITY.search(s) or
        any(t not in {"ETF", "US", "Q", "BPS", "USD", "QC"} for t in re.findall(r"(?<![A-Za-z])([A-Z]{2,6})(?![A-Za-z])", question)) or
        re.search(r"回測\s+[a-z]{1,6}(?=[\s,，]|$)", s) or
        re.search(r"\bbacktest\s+(?!the\b|with\b|from\b|my\b|for\b|top\b|last\b|first\b|weekly\b|monthly\b|an?\b|using\b|over\b)[a-z]{1,6}(?=[\s,，]|$)", s)
    ):
        return None
    scoped = explicit_scope
    params = bool(re.search(_FEE + "|" + _DATE + r"|(?:每月|monthly).*(?:調倉|選|挑|top|rank)|"
                            r"(?:最強|最弱|前|首|top\s+|weakest\s+)\s*(?!3\b|三)[1-9一二四五六七八九]|"
                            r"\d+\s*(?:日|交易日|[- ]sessions?)\s*(?:動能|升幅|漲幅|跌幅|momentum)", s, re.I))
    reading = bool(re.search(_READ, s, re.I))
    new_run = re.search(r"^(?:(?:那|請|幫我|麻煩|我想|請你|用\s*qlib|please)\s*)*(?:回測|跑|執行|測試|backtest\b|run\b|test\b)", s, re.I)
    if (scoped or in_context or re.search(r"qc-[0-9a-f]{8,}", s)) and reading and not new_run and not re.search(_EDIT, s, re.I):
        return "lookup"
    if not in_context and portfolio_draft.is_request(question):
        if portfolio_draft.prepare(question, None, "en")["status"] == "ready" and not re.search(_EDIT, s, re.I):
            return None
    if in_context and (re.search(_EDIT, s, re.I) or params or _HALF.search(s) or scoped):
        return "draft"
    if scoped and (params or re.search(r"分段|成本|情境|scenario|策略|strategy|rebalanc|月|最弱|weakest|佣金|滑價", s)):
        return "draft"
    if params and re.search(r"回測|重跑|backtest|rerun", s, re.I) and not _SECURITY.search(s):
        return "draft"
    if in_context and re.search(_PERF, s, re.I):
        return "lookup"
    return None


def _count(s):
    s = s.lower()
    if s.isdecimal():
        return int(s)
    if s.isascii():
        return "zero one two three four five six seven eight nine ten eleven".split().index(s)
    if "十" in s:
        a, b = s.split("十", 1)
        return (1 if not a else _CN[a]) * 10 + (_CN[b] if b else 0)
    return _CN[s]


def _day(token):
    return date(*map(int, re.findall(r"\d+", token))).isoformat()


_ALLOW = re.compile(
    r"(?:策略開發部門?|美國|美股|板塊|行業|輪動|情境|策略|組合|股票池|資產池|測試|回測|重跑|再跑|"
    r"幫我|請問|請|麻煩|我想|如果|那麼|然後|換(?:成|為|用)|改(?:成|為|用|到)|設定|設為|調整|調至|"
    r"過去|最近|按|從|由|以|用|根據|每次|單邊|每邊|各自|分別|比較|對比|看看|以及|並且|"
    r"持有全部|全部|全體|所有|等權重?|買入並持有|買入持有|持有|價格|收市價|收盤價|"
    r"升幅|漲幅|價格回報|動量|動能|排名|排位|調倉|換倉|選擇|選出|選取|揀|挑選|挑|選|"
    r"跑一下|執行|只|隻|名|個|的|並|及|且|和|與|較|為|把|再|至|到|在|也|做|是|跑|"
    r"扣(?:除)?(?:交易)?成本(?:後)?)|"
    r"(?a:\b(?:qlib|us|american|sector|etfs?|funds?|rotation|portfolio|strategy|strategies|"
    r"backtest|run|rerun|re-run|test|try|simulate|switch|change|set|replace|rebalance|rebalancing|"
    r"please|use|using|compare|versus|vs|with|and|to|from|between|by|over|at|on|of|for|into|the|a|"
    r"all|equal[- ]weight(?:ed)?|buy and hold|hold|in|past|price|return[s]?|momentum|rank(?:ed|ing)?|"
    r"choose|select|pick|per side|each side|per-side|scenario[s]?|window|period|cost[- ]adjusted)\b)|"
    r"[\s,，、。.:：;；!?！？()（）/]+", re.I)


def _parse_clause(sentence, meta):
    """Consume only supported fields. Any leftover expression must be clarified."""
    s = _text(sentence)
    if re.search(r"買入(?:並)?持有\s*(?:最[強弱]|前|首)|\bbuy and hold (?:the )?(?:top|bottom|strongest|weakest)",s):
        raise ValueError("此組合會按週或按月調倉。請確認持有或調倉條件。 / Clarify buy-and-hold versus periodic rebalancing.")
    s = re.sub(r"(?:其他|其它|其餘|其余)(?:的)?(?:設定|條件|參數|規則)?(?:保持)?(?:不變|照舊)|"
               r"keep (?:everything else|(?:all )?(?:other|remaining) (?:settings|rules|parameters)) (?:the same|unchanged)",
               " ", s)
    opts = {}
    rules = {}
    modes = []
    def set_once(target, key, val):
        if key in target and target[key] != val:
            raise ValueError("同一情境有兩個不同的設定，請用分號分開。 / Separate distinct scenarios with a semicolon.")
        target[key] = val
    def costs(m):
        label = m["field"]
        amount = float(m["n"]) * (100 if m["unit"] == "%" else 1)
        key = "slippage_bps" if label in ("滑價", "滑點", "slippage") else "commission_bps"
        if not 0 <= amount <= 100 or (not m["unit"] and amount):
            raise ValueError("單邊成本須為 0–100 基點，請註明基點或 %。 / Specify 0–100 bps per side, with units.")
        set_once(opts, key, round(amount, 10))
        return " "
    fields = r"(?P<field>佣金|手續費|滑價|滑點|commissions?|fees?|slippage)"
    number = r"(?P<n>[+-]?(?:\d+(?:\.\d+)?|\.\d+))"
    unit = r"(?P<unit>基點|個基點|bp[s]?|basis\s+points?|%)?"
    s = re.sub(r"(零|免)\s*(佣金|手續費|滑價|滑點)", r"\2 0 ", s)
    s = re.sub(r"\bzero\s+(commission|fees?|slippage)", r"0 \1", s)
    equal_costs = r"(?:佣金\s*(?:和|與|及|、|,)\s*滑(?:價|點)|滑(?:價|點)\s*(?:和|與|及|、|,)\s*佣金|commission and slippage)\s*(?:各(?:為)?|both|each|均為|同為)\s*"
    s = re.sub(equal_costs + number + r"\s*" + unit,
               lambda m: f"佣金 {m['n']} {m['unit'] or ''} 滑價 {m['n']} {m['unit'] or ''}", s)
    s = re.sub(fields + r"\s*(?:各|為|設為|改為|改成|調至|調到|of|to|=|:)?\s*" + number + r"\s*" + unit, costs, s)
    s = re.sub(number + r"\s*" + unit + r"\s*" + fields, costs, s)
    def dates(m):
        set_once(opts, "start_date", _day(m["a"]))
        set_once(opts, "end_date", _day(m["b"]))
        return " "
    s = re.sub("(?P<a>" + _DATE + ")" + _RANGE + "(?P<b>" + _DATE + ")", dates, s)
    def months(m):
        y = m["year"]
        if y is None:
            bounds = meta(None) if callable(meta) else meta
            if bounds["first_trade_date"][:4] != bounds["last_date"][:4]:
                raise ValueError("請列明月份所屬年份。 / Specify a year for the month range.")
            y = bounds["last_date"][:4]
        m1, m2 = int(m["a"]), int(m["b"])
        set_once(opts, "start_date", date(int(y), m1, 1).isoformat())
        set_once(opts, "end_date", date(int(y), m2, calendar.monthrange(int(y), m2)[1]).isoformat())
        return " "
    s = re.sub(r"(?:(?P<year>\d{4})\s*年\s*)?(?P<a>\d{1,2})\s*月" + _RANGE + r"(?P<b>\d{1,2})\s*月", months, s)
    def rule(pattern, key, val):
        def accept(m):
            set_once(rules, key, val(m) if callable(val) else val)
            return " "
        return re.sub(pattern, accept, s, flags=re.I)
    s = rule(r"每(?:一)?(?:個)?月|月(?:度)?(?:調倉|換倉)|monthly|each month", "rebalance", "monthly")
    s = rule(r"每(?:一)?(?:個)?(?:週|星期)|週(?:調倉|換倉)|weekly|each week", "rebalance", "weekly")
    s = rule(r"(" + _N + r")\s*(?:個)?\s*(?:交易日|日|天|[- ]?(?:trading[- ]?)?(?:sessions?|days?))", "lookback_sessions", lambda m:_count(m[1]))
    def pick(m):
        kind = m[1]
        set_once(rules, "rank_direction", "weakest" if re.search(r"弱|低|尾|末|跌|weak|bottom|worst",kind) else "strongest")
        set_once(rules, "top_k", _count(m[2]))
        return " "
    s = re.sub(r"(最強|最弱|升幅最大|升幅最高|跌幅最大|最差|最低|最高|前|首|尾|末|top|bottom|strongest|weakest|worst)"
               r"\s*(?:的)?\s*(" + _N + r")(?![\d十]|\s*(?:週|周|weeks?))", pick, s)
    s = re.sub(r"(" + _N + r")\s+(strongest|weakest)\b", lambda m: pick((None,m[2],m[1])), s)
    s = rule(r"(?:選擇|選出|挑選|挑|選|揀|pick|select|choose)\s*(" + _N + r")\s*(?:隻|個|名|etfs?)?", "top_k", lambda m:_count(m[1]))
    # A directional phrase can qualify the ranked set even when K is inherited.
    s = rule(r"最弱|跌幅最大|跌幅|weakest|bottom", "rank_direction", "weakest")
    s = rule(r"最強|strongest", "rank_direction", "strongest")
    def half(m):
        first = m[1] or m[3] or m[0]
        qty = m[2] or m[4]
        parts = (["first","last"] if first in ("前後","both") else
                 ["first"] if re.search(r"前|上|first", first) else ["last"])
        for side in parts:
            if (side,qty) not in modes:
                modes.append((side,qty))
        return " "
    s = _HALF.sub(half, s)
    if re.search(r"分段|分兩段|split(?:[- ]period)?",s):
        if not modes:
            modes.extend([("first",None),("last",None)])
        s = re.sub(r"分段|分兩段|split(?:[- ]period)?", " ", s)
    s = re.sub(r"全期\s*(?=雙倍成本|兩倍成本|成本加倍)", "", s)
    if re.search(_FULL, s):
        modes.append(("full",None))
        s = re.sub(_FULL, " ", s)
    if re.search(_DOUBLE,s):
        modes.append(("double",None))
        s = re.sub(_DOUBLE," ",s)
    s = re.sub(r"(?:十一|11)\s*(?:隻|個|只)?\s*(?=(?:美國|美股|板塊|行業|(?:us\s+)?sector|etfs?))|\beleven\s+(?=(?:us\s+)?sector|etfs?)", " ", s)
    remaining = _ALLOW.sub("", s)
    if remaining:
        raise ValueError("未支援或不明的條件 / Unresolved condition: " + remaining[:140])
    if not (opts or rules or modes):
        raise ValueError("請列明要改的排名規則、時段或成本。 / Specify the ranking, period or cost to test.")
    return opts, rules, list(dict.fromkeys(modes))


def _strategy_label(rule, language):
    t = wording(language)
    frequency = t("每週", "weekly") if rule["rebalance"] == "weekly" else t("每月", "monthly")
    direction = t("最強", "strongest") if rule["rank_direction"] == "strongest" else t("最弱", "weakest")
    n, k = rule["lookback_sessions"], rule["top_k"]
    return t(f"{frequency}按 {n} 日升幅選{direction} {k} 隻", f"{frequency}, {k} {direction} by {n}-session price return")


def _base_rows(previous):
    if not previous:
        return []
    state = previous.get("spec") or previous.get("partial") or previous
    return [{k: deepcopy(r[k]) for k in _FIELDS if k in r} for r in state.get("scenarios", [])]


def _clause_rows(clause, previous, meta, language):
    t = wording(language)
    raw = _text(clause)
    matching = [r for r in previous if _text(r["name"]) in raw]
    # Generic full / half / double names also name presets, so let the period parser handle them.
    named = [r for r in matching if not re.fullmatch(_FULL + "|" + _DOUBLE, _text(r["name"]), re.I)
             and not _HALF.fullmatch(_text(r["name"]))]
    if len(named) > 1:
        raise ValueError(t("請為每個指名情境分開列出修改。", "Specify edits for each named scenario separately."))
    if named:
        raw = raw.replace(_text(named[0]["name"]), " ")
    opts, changed, modes = _parse_clause(raw, meta)
    if named:
        bases = named
    elif len(previous) <= 1:
        bases = previous or [{}]
    elif matching and len(matching) == 1:
        bases = matching
    elif re.search(r"所有情境|全部情境|all scenarios", raw):
        bases = previous
    elif previous and not modes and "start_date" not in opts:
        raise ValueError(t("有多個既有情境。請指名要改的情境，或寫「所有情境」。",
                           "Name the scenario to revise, or say 'all scenarios'."))
    else:
        bases = [{}]
    if modes and "start_date" in opts and any(mode in ("first","last") for mode,_ in modes):
        raise ValueError(t("請分開列明分段測試與自選時段。","Separate preset halves from explicit date windows."))
    rows = []
    for base in bases:
        rule = normalize_strategy(dict(normalize_strategy(base.get("strategy")), **changed))
        coverage = meta(rule) if callable(meta) else meta
        first, last = coverage["first_trade_date"], coverage["last_date"]
        trades = coverage["rebalance_dates"]
        for mode, qty in modes or [("inherit", None)]:
            commission = opts.get("commission_bps", base.get("commission_bps", 5))
            slip = opts.get("slippage_bps", base.get("slippage_bps", 5))
            if mode == "double":
                commission, slip = commission * 2, slip * 2
            start, end = opts.get("start_date", base.get("start_date", first)), opts.get("end_date", base.get("end_date", last))
            name = base.get("name", t("全期","Full period"))
            if mode in ("full", "double"):
                name = t("全期","Full period") if mode == "full" else t("雙倍成本","Double costs")
                if "start_date" not in opts and not base:
                    start, end = first, last
            if mode in ("first","last"):
                if not coverage.get("split_second_start"):
                    raise ValueError(t("行情不足以分成兩段。", "Insufficient history for two periods."))
                middle = trades.index(coverage["split_second_start"])
                actual = middle if mode == "first" else len(trades) - middle
                if qty and (int(qty) != actual or rule["rebalance"] != "weekly"):
                    raise ValueError(t("所要求的週數與這套策略的歷史分段不符，請指定起訖日期。",
                                       "The requested week count differs from this history; specify the date range."))
                start, end = (first, coverage["split_first_end"]) if mode == "first" else (coverage["split_second_start"], last)
                name = t("前段","First half") if mode == "first" else t("後段","Last half")
                if rule["rebalance"] == "weekly":
                    name = t(f"前 {actual} 週",f"First {actual} weeks") if mode == "first" else t(f"後 {actual} 週",f"Last {actual} weeks")
            elif mode == "inherit" and ("start_date" in opts or changed and not base):
                name = f"{start} – {end}" if "start_date" in opts else _strategy_label(rule, language)
            if start < coverage.get("history_start", first) or end > last or start > end or not any(start <= d <= end for d in trades):
                raise ValueError(t(f"{start} 至 {end} 沒有合適的完整時段。可用建倉日從 {first} 起，行情截至 {last}。",
                                   f"Invalid period {start} to {end}. Eligible entries begin {first}; coverage ends {last}."))
            if max(commission, slip) > 100:
                raise ValueError(t("單邊成本上限為 100 基點。","Each cost must be at most 100 bps per side."))
            row = dict(name=name, start_date=start, end_date=end, commission_bps=commission, slippage_bps=slip)
            if rule != normalize_strategy():
                row["strategy"] = rule
            rows.append(row)
    return rows


def prepare(question, previous, meta, language="zh-Hant"):
    t = wording(language)
    bases = _base_rows(previous)
    try:
        if bases:
            # The coordinator already bound this reference to an immutable saved record.
            question = re.sub(r"(?i)(?<![a-z0-9])qc-[0-9a-f]{8,64}(?![a-z0-9])", " ", question)
            question = re.sub(r"(?:沿用|使用|用|按|以)?(?:最近|上一次|上次|已儲存|已保存|已存)(?:的)?|沿用|"
                              r"\b(?:reuse|use|using) (?:the )?(?:previous|saved|last)(?:ly saved)?\b", " ", question, flags=re.I)
        with_prior = re.compile(r"(?:和|跟|與|及)(?:原本|原來|之前|原|上一個)(?:的)?(?:策略|設定|情境)(?:一起|作|做)?比(?:較)?|"
                                r"compare (?:it |this )?(?:with|against) (?:the )?(?:previous|original) (?:strategy|scenario)", re.I)
        include_prior = with_prior.search(question) is not None
        if include_prior and len(bases) != 1:
            raise ValueError(t("請先選定一個要比對的原策略。","Select one original strategy for this comparison."))
        clauses = re.split(r"[;；\n]+|[,，]\s*(?=再(?:跑|回測|測試)\s*[0-9])", with_prior.sub(" ",question).strip())
        rows = deepcopy(bases) if include_prior else []
        for clause in filter(str.strip, clauses):
            parts = re.split(r"(?:\bversus\b|\bvs\.?\b|對比|和|以及|與)\s*(?=(?:每週|每月|weekly|monthly))",clause,flags=re.I)
            for part in parts:
                new_rows = _clause_rows(part, bases, meta, language)
                if include_prior and len(new_rows) == 1 and new_rows[0]["name"] == bases[0]["name"]:
                    r = new_rows[0]
                    r["name"] = (_strategy_label(normalize_strategy(r.get("strategy")), language)
                                 if r.get("strategy") != bases[0].get("strategy")
                                 else t("新設定","Revised settings"))
                rows.extend(new_rows)
        if not 1 <= len(rows) <= 8:
            raise ValueError(t("一次可比較 1 至 8 個情境。", "Choose one to eight scenarios."))
        names = set()
        for row in rows:
            name, n = row["name"], 2
            while row["name"].casefold() in names:
                row["name"] = f"{name} ({n})"
                n += 1
            names.add(row["name"].casefold())
    except (ValueError, KeyError) as exc:
        help_text = t("請列明 11 隻板塊 ETF 的排名方向、持有數量、回看期、週/月調倉、日期或成本。多個自訂情境可用分號分開。",
                      "Specify the sector ETF ranking, number held, lookback, weekly/monthly schedule, dates or costs. Separate custom scenarios with semicolons.")
        return {"status":"clarify","spec":None,"partial":{"scenarios":bases},"draft_source":"qlib_comparison",
                "message":str(exc) + "\n\n" + help_text}
    lines = [t("**Qlib 組合比較草稿**","**Qlib portfolio comparison draft**"), "",
             t("每個情境以 100,000 美元獨立起步。11 隻板塊 ETF 按收市價升幅排序，選中標的等權，下一調倉日開市成交。基準為全部 11 隻期初等權持有，及按相同頻率恢復等權。",
               "Each scenario starts with USD 100,000. Rank eleven sector ETFs by closing-price return, equal-weight the selected names and trade at the next rebalancing open. Compare with holding all eleven and with rebalancing all eleven at the same frequency."), ""]
    for row in rows:
        fee, slip = row["commission_bps"], row["slippage_bps"]
        lines.append(f"- {row['name']} · {row['start_date']} – {row['end_date']} · " +
                     _strategy_label(normalize_strategy(row.get("strategy")), language) + " · " +
                     t(f"單邊佣金 {fee:g}、滑價 {slip:g} 基點",f"commission {fee:g} bps, slippage {slip:g} bps per side"))
    lines.extend(["",t("請核對並確認回測。","Review and confirm the backtest.")])
    return {"status":"ready","spec":{"kind":METHOD,"scenarios":rows},"partial":{},
            "draft_source":"qlib_comparison","message":"\n".join(lines)}


def _selected(result, question):
    rows = result["scenarios"]
    text = re.sub(r"\s+", "", _text(question))
    text = re.sub(r"前後(\d+)週",r"前\1週和後\1週",text)
    names = [(re.sub(r"\s+", "", _text(r["name"])),r) for r in rows]
    matched = []
    for name, row in sorted(names, key=lambda item: -len(item[0])):
        if name and name in text:
            matched.append(row)
            text = text.replace(name, " ")
    requested = False
    for mode, pattern in (("double", _DOUBLE),("full", _FULL),("first",r"前半|上半|前\d+週|firsthalf|first\d+weeks"),
                          ("last",r"後半|下半|後\d+週|lasthalf|secondhalf|last\d+weeks")):
        alias = re.search(pattern,text,re.I)
        if not alias:
            continue
        requested = True
        count = re.search(r"\d+",alias[0])
        for name,row in names:
            name_pattern = {"double":r"雙倍|兩倍|double","full":r"^全期$|^fullperiod$|baseline|original",
                            "first":r"前|上半|first","last":r"後|下半|last|second"}[mode]
            if count and row.get("decisions") != int(count[0]):
                continue
            if re.search(name_pattern,name,re.I) and row not in matched:
                matched.append(row)
    return [r for r in rows if r in matched] if requested or matched else rows


def summarize(result, question="", language="zh-Hant"):
    t = wording(language)
    rows = _selected(result, question)
    lines = [t("**已保存的 Qlib 組合比較**", "**Saved Qlib portfolio comparison**"), ""]
    for row in rows:
        books = row["strategies"]
        ranked = next(k for k in books if k.startswith("ranked"))
        reset = next(k for k in books if k not in (ranked, "equal_hold"))
        metrics = books[ranked]["metrics"]
        rule = normalize_strategy(row.get("strategy"))
        names = {ranked:t("排名組合","ranked portfolio"),"equal_hold":t("11 隻期初等權持有","buy and hold all eleven"),
                 reset:t("11 隻定期等權","rebalance all eleven")}
        returns = {k:books[k]["metrics"]["return_pct"] for k in names}
        winners = [names[k] for k in names if abs(returns[k] - max(returns.values())) < 1e-9]
        diff = returns[ranked] - returns["equal_hold"]
        costs = t(f"單邊佣金 {row['commission_bps']:g}、滑價 {row['slippage_bps']:g} 基點",
                  f"commission {row['commission_bps']:g} bps, slippage {row['slippage_bps']:g} bps per side")
        lines.append(f"**{row['name']}** · {row['start']} – {row['end']} · {_strategy_label(rule,language)} · {costs}")
        lines.append(" · ".join(f"{name} {returns[k]:+.2f}%" for k,name in names.items()))
        lines.append(t(f"排名組合相對期初持有 {diff:+.2f} 個百分點，最高扣成本回報為{'、'.join(winners)}。",
                       f"The ranked portfolio differs from buy and hold by {diff:+.2f} pp. Highest net return goes to {', '.join(winners)}."))
        lines.append(t(f"排名組合最大回撤 {metrics['max_drawdown_pct']:.2f}%，佣金與滑價合計 US${metrics['total_cost']:,.2f}。",
                       f"Ranked max drawdown {metrics['max_drawdown_pct']:.2f}%, fees and slippage US${metrics['total_cost']:,.2f}."))
        if re.search(r"回撤|drawdown|費用多少|交易成本多少|成交筆數|fill count|how much.*cost", question,re.I):
            for k in ("equal_hold", reset):
                m = books[k]["metrics"]
                lines.append(t(f"{names[k]}最大回撤 {m['max_drawdown_pct']:.2f}%，總成本 US${m['total_cost']:,.2f}，成交 {m['trade_count']} 筆。",
                               f"{names[k]} had a {m['max_drawdown_pct']:.2f}% maximum drawdown, US${m['total_cost']:,.2f} in trading costs and {m['trade_count']} fills."))
        lines.append("")
    if not rows:
        return t("這次比較沒有相關情境。","No matching scenarios in this comparison.")
    if len(rows) > 1 and len({(r["start"],r["end"]) for r in rows}) == 1:
        def score(row):
            return next(v["metrics"]["return_pct"] for k,v in row["strategies"].items() if k.startswith("ranked"))
        best = max(map(score,rows))
        winners = ", ".join(r["name"] for r in rows if abs(score(r)-best) < 1e-9)
        lines.append(t(f"相同實際時段內，排名組合回報最高的情境為 {winners}（{best:+.2f}%）。",
                       f"Highest ranked-portfolio return over this same period: {winners} ({best:+.2f}%)."))
        if len(rows) == 2:
            delta = score(rows[1])-score(rows[0])
            lines.append(t(f"兩情境的排名組合回報差距（{rows[1]['name']} 減 {rows[0]['name']}）為 {delta:+.2f} 個百分點。",
                           f"The ranked return for {rows[1]['name']} minus {rows[0]['name']} is {delta:+.2f} percentage points."))
    return "\n\n".join(line for line in lines if line)
