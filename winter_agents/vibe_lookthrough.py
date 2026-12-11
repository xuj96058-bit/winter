"""Offline point-in-time equity exposure of an equal-weight ETF signal."""
import csv
from datetime import date
from decimal import Decimal
from hashlib import sha256
from io import StringIO
import re

from .a1 import SECTORS

HEADER = "etf,symbol,weight_pct,as_of,published_at,source"
MAX_BYTES = 2_000_000
MAX_ROWS = 20000
SYMBOL = re.compile(r"[A-Z][A-Z0-9]*(?:[.-][A-Z0-9]+)*", re.ASCII)
NOT_EQUITY = {"CASH", "USD", "OTHER", "OTHERS", "TOTAL", "UNKNOWN", "NA", "UNIDENTIFIED"}
WEIGHT = re.compile(r"(?:0|[1-9]\d{0,2})(?:\.\d{1,8})?", re.ASCII)


def day(s):
    if not isinstance(s, str) or not re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", s):
        raise ValueError("日期須為 YYYY-MM-DD。 / Use YYYY-MM-DD dates.")
    try:
        return date.fromisoformat(s)
    except ValueError as exc:
        raise ValueError("無效日期。 / Invalid date.") from exc


def _read(blob):
    if isinstance(blob, str):
        blob = blob.encode("utf-8")
    if not isinstance(blob, bytes) or len(blob) > MAX_BYTES:
        raise ValueError("請提供 2 MB 以內的 UTF-8 CSV。 / Use a UTF-8 CSV up to 2 MB.")
    try:
        lines = csv.reader(StringIO(blob.decode("utf-8-sig"), newline=""), strict=True)
        cols = [v.strip().lower().replace(" ", "_") for v in next(lines, [])]
        cols = ["symbol" if name == "equity_symbol" else name for name in cols]
        if len(cols) != 6 or set(cols) != set(HEADER.split(",")):
            raise ValueError("欄名不符。 / Required columns: " + HEADER)
        books = {}
        for i, row in enumerate(lines, 2):
            if i > MAX_ROWS + 1:
                raise ValueError("資料超過 20,000 行。 / Too many rows.")
            if len(row) != len(cols):
                raise ValueError(f"第 {i} 行欄數錯誤。 / Wrong column count at row {i}.")
            r = dict(zip(cols, (v.strip() for v in row)))
            etf, sym, w = r["etf"].upper(), r["symbol"].upper(), r["weight_pct"]
            if (etf not in SECTORS or not SYMBOL.fullmatch(sym) or len(sym) > 24
                    or sym in SECTORS or sym in NOT_EQUITY):
                raise ValueError(f"第 {i} 行 ETF 或股票代碼無效。 / Invalid ETF or equity symbol at row {i}.")
            asof, published = day(r["as_of"]), day(r["published_at"])
            if asof > published:
                raise ValueError(f"第 {i} 行公布日早於持倉日。 / Publication precedes holdings date at row {i}.")
            if not WEIGHT.fullmatch(w) or not 0 < Decimal(w) <= 100:
                raise ValueError(f"第 {i} 行權重無效，須大於 0 且不超過 100。 / Invalid percentage at row {i}.")
            src = r["source"]
            if not src or len(src) > 512 or any(not c.isprintable() for c in src):
                raise ValueError(f"第 {i} 行來源無效。 / Invalid source at row {i}.")
            k = (etf, asof, published)
            if k not in books:
                books[k] = {"weights": {}, "source": src, "total": Decimal(0)}
            record = books[k]
            if record["source"] != src or sym in record["weights"]:
                raise ValueError(f"第 {i} 行重複股份或同一期來源不一致。 / Duplicate symbol or competing source at row {i}.")
            record["weights"][sym] = Decimal(w)
            record["total"] += Decimal(w)
            if record["total"] > 100:
                raise ValueError(f"第 {i} 行令該 ETF 的持倉超過 100%。 / ETF snapshot exceeds 100% at row {i}.")
        if not books:
            raise ValueError("請提供至少一行持倉。 / No holdings rows.")
    except (csv.Error, UnicodeError) as exc:
        raise ValueError("無法讀取 UTF-8 CSV。 / Invalid UTF-8 CSV.") from exc
    return books, sha256(blob).hexdigest()


def _selection(report, leg, signal):
    matched = [r for r in report[leg]["rankings"] if r["signal_date"] == signal]
    if len(matched) != 1:
        raise ValueError("找不到唯一的訊號日。 / Missing or duplicate signal.")
    names = matched[0]["selected"]
    if not isinstance(names, list) or not names or len(set(names)) != len(names) or set(names) - set(SECTORS):
        raise ValueError("ETF 清單無效。 / Invalid ETF selection.")
    return list(names)


def _basket(books, selected, cutoff):
    holdings, funds = {}, []
    # Keep totals in ETF percentage units and divide just once. Avoid rounding
    # 1/3 in the inputs, particularly when every snapshot totals exactly 100.
    total = Decimal(0)
    for etf in selected:
        keys = [k for k in books if k[0] == etf and k[2] < cutoff]
        if not keys:
            funds.append(dict(etf=etf, as_of=None, published_at=None, age_days=None, source=None, covered_pct=0.0))
            continue
        _, asof, published = k = max(keys, key=lambda k: k[1:])
        record = books[k]
        funds.append(dict(etf=etf, as_of=asof.isoformat(), published_at=published.isoformat(),
                          age_days=(cutoff-asof).days, source=record["source"], covered_pct=float(record["total"])))
        total += record["total"]
        for s, w in record["weights"].items():
            holdings.setdefault(s, {})[etf] = w
    n = Decimal(len(selected))
    equities = sorted([dict(symbol=s, weight_pct=float(sum(sub.values())/n),
                            by_etf_pct={e: float(v/n) for e, v in sub.items()}) for s, sub in holdings.items()],
                      key=lambda row: (-row["weight_pct"], row["symbol"]))
    return dict(selected=selected, funds=funds, equities=equities, covered_pct=float(total/n),
                unknown_pct=float((100*n-total)/n))


def analyze(report, signal_date, csv_data):
    """Select each ETF's most recent snapshot published before the signal day.

    Percentages remain percentages of the full selected basket. Missing ETFs,
    cash, omitted partial holdings and non-equity assets remain unclassified.
    """
    cutoff = day(signal_date)
    legs = {leg: _selection(report, leg, signal_date) for leg in ("original", "factor")}
    books, digest = _read(csv_data)
    result = {leg: _basket(books, selected, cutoff) for leg, selected in legs.items()}
    unique = sorted({r["symbol"] for b in result.values() for r in b["equities"]})
    weights = {leg: {r["symbol"]: r for r in b["equities"]} for leg, b in result.items()}
    rows = []
    for s in unique:
        pair = {leg: weights[leg].get(s, {}).get("weight_pct", 0.0) for leg in legs}
        rows.append(dict(symbol=s, original_known_pct=pair["original"], factor_known_pct=pair["factor"],
                         original_etfs=list(weights["original"].get(s, {}).get("by_etf_pct", {})),
                         factor_etfs=list(weights["factor"].get(s, {}).get("by_etf_pct", {}))))
    rows.sort(key=lambda x: (-max(x["original_known_pct"], x["factor_known_pct"]), x["symbol"]))
    return dict(result, signal_date=signal_date, report_id=report.get("id"), csv_sha256=digest,
                equities=rows, research_only=True)
