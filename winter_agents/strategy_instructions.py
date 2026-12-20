"""Translate bounded bilingual trading instructions into the existing daily-bar draft.

Document excerpts are ordinary untrusted inputs. Only known settings and complete
conditions are translated. The same validation and execution language applies to
all origins. There is no code generation or inference of missing signals.
"""
from __future__ import annotations

from copy import deepcopy
import re

from . import idea_compiler, strategy_rules as rules
from .output_language import wording
from .rule_expression import canonical_expression


_CASH = (r"(?:初始|起始|開始|起步|投入|啟動)(?:投入)?(?:資金|資本|現金|本金)|本金|資金|"
         r"(?:starting|initial|seed)\s*(?:capital|cash|balance|equity|funds)|start(?:ing)? with|capital")
_EXIT = {
    "trailing_stop_pct": r"(?:移動|跟蹤|追蹤|追隨|動態)(?:式)?止(?:損|蝕)|trailing[ -]stop(?:[ -]loss)?",
    "stop_loss_pct": r"(?:固定)?(?:止損|止蝕|停損)|stop[ -]?loss",
    "take_profit_pct": r"(?:固定)?(?:止盈|止賺|止贏|停利)|take[ -]?profit|profit target",
}
_HOLD = (r"(?:最(?:多|長|大)|上限)?(?:持有|持倉)(?:期限|時間|期|天數|日數)?(?:最多|上限|不超過|滿)?|"
         r"(?:max(?:imum)?[ -]?)?holding (?:period|days|time)|hold(?: for)?(?: up to)?|(?:sell|exit) after")
_OOS = r"(?:樣本外|留出)(?:期(?:間)?|集)?|(?:驗證|測試)(?:期(?:間)?|集)|out[ -]of[ -]sample|holdout|\boos\b|split date"
_BENCH = r"(?:比較|對照)?基準(?:代號|指數|標的)?|benchmark(?: ticker)?"
_VALUE = r"\s*(?:改為|改成|改用|改至|調整為|設為|設定為|設定|使用|選用|為|用|是|從|自|=|:|of|at|from|to|is)?\s*"
_NUM = r"\d+(?:\.\d+)?"
_WHEN = r"(?:個?交易日|個?交易天|日|天|期|[- ]?(?:trading )?(?:sessions?|days?|bars?))"
_DAY = r"(\d{4}-\d{2}-\d{2})"
_END = r"(?:\s*(?:之?後|時)?(?:即|就|再)?(?:賣出|出場|平倉|離場|退出|清倉))?"
_EDIT = r"(?:(?:請(?:幫我)?|幫我|please\s+)?(?:把|將|改用|改成|使用|採用|設置|加上|加入|另加|add |set |change |use )?\s*)"
_EXTRA = re.compile(rf"(?:{'|'.join(_EXIT.values())}|{_HOLD}|{_OOS}|{_BENCH}|初始資|起始資|本金|"
                    r"initial (?:capital|cash)|starting (?:capital|cash)|資金\s*\d|"
                    r"止賺|滑點|倉位|佣金|手續費|滑價|commission|slippage|allocation|position size)")


_CHARS = str.maketrans("资损蚀样准费踪万验证档并将从实读转达内际间长调参模计时则仓现", "資損蝕樣準費蹤萬驗證檔並將從實讀轉達內際間長調參模計時則倉現")


def _normal(text):
    s = rules._normalize(text).translate(_CHARS).replace("≥", ">=").replace("≤", "<=")
    return re.sub(r"[ \t]+", " ", s)


def wants_compiler(text):
    """Narrow opt-in. Leave general questions about indicators to the chat agent."""
    s = _normal(text)
    if re.search(r"^(?:請)?\s*(?:解釋|介紹|教我|甚麼是|什麼是|what (?:is|are)|explain)", s) and not re.search(r"回測|backtest", s):
        return False
    return bool(_EXTRA.search(s) or (
        re.search(r"rsi|ema|sma|均線|移動平均|金叉|死叉|break(?:out|s? (?:above|below))|突破|跌破|新高|新低|"
                  r"\b(?:entry|exit|buy|sell|moving average|cross(?:es)?)\b", s)
        and (rules._ACTION.search(s) or re.search(r"回測|策略|backtest|strategy", s))))


def _settings(s, issues, t):
    """Separate request settings from signal clauses before ticker extraction."""
    settings = {}
    # Preserve the difference between "stop loss or take profit" and a
    # dangling conjunction on a signal. Input text cannot contain this marker.
    marker = "\u0000"
    s = s.replace(marker, " ")

    def put(key, value):
        if key in settings and settings[key] != value:
            issues.append(t(f"{key} 同時指定了 {settings[key]} 和 {value}，請選一個值。",
                            f"Choose one value for {key}: {settings[key]} or {value}."))
        settings[key] = value
        return marker if key in rules.RISK_EXITS else " "

    def cash(m):
        value = float(m[1].replace(",", ""))
        return put("initial_cash", value * {"萬": 10000, "k": 1000}.get(m[2], 1))

    # Currency and thousands separators are allowed only in the cash setting.
    amount = r"(?:us\$|usd|\$|美元|美金)?\s*((?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?)\s*([萬k])?\s*(?:美元|美金|usd)?"
    s = re.sub(rf"{_EDIT}(?:{_CASH}){_VALUE}{amount}", cash, s)
    s = re.sub(rf"(?:使用|用|以|with )\s*{amount}\s*(?:作為|當作|as )?(?:初始資金|本金|資金|initial capital)", cash, s)
    s = re.sub(rf"{_EDIT}(?:{_OOS})\s*(?:開始日?|起始日?|首日|分割日|start(?:ing)?(?: date)?)?"
               rf"{_VALUE}{_DAY}(?:\s*(?:起|開始|之後))?", lambda m: put("split_date", m[1]), s)
    s = re.sub(rf"(?:從|自|from)?\s*{_DAY}\s*(?:起|開始)?(?:作為|為|當作|用作|算作|as )\s*(?:{_OOS})",
               lambda m: put("split_date", m[1]), s)
    ticker = r"(?:us\.)?([a-z]{1,6})(?![a-z0-9_]|\.[a-z0-9])"
    s = re.sub(rf"{_EDIT}(?:{_BENCH}){_VALUE}{ticker}", lambda m: put("benchmark", m[1].upper()), s)
    s = re.sub(rf"(?:使用|採用|以|用|use )?\s*{ticker}\s*(?:作為|為|當作|做|作|as )\s*(?:比較)?(?:{_BENCH})",
               lambda m: put("benchmark", m[1].upper()), s)
    for key, label in _EXIT.items():
        def percent(m):
            return put(key, float(m[1]))
        s = re.sub(rf"{_EDIT}(?:{label}){_VALUE}({_NUM})\s*%{_END}", percent, s)
        s = re.sub(rf"{_EDIT}({_NUM})\s*%\s*(?:的)?(?:{label})(?!{_VALUE}\d){_END}", percent, s)
    s = re.sub(rf"{_EDIT}(?:{_HOLD}){_VALUE}(\d+)\s*{_WHEN}{_END}",
               lambda m: put("max_holding_days", int(m[1])), s)
    s = re.sub(rf"(?<={marker})\s*(?:或是|或者|或|及|和|與|or|and)\s*(?={marker})", " ", s)
    s = s.replace(marker, " ")
    # The legacy compiler retains its own duplicate detection and basis point conversion.
    s = re.sub(r"滑點|滑差", "滑價", s)
    s = re.sub(r"\b(?:basis points?|bp)\b", "bps", s)
    s = re.sub(r"\bposition(?! size)\s*(?=[:=]?\s*\d)", "position size ", s)
    s = re.sub(rf"({_NUM}\s*%)\s*(?:的)?(倉位|配置比例|position size|allocation)(?!{_VALUE}\d)", r"\2 \1", s)
    s = re.sub(rf"({_NUM}\s*(?:%|bps|基點))\s*(佣金|滑價|手續費|commission|slippage)(?!{_VALUE}\d)", r"\2 \1", s)
    s = re.sub(rf"(?:回測)?(?:期間|區間|日期|日期範圍|時間)?\s*[:=]?\s*{_DAY}\s*(?:至|到|to|through|~|—|–|\s-\s)\s*{_DAY}",
               r" \1 至 \2 ", s)
    s = re.sub(r"(?:回測)?(?:區間|期間|from|從|自)?\s*(\d{4})\s*年?\s*(?:至|到|to|through|~|—|–|-)\s*(\d{4})(?:\s*年)?(?!\d|-\d)",
               r" \1-01-01 至 \2-12-31 ", s)
    return s, settings


def extract_settings(text):
    """Extract explicit study parameters only, retaining factor names, weights and cadence."""
    issues = []
    s, values = _settings(_normal(text), issues, wording("zh-Hant"))
    units = r"(?:%|基點|bps?)"
    labels = (r"(?:目標)?(?:持倉比例|目標配置|倉位|部位|配置比例|持倉比重)|"
              r"(?:每邊|單邊)?(?:佣金|手續費|滑價)|(?:target )?(?:allocation|position size|weight)|"
              r"(?:commission|slippage)(?: per side)?")
    # Only run the legacy parameter parser on labelled costs and date ranges.
    # In particular, a bare 60% in an idea may be a factor weight.
    pattern = (rf"(?:把|將)?\s*(?:{labels}){_VALUE}{_NUM}\s*{units}|"
               rf"(?:回測(?:區間|期間)|區間|期間|from|自|從)?\s*{_DAY}\s*至\s*{_DAY}")
    def read(match):
        parsed = {}
        rest = rules._settings(match[0], parsed, {}, issues)
        for key, value in parsed.items():
            if key in values and values[key] != value:
                issues.append(f"{key}: {values[key]} / {value}")
            values[key] = value
        return rest
    return re.sub(pattern, read, s), values, issues


_OPERATORS = {
    "cross_above": r"上穿|升穿|向上穿越|突破|cross(?:es)? (?:above|over)|breaks? above|rises? above",
    "cross_below": r"下穿|跌穿|向下穿越|跌破|cross(?:es)? (?:below|under)|breaks? below|falls? below",
    ">=": r">=|不低於|大於等於|高於或等於|至少|at least",
    "<=": r"<=|不高於|小於等於|低於或等於|不超過|at most",
    ">": r">|大於|高於|高過|超過|站上|above|greater than|higher than|over",
    "<": r"<|小於|低於|低過|少於|below|less than|lower than|under",
}
_COMPARE = re.compile(r"(.+?)\s*(?:\bis\s+)?(" + "|".join(_OPERATORS.values()) + r")\s*(.+)")
_INDICATOR = r"(?:rsi|ema|sma|ma|均線|指數移動平均線|指數均線|指數平均線|移動平均線|moving average|simple moving average|exponential moving average)"
_PERIOD = rf"(?:({_INDICATOR})\s*(?:\(\s*(\d+)\s*\)|(\d+))|(\d+)\s*{_WHEN}\s*({_INDICATOR}))"
_HIGH_LOW = rf"(?:(?:近|過去|之前|前|最近|prior|previous|past|last)\s*)?(\d+)\s*{_WHEN}\s*(?:的)?(新?高(?:點|位)?|新?低(?:點|位)?|最高價?|最低價?|high|low)"
_ENTER = r"(?:買入|買進|建倉|入場|進場|做多|開倉|買|buy|enter(?: long)?|entry|go long)"
_LEAVE = r"(?:賣出|平倉|出場|退出|離場|清倉|賣|sell|exit(?: long)?|liquidate)"


def _term(phrase, period):
    phrase = re.sub(r"^(?:the|its) +", "", phrase.strip())
    if phrase == "rsi":
        return f"rsi(close, {period})" if period else None
    if match := re.fullmatch(_PERIOD, phrase):
        name = match[1] or match[5]
        window = match[2] or match[3] or match[4]
        fn = ("ema" if name.startswith(("ema", "指數", "exponential")) else "rsi" if name == "rsi" else "sma")
        return f"{fn}(close, {window})"
    if match := re.fullmatch(_HIGH_LOW, phrase):
        fn = "highest(high" if re.search(r"高|high", match[2]) else "lowest(low"
        return f"lag({fn}, {match[1]}), 1)"
    if phrase in ("price", "it"):
        return "close" if phrase == "price" else None
    return idea_compiler._term(phrase)


def _atom(phrase, period):
    if re.fullmatch(rf"(?:突破|跌破|breaks? above|breaks? below)\s*(?:the )?{_HIGH_LOW}", phrase):
        phrase = "close " + phrase
    if match := _COMPARE.fullmatch(phrase):
        left, op, right = match.groups()
        left, right = _term(left, period), _term(right, period)
        if left and right:
            symbol = next(k for k, pat in _OPERATORS.items() if re.fullmatch(pat, op))
            if left.startswith("rsi(") and re.fullmatch(_NUM, right) and float(right) > 100:
                raise ValueError("RSI threshold must be between 0 and 100")
            if symbol.startswith("cross_"):
                if right.startswith(("lag(highest(", "lag(lowest(")) and re.search(r"突破|跌破|break", op):
                    symbol = ">" if symbol == "cross_above" else "<"
                else:
                    return f"{symbol}({left}, {right})"
            return f"{left} {symbol} {right}"
    return idea_compiler.compile_condition(phrase)["expr"]


def _translate(clause, period, implicit):
    """Translate complete clauses or leave them intact for existing clarification."""
    clean = rules._clean_clause(clause)
    action = re.fullmatch(rf"({_ENTER}|{_LEAVE})\s*(.+)", clean)
    if action:
        verb, phrase = action.groups()
    elif action := re.fullmatch(rf"(.+?)\s*({_ENTER}|{_LEAVE})", clean):
        phrase, verb = action.groups()
    else:
        return clause
    phrase = re.sub(r"^(?:(?:條件|訊號|rule|signal)\s*)?(?:改為|改成|為|是|[:=])?\s*(?:當|若|如果|when |if )?\s*", "", phrase)
    phrase = re.sub(r"(?:的時候|時就|時才|之後|時|才|就|則|便|後)$", "", phrase).strip()
    if implicit and re.fullmatch(r"(?:" + "|".join(_OPERATORS.values()) + rf")\s*{_NUM}", phrase):
        phrase = "rsi " + phrase
    # Native SMA crossovers retain their existing typed representation and edits.
    if rules._parse_condition(phrase, {}) or not re.search(
            r"rsi|ema|指數|ma\b|exponential|突破|跌破|break|high|low|新高|新低|均線", phrase):
        return clause
    parts = re.split(r"\s*(並且|而且|以及|同時|且|\band\b|或者|或是|或(?!等於)|\bor\b)\s*", phrase)
    try:
        translated = []
        for index, part in enumerate(parts):
            if index % 2:
                translated.append("or" if part.startswith("或") or part == "or" else "and")
            else:
                translated.append("(" + _atom(part.strip(), period) + ")")
        formula = canonical_expression(" ".join(translated))
    except (ValueError, RecursionError):
        return clause
    return ("buy " if re.fullmatch(_ENTER, verb) else "sell ") + formula


def _clauses(s, context):
    # Protect the exchange prefix from sentence splitting, including US.MA.
    s = re.sub(r"(?<![a-z0-9_])us\.([a-z]{1,6})(?![a-z0-9_])", r"$\1", s)
    s = re.sub(r"\b(?:using|with)\s+(?:a |the )?(?:dual )?(?:moving average|sma) crossover\b",
               ", dual moving average crossover", s)
    s = re.sub(r"(?<=\d)\.(?=\s+[a-z])", ";", s)
    s = re.sub(r"\b(?:and|then)\s+(?=(?:buy|sell|enter|exit)\b)", ",", s)
    s = re.sub(r"([^,;。：、\s]\s*(?:買入|賣出|進場|出場))\s*(?:並|再|然後)?\s*(?=(?:若|當|否則|下穿|跌破|rsi|高於|低於))", r"\1,", s)
    s = re.sub(r"[,、]\s*(?:才|便|則|就)?\s*(?=(?:" + _ENTER + "|" + _LEAVE + r")(?:\s*[,、;。.!]|\s*$))", " ", s)
    s = re.sub(r"(?<![a-z])(?:go long|liquidate)\b", lambda m: "buy" if m[0] == "go long" else "sell", s)
    s = re.sub(r"\b(buy|enter|entry|sell|exit)(?:\s+(?:condition|rule|signal))?\s*[:=]\s*", r"\1 ", s)
    s = re.sub(r"(?<![a-z])(\d+)[ -]period\s+", r"\1-day ", s)
    symbols = set(rules.available_symbols())
    s = re.sub(r"\b(buy|sell|enter|exit)\s+([a-z]{1,6})\s+(?=when|if)",
               lambda m: f"{m[2]}, {m[1]} " if m[2].upper() in symbols else m[0], s)
    # A ticker in front of a comparison belongs to the whole request.
    def leading(m):
        return m[0].strip() + ", " if rules._traded_symbol(m, symbols) else m[0]
    s = re.sub(r"(?<![a-z0-9_])\$?([a-z]{1,6})\s+(?=(?:rsi|sma|ema|buy|sell|enter|exit|go long))", leading, s)
    explicit = {int(m[1] or m[2] or m[3]) for m in re.finditer(
        rf"(?<![a-z])rsi\s*(?:\(\s*(\d+)\s*\)|(\d+))|(\d+)\s*{_WHEN}\s*rsi", s)}
    if explicit:
        context["rsi_period"] = next(iter(explicit)) if len(explicit) == 1 else None
    period = context.get("rsi_period", 14)
    implicit = bool(period and "rsi" in s and not re.search(r"ema|sma|均線|成交量|volume|macd|close|收盤|收市", s))
    return ", ".join(_translate(clause.strip(), period, implicit) for clause in idea_compiler.split_clauses(s))


_DOCUMENT = r"(?:這份|本份|這個|此份|這|此|該|上傳的?|附件中的?)?\s*(?:pdf|文件|附件|文檔|論文|研報|報告)"
_DRAFT_REQUEST = re.compile(
    r"(?:只(?:要|需|做)?|僅)(?:給我|幫我|生成|擬定|整理|一份|一個|策略){0,3}草[稿案]|"
    r"(?:先)?(?:不要|不用|不必|別|暫不)(?:進行|執行|歷史)?回測|"
    r"\b(?:draft only|only (?:a )?draft|no backtest|do not backtest)\b")
_WRAPPER = re.compile(
    rf"^(?:(?:請(?:你)?(?:幫我)?|幫我|麻煩|我想(?:要)?|自動|直接|僅|只要|只做|先|並(?:且)?|及|然後|再|"
    rf"按照|根據|參考|依照|依據|按|依|照|把|將|從|用|讀取|閱讀|分析|提取|抽取|擷取|"
    rf"{_DOCUMENT}|中(?:的)?|內容|裡(?:的)?|內(?:的)?|的|生成|建立|設計|產生|轉為|轉成|變成|"
    rf"可(?:以)?回測的|交易規則|買賣規則|交易策略|規則|策略|進行|執行|跑(?:一次)?|做|歷史|回測|"
    rf"一個|一套|一份|標的(?:為|是|改為)?|"
    rf"\b(?:please|using|use|the|a|an|from|this|that|attached|attachment|uploaded|document|pdf|"
    rf"generate|build|extract|and|create|derive|convert|into|trading|strategy|rules|run|backtest|for|on|ticker|symbol)\b)"
    rf"\s*[:：]?\s*)+")


def _stage(text, previous, language, *, document=False, source=False):
    t = wording(language)
    issues = []
    s = _normal(text).strip().replace("\n", ";")
    if not source:
        # Routing still receives the original instruction. This directive is not
        # part of the executable rule or authorization to run a backtest.
        s = _DRAFT_REQUEST.sub(" ", s).strip(" ,:;、。")
    s, settings = _settings(s, issues, t)
    if document or (not source and re.search(r"以下(?:的)?(?:文字|規則|條件)|這段(?:話|文字)", s)):
        s = re.sub(r"以下(?:的)?(?:文字|規則|條件)|這段(?:話|文字)", "文件", s)
        s = _WRAPPER.sub("", s.lstrip())
    else:
        s = re.sub(r"^(?:請(?:幫我)?|幫我|請你|麻煩)?\s*(?:生成|建立|設計)(?:一個|一套)?(?:交易)?策略(?:並(?:且)?)?(?:進行)?(?:歷史)?回測", "", s)
    seed = deepcopy(previous or {})
    partial = seed.get("partial") or seed.get("spec") or rules._DEFAULT.copy()
    partial.update(settings)
    if rules.RISK_EXITS.intersection(partial):
        partial.setdefault("exit", {"kind": "risk_only"})
    seed["partial"] = partial
    context = seed.setdefault("context", {})
    clean = _clauses(s, context)
    draft = rules.draft_strategy(clean, previous=seed, output_language=language)
    if issues:
        draft["issues"].extend(issues)
        draft["unparsed"].extend(issues)
        draft.update(spec=None, status="clarify", message="\n\n".join(
            [t("請核對有衝突的參數。", "Resolve the conflicting settings."), *draft["issues"]]))
    return draft


def compile_request(text, *, source_text="", output_language="zh-Hant", previous=None):
    """Compile a document once, then apply reader instructions to the latest draft."""
    base = previous
    if source_text and not ((base or {}).get("partial") or (base or {}).get("spec")):
        base = _stage(source_text, None, output_language, source=True)
    return _stage(text, base, output_language, document=bool(source_text))

