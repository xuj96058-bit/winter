"""Translate price-factor notation into auditable, bounded vector calculations."""
import ast
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unicodedata

from . import lab_worker as vm

OPS = {ast.Add:"add",ast.Sub:"sub",ast.Mult:"mul",ast.Div:"div",ast.Pow:"pow"}
ALIASES = {"ln":"log","ts_mean":"sma","mean":"sma","ma":"sma","rolling_mean":"sma",
           "returns":"roc","ret":"roc","return_pct_decimal":"roc","ts_std":"std","stdev":"std",
           "rolling_std":"std","ts_max":"highest","ts_min":"lowest","delay":"lag","shift":"lag",
           "ts_sum":"sum","ts_corr":"corr","correlation":"corr","diff":"delta","stddev":"std"}
PRICES = {"p":"close","c":"close","v":"volume","price":"close","收盤價":"close","收市價":"close",
          "開盤價":"open","最高價":"high","最低價":"low","成交量":"volume"}


def normalize(raw):
    if not isinstance(raw, str) or not 1 <= len(raw) <= 512:
        raise ValueError("因子公式長度須在 1 至 512 字之間。")
    if any(token in raw for token in ("#","\n","\r","\\",";")):
        raise ValueError("請提供單行公式，不可包含註釋、指令或額外條件。")
    s = unicodedata.normalize("NFKC",raw).strip().lower().translate(str.maketrans("−×÷","-*/"))
    s = re.sub(r"\b(p|c|v|close|volume)_\{?t\s*-\s*(\d+)\}?",r"lag(\1,\2)",s)
    s = re.sub(r"\b(p|c|v|close|volume)_\{?t\b\}?",r"\1",s)
    s = re.sub(r"\b(close|open|high|low|volume)\.rolling\((\d+)\)\.(mean|std|max|min|sum)\(\)",
               lambda m: {"mean":"sma","std":"std","max":"highest","min":"lowest","sum":"sum"}[m[3]]+"("+m[1]+","+m[2]+")"
               if m[3] != "std" else m[0], s)
    s = re.sub(r"\b(close|open|high|low|volume)\.(shift|pct_change|diff)\((\d+)\)",
               lambda m: ("roc" if m[2]=="pct_change" else m[2])+"("+m[1]+","+m[3]+")",s)
    return s.replace("^","**")


def compile_formula(raw):
    normalized = normalize(raw)
    try:
        root = ast.parse(normalized,mode="eval").body
    except (SyntaxError,RecursionError,ValueError):
        raise ValueError("無法解析因子。請用例如 roc(close,20) / std(roc(close,1),20) 的單一算式。") from None
    program, indices, windows = [], {}, []
    def emit(node, depth=0):
        if depth>12 or len(program)>=64:
            raise ValueError("因子過於複雜，請拆分算式。")
        refs, param = [], None
        if isinstance(node,ast.Name) and PRICES.get(node.id,node.id) in vm.FIELDS:
            op = PRICES.get(node.id,node.id)
        elif isinstance(node,ast.Constant) and type(node.value) in (float,int) and abs(node.value)<=1e8:
            op, param = "const", node.value
        elif isinstance(node,ast.UnaryOp) and isinstance(node.op,ast.USub):
            op,refs = "neg",[emit(node.operand,depth+1)]
        elif isinstance(node,ast.BinOp) and type(node.op) in OPS:
            op,refs = OPS[type(node.op)],[emit(n,depth+1) for n in (node.left,node.right)]
        elif isinstance(node,ast.Call) and isinstance(node.func,ast.Name) and not node.keywords:
            op = ALIASES.get(node.func.id,node.func.id)
            args = node.args
            if op in vm.WINDOWS:
                if len(args)==1 and op!="corr" and isinstance(args[0],ast.Constant):
                    args = [ast.Name(id="close"),*args]
                if op == "roc" and len(args)==1:
                    args = [*args,ast.Constant(value=1)]
                if len(args)!=(3 if op=="corr" else 2) or not isinstance(args[-1],ast.Constant):
                    raise ValueError("窗口函數需要序列和正整數週期，如 sma(close,20)。")
                param = args[-1].value
                if type(param) is not int or not 1<=param<=vm.MAX_WINDOW:
                    raise ValueError("只支援回看 1 至 504 根 K 線，不能使用未來價格。")
                windows.append(param)
                args = args[:-1]
            elif op not in vm.UNARY or len(args)!=1:
                raise ValueError("不支援這項函數。可用 " + ", ".join((*vm.WINDOWS,*vm.UNARY)))
            refs = [emit(arg,depth+1) for arg in args]
        else:
            raise ValueError("只可用 OHLCV、常數、四則運算、次方和白名單函數。")
        key = (op,tuple(refs),param)
        if key not in indices:
            indices[key] = len(program)
            program.append([op,refs,param])
        return indices[key]
    emit(root)
    if len(program)>64 or not any(i[0] in vm.FIELDS for i in program):
        raise ValueError("公式必須含有價格或成交量，且最多 64 個運算。")
    code = ("from winter_agents.lab_worker import compute\n\n"
            "def factor(bars):\n    return compute("+repr(program)+", bars)\n")
    return dict(program=program,python=code,formula=normalized,windows=windows,
                repairs=[] if raw.strip().lower()==normalized else [dict(before=raw,after=normalized)])


def calculate(compiled,bars,timeout=28):
    series = {s:{key:[row.get(key) for row in rows] for key in vm.FIELDS} for s,rows in bars.items()}
    if sum(len(col["close"]) for col in series.values())>vm.MAX_POINTS:
        raise ValueError("研究因子上限 20 萬根 K 線，請縮短期間或減少標的。")
    payload = json.dumps(dict(program=compiled["program"],series=series),allow_nan=False).encode()
    if len(payload)>32*1024**2:
        raise ValueError("因子輸入超出 32 MiB。")
    env = {k:os.environ[k] for k in ("SYSTEMROOT","WINDIR","SYSTEMDRIVE") if k in os.environ}
    with tempfile.TemporaryDirectory() as tmp:
        try:
            proc = subprocess.run([sys.executable,"-I","-S","-B",str(Path(vm.__file__).resolve())],
                                  input=payload,cwd=tmp,env=env,capture_output=True,timeout=timeout,
                                  creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        except subprocess.TimeoutExpired:
            raise ValueError("因子測試超時，已停止該版本。") from None
    if proc.returncode:
        raise ValueError("隔離因子測試失敗或超出資源限制。")
    result=json.loads(proc.stdout)
    if any(len(result[s])!=len(rows) or not any(v is not None for v in result[s]) for s,rows in bars.items()):
        raise ValueError("有標的缺乏有效因子值，請檢查分母、欄位或縮短回看期。")
    return result
