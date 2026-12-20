"""Fixed transforms for a development replay. No IC-based search or performance-dependent feature lists."""
from __future__ import annotations

import hashlib

import numpy as np
import pandas as pd

from ..alpha_lab import protocol
from ..quant_science import algebra, daily
from . import factor_book as book, observations, zoo

SEC_KEYS = ("total_assets_yoy", "revenue_yoy", "net_income_yoy", "cfo_yoy", "cash_yoy", "total_liabilities_yoy",
            "13f_managers", "13f_shares", "13f_reported_usd", "13f_concentration", "13f_age_days")


def _blocks(names):
    # The native peer estimators are defined on small, fixed baskets. No grouping by future availability.
    ordered = sorted(names, key=lambda s: hashlib.sha256(("Winter:11:"+str(s)).encode()).hexdigest())
    n = max(1, (len(ordered)+13)//14)
    return [ordered[i::n] for i in range(n)]


def _apply_papers(records, histories):
    result = dict(histories)
    for r in records:
        if r["section"] == book.PAPER:
            formula = r["formula"]
            x = algebra.compute(formula, histories)
            result[r["key"]] = x.where(histories["ret"].notna())
    return result


def native(records, matrices, tracker, train_days, tick):
    mask = tracker.mask
    groups = _blocks(mask.columns)
    need = {r["key"] for r in records if r["section"] in (book.NATIVE, book.PAPER)}
    values = {k: np.full(mask.shape, np.nan) for k in need}
    details = []
    cut = mask.index[train_days-1].date().isoformat()
    checks = 0
    for i, group in enumerate(groups):
        tick()
        d = {k: matrices[k].loc[:, group].where(mask[group]) for k in (*daily.COLS, "rv", "amount", "roc4h")}
        histories, weights = daily.compute(d, cut, tick=tick)
        out = _apply_papers(records, histories)
        if set(out) != need or any(k > cut for k in [*weights["history"], *weights["fits"]["history"]]):
            raise ValueError("原生模型的輸出或校準時間與登記不一致。")
        if i == 0:
            # Re-run the exact frozen filters and formula expressions on a physically truncated panel.
            last = min(train_days + 31, len(mask)-1)
            before, _ = daily.compute({k: v.iloc[:last] for k, v in d.items()}, cut, locked=weights, tick=tick)
            prefix = _apply_papers(records, before)
            for k, v in out.items():
                if not np.allclose(prefix[k], v.iloc[:last], rtol=1e-7, atol=1e-9, equal_nan=True):
                    raise ValueError("原生模型未通過日期截斷測試。"+k)
                checks += 1
        loc = mask.columns.get_indexer(group)
        for k, frame in out.items():
            if not frame.index.equals(mask.index) or frame.columns.tolist() != group:
                raise ValueError("原生模型輸出錯位。")
            values[k][:, loc] = frame.to_numpy(dtype=float)
        fit = weights["fits"]
        details.append(dict(names=group, regression_dates=len(weights["history"]),
                            fit_dates=sorted(fit["history"]), trials=fit["trials"], evaluations=fit["evaluations"],
                            model_sha256=protocol.digest(weights), coefficients_as_of=cut))
    for k, v in sorted(values.items()):
        tick()
        tracker.add(k, pd.DataFrame(v, index=mask.index, columns=mask.columns))
    return dict(groups=details, prefix_checks=checks, freeze=cut,
                scheduled_trials=sum(r["trials"] + 2*r["regression_dates"] for r in details),
                notes="按代碼雜湊固定分組，每組不超過十四隻。只在初段內按日期校準，之後鎖定。")


def _context(states, mask):
    common = ["market_return", "trend20", "market_vol20", "stress_threshold"]
    data = {k: [] for k in [*common, "beta", "vol"]}
    for d in mask.index:
        state = states[d.date().isoformat()]
        for k in common:
            data[k].extend([state[k]] * len(mask.columns))
        for k in ("beta", "vol"):
            data[k].extend([state["stocks"].get(s, {}).get(k) for s in mask.columns])
    return {"f_context_"+k: np.asarray(v, dtype=float) for k, v in data.items()}


def build(src, panel, facts, states, cfg, pack, *, tick=lambda: None, notify=lambda x: None):
    days, names = observations.dimensions(panel)
    if not pd.MultiIndex.from_frame(facts[["day", "symbol"]]).equals(pd.MultiIndex.from_frame(panel[["day", "symbol"]])):
        raise ValueError("財報與行情錯位。")
    train = cfg["train_days"]
    records = book.load(pack)
    ok = (panel.member.eq(True) & panel.close.gt(0) & panel.volume.gt(0))
    mask = pd.DataFrame(ok.to_numpy(dtype=bool).reshape(len(days), len(names)), index=days, columns=names)
    tracker = book.Book(records, mask)
    notify("逐格核對五分鐘紀錄及舊策略的二十五個收市輸入。")
    d, quality = observations.build(src, panel, facts, records, enabled="5m" in cfg["extras"], tick=tick)
    for k in daily.COLS:
        d[k] = pd.DataFrame(panel[k].to_numpy(float).reshape(mask.shape), index=days, columns=names)
    for r in records:
        if r["section"] == book.BAR:
            tracker.add(r["key"], d[r["key"]])
    notify("校準原生模型，鎖定參數並對照截斷的交易日曆。")
    internal = native(records, d, tracker, train, tick)
    notify("隔離計算美股因子。每個截面只可讀當日或更早的資料。")
    external = zoo.apply(tracker, records, d, facts, train, tick,
                         lambda i, n: notify(f"美股因子快照 {i} / {n}。每次最多讀取當時 260 日。"))
    composite, rows = tracker.finish()
    direct = {("f_filing_"+k): facts["f_"+k].to_numpy(dtype=float, na_value=np.nan) for k in SEC_KEYS}
    direct.update(_context(states, mask))
    direct = pd.DataFrame({k: np.where(ok.to_numpy() & np.isfinite(v), v, np.nan) for k, v in direct.items()})
    extra = pd.concat([composite, direct], axis=1)
    if not extra.columns.is_unique or np.isinf(extra.to_numpy()).any() or not extra.index.equals(panel.reset_index(drop=True).index):
        raise ValueError("研究輸入出現非有限值或列錯位。")
    metadata = dict(intraday=quality, native=internal, external=external, columns=extra.columns.tolist(),
                    coverage={k: int(extra[k].notna().sum()) for k in extra},
                    sha256=hashlib.sha256(extra.to_numpy(dtype="<f8").tobytes()).hexdigest(),
                    catalog=book.BOOK_SHA, tables=dict(src.used), lookup_only=["symbol", "day", "sector", "report_end"])
    opening = {k: d[k] for k in ("bar_close", "window_open", "window_vwap", "window_twap")}
    return extra, rows, metadata, opening
