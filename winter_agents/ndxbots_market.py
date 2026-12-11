"""Constituents and completed daily bars for the forward NDXBots paper desk."""
from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, time, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import json
import logging
from pathlib import Path
import tempfile
from uuid import uuid4
import re

import numpy as np
import pandas as pd
import requests

from early_winter_news.sec_universe import MEMBERSHIP_URLS, build_universe, normalize_symbol
from .vibe_paper_quotes import NY, latest


_HEADERS = {"User-Agent": "Mozilla/5.0 (compatible; Winter research)"}
_QUOTE = "https://query1.finance.yahoo.com/v8/finance/chart/"
_ALT = "https://query2.finance.yahoo.com/v8/finance/chart/"
_HOLDINGS = "https://www.ssga.com/us/en/intermediary/etfs/library-content/products/fund-data/etfs/us/holdings-daily-us-en-{}.xlsx"


def _crosscheck(members, index, fund, now):
    """Check the complete constituent roster against a separate tracking fund disclosure."""
    from openpyxl import load_workbook
    url = _HOLDINGS.format(fund.lower())
    response = requests.get(url, headers=_HEADERS, timeout=(4, 15))
    response.raise_for_status()
    if len(response.content) > 2_000_000:
        raise ValueError("Oversized fund disclosure")
    workbook = load_workbook(BytesIO(response.content), read_only=True)
    try:
        rows = iter(workbook.active.values)
        next(rows)
        if next(rows)[:2] != ("Ticker Symbol:", fund):
            raise ValueError(f"Unexpected fund identity for {fund}")
        date_text = next(rows)[1]
        as_of = datetime.strptime(date_text, "As of %d-%b-%Y").date()
        if not 0 <= (now.astimezone(NY).date() - as_of).days <= 7:
            raise ValueError(f"Stale {fund} holdings from {as_of}")
        next(rows)
        if next(rows)[:2] != ("Name", "Ticker"):
            raise ValueError(f"Unexpected holdings layout for {fund}")
        tickers = {normalize_symbol(row[1].replace("/", "-")) for row in rows
                   if isinstance(row[1], str) and re.fullmatch(r"[A-Z][A-Z./-]{0,10}", row[1])}
    finally:
        workbook.close()
    expected = {r["symbol"] for r in members.values() if index in r["indices"]}
    if tickers != expected:
        raise ValueError(f"{index} membership sources differ ({fund} as of {as_of}); "
                         f"constituent table only: {sorted(expected-tickers)}; tracking fund only: {sorted(tickers-expected)}")
    return {"index": index, "label": f"State Street {fund} complete holdings cross-check", "url": url,
            "as_of": as_of.isoformat(), "retrieved_at": now.isoformat(), "sha256": sha256(response.content).hexdigest()}


def _members(now):
    pages = []
    for url in MEMBERSHIP_URLS.values():
        response = requests.get(url, headers=_HEADERS, timeout=(4, 15))
        response.raise_for_status()
        if len(response.content) > 5_000_000:
            raise ValueError("Oversized index membership response")
        pages.append(response.content)
    roster = build_universe(*pages, fetched_at=now.isoformat())
    members = {r["symbol"]: {k:r[k] for k in ("symbol", "name", "indices")} for r in roster["members"]}
    # The public S&P table lagged two December changes. These dated notices were
    # cross-checked against the entire State Street SPY basket before deployment.
    # Their use is bounded to the verified period before the Dec 21 rebalance.
    changes = (
        ("2026-12-02", "AES", "SN", "SharkNinja",
         "https://press.spglobal.com/2026-11-23-SharkNinja-Set-to-Join-S-P-500-Others-to-Join-S-P-MidCap-400-and-S-P-SmallCap-600"),
        ("2026-12-04", "TECH", "RKT", "Rocket Companies",
         "https://press.spglobal.com/2026-12-01-Rocket-Companies-Set-to-Join-S-P-500"),
    )
    as_of = latest(now)
    for effective, removed, added, name, url in changes:
        if effective <= as_of < "2026-12-21" and removed in members and "sp500" in members[removed]["indices"]:
            members[removed]["indices"].remove("sp500")
            if not members[removed]["indices"]:
                del members[removed]
            member = members.setdefault(added, {"symbol":added, "name":name, "indices":[]})
            if "sp500" not in member["indices"]:
                member["indices"].append("sp500")
            roster["sources"].append({"index":"sp500", "url":url, "effective":effective,
                                      "removed":removed, "added":added, "label":"S&P Dow Jones Indices change notice"})
    for index, fund in (("sp500","SPY"), ("nasdaq100","QNDX")):
        roster["sources"].append(_crosscheck(members, index, fund, now))
    return [members[s] for s in sorted(members)], roster["sources"]


def _daily(symbol, first, last):
    epoch = lambda day: int(datetime.combine(day, time(), NY).timestamp())
    params = {"period1": epoch(first), "period2": epoch(last + timedelta(days=1)),
              "interval": "1d", "includePrePost": "false", "events": "history"}
    err = ""
    for base in (_QUOTE, _ALT):
        try:
            response = requests.get(base+symbol, params=params, headers=_HEADERS, timeout=(4, 12))
            response.raise_for_status()
            chart = response.json()["chart"]["result"][0]
            meta = chart["meta"]
            if (meta["symbol"] != symbol or meta["currency"] != "USD"
                    or meta["dataGranularity"] != "1d" or meta["exchangeTimezoneName"] != "America/New_York"
                    or meta["instrumentType"] != ("ETF" if symbol == "QQQ" else "EQUITY")):
                raise ValueError("Unexpected quote identity or market")
            dates = pd.to_datetime(chart["timestamp"], unit="s", utc=True).tz_convert(NY).tz_localize(None).normalize()
            fields = ("open", "high", "low", "close", "volume")
            quotes = chart["indicators"]["quote"][0]
            frame = pd.DataFrame({k: quotes[k] for k in fields}, index=dates, dtype=float)
            adj = pd.Series(chart["indicators"]["adjclose"][0]["adjclose"], index=dates, dtype=float)
            frame = frame.loc[frame.index <= pd.Timestamp(last)].copy()
            frame["raw_close"] = frame.close
            frame["turnover"] = frame.close * frame.volume
            factor = adj.reindex(frame.index) / frame.raw_close
            for field in ("open", "high", "low", "close"):
                frame[field] *= factor
            frame = frame.replace([np.inf, -np.inf], np.nan).dropna()
            good = ((frame[["open", "high", "low", "close", "raw_close"]]>0).all(axis=1)
                    & (frame.volume>0) & (frame.low <= frame[["open", "close"]].min(axis=1)*1.000001)
                    & (frame.high >= frame[["open", "close"]].max(axis=1)*.999999))
            frame = frame.loc[good].sort_index()
            if frame.empty or frame.index.has_duplicates or frame.index[-1] != pd.Timestamp(last):
                raise ValueError(f"Missing or invalid completed {last} bar")
            frame.index.name = "date"
            frame["code"] = "US."+symbol
            return frame.reset_index(), ""
        except (requests.RequestException, ValueError, IndexError, TypeError, KeyError) as exc:
            err = str(exc)
    return None, err


def _read_market(base):
    pointer = json.loads((base/"current.json").read_text(encoding="utf-8"))
    capture = base/Path(pointer["capture"]).name
    meta = json.loads((capture/"metadata.json").read_text(encoding="utf-8"))
    blob = (capture/"daily.parquet").read_bytes()
    if sha256(blob).hexdigest() != meta["panel_sha256"]:
        raise ValueError("NDXBots daily bar checksum mismatch")
    panel = pd.read_parquet(BytesIO(blob))
    return panel, meta


def add_held_bars(panel, market, symbols):
    """Price any departed holdings without adding them back to the ranking roster."""
    last = datetime.fromisoformat(market["as_of"]).date()
    dated = pd.to_datetime(panel.date).eq(pd.Timestamp(last))
    present = set(panel.loc[dated, "code"])
    codes = {"US." + str(s).upper().removeprefix("US.") for s in symbols}
    missing = sorted(codes - present)
    if not missing:
        return panel
    first = pd.to_datetime(panel.date).min().date()
    extras = []
    for code in missing:
        if not re.fullmatch(r"US\.[A-Z]+(?:[-.][A-Z]+)*", code):
            raise ValueError("Invalid held stock")
        series, error = _daily(code[3:].replace(".", "-"), first, last)
        if series is None:
            raise ValueError(f"Cannot value held stock {code} at {last}: {error}")
        extras.append(series.assign(code=code))
    return pd.concat([panel.loc[~panel.code.isin(missing)], *extras], ignore_index=True)


def refresh_forward_leverage(base, now):
    """Keep FINRA's published monthly series local to forward tests; the native missing-data rule still applies."""
    from ndxbots.regime.leverage import FINRA_XLSX, _normalize
    path = base / "regime_inputs/meta/finra_margin_debt.csv"
    cutoff = pd.Timestamp(now).tz_convert(NY).tz_localize(None) - pd.Timedelta(days=21)
    due = pd.offsets.MonthEnd().rollback(cutoff)
    try:
        old = _normalize(pd.read_csv(path)) if path.is_file() else None
        if old is not None and not old.empty and old.month.iloc[-1] >= due.strftime("%Y-%m"):
            return
        response = requests.get(FINRA_XLSX, headers=_HEADERS, timeout=(4, 15))
        response.raise_for_status()
        if len(response.content) > 5_000_000:
            raise ValueError("Oversized FINRA workbook")
        table = _normalize(pd.read_excel(BytesIO(response.content)))
        if len(table) < 36 or (old is not None and not set(old.month).issubset(table.month)):
            raise ValueError("Incomplete FINRA monthly history")
        if old is not None and table.equals(old):
            return
        path.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.TemporaryDirectory(dir=path.parent) as tmp:
            incoming = Path(tmp) / path.name
            table.to_csv(incoming, index=False)
            incoming.replace(path)
    except (requests.RequestException, OSError, ValueError, KeyError) as exc:
        logging.getLogger(__name__).warning("Could not refresh forward FINRA margin debt: %s", exc)


def prepare_market(root: Path, *, refresh: bool = False):
    """Read a published capture; refresh fetches both lists and all stocks, then atomically publishes.

    Historical bars warm up the rules. This roster is observed at retrieval and
    must not be applied to past sessions for a point-in-time backtest.
    """
    base = Path(root)/"data"/"ndxbots_market"
    if not refresh:
        return _read_market(base)
    base.mkdir(parents=True, exist_ok=True)
    from .news_signal_auto import _machine_lock
    with _machine_lock(base/"market") as acquired:
        if not acquired:
            raise ValueError("Another NDXBots market refresh is in progress")
        return _refresh(base)


def _refresh(base):
    now = datetime.now(timezone.utc)
    refresh_forward_leverage(base, now)
    last = datetime.fromisoformat(latest(now)).date()
    members, sources = _members(now)
    symbols = [row["symbol"] for row in members]
    cached_panel = None
    if (base/"current.json").is_file():
        old_panel, old_meta = _read_market(base)
        if old_meta["as_of"] == last.isoformat() and old_meta["members"] == members:
            # Reuse immutable prices after verifying that both named universes still agree.
            old_signatures = [(s["url"],s.get("sha256")) for s in old_meta["sources"]]
            if old_signatures == [(s["url"],s.get("sha256")) for s in sources]:
                return old_panel, old_meta
            cached_panel = old_panel
    first = last - timedelta(days=750)
    def fetch(symbol):
        frame, error = _daily(symbol, first, last)
        return symbol, frame, error
    frames, errors, short = [], {}, {}
    if cached_panel is None:
        with ThreadPoolExecutor(max_workers=8) as pool:
            for symbol, frame, error in pool.map(fetch, [*symbols, "QQQ"]):
                if frame is None:
                    errors[symbol] = error
                else:
                    frames.append(frame)
    # A failed provider call must never silently remove a constituent from a live ranking.
    if errors:
        raise ValueError("Incomplete NDXBots price capture: "+json.dumps(errors, ensure_ascii=False))
    panel = (pd.concat(frames, ignore_index=True).sort_values(["date", "code"]).reset_index(drop=True)
             if cached_panel is None else cached_panel)
    short = {code.removeprefix("US."): count for code, count in panel.groupby("code").size().items() if count < 253}
    snapshot = now.strftime("%Y%m%dT%H%M%S%fZ")+"-"+uuid4().hex[:8]
    meta = {"schema_version": 1, "as_of": last.isoformat(), "membership_observed_at": now.isoformat(),
            "fetched_at": datetime.now(timezone.utc).isoformat(), "benchmark": "QQQ", "symbols": symbols,
            "members": members, "missing_symbols": [], "sources": sources, "capture":snapshot,
            "price_source":_QUOTE+"{symbol}", "price_basis":"Yahoo daily OHLC × adjusted-close / quoted-close; volume as published. raw_close is the quoted close on the latest split basis. turnover is estimated as quoted close × volume.",
            "coverage":{"expected":len(symbols),"with_latest_bar":len(symbols),"history_rows":len(panel),
                        "under_253_sessions":short, "first_bar":panel.date.min().date().isoformat()},
            "counts":{k:sum(k in row["indices"] for row in members) for k in MEMBERSHIP_URLS}}
    meta["counts"]["symbols"] = len(symbols)
    with tempfile.TemporaryDirectory(dir=base, prefix=".staging-") as tmp:
        stage = Path(tmp)
        capture = base/snapshot
        incoming = stage/"bars"
        incoming.mkdir()
        panel.to_parquet(incoming/"daily.parquet", index=False)
        meta["panel_sha256"] = sha256((incoming/"daily.parquet").read_bytes()).hexdigest()
        (incoming/"metadata.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        incoming.rename(capture)
        descriptor = stage/"current.json"
        descriptor.write_text(json.dumps({"capture":snapshot}), encoding="utf-8")
        descriptor.replace(base/"current.json")
    return panel, meta
