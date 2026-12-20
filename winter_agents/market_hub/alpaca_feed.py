"""Manual, data-only Alpaca adapters. No trading clients or broker endpoints."""

from __future__ import annotations

import hashlib
import logging
import os
import re
import threading
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

from .store import Store, json_text, now
from .updates import merge, number, ohlcv

ET = ZoneInfo("America/New_York")


def _symbols(values):
    if (
        not isinstance(values, list)
        or not 1 <= len(values) <= 30
        or not all(isinstance(s, str) and re.fullmatch(r"[A-Z][A-Z0-9.]{0,12}", s) for s in values)
    ):
        raise ValueError("Select 1–30 US tickers")
    return list(dict.fromkeys(values))


def _time(symbol, v, symbols):
    if symbol not in symbols or not v.tzinfo or v > datetime.now(UTC) + timedelta(seconds=10):
        raise ValueError("Unexpected data time or symbol")
    t = v.astimezone(UTC)
    d = t.astimezone(ET).date()
    return dict(
        symbol=symbol,
        day=d,
        available_on=d,
        timestamp_ms=int(t.timestamp() * 1000),
        time_utc=t.isoformat(),
        received_at=now(),
    )


def normalize_bar(b, symbols, interval):
    t = _time(b.symbol, b.timestamp, symbols)
    prices = ohlcv(vars(b))
    data = dict(
        **t,
        **prices,
        interval_name=interval,
        trade_count=number(b.trade_count) if b.trade_count is not None else None,
        vwap=number(b.vwap) if b.vwap is not None else None,
    )
    return data


def _event(kind, b, symbols):
    e = _time(b.symbol, b.timestamp, symbols)
    data = dict(
        price=None,
        size=None,
        trade_id=None,
        bid=None,
        ask=None,
        bid_size=None,
        ask_size=None,
        open=None,
        high=None,
        low=None,
        close=None,
        volume=None,
        valid=True,
    )
    if kind == "trade":
        data.update(
            price=number(b.price, positive=True),
            size=number(b.size, positive=True),
            trade_id=str(b.id) if b.id is not None else None,
        )
    elif kind == "quote":
        data.update(
            bid=number(b.bid_price),
            ask=number(b.ask_price),
            bid_size=number(b.bid_size),
            ask_size=number(b.ask_size),
        )
        data["valid"] = 0 < data["bid"] <= data["ask"] and min(data["bid_size"], data["ask_size"]) > 0
    elif kind == "bar":
        data.update(ohlcv(vars(b)))
    else:
        raise ValueError("Unexpected stream type")
    key = [kind, e["symbol"], e["time_utc"], data]
    return dict(**e, kind=kind, event_id=hashlib.sha256(json_text(key).encode()).hexdigest(), **data)


def _history(client, symbols, interval, start, end):
    from alpaca.data.enums import Adjustment, DataFeed
    from alpaca.data.requests import StockBarsRequest
    from alpaca.data.timeframe import TimeFrame, TimeFrameUnit

    frames = {
        "1d": (TimeFrame.Day, 3660),
        "1m": (TimeFrame.Minute, 31),
        "5m": (TimeFrame(5, TimeFrameUnit.Minute), 150),
    }
    if interval not in frames:
        raise ValueError("Choose a 1m, 5m or 1d bar")
    tf, cap = frames[interval]
    first, last = date.fromisoformat(start), date.fromisoformat(end)
    if (
        not 0 < (last - first).days + 1 <= cap
        or first < date(2016, 1, 1)
        or ((last - first).days + 1) * len(symbols) > cap * 4
    ):
        raise ValueError("Reduce the historical window or symbol count")
    stop = datetime.combine(last + timedelta(days=1), datetime.min.time(), tzinfo=ET) - timedelta(
        microseconds=1
    )
    if stop > datetime.now(UTC) - timedelta(minutes=16):
        raise ValueError("Choose a finished US day with at least 16 minutes of delay")
    params = StockBarsRequest(
        symbol_or_symbols=symbols,
        timeframe=tf,
        start=datetime.combine(first, datetime.min.time(), tzinfo=ET),
        end=stop,
        feed=DataFeed.SIP,
        adjustment=Adjustment.RAW,
    )
    results = client.get_stock_bars(params).data
    rows = []
    keys = set()
    for sym, bars in results.items():
        for bar in bars:
            item = normalize_bar(bar, symbols, interval)
            k = (item["symbol"], item["timestamp_ms"])
            if not first <= item["day"] <= last or k in keys or item["symbol"] != sym:
                raise ValueError("Duplicate or out-of-window Alpaca bar")
            keys.add(k)
            rows.append(item)
    return rows


def _latest(client, symbols):
    from alpaca.data.enums import DataFeed
    from alpaca.data.requests import StockLatestQuoteRequest, StockLatestTradeRequest

    opts = dict(symbol_or_symbols=symbols, feed=DataFeed.IEX)
    quotes = client.get_stock_latest_quote(StockLatestQuoteRequest(**opts))
    trades = client.get_stock_latest_trade(StockLatestTradeRequest(**opts))
    return [_event("quote", q, symbols) for q in quotes.values()] + [
        _event("trade", t, symbols) for t in trades.values()
    ]


def _stream(stream, symbols, seconds):
    if type(seconds) != int or not 2 <= seconds <= 120:
        raise ValueError("Select 2 to 120 seconds")
    rows = []

    def capture(kind):
        async def on_event(item):
            if len(rows) < 50000:
                rows.append(_event(kind, item, symbols))
            if len(rows) >= 50000:
                stream.stop()

        return on_event

    stream.subscribe_trades(capture("trade"), *symbols)
    stream.subscribe_quotes(capture("quote"), *symbols)
    stream.subscribe_bars(capture("bar"), *symbols)
    stop = threading.Timer(seconds, stream.stop)
    stop.daemon = True
    stop.start()
    try:
        stream.run()
    finally:
        stop.cancel()
        stream.stop()
    return rows


def ingest(root, symbols, mode="latest", interval="1d", start=None, end=None, seconds=10):
    symbols = _symbols(symbols)
    if mode not in ("history", "latest", "stream"):
        raise ValueError("Unknown Alpaca method")
    key = os.getenv("APCA_API_KEY_ID")
    secret = os.getenv("APCA_API_SECRET_KEY")
    if not (key and secret):
        raise ValueError("Alpaca market data credentials are not configured")
    if os.getenv("WINTER_ISOLATED_TEST") == "1":
        raise ValueError("Network disabled for isolated tests")
    # The calling worker is isolated. Never persist exceptions, headers or request URLs.
    logging.disable(logging.CRITICAL)
    try:
        if mode == "stream":
            from alpaca.data.enums import DataFeed
            from alpaca.data.live import StockDataStream

            rows = _stream(StockDataStream(key, secret, feed=DataFeed.IEX), symbols, seconds)
        else:
            from alpaca.data.historical import StockHistoricalDataClient

            client = StockHistoricalDataClient(key, secret)
            rows = (
                _history(client, symbols, interval, start, end)
                if mode == "history"
                else _latest(client, symbols)
            )
    except Exception:
        raise ValueError("Alpaca data request failed. Check feed access, dates and connection.") from None
    return persist(root, symbols, mode, rows)


def persist(root, symbols, mode, rows):
    if not rows:
        raise ValueError("No Alpaca events. Previous snapshot retained.")
    history = mode == "history"
    table = "alpaca_bars" if history else "alpaca_events"
    with Store(root, table) as s:
        payload = json_text(rows).encode()
        s.inputs.append(
            dict(
                source="Alpaca " + mode,
                file="normalized.json",
                bytes=len(payload),
                sha256=hashlib.sha256(payload).hexdigest(),
            )
        )
        if history:
            merge(
                s,
                table,
                rows,
                "symbol,interval_name,timestamp_ms",
                "Alpaca · SIP",
                "Unadjusted · timestamp_ms = UTC start · includes extended sessions",
            )
        else:
            merge(
                s,
                table,
                rows,
                "event_id",
                "Alpaca · IEX",
                "IEX only · latest or short stream sample · check time_utc before use",
            )
        absent = sorted(set(symbols) - {r["symbol"] for r in rows})
        s.audit.update(
            method=mode,
            prior=s.baseline,
            requested=symbols,
            missing=absent,
            events=len(rows),
            capped=mode == "stream" and len(rows) >= 50000,
        )
        return dict(
            version=s.publish(), table=table, rows=len(rows), missing=absent, capped=s.audit["capped"]
        )
