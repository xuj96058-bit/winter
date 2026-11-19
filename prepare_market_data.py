"""Download daily sector ETF and SPY history for A3 backtests on this computer."""
from __future__ import annotations

from runtime import ENGINE, configure


def main():
    configure()
    from early_winter.sector_pricing import PROXIES, fetch_sector_prices

    directory = ENGINE / "memory_training/private/sector_price_cache"
    print("Fetching daily ETF prices from Yahoo Finance ...", flush=True)
    series, errors = fetch_sector_prices(directory)
    for symbol in sorted({*PROXIES.values(), "SPY"}):
        sessions = len(series.get(symbol, []))
        message = f"{symbol}: {sessions} cached sessions"
        if symbol in errors:
            message += f" (refresh failed: {errors[symbol]})"
        print(message)
    print(f"Local cache: {directory}")
    return 1 if errors or not all(series.get(s) for s in (*PROXIES.values(), "SPY")) else 0


if __name__ == "__main__":
    raise SystemExit(main())
