"""Turn an explicitly stated pair of trading conditions into a reviewable local draft.

Only recognized whole clauses are executable. Words left over from a clause are
returned for clarification and cannot be confirmed as part of the current draft.
"""
from copy import deepcopy
from datetime import date
import re
import unicodedata

from . import a1, idea_compiler
from .output_language import wording


def available_symbols():
    cache = a1.PRIVATE / "sector_price_cache"
    from .strategy_market import panel_symbols
    return sorted({p.stem for p in cache.glob("*.json") if re.fullmatch(r"[A-Z]{1,6}", p.stem)} | panel_symbols())


def _number(value, low, high, *, integer=False):
    if type(value) not in ((int,) if integer else (int, float)) or not low <= value <= high:
        raise ValueError(f"參數範圍 / parameter range: {low}–{high}")


def _condition(rule):
    if not isinstance(rule, dict):
        raise ValueError("需要可執行的條件 / Missing rule")
    kind = rule.get("kind")
    if kind == "expression" and set(rule) == {"kind", "expr"}:
        from .rule_expression import canonical_expression
        return {"kind": kind, "expr": canonical_expression(rule["expr"])}
    fields = {
        "sma_cross": {"fast", "slow", "direction"},
        "macd_divergence": {"fast", "slow", "signal", "pivot", "direction"},
        "relative_return": {"lookback", "benchmark", "op", "threshold_pp"},
    }
    if not isinstance(kind, str) or kind not in fields or set(rule) != fields[kind] | {"kind"}:
        raise ValueError("條件有未支援的欄位 / Unsupported condition fields")
    if kind in ("sma_cross", "macd_divergence"):
        _number(rule["fast"], 1 if kind == "sma_cross" else 2, 249, integer=True)
        _number(rule["slow"], rule["fast"] + 1, 250, integer=True)
    if kind == "sma_cross" and rule["direction"] not in ("above", "below"):
        raise ValueError("均線交叉方向無效 / Invalid moving-average crossing direction")
    if kind == "macd_divergence":
        _number(rule["signal"], 2, 100, integer=True)
        _number(rule["pivot"], 1, 30, integer=True)
        if rule["direction"] not in ("bullish", "bearish"):
            raise ValueError("MACD 背離方向無效 / Invalid divergence direction")
    if kind == "relative_return":
        _number(rule["lookback"], 1, 250, integer=True)
        _number(rule["threshold_pp"], -100, 100)
        if rule["benchmark"] != "SPY" or rule["op"] not in ("gt", "gte", "lt", "lte"):
            raise ValueError("相對回報門檻無效 / Invalid relative-return comparison")
    return deepcopy(rule)


PRICE_EXITS = frozenset({"stop_loss_pct", "take_profit_pct", "trailing_stop_pct"})
RISK_EXITS = PRICE_EXITS | {"max_holding_days"}


def validate_spec(spec):
    required = {"symbol", "entry", "exit", "frequency", "target_pct", "commission_bps", "slippage_bps"}
    optional = RISK_EXITS | {"initial_cash", "benchmark", "start_date", "end_date", "split_date"}
    if not isinstance(spec, dict) or not required <= spec.keys() <= required | optional:
        raise ValueError("策略欄位不完整或含未支援內容 / Invalid strategy fields")
    symbols = available_symbols()
    if spec["symbol"] not in symbols:
        raise ValueError("標的缺少本機日線 / No local daily prices for this instrument")
    if "benchmark" in spec and spec["benchmark"] not in symbols:
        raise ValueError("基準代號缺少本機日線 / No local daily prices for the requested benchmark")
    for key in optional.intersection(spec) & (PRICE_EXITS | {"initial_cash"}):
        value = spec[key]
        limit = 100 if key in ("stop_loss_pct", "trailing_stop_pct") else float("inf")
        if type(value) not in (float, int) or not 0 < value < limit:
            raise ValueError(f"{key} 必須大於 0" + (" 且小於 100" if limit == 100 else "") +
                             f" / {key} must be positive and finite" + (" and below 100" if limit == 100 else ""))
    if "max_holding_days" in spec:
        if type(spec["max_holding_days"]) is not int or spec["max_holding_days"] < 1:
            raise ValueError("最長持有交易日須為正整數 / max_holding_days must be a positive integer")
    if spec["frequency"] not in ("daily", "weekly"):
        raise ValueError("請選擇每日或每週觀察 / Choose daily or weekly evaluation")
    _number(spec["target_pct"], 0.01, 100)
    for key in ("commission_bps", "slippage_bps"):
        _number(spec[key], 0, 100)
    spec = deepcopy(spec)
    for key in ("entry", "exit"):
        if key == "exit" and spec[key] == {"kind": "risk_only"}:
            if not RISK_EXITS.intersection(spec):
                raise ValueError("請提供至少一項風控出場條件 / A risk-only exit needs at least one risk limit")
            continue
        spec[key] = _condition(spec[key])
        if spec["symbol"] == "SPY" and spec[key]["kind"] == "relative_return":
            raise ValueError("請選擇 SPY 以外的比較標的 / Select another instrument to compare against SPY")
    for key in ("start_date", "end_date", "split_date"):
        if key in spec:
            v = spec[key]
            if not isinstance(v, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", v):
                raise ValueError("日期請用 YYYY-MM-DD / Dates must use YYYY-MM-DD")
            date.fromisoformat(v)
    if spec.get("start_date", "") > spec.get("end_date", "9999-12-31"):
        raise ValueError("起始日在結束日之後 / The start date follows the end date")
    if "split_date" in spec and not spec.get("start_date", "") < spec["split_date"] <= spec.get("end_date", "9999-12-31"):
        raise ValueError("留出期首日必須在起始日之後，且不晚於結束日 / Invalid holdout split_date")
    return spec


_DEFAULT = {"frequency": "daily", "target_pct": 20.0, "commission_bps": 5.0, "slippage_bps": 5.0}
_SYMBOL = re.compile(r"(?<![a-z0-9_.])(?:us\.|\$)?([a-z]{1,6})(?![a-z0-9_]|\.[a-z0-9])", re.I)
_AMBIGUOUS_SYMBOLS = frozenset(
    "A I IT ON OR AN AS AND ALL ARE HAS NOW FAST SO FOR IF BY IN AT TO IS COST DAY OUT "
    "MA SMA EMA RSI ATR OPEN HIGH LOW CLOSE VOLUME BUY SELL".split())


def _traded_symbol(match, available):
    """Keep 'it crosses', MA(20), and lowest(low, 10) out of ticker detection."""
    symbol = match[1].upper()
    if symbol not in available:
        return False
    if symbol not in _AMBIGUOUS_SYMBOLS or match[0].lower().startswith(("us.", "$")):
        return True
    # Ambiguous names must be isolated tickers or explicitly introduced.
    before = match.string[:match.start()].rstrip()
    after = match.string[match.end():].lstrip()
    if re.search(r"(?:\b(?:ticker|symbol|instrument)|標的|代號)\s*(?:[:=]|為|是)?\s*$", before):
        return True
    if after and after[0] not in ",;。.!、\n":
        return False
    return (not before or before[-1] in ",;。.!、\n" or
            bool(re.search(r"回測$|\b(?:backtest|buy|sell)$", before)))
_BUY = r"(?:買入|買進|買|入場|進場|建倉|開倉|做多|buy|enter(?: long)?|entry)"
_SELL = r"(?:賣出|賣|出場|離場|平倉|清倉|退出|sell|exit(?: long)?)"
_ACTION = re.compile(r"(?!(?:買入|買進|進場|入場)價|(?:buy|entry) price)" + f"({_BUY}|{_SELL})", re.I)
_CHARS = str.maketrans({"买":"買", "卖":"賣", "进":"進", "仓":"倉", "线":"線", "綫":"線",
    "价":"價", "盘":"盤", "测":"測", "赢":"贏", "过":"過", "于":"於", "观":"觀", "标":"標",
    "频":"頻", "较":"較", "对":"對", "报":"報", "点":"點", "个":"個", "时":"時", "离":"離",
    "顶":"頂", "设":"設", "为":"為", "则":"則", "请":"請", "帮":"幫", "现":"現", "双":"雙",
    "间":"間", "长":"長", "简":"簡", "单":"單", "换":"換", "条":"條", "发":"發", "择":"擇",
    "数":"數", "组":"組", "变":"變", "两":"兩", "场":"場", "这":"這",
    "势":"勢", "动":"動", "红":"紅", "阴":"陰", "阳":"陽", "当":"當", "启":"啟", "据":"據"})
_DIGITS = dict(zip("零一二三四五六七八九", range(10)))
_DIGITS.update({"兩": 2, "〇": 0})


def _zh_number(m):
    n = m[0]
    if n == "一" and m.string[m.end():].startswith("個策略"):
        return n
    result = value = 0
    for ch in n:
        if ch in "百十":
            result += (value or 1) * (100 if ch == "百" else 10)
            value = 0
        else:
            value = value * 10 + _DIGITS[ch]
    return str(result + value)


def _normalize(text):
    s = unicodedata.normalize("NFKC", str(text or "")).translate(_CHARS).lower()
    digits = "零〇一二兩三四五六七八九"
    s = re.sub(rf"([{digits}十百]+)[點点]([{digits}]+)(?=\s*倍)",
               lambda m: re.sub(r".+", _zh_number, m[1]) + "." + "".join(str(_DIGITS[c]) for c in m[2]), s)
    return re.sub(rf"[{digits}十百]+(?=\s*(?:個?交易日|日|天|個百分點|基點|期|根|倍))", _zh_number, s)


def looks_like_custom_strategy(text):
    s = _normalize(text)
    if re.search(r"^(?:請(?:你)?|幫我|可以)?\s*(?:解釋|介紹|說明|教我|什麼是|甚麼是|什麽是|what (?:is|are)|explain|describe)\s*", s) and not re.search(r"回測|backtest", s):
        return False
    if re.search(r"均線|均價線|移動平均|雙均|macd|金叉|死叉|背離|\bsma\b|\bema\b|\brsi\b|moving averages?|golden cross|death cross|divergence", s) and (
            _ACTION.search(s) or re.search(r"策略|條件|回測|backtest|strategy|rule", s)):
        return True
    if _ACTION.search(s) and re.search(r"如果|當|若|條件|訊號|才|時|止[損盈]|[穿破]|跑贏|超過|高[於于]|低[於于]|跌|漲|升|\b(?:if|when|cross|above|below|greater|less)\b", s):
        return True
    return bool(re.search(_BUY, s, re.I) and re.search(_SELL, s, re.I)
                or re.search(r"(?:回測|backtest).*(?:百分點|條件|條款|百分比|weekday|only|星期)", s))


def _matches(pattern, s):
    return re.fullmatch(pattern, s, re.I)


def _strip_shell(s):
    s = s.strip(" ：:。.!?？!、")
    # Only wrappers at the edges are disposable. Qualifiers inside a rule must parse.
    lead = (r"^(?:(?:我(?:想要|希望|想|要)|請(?:幫我)?|幫我|麻煩|試試|測試|回測|"
            r"建立|設計|使用|採用|試用|我打算|想做|自訂|自定義|自定|"
            r"一個|一套|一條|這個|以下|規則是|策略是|策略為|策略|規則|標的(?:是|為)?|"
            r"(?:改|換)(?:成|為|用)|設定(?:為)?|用|以|對)|"
            r"(?:i (?:want to|would like to)|please|backtest|test|use|using|for|strategy)\b)\s*[:：]?\s*")
    while True:
        clean = re.sub(lead, "", s, count=1).strip()
        if clean == s:
            return s.strip(" ：:。.!?？!、")
        s = clean


_SMA = (r"(?:sma\s*\(?(\d+)\)?|ma\s*\(?(\d+)\)?|"
        r"(\d+)\s*(?:個?交易日|日|天|期|[- ]?day)?\s*(?:簡單)?(?:移動平均(?:線|價)?|平均線|均線|sma|ma|(?:simple )?moving average)|"
        r"(\d+)\s*(?:日|天)線)")
_CROSS = (r"(?:由下(?:往|向|而)上(?:穿過|穿越|突破)?|向上(?:穿過|穿越|突破)|上穿|升穿|突破|"
          r"由上(?:往|向|而)下(?:穿過|穿越|跌破)?|向下(?:穿過|穿越|跌破)|下穿|跌穿|跌破|"
          r"cross(?:es)?\s+(?:above|below|over|under))")
_INVERSE = {"gt":"lte", "gte":"lt", "lt":"gte", "lte":"gt"}


def _direction(term):
    return "below" if re.search(r"下穿|向下|往下|而下|跌|below|under", term) else "above"


def _ma_tokens(s):
    s = re.sub(r"(?:收[市盤]價|每日收[市盤]|股價|close(?: price)?|closing price)", " ma1 ", s)
    return re.sub(_SMA, lambda m: " m" + str(int(next(x for x in m.groups() if x))) + " ", s)


def _parse_condition(s, context):
    s = re.sub(r"^(?:條件(?:是|為)?|(?:只有|只要|只在|在|當|若|如果|於)|(?:only\s+)?when\b|if\b|on\b|a\b|the\b|:|=)\s*", "", s.strip(), flags=re.I)
    s = re.sub(r"^(?:條件(?:是|為)?|當|若|如果|在|when\b|if\b|:|=)\s*", "", s.strip(), flags=re.I)
    s = re.sub(r"(?:的話|的時候|的時|時|就|才|則|便|訊號|信號|trigger(?:s)?)$", "", s.strip(), flags=re.I).strip()
    s = re.sub(r"(?:時|後|就|才|則|便)$", "", s).strip(" ：:")
    s = re.sub(r"\b(?:the|its|a)\s+", "", s, flags=re.I)
    s = re.sub(r"\s+", " ", _ma_tokens(s)).strip()
    paired = _matches(rf"m(\d+)\s*(?:由)?\s*({_CROSS})\s*m(\d+)", s)
    if paired:
        a, op, b = paired.groups()
        fast, slow = int(a), int(b)
        direction = _direction(op)
        if fast > slow:
            fast, slow = slow, fast
            direction = "below" if direction == "above" else "above"
        return {"kind":"sma_cross","fast":fast,"slow":slow,"direction":direction}
    pair = context.get("ma")
    elliptical = _matches(rf"(?:it\s+)?({_CROSS})\s*m(\d+)", s)
    if pair and elliptical and int(elliptical[2]) == pair[1]:
        return {"kind":"sma_cross", "fast":pair[0], "slow":pair[1], "direction":_direction(elliptical[1])}
    ma = _matches(r"(?:雙均線\s*)?(?:(?:黃金交叉|金叉|golden cross)|(?:死亡交叉|死叉|death cross))", s)
    shorthand = _matches(r"(?:it\s+)?" + _CROSS, s)
    if pair and (ma or shorthand):
        direction = ("below" if re.search(r"死|death", s) else "above") if ma else _direction(s)
        return {"kind":"sma_cross", "fast":pair[0], "slow":pair[1], "direction":direction}
    s = re.sub(r"\b(bullish|bearish) macd(?: histogram)? divergence\b", r"macd \1 divergence", s)
    divergence = _matches(r"(?:macd\s*(?:柱狀圖|柱|histogram)?\s*)?(底背離|頂背離|看漲背離|看跌背離|多頭背離|空頭背離|bullish divergence|bearish divergence)"
                          r"(?:\s*(?:of|on)?\s*macd(?: histogram)?)?", s)
    if divergence and (context.get("macd") or "macd" in s):
        fast, slow, signal = context.get("macd", (12,26,9))
        direction = "bullish" if re.search("底|漲|多頭|bullish", divergence[1]) else "bearish"
        return {"kind":"macd_divergence","fast":fast,"slow":slow,"signal":signal,
                "pivot":context.get("pivot",2),"direction":direction}
    # SPY is spelled out in the clause or established in a separate relative-return heading.
    s = re.sub(r"^(?:比|較)\s*spy\s*(?:高出|高|多出)\s*(?=超過|至少|不超過)", "跑贏 spy ", s)
    s = re.sub(r"^(?:比|較)\s*spy\s*(?:低了|低|少了)\s*(?=超過|至少|不超過)", "跑輸 spy ", s)
    rel = _matches(r"(?:相對\s*spy\s*(?:的)?\s*(?:超額)?(?:回報|收益|報酬|表現)?|"
                   r"跑贏\s*spy|跑輸\s*spy|(?:excess return (?:vs\.?|over) spy)|"
                   r"(?:outperforms?|underperforms?)\s+spy)\s*(?:的幅度)?\s*"
                   r"(超過|超出|高於|大於|高過|至少|不低於|低於|小於|不超過|最多|"
                   r">=|<=|>|<|more than|less than|at least|at most|by more than|by at least|by less than|by at most)?"
                   r"\s*(-?\d+(?:\.\d+)?)\s*(?:個?百分點|percentage points?|pp)", s)
    if rel:
        optext, value = rel.groups()
        if not context.get("lookback") or not optext:
            return None
        op = ("gte" if optext in ("至少", "不低於", ">=", "at least", "by at least") else
              "lte" if optext in ("不超過","最多","<=","at most","by at most") else
              "lt" if optext in ("<","低於","小於","less than","by less than") else "gt")
        amount = float(value)
        if re.search(r"跑輸|underperform", s):
            amount = -amount
            op = {"gt":"lt","lt":"gt","gte":"lte","lte":"gte"}[op]
        return {"kind":"relative_return","lookback":context["lookback"],"benchmark":"SPY",
                "op":op,"threshold_pp":amount}
    if context.get("lookback") and _matches(r"跑贏\s*spy|跑輸\s*spy|(?:outperforms?|underperforms?)\s+spy", s):
        return {"kind":"relative_return","lookback":context["lookback"],"benchmark":"SPY",
                "op":"lt" if re.search(r"跑輸|underperform",s) else "gt", "threshold_pp":0.0}
    return None


def _render_condition(rule, en):
    if rule == {"kind": "risk_only"}:
        return "Exit only on a risk limit" if en else "僅按風控條件出場"
    if rule["kind"] == "expression":
        from .rule_expression import describe_expression
        return describe_expression(rule["expr"], "en" if en else "zh-Hant") + f"\n\n`{rule['expr']}`"
    if rule["kind"] == "sma_cross":
        fast, slow = rule["fast"], rule["slow"]
        left = ("close" if en else "收市價") if fast == 1 else f"SMA({fast})"
        op = ("crosses above" if en else "上穿") if rule["direction"] == "above" else ("crosses below" if en else "下穿")
        return f"{left} {op} SMA({slow})"
    if rule["kind"] == "macd_divergence":
        bullish = rule["direction"] == "bullish"
        condition = ("two consecutive closing-price swing lows: lower price, higher histogram" if bullish else
                     "two consecutive closing-price swing highs: higher price, lower histogram") if en else (
                     "連續兩個收市價低點，價格更低、柱狀圖更高" if bullish else "連續兩個收市價高點，價格更高、柱狀圖更低")
        pivot = rule["pivot"]
        return (f"MACD({rule['fast']},{rule['slow']},{rule['signal']}) " + condition +
                (f"; strict pivot with {pivot} bars on each side, signal on the last confirming close" if en else
                 f"；左右各 {pivot} 個交易日確認嚴格轉折，最後一根確認日線收市才出訊號"))
    op = {"gt":">","lt":"<","gte":"≥","lte":"≤"}[rule["op"]]
    window, threshold = rule["lookback"], rule["threshold_pp"]
    return (f"{window}-session return minus SPY's return {op} {threshold:g} percentage points" if en else
            f"標的近 {window} 個交易日回報減 SPY 同期回報 {op} {threshold:g} 個百分點")


def describe_spec(spec, output_language="zh-Hant"):
    en = output_language == "en"
    t = wording(output_language)
    start = spec.get("start_date") or t("最早可用日", "first available date")
    end = spec.get("end_date") or t("本機資料截至回測日的最後可用日", "last available local bar by the run cutoff")
    weekly = spec["frequency"] == "weekly"
    cadence = (t("每完整交易週僅在最後一個交易日收市檢查當天條件", "Test only the last close of each completed trading week") if weekly else
               t("每個交易日收市檢查", "Test every session close"))
    cash = f"{spec.get('initial_cash', 100000):,.2f}".removesuffix(".00")
    extra = [t(zh, english) + f" {spec[key]:g}" + unit for key, zh, english, unit in (
        ("stop_loss_pct", "止蝕", "Stop loss", "%"), ("take_profit_pct", "止盈", "Take profit", "%"),
        ("trailing_stop_pct", "移動止蝕", "Trailing stop", "%"),
        ("max_holding_days", "持有上限", "Maximum holding period", t(" 個交易日", " sessions"))) if key in spec]
    if spec.get("benchmark"):
        extra.append(t("對照基準 ", "Benchmark ") + spec["benchmark"])
    if spec.get("split_date"):
        extra.append(t("樣本外起日 ", "Holdout from ") + spec["split_date"])
    return "\n\n".join([
        t(f"**{spec['symbol']} 自訂策略草稿**", f"**{spec['symbol']} custom strategy draft**"),
        t("買入：", "Buy when: ") + _render_condition(spec["entry"], en),
        t("賣出：", "Sell when: ") + _render_condition(spec["exit"], en),
        cadence + t("，訊號在下一交易日開市執行。", ". Execute at the next session open."),
        t(f"起始資金為 {cash} 美元現金。空倉時買入至 {spec['target_pct']:g}% 目標倉位，持倉時賣出全部。指標以日線計算。",
          f"Start with US${cash} in cash. Enter only when flat at {spec['target_pct']:g}% allocation and sell the entire holding on exit. Indicators use daily closes."),
        *([" · ".join(extra)] if extra else []),
        t(f"每邊佣金 {spec['commission_bps']:g} 基點，滑價 {spec['slippage_bps']:g} 基點。回測區間：{start} 至 {end}（須有足夠日線形成指標）。",
          f"Commission {spec['commission_bps']:g} bps and slippage {spec['slippage_bps']:g} bps per side. Test range: {start} to {end}, subject to indicator warm-up."),
        t("請核對條件，確認後才會開始本機回測。", "Review these conditions. The local backtest starts after your confirmation.")])


def describe_condition(rule, output_language="zh-Hant"):
    checked = rule if rule == {"kind": "risk_only"} else _condition(rule)
    return _render_condition(checked, output_language == "en")


def _invert_rule(rule, *, other_side):
    out = deepcopy(rule)
    if out["kind"] == "relative_return":
        out["op"] = _INVERSE[out["op"]]
    elif other_side and out["kind"] == "sma_cross":
        out["direction"] = "below" if out["direction"] == "above" else "above"
    elif other_side and out["kind"] == "macd_divergence":
        out["direction"] = "bearish" if out["direction"] == "bullish" else "bullish"
    else:
        # "Otherwise" after a cross/divergence can mean the very next bar
        # without a signal; require the client to specify that exit instead.
        return None
    return out


def _remember(context, rule):
    if not rule:
        return
    if rule["kind"] == "sma_cross":
        context["ma"] = (rule["fast"], rule["slow"])
    elif rule["kind"] == "relative_return":
        context["lookback"] = rule["lookback"]
    elif rule["kind"] == "macd_divergence":
        context["macd"] = (rule["fast"], rule["slow"], rule["signal"])
        context["pivot"] = rule["pivot"]


def report_condition(clause, side, context):
    """Recognize the whole published trigger; an unresolved qualifier blocks that side."""
    s = _normalize(clause).strip(" \t\r\n。.!！")
    action = _BUY if side == "entry" else _SELL
    suffix = r"參與|参与" if side == "entry" else r"失效|改判"
    s = re.sub(r"^(?:" + action + r")\s*(?:when\b|if\b|條件是|條件為|[:：])?\s*", "", s, count=1)
    s = re.sub(r"\s*(?:便|就|則|可|時)?\s*(?:" + action + "|" + suffix + r")$", "", s).strip()
    rule = _parse_condition(s, context)
    if not rule:
        try:
            rule = idea_compiler.compile_condition(s)
        except idea_compiler.NeedDetail:
            return None
    if rule:
        try:
            rule = _condition(rule)
        except ValueError:
            return None
        _remember(context, rule)
    return rule


def _settings(s, partial, context, issues):
    # Consume only explicit declarations with units. Duplicate/conflicting
    # declarations need clarification, rather than silently taking the last.
    seen = {}
    def put(key, value):
        if key in seen and seen[key] != value:
            issues.append(f"{key}: {seen[key]} / {value}")
        seen[key] = value
        partial[key] = value
    def frequency(m):
        put("frequency", "weekly" if re.search("週|周|week", m[0]) else "daily")
        return " "
    s = re.sub(r"(?:每(?:個|一個)?交易日|每日|每天|每[週周](?![一二三四五六日天\d])(?:[末底])?|\bdaily\b|\bweekly\b)"
               r"(?:\s*(?:檢查|觀察|評估|計算|檢視|判斷|evaluate|check))?", frequency, s)
    numeric = r"(\d+(?:\.\d+)?)"
    change = r"\s*(?:(?:改|設|調整|調高|調低|改設|設定)?(?:為|成|至|到)|是|=|:|of|to)?\s*"
    for key, label, units in (
        ("target_pct", r"(?:目標)?(?:持倉比例|目標配置|倉位|部位|配置比例|持倉比重)|(?:target )?(?:allocation|position size|weight)", r"%"),
        ("commission_bps", r"(?:每邊|單邊)?(?:佣金|手續費)|commission(?: per side)?", r"bps?|基點|%"),
        ("slippage_bps", r"(?:每邊|單邊)?滑價|slippage(?: per side)?", r"bps?|基點|%")):
        def setting(m):
            value = float(m[1])
            if key != "target_pct" and m[2] == "%":
                value *= 100
            put(key, value)
            return " "
        s = re.sub(r"(?:(?:把|將)\s*(?:我的)?\s*)?" + f"(?:{label}){change}{numeric}\\s*({units})", setting, s)
    def dates(m):
        put("start_date", m[1])
        put("end_date", m[2])
        return " "
    day = r"(\d{4}-\d{2}-\d{2})"
    s = re.sub(r"(?:回測(?:區間|期間)|區間|期間|from|自|從)?\s*" + day +
               r"\s*(?:至|到|to|through|~|–|—)\s*" + day, dates, s)
    def macd_params(m):
        vals = tuple(map(int, m.groups()))
        if "macd_explicit" in context and context["macd_explicit"] != vals:
            issues.append(m[0])
        context["macd"] = context["macd_explicit"] = vals
        return "macd "
    s = re.sub(r"macd\s*\(\s*(\d+)\s*[,/]\s*(\d+)\s*[,/]\s*(\d+)\s*\)", macd_params, s)
    def pivots(m):
        val = int(m[1])
        if "pivot_explicit" in context and context["pivot_explicit"] != val:
            issues.append(m[0])
        context["pivot"] = context["pivot_explicit"] = val
        return " "
    s = re.sub(r"(?:轉折|樞紐|擺動)?\s*左右各?\s*(\d+)\s*(?:個交易日|根(?:日線|k線)?|日|天)(?:確認)?", pivots, s)
    def lookback(m):
        val = int(m[1])
        if "lookback_explicit" in context and context["lookback_explicit"] != val:
            issues.append(m[0])
        context["lookback"] = context["lookback_explicit"] = val
        return " "
    if re.search(r"spy|跑贏|跑輸|超額", s) or (
            not _ACTION.search(s) and any(partial.get(k, {}).get("kind") == "relative_return" for k in ("entry","exit"))):
        s = re.sub(r"(?:比較|用|採用)?\s*(?:過去|最近|近|trailing\s*)?\s*(\d+)\s*"
                   r"(?:個?交易日|日|天|[- ]?days?)\s*(?:的)?\s*(?:回報率?|收益率?|報酬率?|動能|returns?|momentum)", lookback, s)
    return s


def _clean_clause(clause):
    s = _strip_shell(clause)
    s = re.sub(r"^(?:的(?=雙均線|策略)|標的(?:代碼)?為?|使用|採用|自訂|策略為|規則為)\s*", "", s)
    return s.strip(" ：:")


def draft_strategy(text, *, previous=None, output_language="zh-Hant", initial_symbol=None):
    t = wording(output_language)
    previous = previous if isinstance(previous, dict) else {}
    partial = deepcopy(previous.get("partial") or previous.get("spec") or _DEFAULT)
    if initial_symbol:
        partial.setdefault("symbol", initial_symbol)
    context = deepcopy(previous.get("context") or {})
    for side in ("entry", "exit"):
        if partial.get(side):
            _remember(context, partial[side])
    # This flag tracks conflicts within the current request only.
    for name in ("macd_explicit", "pivot_explicit", "lookback_explicit"):
        context.pop(name, None)
    raw = _normalize(text)
    questions = deepcopy(previous.get("open_questions") or [])
    if questions and not _ACTION.search(raw):
        question = questions[0]
        resolved, narrower = idea_compiler.answer_question(raw, question, output_language)
        if narrower:
            questions[0] = narrower
            raw = ""
        elif resolved:
            action = "買入" if question["side"] == "entry" else "賣出"
            raw = f"{action}條件是 {resolved}"
        elif re.fullmatch(r"\s*(?:不(?:知道|清楚|確定)|我還沒(?:想好|決定)|沒想好|不明白|not sure|i don't know|\d+(?:\.\d+)?)[。!！?？\s]*", raw):
            # A bare number cannot specify both the period and its multiplier.
            # Keep the same open question for the next, more explicit answer.
            raw = ""
    issues = []
    is_relative = bool(re.search(r"相對|跑[贏輸]|超額|(?:比|較)\s*spy|outperform|underperform|excess return|vs\.?\s*spy", raw))
    symbols = set(available_symbols())
    used = {m[1].upper() for m in _SYMBOL.finditer(raw) if _traded_symbol(m, symbols)}
    subjects = used - ({"SPY"} if is_relative else set())
    if len(subjects) > 1:
        issues.append(t("每版只可選一個交易標的", "Choose one traded instrument per version"))
    elif subjects:
        symbol, = subjects
        partial["symbol"] = symbol
        raw = _SYMBOL.sub(lambda m: " " if m[1].upper() == symbol and _traded_symbol(m, symbols) else m[0], raw)
    s = _settings(raw, partial, context, issues)
    # Parameter-only edits preserve both sides; a different family requires new clauses.
    amendment = _matches(r"\s*(?:請(?:幫我)?|幫我)?(?:(?:把|將)?(?:雙均線(?:的?週期)?|均線的?[週周]期|均線參數)?\s*(?:改成|改為|調整為)|change(?: (?:the )?periods)? to)"
                         r"\s*(\d+)\s*[/和及與]\s*(\d+)\s*(?:日|天|days?)?\s*[。.!]?\s*", s)
    if amendment and any(partial.get(k, {}).get("kind") == "sma_cross" for k in ("entry","exit")):
        for side in ("entry","exit"):
            if partial.get(side, {}).get("kind") == "sma_cross":
                partial[side].update(fast=int(amendment[1]), slow=int(amendment[2]))
        s = ""
    # Encode an MA pair in common headings such as "雙均線(5,20)，金叉買入，死叉賣出".
    def ma_heading(m):
        pair = tuple(map(int, m.groups()))
        if context.get("ma_explicit", pair) != pair:
            issues.append(m[0])
        context["ma"] = context["ma_explicit"] = pair
        return " "
    context.pop("ma_explicit", None)
    s = re.sub(r"(?:雙均線|sma pair)\s*\(?\s*(\d+)\s*[,/和及與]\s*(\d+)\s*\)?\s*(?:日)?", ma_heading,s)
    s = re.sub(r"(\d+)\s*[/和及與]\s*(\d+)\s*(?:日|天)?\s*(?:雙均線|均線組合|sma pair)", ma_heading,s)
    s = re.sub(r"\b(and|then)\s+(?=(?:buy|sell|enter|exit)\b)", ",", s)
    s = re.sub(r"(?<=[買賣出入場])\s*(?:並(?:且)?|而|以及|和|然後)?\s*(?=(?:當|若|否則|反之|跌穿|下穿|賣出條件|買入條件))", ",", s)
    # Allow one comma between a condition and its action. Commas otherwise separate clauses.
    s = re.sub(r"[,、]\s*(?:才|便|則|就)?\s*(?=(?:" + _BUY + "|" + _SELL + r")(?:\s*[,、;。.!]|\s*$))", " ", s)
    touched = set()
    requested_family = set()
    for chunk in idea_compiler.split_clauses(s):
        cl = _clean_clause(chunk)
        if not cl:
            continue
        if _matches(r"(?:的\s*)?(?:雙均線(?:交叉)?|macd(?:背離)?|相對\s*spy(?:\s*的)?|"
                    r"dual (?:sma|moving average)(?: crossover)?|macd divergence)(?:\s*策略)?", cl):
            if "macd" in cl and "macd" not in context:
                context["macd"] = (12,26,9)
            requested_family.add("macd_divergence" if "macd" in cl else "relative_return" if "spy" in cl else "sma_cross")
            continue
        actions = list(_ACTION.finditer(cl))
        if len(actions) != 1:
            issues.append(cl)
            continue
        action = actions[0]
        side = "entry" if _matches(_BUY, action[0]) else "exit"
        before, after = cl[:action.start()].strip(), cl[action.end():].strip()
        if before and after:
            if _matches(r"把|將|將我的|我的|我的策略|the", before):
                before = ""
            elif _matches(r"條件(?:改成|改為|為|是)?", after):
                after = ""
        if before and after:
            issues.append(cl)
            continue
        expr = before or after
        expr = re.sub(r"^(?:條件(?:改成|改為|設為|為|是)?|條件為|條件是)\s*[:：]?\s*", "", expr)
        expr = re.sub(r"^(?:當|若|如果|when\b|if\b)\s*", "", expr).strip()
        if side == "exit" and partial.get("entry") and _matches(r"否則|反之|相反(?:時)?|反向交叉(?:時)?|otherwise|on (?:the )?reverse cross", expr):
            rule = _invert_rule(partial["entry"], other_side=expr not in ("否則","otherwise"))
        else:
            rule = _parse_condition(expr, context)
            if not rule and side not in touched and expr:
                try:
                    rule = idea_compiler.compile_condition(expr)
                except idea_compiler.NeedDetail as detail:
                    questions = [q for q in questions if q["side"] != side]
                    questions.append(detail.for_draft(side, expr, output_language))
                    partial.pop(side, None)
                    touched.add(side)
                    continue
        if not rule or side in touched:
            issues.append(cl)
            continue
        questions = [q for q in questions if q["side"] != side]
        touched.add(side)
        partial[side] = rule
        _remember(context, rule)
    if previous.get("unparsed", previous.get("issues")) and touched != {"entry", "exit"}:
        # A follow-up that only changes size cannot silently discard yesterday's
        # unparsed time filter. Require a fresh statement of both executable sides.
        issues.extend(previous.get("unparsed", previous.get("issues", [])))
    kinds = {partial[k]["kind"] for k in ("entry", "exit") if partial.get(k)}
    for key, family, fields in (("macd_explicit", "macd_divergence", ("fast", "slow", "signal")),
                                ("pivot_explicit", "macd_divergence", ("pivot",)),
                                ("lookback_explicit", "relative_return", ("lookback",)),
                                ("ma_explicit", "sma_cross", ("fast", "slow"))):
        if key not in context:
            continue
        requested_family.add(family)
        values = (context[key],) if len(fields) == 1 else context[key]
        requested = dict(zip(fields, values, strict=True))
        rules = [partial[k] for k in ("entry", "exit") if partial.get(k, {}).get("kind") == family]
        if not touched:
            for rule in rules:
                rule.update(requested)
        elif rules and not any(all(rule[f] == value for f, value in requested.items()) for rule in rules):
            issues.append(t("指定的指標參數與買賣條件不同，請核對",
                            "The named indicator parameters disagree with the trading rules. Please check them."))
    if not requested_family <= kinds and all(k in partial for k in ("entry","exit")):
        issues.append(t("提及的指標未用在買入或賣出條件，請寫清觸發方式", "The named indicator does not appear in either condition. Specify how it triggers."))
    missing = [k for k in ("symbol", "entry", "exit") if k not in partial]
    unparsed = list(dict.fromkeys(issues))
    spec = None
    if not missing and not issues and not questions:
        try:
            spec = validate_spec(partial)
        except (TypeError, ValueError) as exc:
            issues.append(str(exc))
    if spec:
        message = describe_spec(spec, output_language)
    else:
        lines = [t("策略開發經理需要釐清條件。", "The strategy development manager needs clarification.")]
        for q in questions:
            side_label = t("買入", "Entry") if q["side"] == "entry" else t("賣出", "Exit")
            lines.append(f"**{side_label}** · {q['prompt']}")
        if issues:
            lines.append(t("這些條件尚未轉成可執行規則：", "Unresolved conditions: ") +
                         " / ".join(dict.fromkeys(issues))[:700])
            if unparsed:
                lines.append(t("請重新寫出要執行的完整買入和賣出條件。", "Restate both complete conditions to replace the unresolved draft."))
            else:
                lines.append(t("請修改上述參數，再核對草稿。", "Correct the parameter and review the updated draft."))
        if "symbol" in missing:
            sample = sorted(symbols) if len(symbols) <= 32 else sorted(symbols.intersection({"AAPL","MSFT","NVDA","TSLA","SPY","QQQ","XLE","XLK"}))
            lines.append(t("請提供交易代號。本機可用：", "Choose a locally available ticker: ") + ", ".join(sample))
        if "entry" in missing and not any(q["side"] == "entry" for q in questions):
            lines.append(t("買入要滿足甚麼條件？", "What condition triggers the entry?"))
        if "exit" in missing and not any(q["side"] == "exit" for q in questions):
            lines.append(t("甚麼條件觸發賣出？", "What condition triggers the exit?"))
        message = "\n\n".join(lines)
    return {"status": "ready" if spec else "clarify", "spec": spec, "partial": partial,
            "issues": list(dict.fromkeys(issues)), "unparsed": unparsed, "missing": missing,
            "open_questions": questions, "context": context, "message": message}
