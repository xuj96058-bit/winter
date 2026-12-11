"""Editable working libraries, separate from immutable research and paper records."""
from contextlib import closing, contextmanager
from hashlib import sha256
import json
import re
import sqlite3

from . import a1


FORMULAS = {
    "momentum": ("價格動能", "Price momentum", "close / close.shift(N) - 1"),
    "volatility": ("每日回報波動率", "Daily return volatility", "std(last N daily returns, ddof=1)"),
    "mean_gap": ("收市價與均線的距離", "Distance from moving average", "close / mean(last N closes) - 1"),
}


@contextmanager
def _connection(write=False):
    path = a1.PRIVATE / "department_strategy_library.sqlite3"
    if not write and not path.is_file():
        yield None
        return
    source = str(path) if write else path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(source, timeout=15, uri=not write)) as db, db:
        if write:
            db.execute("BEGIN IMMEDIATE")
            db.execute("CREATE TABLE IF NOT EXISTS removed(kind TEXT, id TEXT, PRIMARY KEY(kind,id))")
            db.execute("CREATE TABLE IF NOT EXISTS formulas(id TEXT PRIMARY KEY, definition TEXT NOT NULL)")
        else:
            db.execute("BEGIN")
            if not db.execute("SELECT 1 FROM sqlite_master WHERE name='formulas' AND type='table'").fetchone():
                yield None
                return
        yield db


def removed(kind):
    with _connection() as db:
        return {row[0] for row in db.execute("SELECT id FROM removed WHERE kind=?", (kind,))} if db else set()


def is_available(kind, identifier):
    return identifier not in removed(kind)


def set_available(kind, identifier, available):
    if kind not in ("factor", "strategy") or not isinstance(identifier, str) or not identifier or type(available) is not bool:
        raise ValueError("Invalid library item")
    with _connection(write=True) as db:
        if available:
            db.execute("DELETE FROM removed WHERE kind=? AND id=?", (kind, identifier))
        else:
            db.execute("INSERT OR IGNORE INTO removed VALUES(?,?)", (kind, identifier))


def add_factor(code, name, formula, window):
    code, name = code.strip().lower(), name.strip()
    if not re.fullmatch(r"user_[a-z][a-z0-9_]{0,39}", code):
        raise ValueError("因子代碼須以 user_ 開頭，後接小寫英文字母、數字或底線。 / Use a user_ identifier.")
    if not 1 <= len(name) <= 80 or any(ord(c) < 32 for c in name):
        raise ValueError("請輸入 1 至 80 字的因子名稱。 / Enter a name of up to 80 characters.")
    if formula not in FORMULAS or type(window) is not int or not 2 <= window <= 252:
        raise ValueError("請選擇公式及 2 至 252 個交易日的窗口。 / Choose a formula and a 2–252 session window.")
    definition = dict(version=1, id=code, name=name, formula=formula, window=window)
    encoded = json.dumps(definition, ensure_ascii=False, sort_keys=True)
    with _connection(write=True) as db:
        previous = db.execute("SELECT definition FROM formulas WHERE id=?", (code,)).fetchone()
        if previous and previous[0] != encoded:
            raise ValueError("這個代碼已有另一個因子定義，請使用新代碼。 / That ID belongs to another definition.")
        db.execute("INSERT OR IGNORE INTO formulas VALUES(?,?)", (code, encoded))
        db.execute("DELETE FROM removed WHERE kind='factor' AND id=?", (code,))
    return code


def custom_catalog():
    with _connection() as db:
        rows = db.execute("SELECT id, definition FROM formulas ORDER BY id").fetchall() if db else []
    result = []
    for code, encoded in rows:
        definition = json.loads(encoded)
        op, n = definition["formula"], definition["window"]
        if definition["version"] != 1 or definition["id"] != code:
            raise ValueError("Unsupported saved factor definition")
        result.append(dict(id=code, zoo="custom", nickname=definition["name"], name_zh=definition["name"],
                           theme=[op], columns_required=["close"], extras_required=[], requires_sector=False,
                           min_warmup_bars=n if op == "mean_gap" else n + 1,
                           formula_latex=FORMULAS[op][2].replace("N", str(n)), definition=definition,
                           source_sha256=sha256(encoded.encode()).hexdigest()))
    return result


def custom_scores(meta, close):
    op, n = meta["definition"]["formula"], meta["definition"]["window"]
    if op == "momentum":
        return close / close.shift(n) - 1
    if op == "volatility":
        return close.pct_change(fill_method=None).rolling(n).std(ddof=1)
    if op == "mean_gap":
        return close / close.rolling(n).mean() - 1
    raise ValueError("Unknown local factor formula")
