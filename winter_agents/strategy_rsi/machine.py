"""Closed Python authoring surface, also the standalone -I -S worker.

Only a validated single numeric function reaches CPython. There is no import,
ambient built-in, reflection, indexing, iteration, recursion, arbitrary call or
object input. Input contains just the required columns at each completed bar.
"""
from __future__ import annotations

import ast
import collections
import hashlib
import json
import math
import re
import struct
import sys

FLAGS = frozenset("""
    daily_up daily_down day_start day_end bottom30 top30 bottom5 top5 ready30 breakout30
    bull5 bear5 bull5_event bear5_event buy1 buy2 buy3 buy3_close exit rule_entry rule_exit
    required first_hour last_hour
""".split())
NUMBERS = frozenset("""
    open high low close volume minute prev_day_close day_open high_so_far low_so_far
    vwap center_high center_low close30 segment30 stroke30 div30 macd30 stop1 stop2 stop3
    stop3_close roc1 roc3 roc6 roc12 roc24 trend gap rel_volume range_pct position
    pressure distance_vwap stretch vol12 atr12 range_break low_break momentum30 daily_return
    overnight intraday body upper_wick lower_wick volume_shock
""".split())
# Use the same closed vocabulary in the isolated interpreter and in the feature builder.
# h4 = 48 scheduled regular 5-minute slots, d1 = one scheduled exchange session.
HIGH_FLAGS = frozenset(prefix+"_"+field for prefix in ("h4","d1") for field in (
    "ready","bottom","top","breakout","buy1","buy2","buy3","buy3_close","exit"))
HIGH_NUMBERS = frozenset(prefix+"_"+field for prefix in ("h4","d1") for field in (
    "open","high","low","close","volume","prev_close","ret","macd","center_low","center_high",
    "stroke","segment","div","stop1","stop2","stop3","coverage"))
FLAGS |= HIGH_FLAGS
NUMBERS |= HIGH_NUMBERS
FIELDS = NUMBERS | FLAGS
MEMORY = frozenset(("armed anchor age peak trough level count value phase score trail trigger "
                    "retry_on retry_age retry_low retry_high retry_rank").split())
WINDOWS = frozenset("lag sma ema highest lowest stdev rsi recent all_true".split())
HELPERS = {"min": (2,4), "max": (2,4), "abs": (1,1), "valid": (1,1)}
SIGNATURE = "def strategy(bar, memory):"
LIMIT = 6400
_ORDER = ("enter", "exit", "stop", "rank")
_ID = re.compile("[a-z][a-z0-9_]{0,31}")
_RESERVED = set(HELPERS) | WINDOWS | {"strategy", "bar", "memory"}
_BAD = "請用受限 Python，只寫一個 strategy(bar, memory) 函式。"


def _err(node, text):
    raise ValueError(f"第 {getattr(node, 'lineno', 1)} 行，{text}")


class Check:
    def __init__(self):
        self.fields = set()
        self.windows = {}
        self.names = {}
        self.writes = set()

    def attribute(self, node, write=False):
        if not isinstance(node.value, ast.Name):
            _err(node, "不可使用巢狀屬性。")
        ref, field = node.value.id, node.attr
        if ref == "bar" and (field in FIELDS or field=="qs_score") and not write:
            self.fields.add(field)
        elif ref == "memory" and field in MEMORY:
            if write:
                self.writes.add(field)
        else:
            _err(node, "只可讀取已公開的 bar 欄位及讀寫 memory 指定欄位。")

    def expr(self, n, defined, d=0):
        if d > 18:
            _err(n, "算式巢狀過深。")

        def need(child):
            self.expr(child, defined, d+1)

        if isinstance(n, ast.Constant):
            if type(n.value) not in (bool, int, float) or not abs(n.value) <= 1e10:
                _err(n, "僅接受有限數字及布林值。")
        elif isinstance(n, ast.Name):
            if n.id not in defined:
                _err(n, "本地變數未在所有路徑賦值，或欠缺 bar. 前綴。")
        elif isinstance(n, ast.Attribute):
            self.attribute(n)
        elif isinstance(n, ast.BinOp) and type(n.op) in (ast.Add, ast.Sub, ast.Mult, ast.Div):
            need(n.left)
            need(n.right)
        elif isinstance(n, ast.BoolOp) and type(n.op) in (ast.And, ast.Or):
            for arg in n.values:
                need(arg)
        elif isinstance(n, ast.UnaryOp) and type(n.op) in (ast.Not, ast.USub, ast.UAdd):
            need(n.operand)
        elif isinstance(n, ast.Compare) and all(type(op) in (
                ast.Eq, ast.NotEq, ast.Gt, ast.GtE, ast.Lt, ast.LtE) for op in n.ops):
            need(n.left)
            for arg in n.comparators:
                need(arg)
        elif isinstance(n, ast.IfExp):
            need(n.test)
            need(n.body)
            need(n.orelse)
        elif isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and not n.keywords:
            fn = n.func.id
            if fn in WINDOWS and len(n.args) == 2:
                field, length = n.args
                if (not isinstance(field, ast.Attribute) or not isinstance(field.value, ast.Name)
                        or field.value.id != "bar" or field.attr not in FIELDS
                        or not isinstance(length, ast.Constant) or type(length.value) is not int
                        or not 1 <= length.value <= 504):
                    _err(n, "歷史函式只能用 bar.欄位 及 1 到 504 的整數。")
                if fn != "lag" and (field.attr in FLAGS) != (fn in {"recent","all_true"}):
                    _err(n, "歷史欄位類型錯誤。")
                if field.attr in {"required","rule_entry","rule_exit"}:
                    _err(n, "不可對保護條件再套用歷史函式。")
                recipe = (fn, field.attr, length.value)
                self.windows.setdefault(recipe, "series" + str(len(self.windows)))
                if len(self.windows) > 16:
                    _err(n, "最多 16 個不同歷史函式。")
            elif fn in HELPERS and HELPERS[fn][0] <= len(n.args) <= HELPERS[fn][1]:
                for arg in n.args:
                    need(arg)
            else:
                _err(n, "函式或參數不支援。")
        else:
            _err(n, "未核准的 Python 運算。")

    def block(self, lines, defined, depth=0):
        result = set(defined)
        for stmt in lines:
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1:
                self.expr(stmt.value, result)
                target = stmt.targets[0]
                if isinstance(target, ast.Attribute):
                    self.attribute(target, True)
                elif isinstance(target, ast.Name) and _ID.fullmatch(target.id) and target.id not in _RESERVED:
                    self.names.setdefault(target.id, "v"+str(len(self.names)))
                    result.add(target.id)
                else:
                    _err(stmt, "只能為本地變數或 memory 欄位賦值。")
            elif isinstance(stmt, ast.If):
                if depth >= 6:
                    _err(stmt, "條件分支最多 6 層，elif 也算一層。請先用布林變數合併條件，再用較淺的 if 分支。")
                self.expr(stmt.test, result)
                result = self.block(stmt.body, result, depth+1) & self.block(stmt.orelse, result, depth+1)
            else:
                _err(stmt, "支援賦值和 if/elif/else，僅可在最後一行 return。")
        return result


def validate(source):
    if (not isinstance(source, str) or len(source) > LIMIT or len(source.splitlines()) > 100
            or "\x00" in source or "\\" in source or any(ord(c) < 32 and c not in "\n\r\t" for c in source)):
        raise ValueError(_BAD)
    try:
        tree = ast.parse(source)
    except (SyntaxError, ValueError, RecursionError, OverflowError) as e:
        raise ValueError(f"第 {getattr(e,'lineno',1)} 行，語法錯誤。"+_BAD) from None
    if len(tree.body) != 1 or not isinstance(tree.body[0], ast.FunctionDef) or sum(1 for _ in ast.walk(tree)) > 640:
        raise ValueError(_BAD+"上限為 640 個語法節點。")
    func = tree.body[0]
    a = func.args
    if (func.name != "strategy" or func.decorator_list or func.returns or getattr(func,"type_params",[])
            or a.posonlyargs or a.kwonlyargs or a.defaults or a.kw_defaults or a.vararg or a.kwarg
            or [arg.arg for arg in a.args] != ["bar","memory"] or any(x.annotation for x in a.args)):
        raise ValueError(_BAD+"不允許裝飾器、型別標註或預設值。")
    last = func.body[-1]
    if (not isinstance(last, ast.Return) or not isinstance(last.value, ast.Tuple)
            or len(last.value.elts) != 4):
        _err(last, "結尾應回傳 enter, exit, stop, rank 四個純量。")
    check = Check()
    defined = check.block(func.body[:-1], set())
    for item in last.value.elts:
        check.expr(item, defined)
    if not check.fields and not check.windows:
        raise ValueError("不能忽略所有行情欄位。")
    return tree, check


def _sha(body):
    return hashlib.sha256(body.encode()).hexdigest()


def describe(source):
    tree, check = validate(source)
    normalized = ast.unparse(tree) + "\n"
    # Ignore local renames, comments, and numeric values when detecting parameter-only edits.
    for n in ast.walk(tree):
        if isinstance(n, ast.Name) and n.id in check.names:
            n.id = check.names[n.id]
        if isinstance(n, ast.Constant) and type(n.value) in (float, int):
            n.value = 1
    return dict(source=normalized, sha256=_sha(normalized), shape=_sha(ast.dump(tree)),
                fields=sorted(check.fields), writes=sorted(check.writes),
                series={v:list(k) for k,v in check.windows.items()})


class _Lower(ast.NodeTransformer):
    def __init__(self, windows):
        self.windows = windows

    def visit_Call(self, node):
        if node.func.id in WINDOWS:
            field, length = node.args
            name = self.windows[(node.func.id, field.attr, length.value)]
            return ast.copy_location(ast.Attribute(ast.Name("bar", ast.Load()), name, ast.Load()),node)
        return self.generic_visit(node)

    def visit_BinOp(self, node):
        # Prevent growth of Python arbitrary-precision integers (including bool arithmetic).
        node = self.generic_visit(node)
        node.left = ast.Call(ast.Name("_float", ast.Load()), [node.left], [])
        return node

    def visit_Constant(self, node):
        return ast.copy_location(ast.Constant(float(node.value)),node) if type(node.value) is int else node


def _compile(source):
    tree, check = validate(source)
    lowered = ast.fix_missing_locations(_Lower(check.windows).visit(tree))
    context = {"__builtins__": {}, "_float":float, "min":min, "max":max, "valid":math.isfinite, "abs":abs}
    # CPython compiles the validated tree itself, never the untrusted source string.
    exec(compile(lowered, "<strategy>", "exec", dont_inherit=True, optimize=0), context)
    return context["strategy"], check


class _State:
    __slots__ = tuple(sorted(MEMORY))

    def __init__(self):
        for name in self.__slots__:
            setattr(self, name, 0.0)


def layout(check):
    return sorted(check.fields)+list(check.windows.values())


def _worker():
    stream = sys.stdin.buffer
    info = json.loads(stream.readline(65536))
    fn, check = _compile(info["source"])
    names = layout(check)
    row = collections.namedtuple("Bar", names)
    packed = struct.Struct("<"+"d"*(1+len(names)))
    emit = struct.Struct("<dddddd")
    length = info["n"]
    if type(length) is not int or not 0 < length <= 3400000 or len(names) > 64:
        raise ValueError("單次輸入超過限制。")
    memory = _State()
    left = length
    output = sys.stdout.buffer
    while left:
        count = min(4096, left)
        data = stream.read(packed.size*count)
        if len(data) != packed.size * count:
            raise ValueError("歷史資料長度錯誤。")
        results = bytearray()
        for values in packed.iter_unpack(data):
            if values[0]:
                memory = _State()
            prior = bool(memory.armed)
            enter, leave, stop, rank = fn(row(*values[1:]), memory)
            if (enter not in (0,1) or leave not in (0,1) or not math.isfinite(rank)
                    or abs(rank) > 1e12 or not 0 <= stop <= 1e10
                    or any(not abs(getattr(memory, k)) <= 1e12 for k in check.writes)):
                raise ValueError("進出場應為布林值，停損應非負，排序及記憶值須為有限數字。")
            results.extend(emit.pack(enter, leave, stop, rank, bool(memory.armed) and not prior,
                                     prior and not memory.armed and not enter))
        output.write(results)
        left -= count
    output.flush()


if __name__ == "__main__":
    try:
        _worker()
    except Exception as exc:
        # Never forward a traceback, file name or input data out of this process.
        message = ("除數為零，請加入分母保護。" if isinstance(exc, ZeroDivisionError)
                   else str(exc)[:180] if isinstance(exc, ValueError) else "程式計算失敗。")
        sys.stderr.buffer.write(message.encode("utf8"))
        raise SystemExit(2)
