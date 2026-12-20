"""Explicit market hub source for the research lab. Refuse incomplete intraday sessions."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime
from zoneinfo import ZoneInfo

from .query import parse_date
from .store import catalog, changed_inputs, connect, json_text, sqlfile, table_path


def read_panel(root, symbols, interval, start, end, paired=False):
    lo, hi = parse_date(start), parse_date(end)
    if hi < lo or hi > date.today() or not isinstance(symbols, list) or not 1 <= len(symbols) <= 128:
        raise ValueError("Invalid research window")
    if any(not re.fullmatch(r"[A-Z]{1,6}(?:-[A-Z])?(?:~[0-9]{6})?|\d{4,5}\.HK", k) for k in symbols):
        raise ValueError("Unsupported lab ticker")
    if type(paired) != bool or paired and interval != "5m":
        raise ValueError("雙源覆核只適用於美股五分鐘線。")
    daily = interval in ("1d", "1wk", "1mo")
    if not daily and interval not in ("1m", "5m", "30m"):
        raise ValueError("中心提供 1、5、30 分鐘及日、週、月線。")
    hk = symbols[0].endswith(".HK")
    if any(t.endswith(".HK") != hk for t in symbols) or hk and not daily:
        raise ValueError("港股存檔只提供日、週、月線，請分開不同市場。")
    if ((hi - lo).days + 1) * len(symbols) > 450000:
        raise ValueError("縮短所選區間或股票池。")
    manifest = catalog(root)
    if paired and "bar_review" in changed_inputs(root, manifest):
        raise ValueError("五分鐘覆核後行情已有更新，請先重新核對來源。")
    used = {}

    def ref(name):
        item = manifest["tables"].get(name)
        if not item:
            raise ValueError("Missing lab dataset " + name)
        v = item["version"]
        if not re.fullmatch("[0-9a-f]{64}", v) or v != manifest["batches"].get(item["group"]):
            raise ValueError("Invalid dataset version")
        data = (root / "receipts" / (v + ".json")).read_bytes()
        if (
            hashlib.sha256(data).hexdigest() != v
            or dict(json.loads(data)["tables"][name], version=v) != item
        ):
            raise ValueError("Invalid data receipt")
        used[name] = v
        return "read_parquet(" + sqlfile(table_path(root, item)) + ")"

    tab = ("hk_daily" if hk else "us_history") if daily else "us_sip_" + interval
    bars = ref(tab)
    main = manifest["tables"][tab]
    wh = "b.symbol in (select unnest(?)) and b.day between ? and ? and b.available_on<=?"
    values = [symbols, lo, hi, hi]
    if daily:
        if hk:
            cols = "b.open*b.adj_close/b.close,b.high*b.adj_close/b.close,b.low*b.adj_close/b.close,b.adj_close"
            source = "'yahoo_hk'"
        else:
            cols = "b.aopen,b.ahigh,b.alow,b.aclose"
            source = "b.source"
        sql = f"""select b.symbol,b.day,NULL::bigint as ms,{cols},b.volume,{source}
                    from {bars} b where {wh} and b.valid and b.volume>0"""
    else:
        review = ref("us_30m_checks" if interval == "30m" else "us_intraday_checks")
        stamp = "b.end_ms-300000" if interval == "5m" else "b.start_ms"
        condition = "" if interval == "5m" else " and b.session='rth' and b.valid"
        joint = ""
        if paired:
            joint = f"join (select symbol,day from {ref('us_pair_checks')} where status='matched') q using(symbol,day)"
        sql = f"""select b.symbol,b.day,{stamp} as ms,b.open,b.high,b.low,b.close,b.volume,'alpaca_sip'
                from {bars} b join {review} a using(symbol,day) {joint}
                where {wh} {condition} and a.complete and not a.upstream_flag and abs(a.close_gap_bps)<=10"""
    with connect(root) as c:
        rows = c.execute(sql + " order by 1,2,3 limit 200001", values).fetchall()
    if len(rows) > 200000:
        raise ValueError("超過研究實驗室 200,000 根限制。")
    raw = {k: [] for k in symbols}
    providers = {k: set() for k in symbols}
    et = ZoneInfo("America/New_York")
    for sym, d, ms, op, high, low, close, volume, provider in rows:
        if not all(v and v > 0 for v in (op, high, low, close, volume)):
            raise ValueError("Invalid price, stopped")
        # Split factors can create sub-penny floating-point noise at the high or low.
        if min(op, close) < low - 1e-10 or max(op, close) > high + 1e-10:
            raise ValueError("OHLC mismatch")
        label = d.isoformat() if daily else datetime.fromtimestamp(ms / 1000, et).isoformat()
        raw[sym].append(
            dict(
                date=label,
                open=op,
                high=max(high, op, close),
                low=min(low, op, close),
                close=close,
                volume=volume,
            )
        )
        providers[sym].add(provider)
    sources = {}
    for sym, items in raw.items():
        if not items:
            raise ValueError(sym + " 缺乏通過覆核的完整行情，請核對日期、停牌或退市情況。")
        sources[sym] = dict(
            symbol=sym,
            provider="Winter · " + ", ".join(sorted(providers[sym])),
            sha256=hashlib.sha256(json_text(items).encode()).hexdigest(),
            table_sha256=main["sha256"],
            versions=used,
            captured_at=main["recorded_at"],
            basis="Adjusted OHLC, archive volume. Retrospective research only.",
            adjusted=True,
            paired_futu_sip=paired,
            execution_approved=False,
            point_in_time_verified=False,
        )
    return dict(raw=raw, sources=sources)
