"""Fixed read-only yfinance fields missing from the audited MCP profile tool.

Runs only in the existing isolated Yahoo environment. No credentials or shell,
no installation, no trading operations. Output labels its actual transport.
"""
from datetime import datetime, timezone
import importlib.metadata
import json
import math
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from early_winter.yahoo_mcp import _symbol, MAX_REQUEST_BYTES

FIELDS = ("symbol", "shortName", "longName", "quoteType", "currency", "financialCurrency", "sector", "industry",
          "forwardPE", "trailingPE", "forwardEps", "trailingEps", "marketCap", "regularMarketPrice", "regularMarketTime",
          "exchange", "fullExchangeName", "exchangeTimezoneName", "underlyingSymbol", "expireDate", "lastTradeDate")


def main():
    try:
        raw = sys.stdin.buffer.read(MAX_REQUEST_BYTES + 1)
        request = json.loads(raw)
        if len(raw) > MAX_REQUEST_BYTES or not isinstance(request, dict) or set(request) != {"symbol"}:
            raise ValueError("invalid_request")
        symbol = _symbol(request["symbol"])
        if importlib.metadata.version("yfinance") != "1.8.0":
            raise ValueError("unexpected_yfinance_version")
        import yfinance as yf
        info = yf.Ticker(symbol).get_info()
        data = {}
        for field in FIELDS:
            value = info.get(field)
            if isinstance(value, (str, int, float, bool)) or value is None:
                data[field] = None if isinstance(value, float) and not math.isfinite(value) else value
        # Keep Yahoo's actual identity so dynamic instrument resolution can
        # reject an alias or unexpected substitution instead of echoing input.
        data["requested_symbol"] = symbol
        data["symbol"] = info.get("symbol")
        result = {"status": "ok" if info else "error", "data": data,
            "provider": "Yahoo Finance via yfinance", "transport": "isolated_yfinance_readonly",
            "yfinance_version": "1.8.0", "captured_at": datetime.now(timezone.utc).isoformat()}
    except Exception as exc:
        result = {"status": "error", "data": None, "captured_at": datetime.now(timezone.utc).isoformat(),
            "diagnostics": {"error_type": type(exc).__name__}}
    sys.stdout.buffer.write(json.dumps(result, ensure_ascii=False, allow_nan=False).encode("utf-8"))


if __name__ == "__main__":
    main()
