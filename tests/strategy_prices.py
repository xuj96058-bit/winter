"""Small deterministic sector bars for strategy parsing and execution tests."""
from contextlib import contextmanager
from datetime import date, datetime, time, timedelta
import json
from math import sin
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import patch

from winter_agents import a1, a3


@contextmanager
def strategy_prices():
    """Simulated sessions with distinct ranks, crossovers and executable OHLC."""
    first, last = date(2025, 1, 2), date(2026, 11, 13)
    dates = (first + timedelta(days=n) for n in range((last - first).days + 1))
    times = [int(datetime.combine(day, time(10), a3.NY).timestamp()) for day in dates if day.weekday() < 5]
    with TemporaryDirectory() as tmp, patch.object(a1, "PRIVATE", Path(tmp)):
        cache = Path(tmp) / "sector_price_cache"
        cache.mkdir()
        for index, symbol in enumerate(("SPY", *sorted(a1.SECTORS))):
            prices = [round(85 + index + i * (index + 1) / 180 + 4 * sin(index + i / 6), 3)
                      for i in range(len(times))]
            quotes = dict(open=[p - 0.1 for p in prices], close=prices, high=[p + 1 for p in prices],
                          low=[p - 1 for p in prices], volume=[10000 + index * 100 + i for i in range(len(times))])
            chart = dict(meta=dict(symbol=symbol, dataGranularity="1d"), timestamp=times,
                         indicators=dict(quote=[quotes]))
            data = dict(chart=dict(result=[chart]), fixture="synthetic-sector-daily")
            (cache / f"{symbol}.json").write_text(json.dumps(data), encoding="utf-8")
        yield cache
