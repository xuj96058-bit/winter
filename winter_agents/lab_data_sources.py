"""Read-only adapters and isolated, content-addressed historical research storage."""
from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from hashlib import sha256
from io import BytesIO
import json
import math
import os
from pathlib import Path
import re
import tempfile
from zoneinfo import ZoneInfo

from runtime import storage_root
from . import lab_data_calendar as calendar

FIELDS = ("open", "high", "low", "close", "volume")
INTERVALS = ("1m", "5m", "15m", "30m", "60m", "1d", "1wk", "1mo")
ONE_DAY = timedelta(days=1)
VERSION = "winter.market.v1"


def canonical(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, separators=(",", ":")).encode()


def digest(data):
    return sha256(data).hexdigest()


def cache():
    return storage_root() / "data" / "research_lab" / "market"


def _write(path: Path, data: bytes):
    path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent, delete=False) as fd:
        tmp = Path(fd.name)
        fd.write(data)
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _checked(path, fingerprint):
    data = path.read_bytes()
    if digest(data) != fingerprint:
        raise ValueError("行情快照 SHA-256 不符，已中止。")
    return data


def save(panel, meta):
    """Commit Parquet first. The hash of the complete receipt is the replay key."""
    import pyarrow as pa
    import pyarrow.parquet as pq

    flat = [dict(symbol=s, **row) for s, rows in panel.items() for row in rows]
    # from_pylist otherwise takes the first row's keys and drops later borrow fields.
    names = sorted(set().union(*(row.keys() for row in flat)))
    out = BytesIO()
    table = pa.table({k: [row.get(k) for row in flat] for k in names})
    pq.write_table(table, out, compression="zstd")
    raw = out.getvalue()
    meta["parquet_sha256"] = digest(raw)
    meta["schema"] = VERSION
    receipt = canonical(meta)
    uid = digest(receipt)
    folder = cache() / "datasets"
    _write(folder / (uid + ".parquet"), raw)
    _write(folder / (uid + ".json"), receipt)
    meta["dataset_id"] = uid


def replay(uid):
    import pyarrow.parquet as pq

    if not isinstance(uid, str) or not re.fullmatch("[a-f0-9]{64}", uid):
        raise ValueError("dataset_id 必須為完整 SHA-256。")
    folder = cache() / "datasets"
    try:
        meta = json.loads(_checked(folder / (uid + ".json"), uid))
        if meta["schema"] != VERSION:
            raise ValueError("無法重播不同版本的行情快照。")
        raw = _checked(folder / (uid + ".parquet"), meta["parquet_sha256"])
    except FileNotFoundError as exc:
        raise ValueError("找不到指定的研究行情快照。") from exc
    panel = {s: [] for s in meta["symbols"]}
    for row in pq.read_table(BytesIO(raw)).to_pylist():
        panel[row.pop("symbol")].append({k: v for k, v in row.items() if v is not None})
    if digest(canonical(panel)) != meta["bars_sha256"]:
        raise ValueError("重播行情內容與原始記錄不符。")
    meta["dataset_id"] = uid
    return panel, meta


def symbol(value):
    text = str(value or "").strip().upper()
    if re.fullmatch(r"(HK\.)?[0-9]{1,5}(\.HK)?", text):
        code = int(text.removeprefix("HK.").removesuffix(".HK"))
        if code:
            return f"{code:04d}.HK"
    text = text.removeprefix("US.").removesuffix(".US").replace(".", "-")
    if re.fullmatch(r"[A-Z]{1,6}(?:-[A-Z])?", text):
        return text
    raise ValueError("請使用美股或港股代號，例如 AAPL、BRK-B 或 0700.HK。")


def market(s):
    if s.endswith(".HK"):
        return "XHKG", "HKD", ZoneInfo("Asia/Hong_Kong")
    return "XNYS", "USD", ZoneInfo("America/New_York")


def close_hour(venue, day):
    holidays = calendar.XHKG if venue == "XHKG" else calendar.XNYS
    if day.year not in holidays:
        raise ValueError(f"{venue} 交易日曆僅涵蓋 {min(holidays)}–{max(holidays)}。")
    closed, early = holidays[day.year]
    mmdd = day.strftime("%m%d")
    if day.weekday() > 4 or mmdd in closed.split():
        return None
    if mmdd in early.split():
        return 12 if venue == "XHKG" else 13
    return 16


def sessions(venue, start, end):
    while start <= end:
        if close_hour(venue, start):
            yield start
        start += ONE_DAY


def latest_day(venue, tz):
    now = datetime.now(tz)
    day = now.date()
    while True:
        hour = close_hour(venue, day)
        if hour and datetime.combine(day, time(hour, 15), tz) <= now:
            return day
        day -= ONE_DAY


def local(s, interval, start, end, shared):
    """Use just one basis per ticker. Never refresh the operational capture."""
    from . import a1, a3, blend_intraday_data as intraday, sector_history_archive as archive, strategy_market

    options = []
    if interval == "5m" and s in intraday.SYMBOLS and (intraday.SNAPSHOT / "manifest.json").is_file():
        if "intraday" not in shared:
            shared["intraday"] = intraday.load_verified()
        panel, meta = shared["intraday"]
        rows = [dict(row, date=day + "T" + hm) for day, minute in panel[s].items() for hm, row in minute.items()]
        options.append((rows, _archive_meta(meta, s, "sector_intraday")))
    if interval in ("1d", "1wk", "1mo"):
        if s in archive.SYMBOLS and (archive.SNAPSHOT / "manifest.json").is_file():
            if "archive" not in shared:
                shared["archive"] = archive.load_verified()
            panel, meta = shared["archive"]
            receipt = _archive_meta(meta, s, "sector_history")
            if s in archive.SPLIT_2_FOR_1:
                receipt["volume_basis_warning_before"] = "2025-12-05"
            options.append((list(panel[s].values()), receipt))
        if s in strategy_market.panel_symbols():
            rows, meta = strategy_market._daily(s, "9999-12-31", ["high", "low", "volume"])
            if rows:
                options.append((list(rows.values()), dict(meta, provider="ndxbots_market")))
        if re.fullmatch("[A-Z]{1,6}", s) and (a1.PRIVATE / "sector_price_cache" / f"{s}.json").is_file():
            rows, meta = a3._history(s, "9999-12-31", extra_fields=("high", "low", "volume"))
            if rows:
                options.append((list(rows.values()), dict(meta, provider="sector_price_cache", basis="quoted + ex-date dividend")))
    if not options:
        return None

    def rank(option):
        series = option[0]
        first, last = series[0]["date"][:10], series[-1]["date"][:10]
        return ((not start or first <= start) and (not end or last >= end), last, len(series))

    return max(options, key=rank)


def _archive_meta(meta, s, provider):
    return dict(provider=provider, symbol=s, sha256=meta["files"][s]["sha256"],
                manifest_sha256=meta["sha256"], captured_at=meta["retrieved_utc"], basis=meta["basis"])


def _fetch(s, interval, first, last, tz):
    endpoint = "https://query1.finance.yahoo.com/v8/finance/chart/" + s
    params = dict(period1=int(datetime.combine(first, time(), tz).timestamp()),
                  period2=int(datetime.combine(last + ONE_DAY, time(), tz).timestamp()),
                  interval=interval, events="div,splits,capitalGains", includePrePost="false")
    return _request(s, "Yahoo Finance", endpoint, params)


def _request(s, provider, endpoint, params):
    import requests

    try:
        with requests.Session() as session:
            session.trust_env = False  # No .netrc, cookies from other sessions, or proxy credentials.
            with session.get(endpoint, params=params, timeout=(5, 15), allow_redirects=False, stream=True,
                             headers={"User-Agent": "Mozilla/5.0 (compatible; Winter historical research)"}) as r:
                if r.status_code != 200:
                    raise ValueError(f"{s} {provider} 回應 HTTP {r.status_code}，請縮短區間或匯入 CSV。")
                data = bytearray()
                for chunk in r.iter_content(65536):
                    data.extend(chunk)
                    if len(data) > 16_000_000:
                        raise ValueError(f"{s} 行情過大，請縮短區間。")
                return bytes(data), r.url
    except requests.RequestException as exc:
        raise ValueError(f"{s} 無法連線到 {provider}，請匯入 CSV 或稍後重試。") from exc


def _hk_quotes(s, first, last, tz, yahoo, receipt, allow):
    """Yahoo sometimes substitutes 0-volume flat prices on HK half days.

    Replace the WHOLE series with Tencent's unadjusted quotes, only when the
    exchange calendar, active-day price basis and separate cash events agree.
    """
    code = f"hk{int(s[:-3]):05d}"
    key = digest(canonical(["hk-cash-v1", receipt["query_sha256"], receipt["sha256"]]))
    folder = cache() / "tencent"
    pointer = folder / (key + ".json")
    if pointer.is_file():
        uid = pointer.read_text("ascii")
        if not re.fullmatch("[a-f0-9]{64}", uid):
            raise ValueError("港股快取索引無效。")
        meta = json.loads(_checked(folder / (uid + ".receipt"), uid))
        if meta["query_sha256"] != key:
            raise ValueError("港股快取與查詢不符。")
        raw = _checked(folder / (meta["sha256"] + ".raw"), meta["sha256"])
    elif allow:
        raw, url = _request(s, "Tencent Finance", "https://web.ifzq.gtimg.cn/appstock/app/fqkline/get",
                            {"param": f"{code},day,{first},{last},640,"})
        meta = dict(provider="Tencent Finance", symbol=s, url=url, sha256=digest(raw), query_sha256=key,
                    captured_at=datetime.now(timezone.utc).isoformat(), adjusted=False,
                    basis="Tencent quoted OHLCV + Yahoo ex-date cash distributions", action_source=receipt)
    else:
        raise ValueError(f"{s} 部分交易日零成交量，請允許補查港股公開報價或匯入 CSV。")
    try:
        result = json.loads(raw)
        entry = result["data"][code]
        quote = entry["qt"][code]
        if result["code"] != 0 or quote[2] != code[2:] or "HKD" not in quote:
            raise ValueError
        dates = [d.isoformat() for d in sessions("XHKG", first, last)]
        if [r[0] for r in entry["day"]] != dates or list(yahoo["quotes"]) != dates:
            raise ValueError
        dividends = {}
        for e in yahoo["dividends"].values():
            d = datetime.fromtimestamp(e["date"], tz).date().isoformat()
            if d not in dates or d in dividends or e["amount"] <= 0:
                raise ValueError
            dividends[d] = e["amount"]
        rows, diffs = [], []
        for row in entry["day"]:
            d = row[0]
            op, cl, hi, lo, volume = map(float, row[1:6])
            if not (0 < lo <= min(op, cl) <= max(op, cl) <= hi and volume > 0):
                raise ValueError
            prior = yahoo["quotes"][d]
            if prior[4] > 0:
                diffs.append(max(abs(a / b - 1) for a, b in zip((op, hi, lo, cl), prior[:4], strict=True)))
            elif close_hour("XHKG", date.fromisoformat(d)) != 12:
                raise ValueError
            rows.append(dict(date=d, open=op, high=hi, low=lo, close=cl, volume=volume, dividend=dividends.get(d, 0)))
        if not diffs or not math.isfinite(max(diffs)) or max(diffs) > .005:
            raise ValueError
        meta.update(cross_checked_sessions=len(diffs), max_ohlc_relative_difference=max(diffs),
                    half_day_zero_volume_count=len(rows)-len(diffs))
    except (KeyError, ValueError, ArithmeticError, TypeError, IndexError, OSError) as exc:
        raise ValueError(f"{s} 港股雙來源日曆或價格核對失敗，請匯入 CSV。") from exc
    if not pointer.exists():
        _commit_response(folder, pointer, raw, meta)
    return rows, meta


def _commit_response(folder, pointer, raw, receipt):
    blob = canonical(receipt)
    _write(folder / (receipt["sha256"] + ".raw"), raw)
    _write(folder / (digest(blob) + ".receipt"), blob)
    _write(pointer, digest(blob).encode("ascii"))


def public(s, interval, first, last, allow):
    """Reuse only an exact, verified response. No network without affirmative opt-in."""
    venue, currency, tz = market(s)
    granularity = "1d" if interval in ("1wk", "1mo") else interval
    key = digest(canonical([VERSION, s, granularity, first.isoformat(), last.isoformat()]))
    folder = cache() / "yahoo"
    pointer = folder / (key + ".json")
    if pointer.is_file():
        uid = pointer.read_text("ascii")
        if not re.fullmatch("[0-9a-f]{64}", uid):
            raise ValueError("公開資料快取索引無效。")
        receipt = json.loads(_checked(folder / (uid + ".receipt"), uid))
        if receipt["query_sha256"] != key:
            raise ValueError("公開資料快取與查詢不符。")
        raw = _checked(folder / (receipt["sha256"] + ".raw"), receipt["sha256"])
        fresh = False
    elif allow:
        raw, url = _fetch(s, granularity, first, last, tz)
        receipt = dict(provider="Yahoo Finance", symbol=s, url=url, sha256=digest(raw), query_sha256=key,
                       captured_at=datetime.now(timezone.utc).isoformat(), adjusted=granularity == "1d",
                       basis="OHLC × adjclose / close; published volume" if granularity == "1d" else "quoted intraday")
        fresh = True
    else:
        raise ValueError(f"{s} 本機沒有完整區間，請允許下載公開歷史行情或匯入 CSV。")
    try:
        chart = json.loads(raw)["chart"]
        if chart.get("error") or len(chart["result"]) != 1:
            raise ValueError
        result = chart["result"][0]
        m = result["meta"]
        if ((m["symbol"], m["currency"], m["dataGranularity"], m["exchangeTimezoneName"])
                != (s, currency, granularity, tz.key) or m["instrumentType"] not in ("EQUITY", "ETF")
                or (venue == "XHKG" and m["exchangeName"] != "HKG")):
            raise ValueError
        quote, = result["indicators"]["quote"]
        stamps = result["timestamp"]
        if not stamps or stamps != sorted(set(stamps)):
            raise ValueError
        prices = [quote[k] for k in FIELDS]
        adjusted = result["indicators"]["adjclose"][0]["adjclose"] if granularity == "1d" else [None] * len(stamps)
        actions = {k: len(v) for k, v in result.get("events", {}).items() if v}
        if actions and granularity != "1d":
            raise ValueError("corporate actions")
        rows, comparison = [], {}
        excluded = 0
        for stamp, op, hi, lo, cl, vol, adj in zip(stamps, *prices, adjusted, strict=True):
            moment = datetime.fromtimestamp(stamp, tz)
            if first <= moment.date() <= last:
                if granularity != "1d":
                    end = close_hour(venue, moment.date())
                    if end and (moment.time() >= time(end)
                                or venue == "XHKG" and time(12) <= moment.time() < time(13)):
                        excluded += 1
                        continue
                factor = adj / cl if granularity == "1d" else 1
                day = moment.date().isoformat() if granularity == "1d" else moment.isoformat()
                if granularity == "1d" and venue == "XHKG":
                    comparison[day] = (op, hi, lo, cl, vol)
                rows.append(dict(date=day, open=op*factor, high=hi*factor, low=lo*factor, close=cl*factor, volume=vol))
        if not rows:
            raise ValueError
    except (KeyError, ValueError, ArithmeticError, TypeError, IndexError, OSError) as exc:
        if str(exc) == "corporate actions":
            raise ValueError(f"{s} 分鐘行情跨越公司行動，請使用日線或另備已核實的 CSV。") from exc
        raise ValueError(f"{s} Yahoo Finance 行情不完整或標的、幣種、頻率不符。") from exc
    receipt.update(actions=actions, instrument=m["instrumentType"], exchange=m["exchangeName"])
    if excluded:
        receipt.update(excluded_non_continuous=excluded)
    if fresh:
        _commit_response(folder, pointer, raw, receipt)
    if (comparison and not set(actions) - {"dividends"} and len(rows) <= 640
            and any(row["volume"] == 0 for row in rows)
            and all(close_hour(venue, date.fromisoformat(row["date"])) == 12 for row in rows if row["volume"] == 0)):
        return _hk_quotes(s, first, last, tz, dict(quotes=comparison,
                          dividends=result.get("events", {}).get("dividends", {})), receipt, allow)
    return rows, receipt
