"""Research-only, session-aligned US panels. Caller owns the train/holdout access policy."""
from __future__ import annotations

from bisect import bisect_left
import numpy as np
import pandas as pd

from ..lab_data_sources import sessions as exchange_sessions
from .features import DAILY, daily_block
from .hub_io import Snapshot, iso, symbol_ok


EXTRAS = ("30m", "5m", "1m", "xbrl", "form4", "13f", "factors", "minute_audit")
BAR = ("open", "high", "low", "close", "volume")
BLOCK = 32


def inventory(root):
    src = Snapshot(root)
    return {"version": src.version, "tables": src.tables}


def _bounds(src):
    if src.missing("us_history", "us_universe"):
        raise ValueError("資料中心需備有歷史日線及歷史成分。")
    core = [src.tables[name] for name in ("us_history", "us_universe")]
    return max(iso(t["start"]) for t in core), min(iso(t["end"]) for t in core)


def sessions(root):
    """Eligible XNYS calendar, independent of whether a particular ticker was priced."""
    return [d.isoformat() for d in exchange_sessions("XNYS", *_bounds(Snapshot(root)))]


def _range(src, start, end):
    lo, hi = iso(start), iso(end)
    first, last = _bounds(src)
    if not first <= lo <= hi <= last:
        raise ValueError(f"時段需在歷史成分及日線交集 {first} 至 {last} 內。")
    return lo, hi


def _before(src, start, warmup):
    if type(warmup) is not int or warmup < 0:
        raise ValueError("暖機交易日數必須是非負整數。")
    first = iso(src.tables["us_history"]["start"])
    history = [d for d in exchange_sessions("XNYS", first, start) if d < start]
    return history[max(0, len(history) - warmup)] if warmup and history else start


def warmup_start(root, start, warmup=180):
    """Use in the access guard before permitting any prices, including historical warm-up."""
    src = Snapshot(root)
    lo, _ = _range(src, start, start)
    return _before(src, lo, warmup).isoformat()


def _symbols(symbols):
    if (not isinstance(symbols, (list, tuple)) or not 1 <= len(symbols) <= 1024
            or not all(map(symbol_ok, symbols)) or len(set(symbols)) != len(symbols)):
        raise ValueError("需指定 1 至 1024 個不重複的美股歷史識別碼。")
    return sorted(symbols)


def _members(src, lo, hi, ids=None):
    # Do not inspect has_price, source or subsequent index exits when choosing candidates.
    scan = src.dataset("us_universe", ("day", "symbol", "available_on", "sp500", "ndx100"),
                       lo, hi, ids=ids)
    for batch in scan.to_batches():
        if batch.num_rows:
            df = batch.to_pandas(use_threads=False, date_as_object=False)
            keep = (df.sp500.eq(True) | df.ndx100.eq(True)) & (df.available_on <= df.day)
            yield df.loc[keep, ["day", "symbol"]]


def admissions(root, start, end):
    """First eligible membership date within a window. Never rank on eventual history."""
    src = Snapshot(root)
    first = {}
    for chunk in _members(src, *_range(src, start, end)):
        for name, day in chunk.groupby("symbol", sort=False).day.min().items():
            if symbol_ok(name):
                entered = day.date().isoformat()
                first[name] = min(entered, first.get(name, entered))
    return dict(sorted(first.items()))


def universe(root, start, end):
    """Union of dated membership identifiers. Membership for each decision is applied again."""
    return list(admissions(root, start, end))


def _valid(df):
    x = df.loc[:, list(BAR)].to_numpy(dtype=float)
    o, h, low, c, _ = x.T
    tol = 1e-7
    return (np.isfinite(x).all(axis=1) & (x > 0).all(axis=1)
            & (h >= np.maximum(o, c) * (1 - tol))
            & (low <= np.minimum(o, c) * (1 + tol)) & (h >= low))


def bars(root, symbols, start, end, *, tick=lambda: None):
    """Completed regular 5m bars only. No end-of-day quality or completeness look-ahead."""
    from .intraday import edges

    ids = _symbols(symbols)
    lo, hi = iso(start), iso(end)
    src = Snapshot(root, tick)
    frame = src.read("us_sip_5m", ["symbol", "day", *BAR, "end_ms", "available_on"], lo, hi, ids=ids)
    if frame.duplicated(["symbol", "day", "end_ms"]).any():
        raise ValueError("五分鐘行情出現重複時間。")
    cal = pd.DatetimeIndex(list(exchange_sessions("XNYS", lo, hi)))
    starts, stops = edges(cal)
    idx = cal.get_indexer(frame.day)
    if (idx < 0).any():
        raise ValueError("五分鐘行情有非交易日資料。")
    t = frame.end_ms.to_numpy()
    slot = (t > starts[idx]) & (t <= stops[idx]) & ((t - starts[idx]) % 300_000 == 0)
    if not slot.all():
        raise ValueError("五分鐘行情時間不屬於正常美股交易時段。")
    keep = (frame.available_on <= frame.day) & _valid(frame)
    return (frame.loc[keep].drop(columns="available_on")
            .sort_values(["symbol", "day", "end_ms"], ignore_index=True))


def _daily(src, symbols, days, left, catalog=()):
    """Read in bounded symbol blocks. Use the exchange calendar, including missing days."""
    core = [*BAR, *DAILY, *(row["key"] for row in catalog)]
    if len(core)!=len(set(core)):
        raise ValueError("數學特徵名稱重複。")
    shape = (len(days) - left, len(symbols))
    out = np.empty((len(core), *shape), dtype="float64")
    cols = ["day", "symbol", "available_on", "aopen", "ahigh", "alow", "aclose", "volume", "valid", "close"]
    for start in range(0, len(symbols), BLOCK):
        part = symbols[start:start + BLOCK]
        df = src.read("us_history", cols, days[0].date(), days[-1].date(), ids=part)
        if df.duplicated(["day", "symbol"]).any():
            raise ValueError("同一證券日出現重複日線。")
        df = df.rename(columns={"close": "_quote", **{"a" + x: x for x in BAR[:-1]}})
        ok = _valid(df) & df.valid.eq(True) & (df.available_on <= df.day)
        df = df.loc[ok].set_index(["day", "symbol"])[[*BAR, "_quote"]].astype(float)
        df.loc[~np.isfinite(df._quote) | (df._quote <= 0), "_quote"] = np.nan
        block = df.reindex(pd.MultiIndex.from_product([days, part], names=["day", "symbol"]))
        fx = daily_block(block, days, part, src.tick)
        if catalog:
            from . import factor_pack
            extension = factor_pack.attach(fx.assign(close=block["close"]),tick=src.tick)
            if not extension.index.equals(block.index) or set(extension)!={row["key"] for row in catalog}:
                raise ValueError("數學模型輸出和登記目錄或日期不符。")
            fx = pd.concat([fx, extension], axis=1)
        for k, key in enumerate(core):
            v = (block if key in BAR else fx)[key].to_numpy().reshape(len(days), len(part))
            out[k, :, start:start + len(part)] = v[left:]
    return {k: out[j].reshape(-1) for j, k in enumerate(core)}


def _definitions(features, catalog=()):
    names = {
        **DAILY,
        **{row["key"]:row["name"]+" · "+row["source"] for row in catalog},
        "f_cash_assets": "最新公開的同份美元報表現金除以總資產",
        "f_debt_assets": "最新公開的同份美元報表長期債務除以總資產",
        "f_net_margin": "同一季度、單位和申報的淨利潤除以營收",
        "f_insider_flow20": "20 日內已披露非衍生股票買賣金額差除以買賣總額，修訂窗口留空",
        "f_13f_activity": "全市場近 20 日佔近 126 日已核對 13F 原始申報份數的比例",
        "f_13f_breadth": "20 日內有該證券持倉的原始申報份數佔比，只用已核實的歷史 CUSIP",
    }
    for key in ("1m", "5m", "30m"):
        names["f_rv" + key] = f"{key} 各棒收市對開市對數變動平方和的平方根，不計棒間跳空"
        names["f_last" + key] = f"最後一根 {key} 棒的對數變動"
        names["f_late_volume" + key] = f"{key} 行情最後半小時成交量佔正常時段比例"
    return {k: names[k] for k in features}


def panel(root, symbols, start, end, *, warmup=180, extras=(), tick=lambda: None,disclosure_start=None):
    """Emit a dense day-major panel. Features become usable *after* that day's close.

    Only read the explicitly admitted symbols and their guarded lookback. A security
    leaving an index can still have quotes for an existing position. The member
    flag constrains new decisions separately. No missing price is filled.
    """
    src = Snapshot(root, tick)
    ids = _symbols(symbols)
    if not isinstance(extras, (list, tuple)) or any(k not in EXTRAS for k in extras):
        raise ValueError("未登記的延伸資料來源。")
    selected = tuple(k for k in EXTRAS if k in extras)
    lo, hi = _range(src, start, end)
    first = _before(src, lo, warmup)
    dates = list(exchange_sessions("XNYS", first, hi))
    left = bisect_left(dates, lo)
    if left >= len(dates):
        raise ValueError("時段內沒有交易日。")
    days = pd.DatetimeIndex(dates)
    window = days[left:]
    member = np.zeros((len(window), len(ids)), dtype=bool)
    columns = pd.Index(ids)
    for m in _members(src, lo, hi, ids):
        rows, syms = window.get_indexer(m.day), columns.get_indexer(m.symbol)
        if (rows < 0).any() or (syms < 0).any() or member[rows, syms].any() or m.duplicated().any():
            raise ValueError("成分股資料重複，或與交易日曆不符。")
        member[rows, syms] = True

    catalog = []
    if "factors" in selected:
        from . import factor_pack
        catalog = factor_pack.catalog()
    data = _daily(src, ids, days, left, catalog)
    valid = np.isfinite(data["close"])
    usable = member.reshape(-1) & valid
    warnings = [
        "成分股及復權行情取自歷史重建版本，可能有事後修訂或退市清算缺口。",
        "Amihud 採日線報價收市價乘成交量估算成交額，與原五分鐘版口徑不同。",
    ]
    if left < warmup:
        warnings.append(f"可用暖機時段只有 {left} 個交易日，缺失的窗口保留空值。")
    detail, linkage = {}, {}
    if catalog:
        detail["factors"] = ({row["key"]:data.pop(row["key"]) for row in catalog},"")
    if selected:
        from .intraday import sessions as intraday
        from .fundamentals import disclosures

        for key in selected:
            if key in ("30m", "5m", "1m"):
                values, reason = intraday(src, key, window, ids)
                detail[key] = (values, reason)
        filing_days = days
        if disclosure_start is not None:
            anchor = iso(disclosure_start)
            if anchor > first:
                raise ValueError("申報歷史的起日不可截斷既有暖機資料。")
            filing_days = pd.DatetimeIndex(list(exchange_sessions("XNYS",anchor,hi)))
        if {"xbrl","form4","13f"}.intersection(selected):
            detail.update(disclosures(src, selected, filing_days, ids, len(filing_days)-len(window),linkage=linkage))
        if "xbrl" in selected:
            warnings.append("XBRL 發行人清單會受現有公司與其後退市紀錄影響，模型使用這些欄位時只作探索。")
    status = {}
    for key, (values, reason) in detail.items():
        any_ok = np.zeros(len(valid), dtype=bool)
        for name, arr in values.items():
            if name in data or not name.startswith("f_"):
                raise ValueError("延伸特徵命名重複。")
            arr = np.asarray(arr, dtype=float).reshape(len(valid))
            arr = np.where(valid & np.isfinite(arr), arr, np.nan)
            data[name] = arr
            any_ok |= np.isfinite(arr)
        rows = int(np.count_nonzero(any_ok & usable))
        code = "unavailable" if not rows else "partial" if rows < int(usable.sum()) or reason else "available"
        if not rows and not reason:
            reason = "沒有通過時點和完整性核對的有效資料。"
        if reason:
            warnings.append(f"{key} · {reason}")
        status[key] = dict(status=code, features=list(values), rows=rows, reason=reason)
    features = [n for n in data if n.startswith("f_")]
    counts = {}
    for name in features:
        x = data[name]
        x[~np.isfinite(x)] = np.nan
        counts[name] = int(np.count_nonzero(usable & np.isfinite(x)))
    stats = dict(
        version=src.version, tables=src.used, requested_symbols=len(ids),
        member_symbols=int(member.any(axis=0).sum()), member_rows=int(member.sum()),
        priced_member_rows=int(usable.sum()), missing_member_prices=int(member.sum() - usable.sum()),
        sessions=len(window), start=start, end=end, warmup_start=first.isoformat(),
        warmup_sessions=left, warmup_requested=warmup, features=features,
        feature_rows=counts, definitions=_definitions(features,catalog), extras=status, warnings=warnings,
        factor_catalog=catalog, linkage=linkage,
        price_basis="us_history.adjusted", signal_time="after_close",
    )
    index = pd.MultiIndex.from_product([window, ids], names=["day", "symbol"]).to_frame(index=False)
    frame = pd.DataFrame({"day": index.day, "symbol": index.symbol,
                          "member": member.reshape(-1), **data}, copy=False)
    return frame, stats
