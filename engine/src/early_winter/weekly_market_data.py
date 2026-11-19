"""Weekly closes from dated market observations; archive replays are retrospective."""
from __future__ import annotations

import csv
import io
import json
import math
import os
import tempfile
import xml.etree.ElementTree as ET
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from pathlib import Path
from http.client import HTTPException
from urllib.parse import quote, urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from .sector_pricing import PROXIES


ROOT = Path(__file__).resolve().parents[2]
PRIVATE = ROOT / "memory_training" / "private"


@dataclass(frozen=True)
class Instrument:
    key: str
    symbol: str
    label: str
    asset_class: str
    unit: str
    market: str
    metric: str = "close"

    @property
    def is_percent_level(self):
        return self.metric in {"yield", "spread"}

    @property
    def url(self):
        if self.metric == "yield":
            feed = "daily_treasury_real_yield_curve" if self.symbol == "DFII10" else "daily_treasury_yield_curve"
            return "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/pages/xml?data=" + feed
        if self.metric == "spread":
            return f"https://fred.stlouisfed.org/series/{self.symbol}"
        return f"https://finance.yahoo.com/quote/{quote(self.symbol, safe='')}/history/"


SECTOR_NAMES = {
    "XLE": "能源", "XLB": "原材料", "XLI": "工業", "XLY": "非必需消費",
    "XLP": "必需消費", "XLV": "醫療", "XLF": "金融", "XLK": "資訊科技",
    "XLC": "通訊服務", "XLU": "公用事業", "XLRE": "房地產",
}
INSTRUMENTS = (
    Instrument("SPX", "^GSPC", "標普 500", "equity", "點", "US"),
    Instrument("SPY", "SPY", "標普 500 ETF（SPY）", "equity", "USD", "US"),
    Instrument("NDX", "^NDX", "納斯達克 100", "equity", "點", "US"),
    Instrument("RUT", "^RUT", "羅素 2000", "equity", "點", "US"),
    Instrument("HSI", "^HSI", "恒生指數", "equity", "點", "HK"),
    Instrument("N225", "^N225", "日經 225", "equity", "點", "JP"),
    Instrument("STOXX50E", "^STOXX50E", "歐元區 STOXX 50", "equity", "點", "EU"),
    Instrument("DGS2", "DGS2", "美國兩年期國債收益率", "rates", "%", "UST", "yield"),
    Instrument("DGS10", "DGS10", "美國十年期國債收益率", "rates", "%", "UST", "yield"),
    Instrument("DFII10", "DFII10", "美國十年期通脹保值國債實質收益率", "rates", "%", "UST", "yield"),
    Instrument("HYOAS", "BAMLH0A0HYM2", "美國高收益債期權調整利差", "credit", "%", "UST", "spread"),
    Instrument("HYG", "HYG", "美國高收益企業債 ETF（HYG）", "credit", "USD", "US"),
    Instrument("EURUSD", "EURUSD=X", "歐元兌美元", "fx", "USD/EUR", "FX"),
    Instrument("USDJPY", "JPY=X", "美元兌日圓", "fx", "JPY/USD", "FX"),
    Instrument("WTI", "CL=F", "WTI 原油近月期貨", "commodity", "USD/桶", "FUT"),
    Instrument("GOLD", "GC=F", "黃金近月期貨", "commodity", "USD/金衡盎司", "FUT"),
    *(Instrument(symbol, symbol, "美股" + SECTOR_NAMES[symbol] + " ETF", "sector", "USD", "US")
      for symbol in PROXIES.values()),
)


def latest_completed_week(now=None):
    """Allow a Friday only after the UTC day closes, covering all listed markets."""
    today = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).date()
    yesterday = today - timedelta(days=1)
    return (yesterday - timedelta(days=(yesterday.weekday() - 4) % 7)).isoformat()


def _good_friday(year):
    # Gregorian computus. Good Friday is a common exchange closure.
    a, b, c = year % 19, year // 100, year % 100
    h = (19 * a + b - b // 4 - (b - (b + 8) // 25 + 1) // 3 + 15) % 30
    l = (32 + 2 * (b % 4) + 2 * (c // 4) - h - c % 4) % 7
    m = (a + 11 * h + 22 * l) // 451
    x = h + l - 7 * m + 114
    return date(year, x // 31, x % 31 + 1) - timedelta(days=2)


def _common_closure(day, market):
    if market in {"US", "UST", "EU", "HK"} and day == _good_friday(day.year):
        return True
    md = day.month, day.day
    if md == (1, 1) or (market != "JP" and md == (12, 25)):
        return True
    if market in {"US", "UST"}:
        if md == (7, 4) or (day.year >= 2022 and md == (6, 19)):
            return True
        return day.weekday() == 4 and (md == (12, 24) or md == (7, 3)
                                       or (day.year >= 2022 and md == (6, 18)))
    return (market in {"EU", "HK"} and md == (12, 26)) or (market == "JP" and md in {(1, 2), (1, 3), (12, 31)})


def _closing_day(levels, friday, market):
    # Use earlier sessions only across recognised closures. A truncated cache,
    # missing quote, or an unrecognised holiday cannot masquerade as Friday.
    day = friday
    while day.weekday() < 5:
        if day in levels:
            return day
        if not _common_closure(day, market):
            break
        day -= timedelta(days=1)
    return None


def _valid_level(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _yahoo_series(payload, instrument):
    block = payload["chart"]["result"][0]
    meta = block["meta"]
    if meta["symbol"].upper() != instrument.symbol.upper() or meta.get("dataGranularity", "1d") != "1d":
        raise ValueError("wrong instrument or frequency")
    zone = ZoneInfo(meta["exchangeTimezoneName"])
    stamps, closes = block["timestamp"], block["indicators"]["quote"][0]["close"]
    if len(stamps) != len(closes):
        raise ValueError("inconsistent chart")
    levels = {}
    for stamp, close in zip(stamps, closes):
        if not _valid_level(close):
            continue
        day = datetime.fromtimestamp(stamp, timezone.utc).astimezone(zone).date()
        if day.weekday() < 5:
            if day in levels and levels[day] != close:
                raise ValueError("duplicate date")
            levels[day] = close
    return levels


def _fred_series(raw, symbol):
    records = csv.DictReader(io.StringIO(raw.decode("utf-8-sig")))
    if not records.fieldnames or symbol not in records.fieldnames:
        raise ValueError("missing FRED measure")
    levels = {}
    for row in records:
        if row[symbol] in ("", ".", None):
            continue
        day = date.fromisoformat(row.get("observation_date") or row["DATE"])
        value = float(row[symbol])
        if day.weekday() < 5 and math.isfinite(value):
            levels[day] = value
    return levels


def _read_public(url, timeout):
    req = Request(url, headers={"User-Agent": "Mozilla/5.0 (Earlywinter market research)"})
    with urlopen(req, timeout=timeout) as response:
        data = response.read(1_000_001)
    if len(data) > 1_000_000:
        raise ValueError("market response too large")
    return data


def _treasury_series(raw, symbol):
    field = {"DGS2": "BC_2YEAR", "DGS10": "BC_10YEAR", "DFII10": "TC_10YEAR"}[symbol]
    levels = {}
    for row in ET.fromstring(raw).iterfind(".//{*}properties"):
        day = row.findtext("{*}NEW_DATE")
        value = row.findtext("{*}" + field)
        if day and value and math.isfinite(float(value)):
            levels[date.fromisoformat(day[:10])] = float(value)
    return levels


def _fetch(instrument, friday, timeout):
    start = friday - timedelta(weeks=11)
    if instrument.metric == "yield":
        levels = {}
        for year in range(start.year, friday.year + 1):
            url = instrument.url + "&field_tdr_date_value=" + str(year)
            levels.update(_treasury_series(_read_public(url, timeout), instrument.symbol))
    elif instrument.metric == "spread":
        query = urlencode({"id": instrument.symbol, "cosd": start.isoformat(), "coed": friday.isoformat()})
        url = "https://fred.stlouisfed.org/graph/fredgraph.csv?" + query
        levels = _fred_series(_read_public(url, timeout), instrument.symbol)
    else:
        # Margin handles instruments whose local trading session starts on the prior UTC date.
        def epoch(day):
            return int(datetime.combine(day, time.min, timezone.utc).timestamp())
        query = urlencode({"period1": epoch(start - timedelta(days=1)), "period2": epoch(friday + timedelta(days=2)),
                           "interval": "1d", "events": "history"})
        url = "https://query1.finance.yahoo.com/v8/finance/chart/" + quote(instrument.symbol, safe="") + "?" + query
        levels = _yahoo_series(json.loads(_read_public(url, timeout)), instrument)
    return {day: value for day, value in levels.items() if start <= day <= friday}


def _legacy_series(folder, instrument):
    if instrument.is_percent_level:
        return {}, None
    path = folder / (instrument.symbol + ".json")
    if not path.is_file() or path.stat().st_size > 5_000_000:
        return {}, None
    payload = json.loads(path.read_text(encoding="utf-8"))
    captured = payload.get("earlywinter_capture", {}).get("captured_at")
    return _yahoo_series(payload, instrument), captured


def _save_series(path, instrument, friday, levels, captured):
    path.parent.mkdir(parents=True, exist_ok=True)
    body = {"symbol": instrument.symbol, "week_end": friday.isoformat(), "captured_at": captured,
            "levels": {day.isoformat(): value for day, value in levels.items() if day <= friday}}
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent,
                                         suffix=".tmp", delete=False) as file:
            tmp = Path(file.name)
            json.dump(body, file, allow_nan=False)
        os.replace(tmp, path)
    finally:
        if tmp:
            tmp.unlink(missing_ok=True)


def _saved_series(path, instrument, friday):
    data = json.loads(path.read_text(encoding="utf-8"))
    if data["symbol"] != instrument.symbol or data["week_end"] != friday.isoformat():
        raise ValueError("wrong saved series")
    levels = {date.fromisoformat(day): value for day, value in data["levels"].items() if _valid_level(value)}
    return levels, data.get("captured_at")


def _observation(instrument, levels, friday, acquired, mode):
    start = _closing_day(levels, friday - timedelta(weeks=1), instrument.market)
    end = _closing_day(levels, friday, instrument.market)
    if start is None or end is None:
        return None
    previous, value = levels[start], levels[end]
    if instrument.is_percent_level:
        change, unit = (value - previous) * 100, "bp"
        methodology = "觀測值為百分比，週變動為基點。"
    else:
        if previous <= 0 or value <= 0:
            return None
        change, unit = (value / previous - 1) * 100, "%"
        methodology = "兩次市場收盤價的變動，不含股息或票息。"
        if instrument.asset_class == "commodity":
            methodology = "近月期貨報價變動，可能包含轉倉影響；不代表持有合約的總回報。"
    history = []
    for weeks_back in reversed(range(10)):
        day = _closing_day(levels, friday - timedelta(weeks=weeks_back), instrument.market)
        if day:
            history.append({"date": day.isoformat(), "value": levels[day]})
    daily_levels = [{"date": day.isoformat(), "value": levels[day]}
                    for day in sorted(day for day in levels if start <= day <= end and day.weekday() < 5)]
    return {
        "id": "W-" + instrument.key, "symbol": instrument.symbol, "label": instrument.label,
        "asset_class": instrument.asset_class, "metric": instrument.metric, "unit": instrument.unit,
        "previous": previous, "value": value, "change": round(change, 6), "change_unit": unit,
        "start_date": start.isoformat(), "end_date": end.isoformat(), "history": history, "daily_levels": daily_levels,
        "source": {"yield": "美國財政部", "spread": "FRED"}.get(instrument.metric, "Yahoo Finance"),
        "source_url": instrument.url + "&field_tdr_date_value=" + str(friday.year) if instrument.metric == "yield" else instrument.url,
        "acquisition": mode, "captured_at": acquired, "methodology": methodology,
    }


def collect_week(week_end: str, *, allow_network=True, archive_dir=None, cache_dir=None, timeout=8):
    """Build an as-dated cross-asset evidence pack; missing instruments remain explicit gaps."""
    friday = date.fromisoformat(week_end)
    if friday.isoformat() != week_end or friday.weekday() != 4 or week_end > latest_completed_week():
        raise ValueError("請選擇已結束的一週，日期使用 YYYY-MM-DD 的星期五。")
    if not (0 < timeout <= 30):
        raise ValueError("行情連線逾時需介乎 0 至 30 秒。")
    archive = Path(archive_dir) if archive_dir is not None else PRIVATE / "sector_price_cache"
    cache = (Path(cache_dir) if cache_dir is not None else PRIVATE / "weekly_market_cache") / week_end
    recoverable = (OSError, HTTPException, ValueError, KeyError, TypeError, IndexError, OverflowError, ET.ParseError, csv.Error)

    def collect(instrument):
        path = cache / (instrument.key + ".json")
        for mode, loader in (("weekly_cache", lambda: _saved_series(path, instrument, friday)),
                             ("local_archive", lambda: _legacy_series(archive, instrument))):
            try:
                levels, captured = loader()
                if mode == "local_archive" and levels and max(levels) <= friday:
                    if not captured:
                        continue
                    capture = datetime.fromisoformat(captured)
                    if capture.tzinfo is None or capture.astimezone(timezone.utc).date() <= friday:
                        # A Friday intraday snapshot can contain a provisional Friday close.
                        continue
                row = _observation(instrument, levels, friday, captured, mode)
                if row:
                    return row, None
            except recoverable:
                pass
        if allow_network:
            try:
                levels = _fetch(instrument, friday, timeout)
                captured = datetime.now(timezone.utc).isoformat()
                row = _observation(instrument, levels, friday, captured, "public_download")
                if row:
                    try:
                        _save_series(path, instrument, friday, levels, captured)
                    except OSError:
                        pass  # A read-only installation can still use this receipt.
                    return row, None
                reason = "來源沒有兩個可核對的週末收盤值"
            except recoverable as exc:
                reason = "公開來源未取得有效觀測（" + type(exc).__name__ + "）"
        else:
            reason = "本機缺少這段期間的完整觀測"
        return None, f"{instrument.label}（{instrument.symbol}）：{reason}。"

    with ThreadPoolExecutor(max_workers=8) as pool:
        results = list(pool.map(collect, INSTRUMENTS))
    observations = [row for row, _ in results if row]
    return {
        "week_end": week_end, "previous_week_end": (friday - timedelta(weeks=1)).isoformat(),
        "observations": observations, "gaps": [error for _, error in results if error],
        "coverage": {"observed": len(observations), "expected": len(INSTRUMENTS),
                     "asset_classes": sorted({row["asset_class"] for row in observations})},
        "as_of_policy": "僅採用截止週五及之前的行情。歷史序列為回溯取得，未經當時發布版本驗證。",
        "point_in_time_verified": False,
    }
