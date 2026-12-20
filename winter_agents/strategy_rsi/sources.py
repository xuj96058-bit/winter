"""Pinned, academic-only stock data. Never write to paper or production price stores."""
from __future__ import annotations

import io
import json
from functools import lru_cache
from pathlib import Path
from urllib.parse import urljoin, urlsplit

import numpy as np
import pandas as pd

from runtime import storage_root
from .. import chan_data
from ..lab_data_sources import _write, close_hour, digest, sessions

NY = "America/New_York"
COLS = ["open", "high", "low", "close", "volume"]
CATALOG_SHA = "ae9a544ea9f6f349dabd6ddd7e7b2a36404128e26b3b35b7bd193649ddefd381"
MIRROR = "https://huggingface.co/datasets/DDZI43/tradelab-data"
NOTICE = ("Ahmed Elkassabgi, HF Data Library, doi:10.5281/zenodo.19501604 (CC BY 4.0). "
          "Data provided for free by IEX. 經 DDZI43/tradelab-data 取得，Winter 轉為美東常規時段五分鐘線。"
          "只供教學、學術研究，禁止用於投資決策或交易。單一交易所，樣本選擇及存續偏差，僅按拆股調整，未計股息。")
TERMS = ["https://hfdatalibrary.com/pages/terms", "https://www.iex.io/legal/hist-data-terms",
         "https://doi.org/10.5281/zenodo.19501604", "https://creativecommons.org/licenses/by/4.0/", MIRROR]
# Fixed before inspecting returns. These are examples, not a historical index membership list.
REFERENCE = ("AAPL", "MSFT", "AMZN", "GOOGL", "NVDA", "TSLA", "AMD", "INTC")
SOURCE_CAP = 16
MAX_FILE = 16 * 1024 * 1024


def root():
    return storage_root() / "data" / "strategy_rsi"


@lru_cache(maxsize=1)
def catalog():
    data = Path(__file__).with_name("hf_iex.json").read_bytes()
    if digest(data) != CATALOG_SHA:
        raise ValueError("學術行情清單校驗失敗，停止讀取。")
    return json.loads(data)


def key(symbol):
    s = chan_data._symbol(symbol)
    if s not in catalog()["files"]:
        raise ValueError(f"學術資料庫未收錄 {s}。可改用自己的 CSV。")
    return s


def cache_path(s):
    return root() / "academic" / catalog()["revision"] / (key(s) + ".parquet")


def available():
    directory = root() / "academic" / catalog()["revision"]
    return sorted(p.stem for p in directory.glob("*.parquet") if p.stem in catalog()["files"] and p.is_file())


def _public_file(url, size):
    """No API tokens, environment credentials, remote code, or model-controlled URLs."""
    import requests

    with requests.Session() as session:
        session.trust_env = False
        for _ in range(5):
            parts = urlsplit(url)
            host = parts.hostname or ""
            if (parts.scheme != "https" or parts.port not in (None, 443) or parts.username
                    or parts.password or not (host == "huggingface.co"
                    or host.endswith((".huggingface.co", ".hf.co", ".xethub.hf.co")))):
                raise ValueError("行情來源重新導向至未核准網域。")
            with session.get(url, stream=True, timeout=(8, 30), allow_redirects=False) as response:
                if response.is_redirect:
                    url = urljoin(url, response.headers["Location"])
                    continue
                response.raise_for_status()
                data = bytearray()
                for chunk in response.iter_content(131072):
                    if len(data) + len(chunk) > size:
                        raise ValueError("行情超過已核准的長度。")
                    data.extend(chunk)
                return bytes(data)
    raise ValueError("資料來源重新導向次數過多。")


def acquire(symbol, network=False):
    s = key(symbol)
    length, expected = catalog()["files"][s]
    if not 0 < length <= MAX_FILE:
        raise ValueError("超過學術行情單檔上限。")
    path = cache_path(s)
    local = path.is_file()
    if local:
        if path.stat().st_size != length:
            raise ValueError(f"{s} 快取大小不符，已中止讀取。")
        raw = path.read_bytes()
    elif network is True:
        url = f"{MIRROR}/resolve/{catalog()['revision']}/{s}_clean_1min.parquet"
        try:
            raw = _public_file(url, length)
        except Exception:
            raise ValueError(f"無法下載 {s} 的公開學術樣本。請檢查網絡或改用本機 CSV。") from None
    else:
        raise ValueError(f"未快取 {s}，未開啟公開資料下載。")
    if len(raw) != length or digest(raw) != expected:
        raise ValueError(f"{s} 與固定版本的 SHA-256 不符，未送入回測。")
    if not local:
        _write(path, raw)
    return raw


def _minute_bars(raw, symbol):
    data = pd.read_parquet(io.BytesIO(raw), columns=["datetime", "Open", "High", "Low", "Close", "Volume", "source"])
    if not 0 < len(data) < 700000 or not data.source.eq("iex").all():
        raise ValueError(f"{symbol} 的來源或筆數不符。")
    data.columns = data.columns.str.lower()
    idx = pd.DatetimeIndex(data.datetime).tz_localize(NY)
    frame = data[COLS].astype(float).set_axis(idx, axis=0)
    chan_data._check(frame)
    days, inverse = np.unique(idx.tz_localize(None).to_numpy().astype("datetime64[D]"), return_inverse=True)
    end = np.array([(close_hour("XNYS", d) or 0) * 60 for d in days.tolist()])[inverse]
    mins = idx.hour * 60 + idx.minute
    frame = frame[(mins >= 570) & (mins < end) & (frame.volume > 0)]
    # All actual prints in a bucket count. No orders at a stale price in an empty bucket.
    group = frame.groupby(frame.index.floor("5min"), sort=False)
    bars = group.agg({"open":"first", "high":"max", "low":"min", "close":"last", "volume":"sum"})
    bars["observed"] = group.size().astype("int8")
    bars["first_minute"] = frame.index.to_series().groupby(frame.index.floor("5min")).first().dt.minute.to_numpy() % 5
    if bars.empty or not bars.observed.between(1, 5).all():
        raise ValueError("無有效的常規時段成交。")
    bars.index.name = "timestamp"
    return bars


def _quality(bars, start, end):
    calendar = list(sessions("XNYS", start, end))
    expected = sum((close_hour("XNYS", d)*60 - 570)//5 for d in calendar)
    rows = bars.groupby(bars.index.normalize()).size()
    full = sum(n == (close_hour("XNYS", d.date())*60 - 570)//5 for d, n in rows.items())
    return dict(first=str(bars.index[0].date()), last=str(bars.index[-1].date()),
                sessions=len(rows), full_sessions=int(full), expected_sessions=len(calendar),
                bars=len(bars), missing=expected-len(bars), coverage=round(len(bars)/expected,6),
                partial_minutes=int((bars.observed < 5).sum()) if "observed" in bars else None,
                delayed_opens=int((bars.first_minute != 0).sum()) if "first_minute" in bars else None,
                zero_volume=int((bars.volume == 0).sum()))


def market(symbol, source, *, network=False, start=None, end=None, upload=None):
    s = chan_data._symbol(symbol)
    if source == "academic":
        raw = acquire(s, network)
        bars = _minute_bars(raw, s)
        meta = dict(provider="HF Data Library · IEX", revision=catalog()["revision"], sha256=digest(raw),
                    warnings=[NOTICE, "無成交的分鐘留空。每根五分鐘線由該時段實際成交合併，開盤缺分鐘時以第一筆可見成交近似。"],
                    terms=TERMS, research_only=True)
    elif source == "winter":
        bars = chan_data.load(s)
        meta = dict(provider=bars.attrs["source"], warnings=bars.attrs["warnings"], research_only=True)
    elif source == "hub":
        from ..continuous.data import hub_market
        bars,meta = hub_market(s,start,end)
    elif source == "csv":
        bars = chan_data.from_csv(upload, s)
        meta = dict(provider="CSV", sha256=digest(upload), warnings=bars.attrs["warnings"], research_only=True)
    else:
        raise ValueError("請選擇學術資料、本機 Winter 或 CSV。")
    chan_data._check(bars[COLS])
    first = pd.Timestamp(start).date() if start else bars.index[0].date()
    last = pd.Timestamp(end).date() if end else bars.index[-1].date()
    from ..lab_data_calendar import XNYS
    if first > last or first.year not in XNYS or last.year not in XNYS or last > pd.Timestamp.now(tz=NY).date():
        raise ValueError("請指定交易日曆以內、已收線的美股歷史期間。")
    bars = bars.loc[str(first):str(last)].copy()
    if bars.empty or len(bars) > 200000 or bars.index[-1]+pd.Timedelta("5min") > pd.Timestamp.now(tz=NY):
        raise ValueError(f"{s} 指定區間沒有合適的完整歷史行情。")
    # Hash the normalized view, including time and observed intrabar coverage.
    body = bars.index.as_unit("ns").asi8.astype("<i8").tobytes() + bars.to_numpy(dtype="<f8").tobytes()
    meta.update(symbol=s, fingerprint=digest(body), **_quality(bars, first, last))
    bars.attrs.clear()
    return bars, meta
