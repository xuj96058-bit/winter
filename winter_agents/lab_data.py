"""Validated regular-session data for Winter's research lab. No order or service APIs."""
from __future__ import annotations

from bisect import bisect_right
from collections import defaultdict
import csv
from datetime import date, datetime, time, timedelta
from io import StringIO
from itertools import groupby
import math
import re

from . import lab_data_sources as src

MAX_POINTS = 200_000
DAY = src.ONE_DAY
normalize_symbol = src.symbol


def _date(value):
    if isinstance(value, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", value):
        try:
            return date.fromisoformat(value)
        except ValueError:
            pass
    raise ValueError("日期須為有效 YYYY-MM-DD。")


def _csv(text, required, optional=()):
    if not isinstance(text, str) or len(text.encode("utf-8")) > 24_000_000:
        raise ValueError("請提供不超過 24 MB 的 UTF-8 CSV 文字。")
    try:
        reader = csv.DictReader(StringIO(text.lstrip("\ufeff")), strict=True)
        fields = [key.strip().lower() for key in reader.fieldnames or []]
        fields = ["symbol" if key == "ticker" else key for key in fields]
        if (len(fields) != len(set(fields)) or not set(required) <= set(fields)
                or set(fields) - set(required) - set(optional)):
            raise ValueError("CSV 欄位缺少、重複或多餘，必填欄位為 " + ",".join(required))
        reader.fieldnames = fields
        for row in reader:
            if reader.line_num > MAX_POINTS + 1 or None in row or None in row.values():
                raise ValueError(f"CSV 第 {reader.line_num} 行欄數不符或超出行數上限。")
            yield {k: v.strip() for k, v in row.items()}
    except csv.Error as exc:
        raise ValueError("CSV 格式錯誤。") from exc


def _membership(text, symbols):
    ranges = defaultdict(list)
    for row in _csv(text, ("symbol", "start_date", "end_date")):
        s = src.symbol(row["symbol"])
        first = _date(row["start_date"])
        last = _date(row["end_date"]) if row["end_date"] else date.max
        if first >= last:
            raise ValueError(f"{s} 成分區間結束日期須晚於起始日期。")
        ranges[s].append((first, last))
    if symbols and set(symbols) != set(ranges):
        raise ValueError("成分表與指定股票池不一致，請提供所有歷史成分。")
    for s, windows in ranges.items():
        windows.sort()
        if any(b[0] < a[1] for a, b in zip(windows, windows[1:])):
            raise ValueError(f"{s} 的歷史成分期間重疊。")
    if not ranges:
        raise ValueError("成分表沒有記錄。")
    return ranges


def _csv_prices(text, symbols):
    data = defaultdict(list)
    required = ("date", *src.FIELDS)
    optional = ("symbol", "available_at", "dividend", "split", "borrowable", "borrow_bps")
    for row in _csv(text, required, optional):
        s = src.symbol(row.pop("symbol", symbols[0] if len(symbols) == 1 else ""))
        if s not in symbols:
            raise ValueError(f"CSV 含有股票池之外的 {s}。")
        data[s].append(row)
    if set(data) != set(symbols):
        raise ValueError("CSV 缺少指定標的。")
    return data


def _number(raw, key, default=None):
    value = raw.get(key)
    if default is not None and value in (None, ""):
        return default
    try:
        n = float(value)
        if type(value) is bool or not math.isfinite(n) or n > 1e18:
            raise ValueError
        return n
    except (TypeError, ValueError, OverflowError) as exc:
        raise ValueError(f"{key} 需要有限數值。") from exc


def _moment(value, tz):
    try:
        dt = datetime.fromisoformat(value)
        if len(value) < 16 or dt.second or dt.microsecond:
            raise ValueError
        return dt.astimezone(tz) if dt.tzinfo else dt.replace(tzinfo=tz)
    except (TypeError, ValueError) as exc:
        raise ValueError("分時時間須為 ISO 日期及整分鐘。") from exc


def _grid(venue, tz, d, interval):
    """Yield (label, open, last information time). The last hourly bar can be short."""
    end = src.close_hour(venue, d)
    if not end:
        return
    opening = datetime.combine(d, time(9, 30), tz)
    if interval in ("1d", "1wk", "1mo"):
        # HK's closing auction can run ten minutes beyond continuous trading.
        yield d.isoformat(), opening, datetime.combine(d, time(end, 10 if venue == "XHKG" else 0), tz)
        return
    step = timedelta(minutes=int(interval[:-1]))
    spans = [(opening, datetime.combine(d, time(end), tz))]
    if venue == "XHKG" and end > 12:
        spans = [(opening, datetime.combine(d, time(12), tz)),
                 (datetime.combine(d, time(13), tz), spans[0][1])]
    for current, finish in spans:
        while current < finish:
            yield current.isoformat(), current, min(current + step, finish)
            current += step


def _label(row, tz, interval):
    if interval.endswith("m"):
        return _moment(row["date"], tz).isoformat()
    return _date(row["date"]).isoformat()


def _clean(s, raw, label, opens, closes, tz, windows):
    values = {k: _number(raw, k) for k in src.FIELDS}
    lo, hi = sorted((values["open"], values["close"]))
    if not (0 < values["low"] <= lo <= hi <= values["high"] and values["volume"] > 0):
        raise ValueError(f"{s} 在 {label} 的 OHLCV 或成交量無效。")
    div, split = _number(raw, "dividend", 0.), _number(raw, "split", 1.)
    if div < 0 or not 1e-8 <= split <= 1e8:
        raise ValueError(f"{s} 股息或拆股倍數不正確。")
    if (div or split != 1) and opens.time() != time(9, 30):
        raise ValueError("分時股息及拆股須記錄在除權息日第一根行情。")
    if raw.get("borrowable") not in (None, ""):
        flag = str(raw["borrowable"]).lower()
        if flag not in ("1", "0", "true", "false"):
            raise ValueError("borrowable 應為 true/false 或 1/0。")
        values["borrowable"] = flag in ("1", "true")
    if raw.get("borrow_bps") not in (None, ""):
        cost = _number(raw, "borrow_bps")
        if not 0 <= cost <= 100000:
            raise ValueError("借券成本超出範圍。")
        values["borrow_bps"] = cost
    available = _moment(raw["available_at"], tz) if raw.get("available_at") else closes
    if available < closes or available > datetime.now(tz):
        raise ValueError(f"{s} 在 {label} 的可用時間早於收線或晚於目前時間。")
    eligible = True
    if windows:
        i = bisect_right(windows, (opens.date(), date.max)) - 1
        eligible = i >= 0 and opens.date() < windows[i][1]
    return dict(date=label, available_at=available.isoformat(), eligible=eligible,
                dividend=div, split=split, **values)


def _period_key(day, interval):
    return day.isocalendar()[:2] if interval == "1wk" else (day.year, day.month)


def _aggregate(rows, venue, interval):
    """Never move an ex-date cash flow, borrow change or membership change to period open."""
    grouped = []
    for _, series in groupby(rows, lambda r: _period_key(_date(r["date"]), interval)):
        chunk = list(series)
        first, last = _date(chunk[0]["date"]), _date(chunk[-1]["date"])
        if interval == "1wk":
            left, right = first - timedelta(days=first.weekday()), last + timedelta(days=4-last.weekday())
        else:
            left = first.replace(day=1)
            right = (left + timedelta(days=32)).replace(day=1) - DAY
        days = list(src.sessions(venue, left, right))
        if first != days[0] or last != days[-1]:
            continue
        if any(row["dividend"] or row["split"] != 1 for row in chunk):
            raise ValueError("週／月內有除權息，請使用日線或匯入已含股息的復權日線。")
        if any(len({row.get(k) for row in chunk}) > 1 for k in ("eligible", "borrowable", "borrow_bps")):
            raise ValueError("期間內成分或借券資料變動，請改用日線。")
        grouped.append(dict(chunk[0], high=max(r["high"] for r in chunk), low=min(r["low"] for r in chunk),
                            close=chunk[-1]["close"], volume=sum(r["volume"] for r in chunk),
                            available_at=chunk[-1]["available_at"]))
    if not grouped:
        raise ValueError("沒有完整週或月的交易日。")
    return grouped


def _align(s, raw, windows, first, last, interval, venue, tz):
    by_date = {}
    for row in raw:
        label = _label(row, tz, interval)
        if first <= _date(label[:10]) <= last:
            if label in by_date:
                raise ValueError(f"{s} 在 {label} 行情重複。")
            by_date[label] = row
    cleaned = []
    previous_time = None
    for day in src.sessions(venue, first, last):
        for label, opens, closes in _grid(venue, tz, day, interval):
            if previous_time and previous_time > opens:
                raise ValueError(f"{s} 前一根行情在 {label} 開盤時仍未公布。")
            if label not in by_date:
                raise ValueError(f"{s} 缺少 {label} 的 {interval} 行情，不填補停牌、上市前或退市後價格。")
            item = _clean(s, by_date.pop(label), label, opens, closes, tz, windows)
            previous_time = datetime.fromisoformat(item["available_at"])
            cleaned.append(item)
    if by_date:
        raise ValueError(f"{s} 在 {min(by_date)} 的時間不屬於指定交易日曆或頻率。")
    if interval in ("1wk", "1mo"):
        cleaned = _aggregate(cleaned, venue, interval)
    return cleaned


def _limits(rows, tz, interval):
    dates = [_label(row, tz, interval)[:10] for row in rows]
    return _date(min(dates)), _date(max(dates))


def _request(spec):
    raw = spec.get("symbols", [])
    if not isinstance(raw, list):
        raise ValueError("symbols 需要股票代號清單。")
    names = [src.symbol(k) for k in raw]
    windows = _membership(spec["membership_csv"], names) if "membership_csv" in spec else {}
    names = names or list(windows)
    if not 1 <= len(names) <= 128 or len(set(names)) != len(names):
        raise ValueError("請指定 1–128 個不同的股票或 ETF。")
    if len({src.market(k) for k in names}) > 1:
        raise ValueError("暫不混合美元與港元，請按市場分開回測。")
    interval = spec.get("interval", "1d")
    if interval not in src.INTERVALS:
        raise ValueError(f"可用週期為 {', '.join(src.INTERVALS)}。")
    warmup, allow = spec.get("warmup", 0), spec.get("allow_download", False)
    if type(warmup) is not int or not 0 <= warmup <= 5000 or type(allow) is not bool:
        raise ValueError("warmup 須為 0–5000 整數，allow_download 須為布林值。")
    return names, windows, interval, warmup, allow


def _date_bounds(spec, venue, tz):
    start = _date(spec["start_date"]) if spec.get("start_date") else None
    end = _date(spec["end_date"]) if spec.get("end_date") else None
    latest = src.latest_day(venue, tz)
    if spec.get("cutoff"):
        latest = min(latest, _date(spec["cutoff"]))
    if end and end > latest:
        if any(src.sessions(venue, latest + DAY, end)):
            raise ValueError(f"截止日之後的交易日尚未完成或不允許使用，最晚可用 {latest}。")
    stop = min(end or latest, latest)
    if start and start > stop:
        raise ValueError("起始日期不可晚於可用截止日。")
    if start:
        days = list(src.sessions(venue, start, stop))
        if not days:
            raise ValueError("指定期間沒有交易日。")
        start = days[0]
    while not src.close_hour(venue, stop):
        stop -= DAY
    return start, stop if end else None, stop


def _warmup_start(start, interval, warmup, venue, tz):
    """Count actual prior sessions, including short days, without downloading unrelated history."""
    floor = date(2012 if venue == "XHKG" else 2000, 1, 1)
    if interval in ("1wk", "1mo"):
        first = start
        for _ in range(warmup):
            first = (first - timedelta(days=first.weekday() + 7) if interval == "1wk"
                     else (first.replace(day=1) - DAY).replace(day=1))
            if first <= floor:
                return floor
        return first
    first = start
    while warmup > 0 and first > floor:
        first -= DAY
        warmup -= sum(1 for _ in _grid(venue, tz, first, interval))
    return first


def _gather(spec, names, start, end, stop, interval, reserve, allow, venue, tz):
    raw, sources, shared = {}, {}, {}
    if spec.get("market_hub"):
        if spec["market_hub"] is not True or spec.get("csv_text") is not None or allow or not start or not end:
            raise ValueError("數據中心行情需要明確起訖日期，不可同時選用 CSV 報價或外部下載。")
        from .market_hub.client import lab_panel
        data = lab_panel(names, interval, (reserve or start).isoformat(), stop.isoformat(), spec.get("hub_ids"),
                         paired=spec.get("hub_paired", False))
        return data["raw"], data["sources"]
    if spec.get("csv_text") is not None:
        raw = _csv_prices(spec["csv_text"], names)
        sha = src.digest(spec["csv_text"].encode())
        for s in names:
            sources[s] = dict(provider="CSV", symbol=s, sha256=sha, basis="user-supplied OHLCV and explicit actions",
                              captured_at=None)
        return raw, sources

    span = 5 if interval == "1m" else 30 if interval.endswith("m") else 730
    begin = reserve or max(stop - timedelta(days=span-1), date(2012 if venue == "XHKG" else 2000, 1, 1))
    missing = []
    for s in names:
        option = src.local(s, interval, start.isoformat() if start else None, end.isoformat() if end else None, shared)
        if option:
            a, b = _limits(option[0], tz, interval)
            if a <= (start or stop) and (not end or b >= end):
                raw[s], sources[s] = option
                continue
        missing.append(s)
    if allow and len(missing) > 32:
        raise ValueError("每次最多補充 32 個公開標的，請改用本機 CSV。")
    for s in missing:
        raw[s], sources[s] = src.public(s, interval, begin, stop, allow)
    return raw, sources


def load(spec: dict):
    """Get (panel, receipt) or replay a committed dataset by dataset_id alone."""
    if not isinstance(spec, dict):
        raise ValueError("行情設定必須為字典。")
    if spec.get("dataset_id"):
        if set(spec) != {"dataset_id"}:
            raise ValueError("重播請單獨提供 dataset_id，避免忽略新條件。")
        return src.replay(spec["dataset_id"])
    if "hub_paired" in spec and (type(spec["hub_paired"]) is not bool or
            spec["hub_paired"] and (spec.get("market_hub") is not True or spec.get("interval") != "5m")):
        raise ValueError("雙源覆核只適用於數據中心的美股五分鐘線。")
    if "hub_ids" in spec and spec.get("market_hub") is not True:
        raise ValueError("舊公司的代號只可在數據中心行情中指定。")
    roster_version = None
    if spec.get("hub_members"):
        if "membership_csv" in spec:
            raise ValueError("成分來源只能選擇一個。")
        from .market_hub.client import membership_csv
        csv_data, roster_version = membership_csv([src.symbol(k) for k in spec.get("symbols", [])],
            spec["hub_members"], spec.get("start_date"), spec.get("end_date"))
        spec = dict(spec, membership_csv=csv_data)
    names, windows, interval, warmup, allow = _request(spec)
    venue, currency, tz = src.market(names[0])
    start, end, stop = _date_bounds(spec, venue, tz)
    reserve = _warmup_start(start, interval, warmup, venue, tz) if start else None
    raw, sources = _gather(spec, names, start, end, stop, interval, reserve, allow, venue, tz)
    limits = {s: _limits(rows, tz, interval) for s, rows in raw.items()}
    common_start = max(a for a, _ in limits.values())
    common_end = min(stop, min(b for _, b in limits.values()))
    if (start and common_start > start) or (end and common_end < end) or common_start > common_end:
        raise ValueError(f"請求超出共同資料範圍 {common_start} 至 {common_end}。")
    first = max(common_start, reserve) if reserve else common_start
    last = end or common_end
    if last < (start or first):
        raise ValueError("所選期間沒有共同交易日。")
    count = 0
    for d in src.sessions(venue, first, last):
        count += sum(1 for _ in _grid(venue, tz, d, interval)) * len(names)
        if count > MAX_POINTS:
            break
    if count > MAX_POINTS or count == 0:
        raise ValueError("請縮短區間或調整股票池，總行情須為 1 到 200,000 根。")
    panel, coverage, warnings = {}, {}, []
    if roster_version:
        warnings.append("僅按所選股票的歷史成分區間限制資格，成分重建未核實當時公告時間，未包含所有退市回報。")
    if spec.get("market_hub"):
        warnings.append("數據中心使用事後收集的歷史行情。缺少完整交易時段即中止，禁止用於自動下單。")
        if spec.get("hub_paired"):
            warnings.append("已按富途和 SIP 完整交易日事後覆核，可能產生樣本選擇偏差，不代表當時能預知資料質量或成交。")
        if spec.get("hub_ids"):
            warnings.append("舊公司按完整歷史識別碼取價，未推算收購或下市結算金額。 " +
                            ", ".join(sorted(spec["hub_ids"].values())))
    if not windows:
        warnings.append("固定股票池未核實歷史成分，可能有存活者偏差。")
    if any(r.get("adjusted") for r in sources.values()):
        warnings.append("復權 OHLC 已含股息，禁止再加現金股息。復權價格與原始成交價不同。")
    if any(r["provider"] == "Tencent Finance" for r in sources.values()):
        warnings.append("港股半日市存在零量報價，整段改用騰訊原價及 Yahoo 現金股息，來源差異見收據。")
    if any(r["provider"] == "CSV" for r in sources.values()):
        warnings.append("CSV 來源、價格口徑、公司行動及發布時間由提供者負責。")
    if not start or not end:
        warnings.append("未指定的日期採用各標的共同可用歷史，請核對實際日期。")
    if interval in ("1wk", "1mo"):
        warnings.append("只保留完整交易週／月，日期為首日，收線時間為末日。")
    for s in names:
        series = _align(s, raw[s], windows.get(s), first, last, interval, venue, tz)
        if series[-1]["available_at"][:10] > last.isoformat():
            raise ValueError(f"{s} 最後行情在研究截止日之後才公布。")
        if sources[s].get("volume_basis_warning_before", "") > first.isoformat():
            warnings.append(f"{s} 拆股前成交量口徑未獨立核實，請勿用於跨拆股成交量比較。")
        offset = next((i for i, row in enumerate(series) if not start or row["date"][:10] >= start.isoformat()), len(series))
        if offset == len(series):
            raise ValueError(f"{s} 沒有回測期內的完整行情。")
        skip = max(0, offset - warmup)
        panel[s] = series[skip:]
        for i, row in enumerate(panel[s]):
            row["warmup"] = i < offset - skip
        coverage[s] = dict(first=series[offset]["date"], last=series[-1]["date"], last_available_at=series[-1]["available_at"],
                           source_first=limits[s][0].isoformat(), source_last=limits[s][1].isoformat(),
                           bars=len(series)-offset, warmup=offset-skip, eligible_bars=sum(r["eligible"] for r in series[offset:]),
                           missing=0, duplicates=0)
    ref = coverage[names[0]]
    if start and ref["warmup"] < warmup:
        warnings.append(f"預熱要求 {warmup} 根，僅取得 {ref['warmup']} 根。")
    meta = dict(symbols=names, interval=interval, currency=currency, timezone=tz.key, calendar=venue,
                calendar_version="exchange_calendars 4.13.4", start_date=ref["first"][:10],
                end_date=ref["last_available_at"][:10], coverage=coverage, sources=sources, warnings=warnings,
                price_availability="session/bar close or later supplied available_at; no vendor latency model",
                membership_sha256=src.digest(spec["membership_csv"].encode()) if windows else None,
                bars_sha256=src.digest(src.canonical(panel)))
    if spec.get("market_hub") or roster_version:
        meta.update(execution_approved=False, point_in_time_verified=False,
                    hub_members=spec.get("hub_members"), membership_version=roster_version)
    src.save(panel, meta)
    return panel, meta
