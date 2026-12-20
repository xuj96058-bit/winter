"""Phase 10 development-only daily signal and exposure audit. Never submit orders."""
from __future__ import annotations

import math

import numpy as np

from .. import events
from ..protocol import SEED, digest
from . import ten_attr_books as accounting
from . import ten_attr_signal as signal
from .ten_qlib import Crosscheck


ARMS = ("A", "B", "C", "D", "F")
SCREENED = ("A", "C", "D", "F")
PAIRS = (("D", "C"), ("C", "B"), ("D", "A"), ("F", "C"), ("D", "F"))


def _inputs(frame, panel, scores, witness, cfg):
    days, names = events._validate(panel)
    n, width = len(days), len(names)
    first, horizon = cfg["train_days"], cfg["horizon"]
    if (cfg["mode"] != "daily" or cfg.get("policy", "standard") != "standard"
            or not 0 <= first < n or not 1 <= horizon < n or len(panel) != len(frame)
            or len(scores) != len(frame) or not scores.index.equals(frame.index)
            or not np.array_equal(frame.day.to_numpy(), panel.day.to_numpy())
            or not np.array_equal(frame.symbol.to_numpy(), panel.symbol.to_numpy())):
        raise ValueError("選股歸因只接受同一日曆的日線及標準下單規則。")
    steps = np.arange(n)[:, None] * events.CLOCK
    shape = (n, width)
    folds = scores.fold.to_numpy().reshape(shape)
    expected = np.zeros((n, 1), dtype=int)
    for number, block in enumerate(np.array_split(np.arange(first, n), cfg["folds"]), 1):
        expected[block] = number
    if (not (folds == expected).all()
            or not (frame.clock.to_numpy().reshape(shape) == steps + 80).all()
            or not (frame.entry_step.to_numpy().reshape(shape) == steps + events.CLOCK).all()
            or not (frame.exit_step.to_numpy().reshape(shape) == steps + (horizon + 1) * events.CLOCK).all()):
        raise ValueError("訊號、分段、預定開盤或持有期不一致。")
    current = (frame.eligible.to_numpy(bool).reshape(shape) & (folds > 0)
               & ~np.isin(names, list(witness))[None, :])
    # The administrative horizon is fixed before looking at any quote.
    active = current & (steps < (n - horizon - 1) * events.CLOCK)
    passed = active & (frame.formula.to_numpy(float).reshape(shape) > 0)
    forecasts = {a: scores[a].to_numpy(float).reshape(shape) for a in ARMS}
    if not np.array_equal(forecasts["B"][passed], forecasts["C"][passed], equal_nan=True):
        raise ValueError("C 未完整沿用 B 在公式池的同日原始評分。")
    opening = panel.open.to_numpy(float).reshape(shape)
    enter = frame.entry.to_numpy(float).reshape(shape)
    end = frame.exit.to_numpy(float).reshape(shape)
    target = frame.target.to_numpy(float).reshape(shape)
    net = np.where(active & np.isfinite(target), target, np.nan)
    valid = np.isfinite(net)
    if (not np.isfinite(enter[valid]).all() or not np.isfinite(end[valid]).all()
            or (enter[valid] <= 0).any() or (end[valid] <= 0).any()
            or not np.allclose(events.net(enter[valid], end[valid], cfg["cost_bps"]),
                               net[valid], rtol=1e-9, atol=1e-11)):
        raise ValueError("可核對的持有期標籤、交易價格或成本不一致。")
    d, j = np.nonzero(valid)
    if (not np.array_equal(frame.label_end.to_numpy().reshape(shape)[valid], days.to_numpy()[d + 1 + horizon])
            or not np.allclose(enter[valid], opening[d + 1, j], rtol=1e-9, atol=1e-10)
            or not np.allclose(end[valid], opening[d + 1 + horizon, j], rtol=1e-9, atol=1e-10)):
        raise ValueError("訊號結果的到期日或開盤價沒有對應預定交易日。")
    gross = np.full(shape, np.nan)
    gross[valid] = end[valid] / enter[valid] - 1.
    return (list(days.strftime("%Y-%m-%d")), names, active, passed, forecasts, opening,
            net, gross, int((current & ~active).sum()))


def _slot(book, clock, offset, pool, allowed, history, k, codes, day):
    raw = book["slots"].get(clock)
    empty = np.empty(0, dtype=np.int64)
    if raw is None:
        if len(pool):
            raise ValueError("合資格的訊號日缺少交易前帳戶快照。")
        return empty, empty, empty, 0

    def ids(field):
        source = np.asarray(raw[field])
        if source.ndim != 1 or (len(source) and source.dtype.kind not in ("i", "u")):
            raise ValueError("交易前快照的事件序號須為一維整數。")
        values = source.astype(np.int64, copy=False) - offset
        if len(np.unique(values)) != len(values) or not np.isin(values, pool).all():
            raise ValueError("事前名額含重複、跨日或保留組事件。")
        return values

    if (not np.array_equal(np.sort(ids("eligible")), pool)
            or not np.array_equal(np.sort(ids("history_excluded")), history)):
        raise ValueError("不同版本不能有不同的歷史資料合資格標準。")
    cash, free = raw["cash"], raw["free"]
    mark = book["daily"][day]
    occupied = set(raw["occupied"])
    blocked = occupied.union(raw["blocked"])
    if (not math.isfinite(cash) or type(free) is not int or not 0 <= free <= k or cash < -1e-10
            or not math.isclose(cash, mark["cash"], abs_tol=1e-10, rel_tol=1e-10)
            or len(occupied) != mark["positions"] or free + len(occupied) != k
            or blocked.difference(codes)):
        raise ValueError("交易前可用資金或倉位異常。")
    available, intents, filled, missing = map(ids, ("available", "intents", "filled", "missing"))
    excluded = np.r_[history, np.asarray([codes[k] for k in blocked], dtype=np.int64)]
    if not np.array_equal(np.sort(available), pool[~np.isin(pool, excluded)]):
        raise ValueError("可買清單與歷史門檻、持倉或冷卻期不符。")
    available = np.intersect1d(available, allowed, assume_unique=True) if free and cash > 1e-10 else empty
    if (len(intents) > free or not np.isin(intents, available).all()
            or not np.array_equal(np.sort(intents), np.sort(np.r_[filled, missing]))):
        raise ValueError("成交不符訊號當時可用名額。")
    return available, intents, filled, free


def _ledger(books, frame, opening):
    symbols = frame.symbol.to_numpy()
    clock = frame.clock.to_numpy()
    output = {}
    width = opening.shape[1]
    for arm in ARMS:
        lookup = {}
        capital = books[arm]["capital"]
        for trade in books[arm]["ledger"]:
            i = trade["event"]
            if (not 0 <= i < len(frame) or i in lookup or trade["clock"] != clock[i]
                    or trade["symbol"] != symbols[i] or trade["start"] != clock[i] + 20):
                raise ValueError("實際成交重複或未對應原始事件。")
            # An accounting identity alone cannot detect a coherent but stale
            # entry or a partial sale assigned to the wrong auction.
            accounting._equal(trade["entry"], opening[i // width + 1, i % width])
            accounting._equal(trade["paid_before_cost"], trade["units"] * trade["entry"] / capital)
            for sale in trade["exits"]:
                day, remainder = divmod(sale["step"], events.CLOCK)
                if remainder or not 0 <= day < len(opening):
                    raise ValueError("分批成交不在有效的交易日開盤。")
                accounting._equal(sale["price"], opening[day, i % width])
                accounting._equal(sale["proceeds"] + sale["cost"], sale["price"] * sale["units"] / capital)
            lookup[i] = trade
        output[arm] = lookup
    return output


def _paired_signal(left, right, same_pool):
    """Per-date differences on identical, fully labeled common opportunities."""
    out = {}
    for field in ("rank_ic", "common_rank_ic", "common_top_net", "common_buy_net"):
        values = []
        for a, b in zip(left, right):
            if not same_pool or a[field] is None or b[field] is None:
                continue
            if field == "rank_ic" and (not a["complete"] or not b["complete"]):
                continue
            if field != "rank_ic" and not (
                    a["common_pairs"] == b["common_pairs"] == a["common_candidates"] == b["common_candidates"]):
                continue
            values.append(a[field] - b[field])
        out[field + "_days"] = len(values)
        out[field + "_delta"] = signal.mean(values)
    return out


def summarize(frame, panel, scores, witness, cfg, plan, books, *, tick=lambda: None):
    """Build daily statistics without mutating the forecast, event or execution tables."""
    if (plan["primary"], plan["control"]) != ("D", "C"):
        raise ValueError("選股歸因的指定主要對照不一致。")
    days, names, active, passed, forecasts, opening, net, gross, boundary = _inputs(
        frame, panel, scores, witness, cfg)
    first, horizon, k = cfg["train_days"], cfg["horizon"], cfg["top_k"]
    series = {key: [] for key in ARMS}
    traded = _ledger(books, frame, opening)
    check = Crosscheck(ARMS, tick)
    width = len(names)
    codes = {name: j for j, name in enumerate(names)}
    folds = scores.fold.to_numpy()[::width]
    liquid = active.copy()
    hashes = np.array([int(digest([SEED, str(name)])[:8], 16) for name in names], dtype=np.uint64)
    for d in range(first, len(days) - horizon - 1):
        if d % 24 == 0:
            tick()
        clock, offset = d * events.CLOCK + 80, d * width
        tie = (hashes ^ np.uint64(clock * 2654435761)) % 4294967291
        all_names, filtered = np.flatnonzero(active[d]), np.flatnonzero(passed[d])
        broad = books["B"]["slots"].get(clock, {})
        history = np.sort(np.asarray(broad.get("history_excluded", ()), dtype=np.int64) - offset)
        if not np.isin(history, all_names).all():
            raise ValueError("歷史資料門檻與已選日期不一致。")
        liquid[d, history] = False
        slots = {a: _slot(books[a], clock, offset, all_names, all_names if a == "B" else filtered,
                          history, k, codes, d - first) for a in ARMS}
        joint = filtered
        for a in SCREENED:
            joint = np.intersect1d(joint, slots[a][0], assume_unique=True)
        capacity = min(len(joint), *(slots[a][3] for a in SCREENED))
        for a in ARMS:
            pool = all_names if a == "B" else filtered
            available, intents, filled, free = slots[a]
            score = forecasts[a][d]
            ranked = signal.order(available, score, tie)
            if not np.array_equal(intents, ranked[score[ranked] > 0][:free]):
                raise ValueError("成交候選次序或訊號當時的現金、持倉與下單帳本不符。")
            executions = [traded[a].pop(int(i + offset), None) for i in filled]
            if any(item is None for item in executions):
                raise ValueError("缺少已成交事件的明細。")
            realized = None
            if executions and books[a]["matched"]:
                realized = math.fsum(t["profit"] for t in executions) / math.fsum(t["paid"] for t in executions)
            row = signal.observe(a, days[d], pool, score, tie, net[d], gross[d], k, available,
                                 joint if a != "B" else joint[:0], capacity if a != "B" else 0,
                                 intents, filled, realized, check)
            row.update(history_excluded=int(np.isin(pool, history).sum()), free=free,
                       fold=int(folds[d]), signal_step=clock, entry_day=days[d + 1],
                       scheduled_exit_day=days[d + horizon + 1])
            series[a].append(row)
    if any(traded.values()):
        raise ValueError("存在未在樣本外訊號時點登記的成交。")
    tick()
    qlib = check.finish()
    market = accounting.Market(opening, liquid, liquid & passed, gross, horizon)
    attribution = {a: accounting.summarize(a, books[a], market, days, first) for a in ARMS}
    paired = {f"{a}_{b}": dict(**accounting.paired(attribution[a], attribution[b]),
                              **_paired_signal(series[a], series[b], "B" not in (a, b))) for a, b in PAIRS}
    market_days = sum(b is not None for b, _ in market.schedule)
    diagnostics = dict(rank_ic=len(ARMS), groups=len(ARMS), top_k=len(ARMS), winners=len(ARMS),
                       availability=len(ARMS), paired=len(PAIRS))
    scope = dict(horizon=horizon, cost_bps=cfg["cost_bps"], top_k=k, screened=list(SCREENED),
                 dates=len(days) - first, signal_days=len(series["D"]), outside_horizon=boundary,
                 market_mean=market.average, market_days=market_days,
                 incomplete_market_days=int(liquid.any(axis=1).sum()) - market_days,
                 history_excluded=int((active & ~liquid).sum()), witness_included=False,
                 signal="按樣本外收市訊號日等權平均。B 看全池，A、C、D、F 只看公式正分。標籤按固定費計算，持有期可重疊，不複利。",
                 groups="第 1 組分數最高，第 5 組最低，兩端各取五分之一向下取整。缺標籤不補位。Rank IC 用有結果的同日分數配對。",
                 winners="實現收益前 K 名的捕捉率只看標籤齊備且人數多於 K 的日子，邊界同分按比例計算。",
                 common="補充比較取 A/C/D/F 四組都可買、非持倉且不在冷卻的交集。任一組無可用現金則不配對。名額取各組剩餘名額與交集人數的最小值。",
                 orders="共同排名按可用名額取最高分，含負分。可下單限正分。實際成交按各帳本剩餘現金及名額計算，成交淨回報按投入金額加權。",
                 reference="同一訊號日已具成交歷史的合資格全池等權開至開毛收益，只作市場代理。缺任一成分的價格就另列無法歸因毛利。",
                 timing="擇時基準為所有成分價格齊備的訊號日平均，包含沒有下單的日子。缺價日數另列。實際延長持有按每筆分批賣出重算原籃子。",
                 identity="市場平均乘已核實投入本金，加擇時、延遲持有、選股和無法歸因毛利，扣實際模擬成本等於淨利。選股再拆公式篩選和池內選擇。",
                 units="損益按訊號日歸屬，以初始本金為 1。現金及持股按當日收市權益計，日曆月淨值回報另由每日權益複利。")
    return dict(scope=scope, signals={a: signal.summarize(series[a]) for a in ARMS},
                qlib=qlib, attribution=attribution, paired=paired,
                trials=sum(diagnostics.values()), trial_detail=diagnostics, promotion_allowed=False)
