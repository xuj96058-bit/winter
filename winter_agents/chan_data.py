"""Read-only 5-minute US equity data. Each timestamp marks the OPEN of its bar.

CSV is UTF-8, one symbol per file, ordered by timestamp. Use an ISO timestamp
such as 2025-01-02T09:30:00-05:00 or its UTC equivalent. Naive timestamps
are exchange-local. Both 1m and 5m inputs must contain complete sessions.
"""
from __future__ import annotations

from functools import lru_cache
from hashlib import sha256
from io import BytesIO
import json
from pathlib import Path
import re

import numpy as np
import pandas as pd

from . import blend_intraday_data as etf
from .lab_data_sources import close_hour, sessions

CSV_TEMPLATE = b"symbol,timestamp,open,high,low,close,volume\n"
_DATA = Path(__file__).resolve().parents[1] / "engine" / "data"
_MANIFEST = "b6b441af49646a56a4670e01d837059b3867fe78b11bbdf597275e86898af785"
_NY = "America/New_York"
_FIELDS = ["open", "high", "low", "close", "volume"]
_LIMIT = 20 * 1024 * 1024


def _symbol(value):
    s = value.strip().upper().removeprefix("US.") if isinstance(value, str) else ""
    if not re.fullmatch(r"[A-Z]{1,6}(?:[.-][A-Z])?", s):
        raise ValueError("請使用單一美股代號，例如 ON 或 NVDA。")
    return s.replace(".", "-")


def _check(frame):
    idx = frame.index
    if (frame.empty or idx.hasnans or not idx.is_monotonic_increasing or not idx.is_unique
            or not idx.equals(idx.floor("min"))):
        raise ValueError("時間須按整分鐘遞增，不得重複或缺失。")
    prices = frame[_FIELDS[:4]]
    if (not np.isfinite(frame.to_numpy(dtype=float)).all() or (prices <= 0).any().any()
            or (frame.volume < 0).any() or (frame.low > frame.open).any()
            or (frame.low > frame.close).any() or (frame.high < frame.open).any()
            or (frame.high < frame.close).any()):
        raise ValueError("OHLCV 須為有限數值，股價為正，高低價涵蓋開收價，成交量不可為負。")


def _finish(frame, source, warnings, symbol):
    """Use a single contiguous block. Never stitch the sparse replay cache across missing sessions."""
    _check(frame)
    idx = frame.index
    if (idx.minute % 5).any() or idx[-1] + pd.Timedelta(minutes=5) > pd.Timestamp.now(tz=_NY):
        raise ValueError("只接受已收線並對齊 5 分鐘的歷史行情。")
    dates = idx.tz_localize(None).to_numpy().astype("datetime64[D]")
    days, counts = np.unique(dates, return_counts=True)
    sizes = dict(zip(days.tolist(), counts))
    # Counts alone do not rule out a missing open replaced by an after-hours bar.
    minutes = idx.hour * 60 + idx.minute
    ends = np.cumsum(counts) - 1
    opens = np.r_[0, ends[:-1] + 1]
    if ((minutes[opens] < 570).any() or any(
            end >= 60 * (close_hour("XNYS", day) or 0)
            for end, day in zip(minutes[ends], sizes))):
        raise ValueError("行情含非美股常規時段的時間標記。")
    best = run = 0
    for day in sessions("XNYS", days[0].item(), days[-1].item()):
        expected = (close_hour("XNYS", day) * 60 - 570) // 5
        run = run + 1 if sizes.get(day) == expected else 0
        if run and run >= best:  # Resolve equal lengths by recency, never by return.
            best, last = run, day
    if not best:
        raise ValueError("沒有完整的美股交易日。請提供美東 09:30 至 15:55 開始的 K 線，半日市至 12:55。")
    if best < len(days):
        warnings.append(f"原有 {len(days)} 天，因缺日或缺棒只保留最長連續完整的 {best} 個交易日，同長取最近一段，未補值。")
        stop = int(days.searchsorted(np.datetime64(last), side="right"))
        frame = frame.loc[(dates >= days[stop-best]) & (dates <= days[stop-1])].copy()
    if zero := int((frame.volume == 0).sum()):
        warnings.append(f"有 {zero} 根零成交量 K 線，不能用於模擬成交。")
    frame.index.name = "timestamp"
    frame.attrs.update(source=source, warnings=warnings, symbol=symbol, sessions=best)
    return frame


def _files():
    raw = (_DATA / "manifest.json").read_bytes()
    if sha256(raw).hexdigest() != _MANIFEST:
        raise ValueError("本機 NDXBots 快照清單校驗失敗。")
    # Only the installed snapshot is in scope. Never read source_path in a manifest.
    return {m[1]: item["snapshot_sha256"] for item in json.loads(raw)["files"]
            if (m := re.fullmatch(r"intraday/kline/US_([A-Z]{1,6})\.parquet", item["snapshot_path"]))}


def _native(symbol, digest):
    raw = (_DATA / "intraday" / "kline" / f"US_{symbol}.parquet").read_bytes()
    if sha256(raw).hexdigest() != digest:
        raise ValueError("本機 5 分鐘行情檔校驗失敗。")
    data = pd.read_parquet(BytesIO(raw), columns=["code", "bar_end", *_FIELDS])
    if not data.code.eq("US." + symbol).all() or data.bar_end.dt.tz is None:
        raise ValueError("本機行情標的或時區不符。")
    frame = data[_FIELDS].copy()
    frame.index = pd.DatetimeIndex(data.bar_end).tz_convert(_NY) - pd.Timedelta(minutes=5)
    return _finish(frame, f"Winter · NDXBots · US.{symbol} · 5m · SHA-256 {digest[:12]}",
                   ["選定日期的歷史研究快照，並非獨立樣本。沿用原檔價格，未另行核實或調整企業行動。"], symbol)


@lru_cache(maxsize=1)
def _ranges(root, snapshot):
    rows = []
    try:
        files = _files()
    except (OSError, ValueError):
        files = {}
    for symbol, digest in files.items():
        try:
            frame = _native(symbol, digest)
        except (OSError, ValueError):
            continue
        n = frame.attrs["sessions"]
        if n >= 4:
            rows.append((n, symbol, frame.index[0].date(), frame.index[-1].date(), "NDXBots"))
    try:
        _, meta = etf.load_verified()
        rows.extend((len(meta["session_last"]), s, etf.START, etf.END, "ETF") for s in etf.SYMBOLS)
    except (OSError, ValueError):
        pass
    return tuple(sorted(rows, key=lambda r: (-r[0], r[1])))


def catalog() -> dict[str, str]:
    """Cache short coverage labels, not prices. load() always rechecks the archive."""
    return {s: f"{start} – {end} · {n} 日 · {kind}"
            for n, s, start, end, kind in _ranges(_DATA, etf.SNAPSHOT)}


def load(symbol: str) -> pd.DataFrame:
    s = _symbol(symbol)
    try:
        if s in etf.SYMBOLS:
            panel, meta = etf.load_verified()
            rows = {f"{d} {hm}": bar for d, day in panel[s].items() for hm, bar in day.items()}
            frame = pd.DataFrame.from_dict(rows, orient="index")[_FIELDS]
            frame.index = pd.DatetimeIndex(frame.index).tz_localize(_NY)
            source = f"Winter · Yahoo Finance · {s} · 5m · SHA-256 {meta['files'][s]['sha256'][:12]}"
            return _finish(frame, source, ["行業 ETF 短期快照，首尾成交價可能與交易所競價不同。"], s)
        if digest := _files().get(s):
            frame = _native(s, digest)
            if frame.attrs["sessions"] >= 4:
                return frame
    except OSError as exc:
        raise ValueError("本機行情快照未安裝或不可用。") from exc
    raise ValueError("此代號缺少連續的本機 5 分鐘資料，請上傳 CSV。")


def _timestamps(values, warnings):
    if not values.str.fullmatch(r"\d{4}-\d\d-\d\d[T ]\d\d:\d\d(?::\d\d)?(?:Z|[+-](?:0\d|1[0-3]):?[0-5]\d|[+-]14:?00)?").all():
        raise ValueError("timestamp 須為 ISO 日期時間，例如 2025-01-02T09:30:00-05:00。")
    offset = values.str.contains(r"(?:Z|[+-]\d\d:?\d\d)$")
    if offset.any() and not offset.all():
        raise ValueError("不可混用有時區與無時區的時間。")
    try:
        stamps = pd.DatetimeIndex(pd.to_datetime(values, format="ISO8601", utc=bool(offset.all())))
        if offset.all():
            return stamps.tz_convert(_NY)
        warnings.append("CSV 未提供時區，已按美東當地時間解讀。")
        return stamps.tz_localize(_NY)
    except (ValueError, OverflowError) as exc:
        raise ValueError("時間無效或有夏令時間歧義，請使用明確 UTC 位移。") from exc


def from_csv(raw: bytes, symbol: str) -> pd.DataFrame:
    s = _symbol(symbol)
    if not isinstance(raw, bytes) or not raw or len(raw) > _LIMIT or b"\x00" in raw:
        raise ValueError("請上傳 20 MiB 內的 UTF-8 CSV。")
    if any(line and line.count(b",") != 6 for line in raw.splitlines()):
        raise ValueError("每列必須有七欄，請移除額外分隔符和千位逗號。")
    try:
        data = pd.read_csv(BytesIO(raw), encoding="utf-8-sig", dtype=str, keep_default_na=False)
    except (ValueError, UnicodeError) as exc:
        raise ValueError("無法讀取 UTF-8 CSV。") from exc
    data.columns = data.columns.str.strip().str.lower()
    if (data.empty or not isinstance(data.index, pd.RangeIndex) or not data.columns.is_unique
            or set(data.columns) != {"symbol", "timestamp", *_FIELDS}):
        raise ValueError("請依範本提供 symbol,timestamp,open,high,low,close,volume 七欄。")
    if any(_symbol(v) != s for v in data.symbol.unique()):
        raise ValueError("CSV 含不同代號，請每次只上傳所選的一隻美股。")
    warnings = ["使用上傳檔原價，來源與復權口徑未經獨立核實。時間標記須為 K 線起點。"]
    frame = data[_FIELDS].apply(pd.to_numeric, errors="coerce").astype(float)
    frame.index = _timestamps(data.timestamp, warnings)
    _check(frame)
    idx = frame.index
    dates = idx.tz_localize(None).to_numpy().astype("datetime64[D]")
    days, ids = np.unique(dates, return_inverse=True)
    closes = np.array([(close_hour("XNYS", d) or 0) * 60 for d in days.tolist()])
    minute = idx.hour * 60 + idx.minute
    valid = (minute >= 570) & (minute < closes[ids])
    if not valid.all():
        warnings.append(f"略過 {int((~valid).sum())} 根常規交易時段以外的 K 線。")
        frame = frame.loc[valid]
    if frame.empty:
        raise ValueError("CSV 未包含美股常規交易時段。")
    minutes = 1 if (frame.index.minute % 5).any() else 5
    if minutes == 1:
        grouped = frame.groupby(frame.index.floor("5min"))
        sizes = grouped.size()
        frame = grouped.agg(dict(open="first", high="max", low="min", close="last", volume="sum"))
        frame = frame.loc[sizes == 5]
        warnings.append(f"按五根完整 1 分鐘棒合併，略過 {int((sizes != 5).sum())} 組不完整資料。")
    source = f"CSV · {s} · {minutes}m → 5m · SHA-256 {sha256(raw).hexdigest()[:12]}"
    return _finish(frame, source, warnings, s)
