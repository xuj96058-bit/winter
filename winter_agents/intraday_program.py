"""Compile reviewable intraday rules to a bounded tree. No source code is executed."""
from __future__ import annotations

import ast
import math
import operator
import re
import unicodedata
import numpy as np
import pandas as pd

FLAGS = frozenset("daily_up bottom30 top30 bull5 bear5 bull5_event bear5_event buy1 buy2 buy3 buy3_close exit breakout30".split())
NUMERIC = frozenset("open high low close volume center_high center_low macd30 segment30 close30 prev_day_close minute".split())
_WINDOWS = {"lag", "sma", "ema", "highest", "lowest", "rsi", "all_true", "recent"}
_CROSS = {"cross_above", "cross_below"}
_MATH = {ast.Add:operator.add, ast.Sub:operator.sub, ast.Mult:operator.mul, ast.Div:operator.truediv}
_TEST = {ast.Gt:operator.gt, ast.Lt:operator.lt, ast.GtE:operator.ge, ast.LtE:operator.le, ast.Eq:operator.eq, ast.NotEq:operator.ne}
_TERMS = {
    "日線向上":"daily_up", "日线向上":"daily_up", "日線上升":"daily_up", "日線多頭":"daily_up",
    "30分鐘底分型":"bottom30", "30分鐘頂分型":"top30", "30分钟底分型":"bottom30", "30分钟顶分型":"top30",
    "5分鐘底背馳":"bull5", "5分钟底背驰":"bull5", "5分鐘頂背馳":"bear5", "5分钟顶背驰":"bear5",
    "一買":"buy1", "二買":"buy2", "三買":"buy3", "一买":"buy1", "二买":"buy2", "三买":"buy3",
    "三買收盤版":"buy3_close", "中樞上緣":"center_high", "中樞下緣":"center_low",
    "結構賣點":"exit", "背馳賣點":"exit", "30分鐘收盤價":"close30", "前日收盤價":"prev_day_close",
    "5分鐘收盤價":"close", "收市價":"close", "收盤價":"close", "收盘价":"close", "開盤價":"open",
    "最高價":"high", "最低價":"low", "成交量":"volume", "大於等於":">=", "小於等於":"<=",
    "不低於":">=", "不高於":"<=", "高於":">", "低於":"<", "大於":">", "小於":"<", "高于":">", "低于":"<",
    "並且":"and", "而且":"and", "同時":"and", "以及":"and", "且":"and", "和":"and", "或者":"or", "或":"or",
    "並":"and", "非":"not", "≥":">=", "≤":"<=", "×":"*", "÷":"/",
}
_WINDOWS_ZH = re.compile(r"(\d+)\s*(?:根|期)?(?:移動)?均[線线]")
_TOKENS = re.compile("|".join(map(re.escape, sorted(_TERMS, key=len, reverse=True))))
_SIMPLE = r"(?:[a-z_][a-z_0-9]*(?:\([a-z0-9_, ]+\))?|[0-9.]+)"
CLOUD_HINT = (
    " For US long-only 5-minute research, if the entry AND exit conditions can both be represented"
    " exactly, append two separate plain lines 'ENTRY: <boolean>' and 'EXIT: <boolean>'."
    " Omit both for unclear or unsupported logic. These are untrusted proposals for manual review."
    " Use only parentheses, numbers, comparisons, + - * /, and/or/not, numeric fields "
    + ", ".join(sorted(NUMERIC)) + ", boolean fields " + ", ".join(sorted(FLAGS))
    + ". buy1/2/3 are confirmed 30m Chan entries without the daily or divergence filter."
    " daily_up is prior daily close above preceding close. bull5/bear5 are recent 5m divergences."
    " exit is a 30m exhaustion top. Windows on 5m bars: " + ", ".join(sorted(_WINDOWS))
    + " (series,n), cross_above(a,b), cross_below(a,b). No raw code or invented thresholds."
)


def normalize(text):
    if not isinstance(text, str) or not 0 < len(text) <= 600 or "\n" in text:
        raise ValueError("每條規則請填一行，最多 600 字。")
    s = unicodedata.normalize("NFKC", text).strip(" 。").lower()
    s = re.sub(r"(?<=\d)\s+(?=分[鐘钟])", "", s)
    s = _WINDOWS_ZH.sub(r" sma(close,\1) ", s)
    s = _TOKENS.sub(lambda m:" " + _TERMS[m[0]] + " ", s)
    s = re.sub(r"\b(rsi|sma|ema|ma)\s*\(\s*(\d+)\s*\)",
               lambda m: ("sma" if m[1]=="ma" else m[1])+f"(close,{m[2]})", s)
    s = re.sub(r"\bma(\d+)\b", r"sma(close,\1)", s)
    s = re.sub(rf"({_SIMPLE})\s*(上穿|下穿)\s*({_SIMPLE})",
               lambda m: ("cross_above" if m[2]=="上穿" else "cross_below")+f"({m[1]},{m[3]})", s)
    return " ".join(s.split())


def _tree(expr):
    s = normalize(expr)
    if not re.fullmatch(r"[a-z0-9_ ,.()+*/><=!-]{1,900}", s):
        raise ValueError("還有未辨識的條件。請拆分句子或改用欄位及運算式，未執行回測。")
    try:
        root = ast.parse(s, mode="eval").body
    except (SyntaxError, ValueError, RecursionError):
        raise ValueError("請檢查比較符號、括號及「且／或」。") from None
    nodes = list(ast.walk(root))
    if len(nodes)>120:
        raise ValueError("單條規則超過 120 個語法節點，請簡化。")
    def check(n, expected=None, depth=0):
        if depth>16:
            raise ValueError("條件巢狀超過 16 層。")
        def need(x, want=None):
            return check(x, want, depth+1)
        kind = None
        if isinstance(n, ast.Name):
            kind = "flag" if n.id in FLAGS else "num" if n.id in NUMERIC else None
        elif isinstance(n, ast.Constant) and type(n.value) in (int,float) and abs(n.value)<=1e10:
            kind = "num"
        elif isinstance(n, ast.UnaryOp) and type(n.op) in (ast.Not,ast.USub,ast.UAdd):
            kind = need(n.operand, "flag" if isinstance(n.op, ast.Not) else "num")
        elif isinstance(n, ast.BoolOp) and type(n.op) in (ast.And,ast.Or):
            for child in n.values:
                need(child, "flag")
            kind = "flag"
        elif isinstance(n, ast.Compare) and len(n.ops)==1 and type(n.ops[0]) in _TEST:
            need(n.left,"num")
            need(n.comparators[0],"num")
            kind = "flag"
        elif isinstance(n, ast.BinOp) and type(n.op) in _MATH:
            need(n.left,"num")
            need(n.right,"num")
            kind = "num"
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and len(n.args)==2 and not n.keywords:
            fn = n.func.id
            a,b = n.args
            if fn in _CROSS:
                need(a,"num")
                need(b,"num")
                kind = "flag"
            elif fn in _WINDOWS:
                if not isinstance(b, ast.Constant) or type(b.value) is not int or not 1<=b.value<=504:
                    raise ValueError("週期必須是 1 至 504 根已完成的 5 分鐘 K 線。")
                kind = need(a, None if fn=="lag" else "flag" if fn in {"all_true","recent"} else "num")
        if not kind or expected and expected!=kind:
            raise ValueError("欄位、運算或條件類型不支援，請核對 " + ast.unparse(n)[:80])
        return kind
    check(root,"flag")
    if not any(isinstance(n,ast.Name) and n.id in FLAGS|NUMERIC for n in nodes):
        raise ValueError("規則需要引用行情或事件。")
    return root


def compile_rules(entry, exit_rule):
    return {"entry":ast.unparse(_tree(entry)), "exit":ast.unparse(_tree(exit_rule))}


def evaluate(expr, frame):
    """Vectorized interpreter. Unknown comparisons remain unknown, including under not."""
    def run(n):
        if isinstance(n,ast.Name):
            if n.id not in frame:
                raise ValueError(f"缺少訊號欄位 {n.id}")
            return frame[n.id].astype("boolean" if n.id in FLAGS else "Float64")
        if isinstance(n,ast.Constant):
            return pd.Series(float(n.value),index=frame.index,dtype="Float64")
        if isinstance(n,ast.UnaryOp):
            return {ast.Not:operator.invert,ast.USub:operator.neg,ast.UAdd:operator.pos}[type(n.op)](run(n.operand))
        if isinstance(n,ast.BoolOp):
            out = run(n.values[0])
            for item in n.values[1:]:
                out = (out & run(item)) if isinstance(n.op,ast.And) else (out | run(item))
            return out
        if isinstance(n,ast.Compare):
            return _TEST[type(n.ops[0])](run(n.left),run(n.comparators[0]))
        if isinstance(n,ast.BinOp):
            v = _MATH[type(n.op)](run(n.left),run(n.right))
            if not np.isfinite(v.to_numpy(dtype=float,na_value=0)).all() or (v.abs()>1e100).any():
                raise ValueError("公式產生無限值或溢位。")
            return v.mask(v.isna())
        fn = n.func.id
        a,b = n.args
        x = run(a)
        if fn in _CROSS:
            y = run(b)
            if fn=="cross_above":
                return (x.shift(1)<=y.shift(1)) & (x>y)
            return (x.shift(1)>=y.shift(1)) & (x<y)
        size = b.value
        if fn=="lag":
            return x.shift(size)
        if fn in ("recent","all_true"):
            roll = x.astype("Float64").rolling(size)
            return (roll.max() if fn=="recent" else roll.min()).astype("boolean")
        if fn=="rsi":
            from .rule_expression import _smoothed
            from decimal import Decimal
            data = (None if pd.isna(v) else Decimal(str(v)) for v in x)
            return pd.Series([None if y is None else float(y) for y in _smoothed(data,size,rsi=True)],
                             index=x.index,dtype="Float64")
        if fn=="ema":
            return x.ewm(span=size,adjust=False,min_periods=size).mean().astype("Float64")
        return getattr(x.rolling(size), {"sma":"mean","highest":"max","lowest":"min"}[fn])().astype("Float64")
    return run(_tree(expr)).fillna(False).astype(bool)


def proposal(draft):
    """Only propose. The research form exposes the entire translation before any test."""
    prefs = draft.get("preferences") or {}
    body = draft.get("markdown","")
    if prefs.get("market") not in (None,"US") or prefs.get("direction") not in (None,"long"):
        raise ValueError("此研究器僅接受美股單一標的做多。請保留原方向，另建適用的研究方案。")
    lines = {}
    source=draft.get("formula_proposal") or body
    text=draft.get("reader_text","")
    if re.match(r"^\s*(?:進場|出場|进场|出场|ENTRY|EXIT)\s*[：:]",text,re.I):
        source=re.sub(r"[;；]\s*(?=(?:進場|出場|进场|出场|ENTRY|EXIT)\s*[：:])","\n",text,flags=re.I)
    for key, expr in re.findall(r"(?im)^[ \t]*(ENTRY|EXIT|進場|出場|进场|出场)[ \t]*[：:]([^\r\n]*)",source):
        side="entry" if key.lower() in ("entry","進場","进场") else "exit"
        if side in lines:
            raise ValueError("找到多份進出場規則，請逐項核對並選擇。")
        lines[side]=expr.strip()
    if lines:
        if set(lines)!={"entry","exit"}:
            raise ValueError("只找到單邊條件，請先填齊進場和出場。")
        return compile_rules(lines["entry"],lines["exit"]), "原稿公式，請逐項核對"
    if not all(re.search(pattern,body) for pattern in ("中[樞枢]", "[背][馳驰]", "30\\s*分", "5\\s*分", "[一二三][買买]")):
        return {"entry":"","exit":""}, "請輸入進出場條件，可用中文或公式"
    picks = prefs.get("signal","一二三")
    if not picks:
        raise ValueError("現有草稿已移除所有買點，請先定義新的進場規則。")
    rules = {"一":"buy1", "二":"(buy2 and bull5)", "三":"(buy3 and bull5)"}
    selected = [rules[key] for key in picks if key in rules and (key+"買" in body or key+"买" in body)]
    if not selected:
        return {"entry":"","exit":""}, "請指定要測的買點"
    return compile_rules("daily_up and ("+" or ".join(selected)+")","exit and bear5"), "纏論研究假設，請核對選用的買點和出場條件"


DEFAULTS = dict(allocation_pct=20., risk_pct=2., profit_pct=0., fee_bps=5., slip_bps=5.,
                max_hold=78, cooldown=0, confirm_bars=6, initial_cash=100000., trend_mode=0, retest_mode=0)
_BOUNDS = dict(allocation_pct=(0.01,100),risk_pct=(0,99),profit_pct=(0,1000),fee_bps=(0,100),
               slip_bps=(0,100),max_hold=(0,10000),cooldown=(0,500),confirm_bars=(1,78),initial_cash=(1,1e12),
               trend_mode=(0,1), retest_mode=(0,1))


def variants(rules, params):
    """The only alternative definitions the UI may offer. Each is separately visible."""
    text = rules["entry"]+" "+rules["exit"]
    allowed = {}
    if re.search(r"\bdaily_up\b",text):
        allowed["trend_mode"] = [1]
    if re.search(r"\bbuy3\b",text):
        allowed["retest_mode"] = [1]
    if re.search(r"\b(bull5|bear5)\b",text):
        allowed["confirm_bars"] = [n for n in (9,12) if n>params["confirm_bars"]]
    if params["max_hold"]:
        allowed["max_hold"] = sorted({max(1,params["max_hold"]//2),min(10000,params["max_hold"]*2)}-{params["max_hold"]})
    allowed["cooldown"] = [6,12]
    return {k:v for k,v in allowed.items() if v}


def validate(spec):
    if type(spec) is not dict or set(spec)!={"entry","exit","params","tuning","structural_stop"} or type(spec["structural_stop"]) is not bool:
        raise ValueError("此策略格式不受支援。")
    rules = compile_rules(spec["entry"],spec["exit"])
    params = spec["params"]
    if type(params) is not dict or set(params)!=set(_BOUNDS):
        raise ValueError("策略參數缺漏或多出未支援的條件。")
    def check(k,v):
        low,high = _BOUNDS[k]
        if (type(v) not in (int,float) or not low<=v<=high or not math.isfinite(v) or
                k in ("max_hold","cooldown","confirm_bars","trend_mode","retest_mode") and type(v) is not int):
            raise ValueError(f"{k} 必須介乎 {low} 和 {high}，棒數須為整數。")
    for k,v in params.items():
        check(k,v)
    tuning = spec["tuning"]
    if type(tuning) is not dict or set(tuning)-{"max_hold","cooldown","risk_pct","allocation_pct","confirm_bars","trend_mode","retest_mode"}:
        raise ValueError("改版只可調整明列的參數。")
    for k,values in tuning.items():
        if type(values) is not list or len(values)>6:
            raise ValueError("每個參數最多提供 6 個候選值。")
        for v in values:
            check(k,v)
    if spec["structural_stop"] and not re.search(r"\bbuy[123](?:_close)?\b",rules["entry"]):
        raise ValueError("結構停損需要對應的一買、二買或三買。自訂條件可關閉此選項。")
    return {**spec,**rules}
