"""Read-only bars for historical custom strategies. Never refresh a trading service."""
from functools import lru_cache
from hashlib import sha256
from io import BytesIO
import json
import math
import re

from . import a1, a3


def _capture():
    base = a1.PRIVATE.parents[2] / "data" / "ndxbots_market"
    pointer = base / "current.json"
    if not pointer.is_file():
        return None
    name = json.loads(pointer.read_text(encoding="utf-8"))["capture"]
    if not re.fullmatch(r"\d{8}T\d+Z-[a-f0-9]{8}", name):
        raise ValueError("Invalid Winter market capture")
    return base / name


@lru_cache(maxsize=2)
def _meta(folder):
    return json.loads((folder / "metadata.json").read_text(encoding="utf-8"))


def panel_symbols():
    try:
        folder = _capture()
        if not folder or not (folder / "daily.parquet").is_file():
            return set()
        meta = _meta(folder)
        available = set(meta["symbols"]) | {meta["benchmark"]}
        return {s for s in available if re.fullmatch("[A-Z]{1,6}", s) and s not in meta.get("missing_symbols", [])}
    except (KeyError, TypeError, ValueError, OSError, IndexError):
        return set()


@lru_cache(maxsize=1)
def _panel(folder, digest, mtime_ns, size):
    import pyarrow.parquet as pq
    blob = (folder / "daily.parquet").read_bytes()
    if sha256(blob).hexdigest() != digest:
        raise ValueError("本機日線檔案與封存版本不符，已停止回測。")
    return pq.read_table(BytesIO(blob), columns=["date", "code", "open", "high", "low", "close", "volume"])


def _daily(symbol, cutoff, extra_fields):
    import pyarrow.compute as pc
    folder = _capture()
    meta = _meta(folder)
    digest = meta["panel_sha256"]
    stat = (folder / "daily.parquet").stat()
    table = _panel(folder, digest, stat.st_mtime_ns, stat.st_size)
    rows = table.filter(pc.equal(table["code"], "US." + symbol))
    bars = {}
    for row in rows.to_pylist():
        day = str(row["date"])[:10]
        if day > cutoff:
            continue
        if day in bars or any(not math.isfinite(row[k]) or row[k] <= 0 for k in ("open", "high", "low", "close", "volume")):
            raise ValueError(f"{symbol} 在 {day} 的日線無效。")
        # Allow only the rounding tolerance used by the local market importer.
        lo, hi = min(row["open"], row["close"]), max(row["open"], row["close"])
        if row["low"] > lo * 1.000001 or row["high"] < hi * .999999:
            raise ValueError(f"{symbol} 在 {day} 的價格區間無效。")
        row.update(low=min(row["low"], lo), high=max(row["high"], hi))
        bars[day] = dict(date=day, dividend=0, **{k: row[k] for k in ("open", "close", *extra_fields)})
    return bars, dict(symbol=symbol, sha256=digest, adjusted=True, basis=meta["price_basis"],
                      captured_at=meta["fetched_at"], capture=folder.name, last_split="", available_through=meta["as_of"],
                      url=f"https://finance.yahoo.com/quote/{symbol}/history/")


def history(symbol, cutoff, output_language="zh-Hant", *, extra_fields=(), start=None):
    """One source per symbol. Never splice adjusted and quoted prices together."""
    if not re.fullmatch("[A-Z]{1,6}", symbol) or set(extra_fields) - {"high", "low", "volume"}:
        raise ValueError("無法讀取這個代號或欄位。")
    cached = (a1.PRIVATE / "sector_price_cache" / (symbol + ".json")).is_file()
    if not cached and symbol in panel_symbols():
        return _daily(symbol, cutoff, extra_fields)
    raw = a3._history(symbol, cutoff, output_language, **({"extra_fields": extra_fields} if extra_fields else {}))
    if cached:
        path = a1.PRIVATE / "sector_price_cache" / (symbol + ".json")
        stamps = json.loads(path.read_bytes())["chart"]["result"][0]["timestamp"]
        if stamps:
            raw = raw[0], dict(raw[1], available_through=a3._day(max(stamps)))
    if start and (not raw[0] or start < min(raw[0]) or cutoff > raw[1].get("available_through", cutoff)):
        from . import sector_history_archive as archive
        if symbol in archive.SYMBOLS and (archive.SNAPSHOT / "manifest.json").is_file():
            if "volume" in extra_fields and symbol in archive.SPLIT_2_FOR_1 and start < "2025-12-05":
                raise ValueError(f"{symbol} 拆股前的成交量口徑尚未核實。")
            panel, meta = archive.load_verified()
            rows = {day: row for day, row in panel[symbol].items() if day <= cutoff}
            return rows, dict(symbol=symbol, available_through=meta["end"], sha256=meta["files"][symbol]["sha256"],
                              captured_at=meta["retrieved_utc"], last_split="", basis=meta["basis"], split_basis=True)
        if symbol == "SPY" and not extra_fields:
            from . import quant_replay
            if (quant_replay.PANEL / "manifest.json").is_file():
                ref = quant_replay.load("vrp")
                bars = {}
                for ts, op, cl in zip(ref.open.index, ref.open["SPY"], ref.close["SPY"], strict=True):
                    day = ts.date().isoformat()
                    if day <= cutoff:
                        bars[day] = dict(date=day, open=float(op), close=float(cl), dividend=0)
                return bars, dict(symbol="SPY", adjusted=True, basis="total_return_adjusted", last_split="",
                                  sha256=quant_replay.REFERENCE["manifest.json"],
                                  available_through=ref.open.index[-1].date().isoformat(), captured_at="")
    if start and (not raw[0] or start < min(raw[0]) or cutoff > raw[1].get("available_through", cutoff)) and symbol in panel_symbols():
        other = _daily(symbol, cutoff, extra_fields)
        if other[0] and (not raw[0] or min(other[0]) < min(raw[0]) or max(other[0]) > max(raw[0])):
            return other
    return raw
