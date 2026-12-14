"""Offline, point-in-time inputs for analyst monitoring. Never assembles a return across panels."""
from __future__ import annotations

from bisect import bisect_right
from collections import Counter
from dataclasses import dataclass, field
from datetime import date, datetime, time, timezone
import hashlib
import io
import json
from pathlib import Path
import re

from .analyst_portfolio import _NY, _close_hour, _sessions

DAYS = tuple(_sessions(date(2015, 1, 1), date(2028, 12, 31)))
BENCHMARK = "QQQ"
_PROVIDER = "https://query1.finance.yahoo.com/v8/finance/chart/{symbol}"


def clock(value):
    dt = datetime.fromisoformat(value.replace("Z", "+00:00")) if isinstance(value, str) else value
    if not isinstance(dt, datetime) or dt.utcoffset() is None:
        raise ValueError("timezone_required")
    return dt.astimezone(timezone.utc)


def settled(day):
    """Only observe a daily bar once the scheduled US close plus 15 minutes has passed."""
    hour = _close_hour(day)
    if not hour:
        raise ValueError("not_session")
    return datetime.combine(day, time(hour, 15), _NY).astimezone(timezone.utc)


def window(decision, horizon):
    day = decision.astimezone(_NY).date()
    i = bisect_right(DAYS, day)
    if day.year < DAYS[0].year or i + horizon >= len(DAYS):
        return None
    return DAYS[i].isoformat(), DAYS[i + horizon].isoformat()


def digest(data):
    return hashlib.sha256(data).hexdigest()


def encoded(obj):
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":")).encode()


def _unique(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise ValueError("duplicate_artifact_key")
    return obj


def read_object(path):
    if path.is_symlink() or path.stat().st_size > 16 * 1024 * 1024:
        raise ValueError("unsafe_artifact")
    obj = json.loads(path.read_text("utf-8-sig"), object_pairs_hook=_unique)
    if type(obj) is not dict:
        raise ValueError("invalid_artifact")
    return obj


def _price(value):
    if type(value) not in (float, int) or not (0 < value < 1e12) or value < 1e-10:
        return None
    return float(value)


@dataclass
class _Panel:
    captured: datetime
    end: date
    receipt: dict
    path: Path | None = None
    prices: dict = field(default_factory=dict)

    def load(self, tickers):
        if self.path is None:
            return
        # Read only an immutable byte image matching the receipt, even if a refresh is underway.
        import pyarrow.parquet as pq

        data = self.path.read_bytes()
        if digest(data) != self.receipt["panel_sha256"]:
            raise ValueError("panel_hash_mismatch")
        table = pq.read_table(io.BytesIO(data), columns=["code", "date", "close"],
                              filters=[("code", "in", ["US." + s for s in tickers])])
        for item in table.to_pylist():
            symbol = item["code"].removeprefix("US.")
            dt = item["date"]
            day = dt.date() if isinstance(dt, datetime) else dt
            if not isinstance(day, date) or day > self.end:
                raise ValueError("invalid_panel_date")
            by_day = self.prices.setdefault(symbol, {})
            # A duplicate makes this exact endpoint ambiguous. Do not pick by row order.
            by_day[day] = _price(item["close"]) if day not in by_day else None


def _native(folder, cutoff):
    if folder.is_symlink() or folder.resolve().parent != folder.parent.resolve():
        raise ValueError("unsafe_panel")
    meta = read_object(folder / "metadata.json")
    captured = clock(meta["fetched_at"])
    if captured > cutoff:
        return None
    end = date.fromisoformat(meta["as_of"])
    path = folder / "daily.parquet"
    if (meta["price_source"] != _PROVIDER or meta["benchmark"] != BENCHMARK
            or not meta["price_basis"].startswith("Yahoo daily OHLC × adjusted-close / quoted-close;")
            or not re.fullmatch(r"[a-f0-9]{64}", meta["panel_sha256"])
            or meta["capture"] != folder.name or path.is_symlink()
            or captured < settled(end)):
        raise ValueError("invalid_panel")
    return _Panel(captured, end, {
        "provider": "Yahoo Finance", "basis": "adjusted_close", "capture": meta["capture"],
        "captured_at": captured.isoformat(), "last_session": end.isoformat(),
        "panel_sha256": meta["panel_sha256"], "metadata_sha256": digest(encoded(meta)),
    }, path)


def _simulated(item, cutoff):
    captured = clock(item["captured_at"])
    if captured > cutoff:
        return None
    prices = {}
    for ticker, series in item["prices"].items():
        prices[ticker] = {}
        for key, close in series.items():
            day = date.fromisoformat(key)
            if day.isoformat() != key or captured < settled(day):
                raise ValueError("future_price")
            prices[ticker][day] = _price(close)
    last = max(day for rows in prices.values() for day in rows)
    return _Panel(captured, last, {
        "provider": "simulation", "basis": "simulated_adjusted_close",
        "captured_at": captured.isoformat(), "last_session": last.isoformat(),
        "panel_sha256": digest(encoded(item["prices"])),
    }, prices=prices)


class Market:
    """Lazily hash and decode at most one copy of each eligible parquet file per sync."""

    def __init__(self, directory, snapshots, cutoff, symbols):
        self.diagnostics = Counter()
        self.tickers = symbols | {BENCHMARK}
        self.panels = []
        self.loaded = set()
        self.failed = set()
        if snapshots is not None:
            items, parse = snapshots, _simulated
        else:
            items = ([directory] if (directory / "metadata.json").is_file()
                     else [path.parent for path in directory.glob("*/metadata.json")])
            parse = _native
        for item in items:
            try:
                panel = parse(item, cutoff)
                if panel is not None:
                    self.panels.append(panel)
            except (ValueError, KeyError, TypeError, AttributeError, OverflowError, OSError):
                self.diagnostics["invalid_market_snapshot"] += 1
        self.panels.sort(key=lambda p: (p.captured, p.receipt["panel_sha256"]))

    def _prices(self, panel):
        key = id(panel)
        if key not in self.loaded:
            self.loaded.add(key)
            try:
                panel.load(self.tickers)
            except (ImportError, ValueError, KeyError, TypeError, AttributeError, OverflowError, OSError):
                self.diagnostics["unreadable_market_panel"] += 1
                self.failed.add(key)
        return {} if key in self.failed else panel.prices

    def regime(self, cutoff):
        # No retroactive regime labels from the eventual outcome snapshot.
        i = bisect_right(DAYS, cutoff.astimezone(_NY).date()) - 1
        if i >= 0 and settled(DAYS[i]) > cutoff:
            i -= 1
        if i >= 20:
            for panel in reversed(self.panels):
                if panel.captured > cutoff or panel.end != DAYS[i]:
                    continue
                prices = self._prices(panel).get(BENCHMARK, {})
                start, end = prices.get(DAYS[i - 20]), prices.get(DAYS[i])
                if start and end:
                    move = round(100 * (end / start - 1), 8)
                    return {
                        "regime": "up" if move > 3 else "down" if move < -3 else "range",
                        "regime_qqq_pct": move, "regime_from": DAYS[i - 20].isoformat(),
                        "regime_to": DAYS[i].isoformat(), "regime_closes": [start, end],
                        "regime_source": panel.receipt,
                    }
        return {"regime": "unknown"}

    def outcome(self, record):
        entry, due = (date.fromisoformat(record[key]) for key in ("entry_date", "due_date"))
        for panel in self.panels:
            if panel.end < due or panel.captured < settled(due):
                continue
            prices = self._prices(panel)
            endpoints = [[prices.get(t, {}).get(day) for day in (entry, due)]
                         for t in (record["ticker"], BENCHMARK)]
            if not all(v for pair in endpoints for v in pair):
                continue
            stock, index = (100 * (end / start - 1) for start, end in endpoints)
            excess = round(stock - index, 8)
            side = {"bullish": 1, "bearish": -1, "neutral": 0}[record["signal"]]
            hit = (side * stock > 0) if side else None
            return {
                "status": "scored" if side else "observed",
                "reason": ("neutral_no_direction" if not side else "flat" if stock == 0
                           else "direction_hit" if hit else "wrong_direction"),
                "price_source": panel.receipt,
                "closes": endpoints[0], "benchmark_closes": endpoints[1],
                "return_pct": round(stock, 8), "benchmark_return_pct": round(index, 8),
                "excess_pp": round(excess, 8), "hit": hit,
                "signed_excess_pp": round(side * excess, 8) if side else None,
                "relative_hit": side * excess > 0 if side else None,
            }
        return None
