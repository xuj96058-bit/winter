"""Verify and read Winter's immutable historical sector-ETF research capture, offline."""
from datetime import datetime
import hashlib
import json
import math
from pathlib import Path
from zoneinfo import ZoneInfo

ROOT = Path(__file__).resolve().parents[1]
SNAPSHOT = ROOT / "data" / "sector_history" / "20181203-20261113-v1"
SYMBOLS = ("XLB","XLC","XLE","XLF","XLI","XLK","XLP","XLRE","XLU","XLV","XLY")
XNYS_SHA256 = "532ae62e72b86bc6d4ab329d480043650bf49ca7978144d253632a6bcc20dbc6"
MANIFEST_SHA256 = "5a53bd37eaad8ab7eea845215fe6d4307c9a9b7faff2182962560e88af8418bd"
SPLIT_2_FOR_1 = {"XLB", "XLE", "XLK", "XLU", "XLY"}
SPLIT_NOTICE = "https://www.ssga.com/library-content/products/fund-docs/etfs/us/information-schedules/select-sector-spdr-fund-share-splits-faq.pdf"
NY = ZoneInfo("America/New_York")
START = "2018-12-03"
END = "2026-11-13"


def _date(ts):
    return datetime.fromtimestamp(ts, NY).date().isoformat()


def hash_bytes(raw):
    return hashlib.sha256(raw).hexdigest()


def _valid(x):
    return type(x) in (float, int) and math.isfinite(x) and x > 0


def decode(raw, symbol):
    """Check identity, 1,998 expected NYSE sessions, split basis and every distribution."""
    if symbol not in SYMBOLS:
        raise ValueError("Unknown sector ETF")
    chart = json.loads(raw)["chart"]
    if chart.get("error") or len(chart["result"]) != 1:
        raise ValueError("Invalid Yahoo chart for " + symbol)
    r = chart["result"][0]
    m = r["meta"]
    if (m["symbol"], m["currency"], m["dataGranularity"], m["instrumentType"],
        m["exchangeTimezoneName"],m["exchangeName"]) != (symbol,"USD","1d","ETF","America/New_York","PCX"):
        raise ValueError("Unexpected ETF, exchange, currency or bar frequency: " + symbol)
    dates = [_date(t) for t in r["timestamp"]]
    if (len(dates) != 1998 or dates[0] != START or dates[-1] != END
            or hash_bytes("\n".join(dates).encode("ascii")) != XNYS_SHA256):
        raise ValueError("Calendar differs from the verified XNYS sessions: " + symbol)
    events = r.get("events", {})
    if set(k for k,v in events.items() if v) - {"dividends","splits"}:
        raise ValueError("Unsupported corporate action: " + symbol)
    splits = sorted([_date(s["date"]),s["numerator"],s["denominator"]] for s in events.get("splits",{}).values())
    if splits != ([["2025-12-05",2,1]] if symbol in SPLIT_2_FOR_1 else []):
        raise ValueError("Split dates or terms differ from issuer notice: " + symbol)
    dividends = {}
    for e in events.get("dividends",{}).values():
        d = _date(e["date"])
        if d not in dates or d in dividends or not _valid(e["amount"]):
            raise ValueError("Invalid ex-date dividend: " + symbol)
        dividends[d] = e["amount"]
    q = r["indicators"]["quote"][0]
    adj = r["indicators"]["adjclose"][0]["adjclose"]
    bars, residual, prev, prev_adj = {}, 0., None, None
    for d,op,hi,lo,cl,vo,ac in zip(dates,q["open"],q["high"],q["low"],q["close"],q["volume"],adj,strict=True):
        if (not all(_valid(x) for x in (op,hi,lo,cl,ac)) or hi < max(op,cl)
                or lo > min(op,cl) or type(vo) is not int or vo <= 0):
            raise ValueError(f"{symbol} {d} invalid OHLCV")
        div = dividends.get(d,0.)
        if prev is not None:
            # On ex date, prior adjustment factor / new factor = 1 - dividend / prior close.
            # Keep Yahoo's split-denominated quote and cash distribution, never adjclose, for returns.
            implied = prev * (1 - (prev_adj/prev) / (ac/cl))
            err = abs(implied-div)
            residual = max(residual,err)
            if err > 0.00025:
                raise ValueError(f"{symbol} {d} price/distribution basis mismatch")
            if symbol in SPLIT_2_FOR_1 and d=="2025-12-05" and abs(op/prev-1) > .15:
                raise ValueError(f"{symbol} split break in opening price")
        bars[d] = dict(date=d,open=op,high=hi,low=lo,close=cl,volume=vo,dividend=div)
        prev,prev_adj = cl,ac
    return bars,dict(distributions=len(dividends),splits=splits,max_dividend_check_error_usd=residual)


def load_verified():
    """Return fresh USD OHLCV histories and audit metadata. Never accesses market or account APIs."""
    raw_manifest = (SNAPSHOT/"manifest.json").read_bytes()
    if hash_bytes(raw_manifest) != MANIFEST_SHA256:
        raise ValueError("Unexpected historical sector manifest digest")
    m = json.loads(raw_manifest)
    if set(m["files"]) != set(SYMBOLS):
        raise ValueError("Incomplete historical sector snapshot")
    bars = {}
    for s in SYMBOLS:
        raw = (SNAPSHOT/(s+".json")).read_bytes()
        rec = m["files"][s]
        if hash_bytes(raw) != rec["sha256"]:
            raise ValueError("Unexpected historical data digest for " + s)
        bars[s], validated = decode(raw,s)
        if any(validated[k] != rec[k] for k in validated):
            raise ValueError("Invalid historical validation receipt for " + s)
    source = {k:m[k] for k in ("label","start","end","sessions","retrieved_utc","calendar","basis","files","legacy_overlap","split_notice")}
    source["sha256"] = MANIFEST_SHA256
    return bars,source

