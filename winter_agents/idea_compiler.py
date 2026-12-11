"""Compile local price/volume language into the same bounded expressions that are reviewed and executed."""
from __future__ import annotations

import re

from .output_language import wording


class NeedDetail(ValueError):
    def __init__(self, slot, fragment, zh, en):
        self.slot = slot
        self.fragment = fragment
        self.wording = (zh, en)
        super().__init__(zh)

    def for_draft(self, side, clause, language):
        return {"side": side, "slot": self.slot, "fragment": self.fragment, "clause": clause,
                "prompt": wording(language)(*self.wording)}


_FIELDS = {
    "close": r"收[市盤](?:價|價格)?|股價|價格|close|closing price",
    "open": r"開[市盤](?:價|價格)?|open|opening price",
    "high": r"最?高價|日內高[點價]|high",
    "low": r"最?低價|日內低[點價]|low",
    "volume": r"成交量|交易量|量|volume",
    "spy_close": r"spy\s*(?:的)?\s*(?:收[市盤]價|close)",
}
_NUM = r"\d+(?:\.\d+)?"
_DAYS = r"(?:個?交易日|個?交易天|日|天|期|[- ]?(?:trading )?(?:sessions?|days?))"
_WINDOW = rf"(\d+)\s*{_DAYS}"
_ROLL = r"最高|最大|最低|最小|平均|均"
_OP = (r"不少於|不低於|不超過|不高於|大於等於|小於等於|大於或等於|小於或等於|高於或等於|低於或等於|"
       r"上穿|下穿|升穿|跌穿|突破|跌破|高於|大於|超過|高過|高出|低於|小於|低過|少於|等於|至少|最多|"
       r"cross(?:es)?\s+(?:above|below)|breaks?\s+(?:above|below)|(?:is\s+)?(?:at least|at most|above|below|greater than|less than)|>=|<=|==|!=|>|<")
_FULL = re.fullmatch
_AND = r"\s*(?:並且|而且|以及|同時|且|\band\b)\s*"
_OR = r"\s*(?:或者|或是|或(?!等於)|\bor\b)\s*"
_WEEKDAYS = {"一":1, "二":2, "三":3, "四":4, "五":5, "六":6, "日":7, "天":7,
             "monday":1, "tuesday":2, "wednesday":3, "thursday":4, "friday":5}


def _field(text):
    return next((key for key, regex in _FIELDS.items() if _FULL(regex, text.strip())), None)


def _term(text):
    """Numeric phrases with explicit rolling-window endpoints and scale."""
    text = text.strip()
    field = _field(text)
    if field:
        return field
    if _FULL(_NUM, text):
        return text
    m = (_FULL(rf"(.+?)(?:\s*的\s*|\s*)({_NUM})\s*(?:倍|times)", text) or
         _FULL(rf"(.+?)\s*(?:乘以|\*)\s*({_NUM})", text))
    if m:
        lhs = _term(m[1])
        if lhs:
            return f"({lhs} * {m[2]})"
    if m := _FULL(rf"({_NUM})\s*(?:倍\s*(?:於|的)?|times\s+)\s*(.+)", text):
        rhs = _term(m[2])
        if rhs:
            return f"({m[1]} * {rhs})"
    if m := _FULL(rf"(\d+)\s*{_DAYS}\s*前(?:的)?\s*(.+)", text):
        field = _field(m[2])
        if field:
            return f"lag({field}, {m[1]})"
    if m := _FULL(r"(?:昨日|昨[天日]|上個交易日|上一個交易日|前一個交易日|前一日|previous session(?:'s)?)\s*(?:的)?\s*(.+)", text):
        field = _field(m[1])
        if field:
            return f"lag({field}, 1)"
    if m := _FULL(rf"(?:過去|前|上|最近|近)\s*{_WINDOW}\s*(?:的)?\s*({_ROLL})\s*(?:的)?\s*(.+)", text):
        field = _field(m[3])
        if field:
            fn = "highest" if m[2] in ("最高", "最大") else "lowest" if m[2] in ("最低", "最小") else "sma"
            return f"lag({fn}({field}, {m[1]}), 1)"
    if m := _FULL(rf"(過去|前|近|最近)?\s*{_WINDOW}\s*(?:的)?\s*(?:(均量|平均量|平均成交量|均線|移動平均線|平均線|新高|新低|最高價|最低價))", text):
        window, name = m[2], m[3]
        fn, field = {"均量":("sma","volume"), "平均量":("sma","volume"), "平均成交量":("sma","volume"),
                     "均線":("sma","close"), "移動平均線":("sma","close"), "平均線":("sma","close"),
                     "新高":("highest","high"), "新低":("lowest","low"), "最高價":("highest","high"), "最低價":("lowest","low")}[name]
        value = f"{fn}({field}, {window})"
        return f"lag({value}, 1)" if m[1] or fn != "sma" else value
    if m := _FULL(rf"(?:the\s+)?(highest|lowest|average|mean)\s+(close|high|low|volume|open)\s+(?:of|over|in)\s+(?:the\s+)?(?:previous|prior|past)\s+{_WINDOW}", text):
        fn = {"highest":"highest","lowest":"lowest","average":"sma","mean":"sma"}[m[1]]
        return f"lag({fn}({m[2]}, {m[3]}), 1)"
    if m := _FULL(rf"{_WINDOW}\s+(?:sma|moving average)", text):
        return f"sma(close, {m[1]})"
    return None


def _comparison(s):
    comparison = _FULL(rf"(.+?)\s*({_OP})\s*(.+)", s)
    if not comparison:
        return None
    left, op, right = comparison.groups()
    lhs, rhs = _term(left), _term(right)
    if not lhs or not rhs:
        return None
    op = op.removeprefix("is ")
    if op in ("突破", "跌破") and rhs.startswith(("lag(highest(", "lag(lowest(")):
        op = ">" if op == "突破" else "<"
    if op in ("上穿","升穿","突破","crosses above","cross above","breaks above","break above"):
        return f"cross_above({lhs}, {rhs})"
    if op in ("下穿","跌穿","跌破","crosses below","cross below","breaks below","break below"):
        return f"cross_below({lhs}, {rhs})"
    if op in ("不少於","不低於","大於等於","大於或等於","高於或等於","至少","at least"):
        op = ">="
    elif op in ("不高於","不超過","小於等於","小於或等於","低於或等於","最多","at most"):
        op = "<="
    elif op in ("超過","大於","高於","高過","高出","above","greater than"):
        op = ">"
    elif op in ("小於","低於","低過","少於","below","less than"):
        op = "<"
    elif op == "等於":
        op = "=="
    return f"{lhs} {op} {rhs}"


def _atom(s):
    s = re.sub(r"^(?:只在|只有在|只要|當|若|如果|在|when\s+|if\s+|the\s+)", "", s).strip()
    if m := _FULL(rf"(?:收[市盤]價|股價|價格)創(?:下|出)?\s*(?:前|近|過去)?\s*{_WINDOW}\s*(?:的)?新(高|低)", s):
        fn, op = ("highest", ">") if m[2] == "高" else ("lowest", "<")
        return f"close {op} lag({fn}(close, {m[1]}), 1)"
    if m := _FULL(rf"(?:(?:收[市盤]價|股價|價格)(?:在|的)?)?(?:單日|當日|一天|1天)?(跌幅|漲幅|升幅)"
                  rf"\s*(超過|大於|高於|達到|至少|不低於|低於|小於)\s*({_NUM})\s*%", s):
        op = ">=" if m[2] in ("達到", "至少", "不低於") else "<" if m[2] in ("低於", "小於") else ">"
        ratio = "(1 - close / lag(close, 1))" if m[1] == "跌幅" else "(close / lag(close, 1) - 1)"
        condition = f"{ratio} * 100 {op} {m[3]}"
        return f"{ratio} > 0 and {condition}" if op == "<" else condition
    if m := _FULL(rf"(?:過去|近|最近)?\s*{_WINDOW}\s*(?:的)?(?:收[市盤]價)?(?:回報率?|收益率|報酬率)\s*"
                  rf"(高於|大於|超過|低於|小於|不少於|不低於|不超過|至少|最多|>=|<=|>|<)\s*(-?{_NUM})\s*%", s):
        value = m[2]
        op = (">" if value in ("高於","大於","超過") else "<" if value in ("低於","小於") else
              ">=" if value in ("不少於","不低於","至少") else "<=" if value in ("不超過","最多") else value)
        return f"(close / lag(close, {m[1]}) - 1) * 100 {op} {m[3]}"
    if m := _FULL(r"(?:(?:每(?:逢|個)?|逢)?(?:星期|禮拜|[週周]))([一二三四五六日天])|(?:on\s+|every\s+)?(monday|tuesday|wednesday|thursday|friday)s?", s):
        return f"weekday == {_WEEKDAYS[m[1] or m[2]]}"
    m = _FULL(rf"(?:(?:收[盤市]價|價格|股價)(?:較上日)?)?(?:連續|連)(?:收[盤市]價)?(下跌|上漲|上升|收跌|收漲|升|漲|跌)(?:了)?\s*{_WINDOW}", s)
    reversed_streak = _FULL(rf"(?:(?:收[盤市]價|價格|股價))?連續\s*{_WINDOW}\s*(下跌|上漲|上升|收跌|收漲|升|漲|跌)", s)
    if reversed_streak:
        op = "<" if "跌" in reversed_streak[2] else ">"
        return f"all_true(close {op} lag(close, 1), {reversed_streak[1]})"
    if not m:
        en = _FULL(rf"(?:the )?(?:close |price )?(falls?|drops?|declines?|rises?|gains?) (?:for )?(\d+) (?:consecutive )?(?:days?|sessions?)", s)
        if en:
            m = en
    if m:
        op = "<" if re.search(r"跌|fall|drop|decline", m[1]) else ">"
        return f"all_true(close {op} lag(close, 1), {m[2]})"
    if comparison := _comparison(s):
        return comparison
    if _FULL(r"(?:出現)?(?:明顯)?(?:放量|爆量|成交量放大|成交量大增|成交量增加|成交量翻倍|high volume|volume spikes?)", s):
        raise NeedDetail("volume", s, f"「{s}」要比較前多少個交易日的平均成交量，超過幾倍才成立？例如「前 5 日平均成交量的 1.5 倍」。",
                         f"For “{s}”, how many previous sessions form the average volume, and what multiple must today's volume exceed? For example, “1.5 times the average volume over the previous 5 days”.")
    if re.search(r"營收|盈利|基本面|財報|業績|新聞|情緒|估值|市盈率|市賺率|本益比|盤中|分[鐘钟]|分時|即時|逐筆|tick\b|intraday|minute|earnings|fundamental|revenue|sentiment|news|valuation", s):
        raise NeedDetail("unavailable_data", s, f"「{s}」需要本機日線之外的資料。這次先保留該條件；若要用行情來表達，可指定價格或成交量要滿足的條件。",
                         f"“{s}” needs data outside the archived daily bars. This condition is still unresolved. To use a price or volume proxy, specify its rule.")
    if re.search(r"入場價|進場價|買入價|成本價|持倉天數|持有天數|持有.{0,3}天|止損|止蝕|止盈|移動止|trailing stop|entry price|holding period|stop.loss|take.profit", s):
        raise NeedDetail("unavailable_data", s, f"「{s}」需要在計算訊號時讀取每筆持倉狀態。目前規則只可讀取日線及交易日，請保留待補或指定另一條可觀察的條件。",
                         f"“{s}” depends on individual position state, which the rule inputs do not expose. Keep it unresolved or specify a replacement using daily bars.")
    if recent := re.search(r"近期|一段時間|最近(?=的?(?:新高|新低|最高|最低|高點|低點))", s):
        raise NeedDetail("lookback", recent[0], "「近期」指前多少個交易日？例如「前 20 個交易日」。",
                         "How many previous trading sessions should the lookback cover?")
    raise NeedDetail("definition", s, f"「{s}」要在甚麼可觀察條件下成立？請指出欄位、比較方式和數值，例如「收市價高於 20 日均線」。",
                     f"What observable condition defines “{s}”? Give the field, comparison and threshold, for example “close above the 20-day SMA”.")


def _logical(s, level=0):
    """Split top-level disjunctions before conjunctions, respecting explicit grouping."""
    s = s.strip()
    if not s or level > 12:
        raise NeedDetail("definition", s, "請補齊或簡化這組條件。", "Complete or simplify this condition group.")
    depth, outer, boundaries = 0, True, []
    for pos, char in enumerate(s):
        if char == "(":
            depth += 1
        elif char == ")":
            depth -= 1
        if depth < 0:
            break
        if depth == 0:
            if pos != len(s)-1:
                outer = False
            boundaries.append(pos)
    if depth != 0:
        raise NeedDetail("definition", s, "這組條件的括號不配對，請補齊。", "Match the parentheses in this group.")
    if outer and s.startswith("(") and s.endswith(")"):
        return _logical(s[1:-1], level+1)
    positions = set(boundaries)
    for pattern, op in ((_OR, "or"), (_AND, "and")):
        cuts = [m for m in re.finditer(pattern, s) if m.start() in positions]
        if cuts:
            pieces, start = [], 0
            for cut in cuts:
                pieces.append(_logical(s[start:cut.start()], level+1))
                start = cut.end()
            pieces.append(_logical(s[start:], level+1))
            return "(" + f" {op} ".join(pieces) + ")"
    if negated := re.match(r"^(?:並非|不符合|不是|not\s+)", s):
        return f"(not {_logical(s[negated.end():], level+1)})"
    return "(" + _atom(s) + ")"


def compile_condition(clause):
    """Consume the entire clause or return a focused question for the unresolved fragment."""
    from .rule_expression import canonical_expression

    s = clause.strip()
    s = re.sub(r"^(?:規則|公式|expression|formula)\s*[:：]\s*", "", s)
    s = s.strip("`").strip()
    s = re.sub(r"(?:的話|的時候|時就|時才|的時|之後|後|時|才|就|則|便)$", "", s.strip()).strip()
    if len(s) > 1200:
        raise NeedDetail("definition", clause, "這一側的條件過長，請縮短後重述。", "This side is too long. Restate it more concisely.")
    if re.fullmatch(r"[a-z0-9_.<>=!()\s+*/,-]+", s) and re.search(r"[<>=]|\w+\s*\(", s):
        try:
            return {"kind":"expression", "expr": canonical_expression(s)}
        except ValueError:
            pass
    formula = _logical(s)
    try:
        return {"kind":"expression", "expr": canonical_expression(formula)}
    except ValueError as exc:
        raise NeedDetail("definition", s, str(exc), str(exc)) from exc


def answer_question(text, question, language):
    """Return the revised clause plus an optional remaining, narrower question."""
    s = text.strip(" \t\n。.!！?")
    if question["slot"] == "volume":
        if _FULL(_NUM, s):
            if "volume_window" in question:
                s += "倍"
            elif "volume_multiple" in question:
                s += "日"
        s = re.sub(r"^(?:我說的|所謂|把|將)?(?:放量|爆量|成交量放大|high volume)?\s*(?:我指的是|我的意思是|的意思是|定義(?:為|是)|就是|指的是|指|是|用|採用|按|means)\s*", "", s)
        # Accept common answers consisting only of a period and multiplier.
        compact = _FULL(rf"(?:過去|前|最近|近)?\s*{_WINDOW}\s*[,，、 ]\s*({_NUM})\s*倍", s)
        if compact:
            s = f"前{compact[1]}日平均成交量的{compact[2]}倍"
        period = _FULL(rf"(?:用|取)?\s*(?:過去|前|最近|近)?\s*{_WINDOW}\s*(?:的?(?:平均成交量|均量|平均量))?", s)
        multiple = _FULL(rf"(?:超過|大於|多於)?\s*({_NUM})\s*倍", s)
        if period or multiple:
            q = dict(question)
            if period:
                q["volume_window"] = int(period[1])
            if multiple:
                q["volume_multiple"] = multiple[1]
            if not 1 <= q.get("volume_window", 1) <= 252 or float(q.get("volume_multiple", "1")) <= 0:
                return None, None
            if "volume_window" in q and "volume_multiple" in q:
                s = f"前{q['volume_window']}日平均成交量的{q['volume_multiple']}倍"
            else:
                q["prompt"] = (wording(language)(f"以之前 {q['volume_window']} 個交易日的平均成交量比較，當日成交量要超過多少倍？",
                                   f"Using the previous {q['volume_window']} sessions' average volume, what multiple must today's volume exceed?")
                               if period else wording(language)(f"門檻是超過 {q['volume_multiple']} 倍。要比較前多少個交易日的平均成交量？",
                                   f"The threshold is more than {q['volume_multiple']} times average volume. How many previous sessions form the average?"))
                return None, q
        if _term(s) and re.search(r"量|volume", s) and re.search(r"倍|times|\*", s):
            replacement = f"成交量超過{s}"
        elif _comparison(s) and re.search(r"量|volume", s):
            replacement = s
        else:
            return None, None
    elif question["slot"] == "lookback":
        m = _FULL(rf"(?:(?:近期|最近)(?:是指|指|用|是)?)?\s*(?:過去|前|最近|近)?\s*(\d+)\s*(?:{_DAYS})?", s)
        if not m or not 1 <= int(m[1]) <= 252:
            return None, None
        replacement = f"過去{m[1]}日"
    else:
        try:
            compile_condition(s)
        except (NeedDetail, ValueError):
            return None, None
        replacement = s
    return question["clause"].replace(question["fragment"], replacement, 1), None


def split_clauses(s):
    """Commas inside formulas belong to calls. A following connective continues a side."""
    s = re.sub(r"[,，]\s*(?=並且|而且|以及|同時|且|或者|或是|或|\b(?:and|or)\b)", " ", s)
    depth, start = 0, 0
    for i, char in enumerate(s):
        if char == "(":
            depth += 1
        elif char == ")" and depth:
            depth -= 1
        elif not depth and (char in ",;。！？\n、" or
                char == "." and (i == 0 or not s[i-1].isdigit()) and (i+1 == len(s) or not s[i+1].isdigit())):
            yield s[start:i]
            start = i + 1
    yield s[start:]
