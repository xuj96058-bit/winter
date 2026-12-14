"""Prospective research registry with an immutable rule, calendar and one upload.

Registration is local. Hashes detect inconsistent records but cannot attest to
the workstation clock, prove vendor authenticity or prevent database replacement.
No result from this module changes a committee decision or grants execution.
"""
from __future__ import annotations

from bisect import bisect_right
from contextlib import contextmanager
import csv
from datetime import date, datetime, time, timezone
from hashlib import sha256
from io import StringIO
import json
import math
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit

import numpy as np
import pandas as pd

from . import quant_committee as committee, quant_replay as replay

try:
    from early_winter.analyst_portfolio import _NY, _sessions
except ModuleNotFoundError:  # Standalone workbench checkout
    from engine.src.early_winter.analyst_portfolio import _NY, _sessions


SESSIONS = 63
WARMUP = 300
HEADER = ("Date", "Symbol", "Open", "Close", "Adj Close", "Dividend", "Source", "Captured UTC")
_DAYS = tuple(_sessions(date(2015, 1, 1), date(2028, 12, 31)))
_DECISIONS = {"reject", "revise", "insufficient", "eligible_for_holdout"}
_KINDS = {"rotation", "tsmom", "bab", "stat_arb", "vrp"}
_COSTS = {"base": dict(cost=10, borrow=100, delay=1), "double": dict(cost=20, borrow=200, delay=1),
          "high_borrow": dict(cost=10, borrow=500, delay=1), "delay": dict(cost=10, borrow=100, delay=2)}


def _now():
    return datetime.now(timezone.utc)


def _path(db_path):
    if db_path is None:
        from . import a1
        return a1.PRIVATE / "quant_forward.sqlite3"
    return Path(db_path)


def _head(db):
    # Bind membership and order separately from the payload checks. A removed
    # settlement must not reopen the window for another upload.
    return committee.digest([
        db.execute("SELECT id FROM forward_plan ORDER BY rowid").fetchall(),
        db.execute("SELECT id,checksum FROM forward_result ORDER BY rowid").fetchall(),
    ])


@contextmanager
def _db(path, *, write=False):
    if write:
        path.parent.mkdir(parents=True, exist_ok=True)
    db = sqlite3.connect(path, timeout=30)
    try:
        db.execute("PRAGMA foreign_keys=ON")
        db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        if write:
            db.execute("CREATE TABLE IF NOT EXISTS forward_plan(id TEXT PRIMARY KEY, body BLOB NOT NULL)")
            db.execute("""CREATE TABLE IF NOT EXISTS forward_result(
                id TEXT PRIMARY KEY REFERENCES forward_plan(id), body BLOB NOT NULL,
                checksum TEXT NOT NULL, upload BLOB NOT NULL)""")
            db.execute("CREATE TABLE IF NOT EXISTS forward_head(id INTEGER PRIMARY KEY, digest TEXT NOT NULL)")
            db.execute("INSERT OR IGNORE INTO forward_head VALUES(1,?)", (committee.digest([[], []]),))
        if db.execute("SELECT digest FROM forward_head WHERE id=1").fetchone() != (_head(db),):
            raise ValueError("前瞻登記或結算日誌不完整")
        yield db
        if write:
            db.execute("UPDATE forward_head SET digest=? WHERE id=1", (_head(db),))
        db.commit()
    finally:
        db.close()


def _plans(db):
    for key, body in db.execute("SELECT id,body FROM forward_plan ORDER BY rowid DESC"):
        if sha256(body).hexdigest() != key:
            raise ValueError("前瞻登記紀錄指紋不符")
        yield key, json.loads(body)


def _plan(db, key):
    for identifier, body in _plans(db):
        if identifier == key:
            return body
    raise ValueError("找不到前瞻登記")


def _code():
    return sha256(Path(__file__).read_bytes().replace(b"\r\n", b"\n")).hexdigest()


def _dates(now):
    i = bisect_right(_DAYS, now.astimezone(_NY).date())
    if i < WARMUP or i + SESSIONS > len(_DAYS):
        raise ValueError("已核對紐約交易日曆未涵蓋完整觀察期")
    days = _DAYS[i-WARMUP:i+SESSIONS]
    # Conservative publication cutoff, including on shortened equity sessions.
    due = datetime.combine(days[-1], time(17), _NY).astimezone(timezone.utc)
    return [d.isoformat() for d in days], due


def _review(doc, kind):
    try:
        if (kind not in _KINDS or kind not in committee.RULES or doc["protocol"] != committee.protocol()
                or doc["research_only"] is not True or doc["execution_authorized"] is not False):
            raise ValueError("策略或規則指紋不符")
        item = doc["strategies"][kind]
        symbols = ["SPY", "^VIX"] if kind == "vrp" else sorted(replay.archive.SYMBOLS)
        decision = item["decision"]
        expected = committee.decide(item, item["statistics"])
        if (item["kind"] != kind or decision not in _DECISIONS or item["rule"] != committee.RULES[kind]
                or item["symbols"] != symbols or item["execution_authorized"] is not False
                or any(item[k] != v for k, v in expected.items())
                or item["data_sha256"] != doc["protocol"]["sources"][int(kind == "vrp")]):
            raise ValueError("驗收結果與註冊策略不符")
        return symbols, decision, committee.digest(doc)
    except (KeyError, TypeError, IndexError, AttributeError):
        raise ValueError("前瞻登記需要完整研究驗收紀錄") from None


def register(doc, kind, *, db_path=None):
    """Freeze one canonical committee rule for the next 63 XNYS sessions."""
    symbols, decision, fingerprint = _review(doc, kind)
    with _db(_path(db_path), write=True) as db:
        now = _now()
        days, due = _dates(now)
        start, end = days[WARMUP], days[-1]
        for _, row in _plans(db):
            # The semantic key is the built-in strategy, never its display
            # title, document ID, run hash or original committee verdict.
            if row["kind"] == kind and row["start"] <= end and row["end"] >= start:
                raise ValueError("相同策略已有重疊的前瞻觀察期")
        plan = dict(kind=kind, decision=decision, symbols=symbols, registered_at=now.isoformat(),
                    sessions=SESSIONS, warmup_start=days[0], start=start, end=end, due_at=due.isoformat(),
                    calendar=days, costs=_COSTS, variant=0, research_only=True, execution_authorized=False,
                    promotion_authorized=False, document_sha256=fingerprint, code_sha256=_code(),
                    protocol_sha256=committee.digest(doc["protocol"]), rule_sha256=committee.digest(committee.RULES[kind]))
        key = committee.digest(plan)
        db.execute("INSERT INTO forward_plan VALUES (?,?)", (key, committee.encode(plan)))
        return key


def history(*, db_path=None):
    """Return newest entries first, excluding uploaded prices and source URLs."""
    path = _path(db_path)
    if not path.is_file() or path.stat().st_size == 0:
        return []
    now = _now()
    rows = []
    with _db(path) as db:
        for key, plan in _plans(db):
            result = db.execute("SELECT body,checksum,upload FROM forward_result WHERE id=?", (key,)).fetchone()
            status = "ready" if datetime.fromisoformat(plan["due_at"]) <= now else "pending"
            evidence, report = "registered_only", None
            if result:
                body, checksum, raw = result
                if sha256(body).hexdigest() != checksum:
                    raise ValueError("前瞻結算紀錄指紋不符")
                report = json.loads(body)
                if report["id"] != key or report["source_sha256"] != sha256(raw).hexdigest():
                    raise ValueError("前瞻原始日線指紋不符")
                evidence, status = report["evidence"], "settled"
            plan.pop("calendar")
            rows.append(dict(plan, id=key, status=status, evidence=evidence, report=report))
    return rows


def template(id, *, db_path=None):
    """Exact required rows in chronological order. Emit UTF-8 for spreadsheet readers."""
    path = _path(db_path)
    if not path.is_file():
        raise ValueError("找不到前瞻登記")
    with _db(path) as db:
        plan = _plan(db, id)
    stream = StringIO(newline="")
    writer = csv.writer(stream)
    writer.writerow(HEADER)
    for day in plan["calendar"]:
        for symbol in plan["symbols"]:
            writer.writerow([day, symbol, "", "", "", "", "", ""])
    return stream.getvalue().encode("utf-8-sig")


def _source(url, stamp, due, now):
    if (len(url) > 512 or not re.fullmatch(r"https://[A-Za-z0-9.-]+/[A-Za-z0-9._%~+/:-]*", url)
            or "." not in urlsplit(url).netloc or re.search(r"sk-[\w-]{16,}", url)):
        raise ValueError("Source 須為不含金鑰、登入資訊或查詢參數的 HTTPS 來源頁")
    if len(stamp) > 40 or not stamp.endswith(("Z", "+00:00")):
        raise ValueError("Captured UTC 需要含 UTC 時區的 ISO 時戳")
    captured = datetime.fromisoformat(stamp.replace("Z", "+00:00"))
    if captured.utcoffset() is None or not due <= captured <= now:
        raise ValueError("日線必須在到期後取得，不能使用未來時間")
    return sha256(url.encode()).hexdigest(), captured.isoformat()


def _number(text, *, dividend=False):
    if len(text) > 32 or not re.fullmatch(r"(?:[0-9]+(?:\.[0-9]*)?|\.[0-9]+)(?:[eE][+-]?[0-9]{1,3})?", text):
        raise ValueError("缺少行情或數字格式不正確")
    value = float(text)
    if not math.isfinite(value) or not (0 if dividend else 1e-8) <= value <= 1e9:
        raise ValueError("價格應為正數且股息不得為負")
    return value


def _market(plan, raw, now):
    if not isinstance(raw, bytes) or not 0 < len(raw) <= 10*1024*1024:
        raise ValueError("需要 10 MiB 以內的 UTF-8 CSV 日線")
    days, symbols = plan["calendar"], plan["symbols"]
    due = datetime.fromisoformat(plan["due_at"])
    data, sources = {}, {}
    try:
        reader = csv.reader(StringIO(raw.decode("utf-8-sig"), newline=""), strict=True)
        if tuple(next(reader, [])) != HEADER:
            raise ValueError("CSV 欄位與前瞻模板不一致")
        for row in reader:
            if len(row) != len(HEADER):
                raise ValueError("日線 CSV 欄數不正確")
            day, symbol, op, close, adj, div, url, stamp = row
            if symbol not in symbols or (day, symbol) in data:
                raise ValueError("重複日線或非登記標的")
            if not re.fullmatch(r"\d{4}-\d\d-\d\d", day) or day > plan["end"]:
                raise ValueError("日期錯誤或含窗口後資料")
            receipt = _source(url, stamp, due, now)
            if sources.setdefault(symbol, receipt) != receipt:
                raise ValueError("同一標的需使用單一來源及擷取時間")
            data[day, symbol] = (_number(op), _number(close), _number(adj), _number(div, dividend=True))
    except (UnicodeError, csv.Error):
        raise ValueError("無法讀取 UTF-8 CSV 日線") from None
    # Extra contiguous history is validated but never changes the fixed model
    # initialization. This matters for path-dependent entry/exit decisions.
    start = min((k[0] for k in data), default=plan["start"])
    valid = [d.isoformat() for d in _DAYS if start <= d.isoformat() <= plan["end"]]
    if (valid[-len(days):] != days or len(data) != len(valid)*len(symbols)
            or any((d,s) not in data for d in valid for s in symbols)):
        raise ValueError("需要連續 300 個預熱交易日及完整 63 日窗口，不能缺值或混入休市日")
    op, close, adj, div = np.asarray([[data[d,s] for s in symbols] for d in valid]).transpose(2, 0, 1)
    for j, symbol in enumerate(symbols):
        if symbol == "^VIX":
            if (div[:, j] != 0).any() or not np.array_equal(close[:, j], adj[:, j]):
                raise ValueError("VIX 指數不得含股息或調整")
            continue
        # Quotes are split-adjusted. Independent vendor adjusted closes
        # validate dividend factors, never paid a second time on the book.
        prev = close[:-1, j]
        fraction = adj[:, j] / close[:, j]
        implied = prev * (1 - fraction[:-1] / fraction[1:])
        overnight = (op[1:, j] + div[1:, j]) / prev
        if (not np.allclose(implied, div[1:, j], rtol=1e-4, atol=2e-5*prev)
                or np.any(div[1:, j] >= prev) or np.any((overnight < .60) | (overnight > 1.60))):
            raise ValueError("請核對拆股調整、股息及隔夜價格跳空")
    frames = [pd.DataFrame(a[-len(days):], index=pd.to_datetime(days), columns=symbols) for a in (op, close, div)]
    return replay.Market(*frames, sha256(raw).hexdigest()), sources


def settle(id, raw_csv_bytes, *, db_path=None):
    """One atomic settlement after maturity. Invalid inputs do not consume the upload."""
    path = _path(db_path)
    if not path.is_file():
        raise ValueError("找不到前瞻登記")
    with _db(path, write=True) as db:
        plan = _plan(db, id)
        if db.execute("SELECT 1 FROM forward_result WHERE id=?", (id,)).fetchone():
            raise ValueError("此觀察期已結算，不可重試")
        now = _now()
        if now < datetime.fromisoformat(plan["due_at"]):
            raise ValueError("觀察期尚未到期")
        kind = plan["kind"]
        if (plan["protocol_sha256"] != committee.digest(committee.protocol()) or plan["code_sha256"] != _code()
                or plan["rule_sha256"] != committee.digest(committee.RULES.get(kind))
                or plan["calendar"] != _dates(datetime.fromisoformat(plan["registered_at"]))[0]
                or plan["costs"] != _COSTS):
            raise ValueError("登記後規則、程式或日曆已變更，拒絕用新版本追溯結算")
        market, receipts = _market(plan, raw_csv_bytes, now)
        signals = market.signals()
        target = replay.targets(kind, signals, plan["variant"])
        records = {}
        for key, settings in plan["costs"].items():
            series, record = replay.replay(market, target, WARMUP, kind=kind, verify=True, **settings)
            if len(series) != SESSIONS or not np.isfinite(series.to_numpy()).all():
                raise ValueError("結算窗口未完整重播")
            records[key] = record
        report = dict(id=id, kind=kind, decision=plan["decision"], settled_at=now.isoformat(),
                      start=plan["start"], end=plan["end"], sessions=SESSIONS,
                      protocol_sha256=plan["protocol_sha256"], source_sha256=market.source, sources=receipts,
                      evidence="uploaded_unverified", research_only=True, execution_authorized=False,
                      promotion_authorized=False, **records)
        encoded = committee.encode(report)
        db.execute("INSERT INTO forward_result VALUES (?,?,?,?)",
                   (id, encoded, sha256(encoded).hexdigest(), raw_csv_bytes))
        return json.loads(encoded)
