"""Standalone numeric worker. Only a closed instruction set crosses the pipe."""
from collections import deque
from statistics import fmean, pstdev, correlation
import json
import math
import operator
import os
import sys

FIELDS = ("open", "high", "low", "close", "volume")
UNARY = {"neg":operator.neg, "abs":abs, "log":math.log, "sqrt":math.sqrt, "exp":math.exp}
BINARY = {"add":operator.add, "sub":operator.sub, "mul":operator.mul, "div":operator.truediv, "pow":math.pow}
WINDOWS = ("sma","ema","std","lag","roc","delta","rsi","highest","lowest","sum","corr","zscore")
MAX_WINDOW = 504
MAX_POINTS = 200_000


def finite(value):
    if isinstance(value, (float,int)) and math.isfinite(value) and abs(value) < 1e80:
        return float(value)
    return None


def scalar(fn, *values):
    if None in values:
        return None
    try:
        return finite(fn(*values))
    except (ValueError, ArithmeticError):
        return None


def rolling(op, args, n):
    if type(n) is not int or not 1 <= n <= MAX_WINDOW:
        raise ValueError("window")
    prev = None
    out = []
    values = args[0]
    window = deque(maxlen=n)
    for i, x in enumerate(values):
        y = None
        if op in ("lag","roc","delta"):
            p = values[i-n] if i >= n else None
            if op == "lag":
                y = p
            elif x is not None and p is not None:
                y = x-p if op == "delta" else x/p-1 if p else None
        elif op == "ema":
            prev = None if x is None else x if prev is None else prev + 2*(x-prev)/(n+1)
            y = prev
        else:
            v = x
            if op == "rsi":
                v = x-values[i-1] if i and x is not None and values[i-1] is not None else None
            if v is None or (op == "corr" and args[1][i] is None):
                window.clear()
            else:
                window.append(v)
            if len(window) == n:
                if op == "sma": y = fmean(window)
                elif op == "std": y = pstdev(window)
                elif op == "highest": y = max(window)
                elif op == "lowest": y = min(window)
                elif op == "sum": y = math.fsum(window)
                elif op == "corr": y = scalar(correlation, list(window), args[1][i-n+1:i+1])
                elif op == "rsi":
                    total = math.fsum(map(abs, window))
                    y = 100*math.fsum(max(0,z) for z in window)/total if total else 50
                elif op == "zscore":
                    sd = pstdev(window)
                    y = (x-fmean(window))/sd if sd else None
        out.append(finite(y))
    return out


def compute(program, bars):
    """Instruction references are indices into earlier vectors. Never load a user module."""
    size = len(bars["close"])
    if not 1 <= len(program) <= 64 or size > MAX_POINTS:
        raise ValueError("size")
    slots = []
    for op, refs, param in program:
        args = [slots[i] for i in refs]
        if op in FIELDS:
            result = list(map(finite, bars[op]))
        elif op == "const":
            result = [finite(param)]*size
        elif op in UNARY:
            result = [scalar(UNARY[op], x) for x in args[0]]
        elif op in BINARY:
            result = [scalar(BINARY[op], a, b) for a,b in zip(*args)]
        elif op in WINDOWS:
            result = rolling(op,args,param)
        else:
            raise ValueError("opcode")
        if len(result) != size:
            raise ValueError("length")
        slots.append(result)
    return slots[-1]


def isolate():
    if sys.platform == "win32":
        import ctypes as c
        kernel = c.WinDLL("kernel32", use_last_error=True)
        kernel.CreateJobObjectW.restype = c.c_void_p
        handle = c.c_void_p(kernel.CreateJobObjectW(None,None))
        # Windows x64 JOBOBJECT_EXTENDED_LIMIT_INFORMATION
        if c.sizeof(c.c_void_p) != 8:
            raise RuntimeError("architecture")
        limits = c.create_string_buffer(144)
        c.c_uint32.from_buffer(limits,16).value = 0x102
        c.c_uint64.from_buffer(limits,0).value = 25 * 10_000_000
        c.c_uint64.from_buffer(limits,112).value = 512 * 1024**2
        if not (handle.value and kernel.SetInformationJobObject(handle,9,c.byref(limits),144)
                and kernel.AssignProcessToJobObject(handle,c.c_void_p(-1))):
            raise RuntimeError("job limit")
    else:
        import resource
        resource.setrlimit(resource.RLIMIT_CPU,(25,26))
        resource.setrlimit(resource.RLIMIT_AS,(512*1024**2,512*1024**2))
    def restrict(event, args):
        if event in {"open","exec","compile","import"} or event.startswith(("os.","socket.","subprocess.","ctypes.")):
            raise PermissionError(event)
    sys.addaudithook(restrict)


def main():
    isolate()
    request = json.loads(sys.stdin.buffer.read(32*1024**2+1))
    program = request["program"]
    output = {}
    for symbol, columns in request["series"].items():
        values = compute(program, columns)
        cut = len(values)*2//3
        if cut and compute(program,{key:val[:cut] for key,val in columns.items()}) != values[:cut]:
            raise ValueError("lookahead")
        output[symbol] = values
    sys.stdout.buffer.write(json.dumps(output,allow_nan=False,separators=(",",":")).encode("ascii"))


if __name__ == "__main__":
    main()
