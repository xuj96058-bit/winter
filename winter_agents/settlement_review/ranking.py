"""Post-hoc summaries of an already verified Phase 10 ranking attachment.

No market access, score reconstruction or re-ranking. The original daily signal
table is defined on the common formula-positive pool. Its four-arm opportunity
columns include F, so they cannot stand in for the A/C/D draws used here.
"""
from __future__ import annotations

from collections import Counter
from datetime import date
import math


_ARMS = ("A", "C", "D")
_PAIRS = (("C", "A"), ("D", "A"), ("D", "C"))
_TOL = 1e-12


def _check(ok, reason):
    if not ok:
        raise ValueError("排名附件核對失敗。" + reason)


def _finite(value):
    return type(value) in (int, float) and math.isfinite(value)


def _count(x):
    return type(x) is int and x >= 0


def _mean(values):
    values = list(values)
    return math.fsum(values) / len(values) if values else None


def _same(x, y):
    return x is y if x is None or y is None else (
        _finite(x) and _finite(y) and math.isclose(x, y, abs_tol=_TOL, rel_tol=_TOL))


def _indexed(rows, key, calendar):
    keys = [row[key] for row in rows]
    _check(keys == sorted(set(keys)) and set(keys) <= calendar, "日期重複、亂序或超出可評估範圍。")
    return dict(zip(keys, rows))


def _directions(deltas):
    wins = sum(d > _TOL for d in deltas)
    losses = sum(d < -_TOL for d in deltas)
    return dict(wins=wins, losses=losses, ties=len(deltas)-wins-losses)


def _basket(rows, group, k):
    weights = [k if group == "full" else r["slots"] for r in rows]
    total = sum(weights)
    values = {a:[r[group][a] for r in rows] for a in _ARMS}
    for a,b in _PAIRS:
        values[a+"_"+b] = [x-y for x,y in zip(values[a], values[b])]
    equal = {name:_mean(data) for name,data in values.items()}
    by_slot = {name:math.fsum(v*w for v,w in zip(data, weights))/total if total else None
               for name,data in values.items()}
    return dict(days=len(rows), dates=[r["day"] for r in rows], slots=total,
                day_weighted=equal, slot_weighted=by_slot, **_directions(values["D_C"]))


def _coverage(rows):
    slots = [r for r in rows if r["slots"]]
    usable = [r for r in slots if r["common"] is not None]
    both = [r for r in usable if r["full"] is not None]
    return dict(days=len(slots), dates=[r["day"] for r in slots], slots=sum(r["slots"] for r in slots),
                usable_days=len(usable), usable_slots=sum(r["slots"] for r in usable),
                matched_days=len(both), matched_slots=sum(r["slots"] for r in both))


def _pool(records, k):
    """The top K cannot be rescued by dropping incomplete unselected stocks."""
    first = records["A"]
    n = first["candidates"]
    _check(_count(n), "候選數無效。")
    complete = True
    for row in records.values():
        _check(row["candidates"] == n and row["labels"] == first["labels"]
               and _same(row["mean_net"], first["mean_net"]), "A、C、D 的公式池不同。")
        for field in ("scored","labels","pairs","top_n","top_labels"):
            _check(_count(row[field]) and row[field] <= n, "候選、標籤或入選數無效。")
        _check(row["pairs"] <= min(row["scored"],row["labels"])
               and row["pairs"] >= row["scored"] + row["labels"] - n
               and row["top_n"] == min(k,row["scored"])
               and row["top_labels"] <= min(row["top_n"],row["pairs"])
               and row["top_labels"] >= row["top_n"] - (row["scored"] - row["pairs"]),
               "入選股或可用配對數不一致。")
        for size, known, value in (("candidates","labels","mean_net"),("top_n","top_labels","top_net")):
            available = row[size] > 0 and row[size] == row[known]
            _check(_finite(row[value]) if available else row[value] is None,
                   "缺失回報或完整池的平均數與標籤數不符。")
        valid = n > 0 and row["pairs"] == n
        _check(row["complete"] is valid, "完整池註記與配對數不一致。")
        complete &= valid
    if not complete:
        return None, "incomplete_pool"
    if n < k:
        return None, "below_k"
    _check(all(row["top_labels"] == k and _finite(row["top_net"]) for row in records.values()),
           "完整池缺少固定名額報酬。")
    if n == k:
        _check(all(_same(r["top_net"], first["mean_net"]) for r in records.values()),
               "全體候選均入選時，各組回報應相同。")
    return {a:r["top_net"] for a,r in records.items()}, None


def _opportunity(draw, records, k):
    if draw is None:
        return 0, None
    n, labels = records["A"]["candidates"], records["A"]["labels"]
    slots, size = draw["slots"], draw["candidates"]
    _check(_count(slots) and _count(size) and 0 < slots <= min(size, k) and size <= n
           and _count(draw["missing_labels"]) and draw["missing_labels"] <= min(n-labels,size)
           and size-draw["missing_labels"] <= labels
           and type(draw["score_coverage"]) is bool, "共同名額與原池不符。")
    _check((min(r["scored"] for r in records.values()) >= size if draw["score_coverage"] else
            any(r["scored"] < n for r in records.values())), "共同名額的評分覆蓋與原池矛盾。")
    usable = draw["score_coverage"] and draw["missing_labels"] == 0
    _check(draw["used"] is usable, "共同籃子的完整性註記不符。")
    if not usable:
        return slots, None
    _check(all(_finite(draw[a]) for a in _ARMS), "共同籃子欠缺已選股票報酬。")
    if slots == size:
        _check(all(_same(draw[a],draw["equal"]) for a in _ARMS), "全數入選的共同籃子回報不符。")
    return slots, {a:draw[a] for a in _ARMS}


def _rank_days(rows):
    sample = [r for r in rows if r["rank_ic"] is not None]
    def col(name):
        return [r["rank_ic"][name] for r in sample]
    c, d, e = col("C"), col("D"), col("E_mean")
    delta = [x-y for x,y in zip(d,e)]
    return dict(days=len(sample), dates=[r["day"] for r in sample],
                C=_mean(c), D=_mean(d), E_mean=_mean(e), D_E=_mean(delta),
                D_C=_mean(x-y for x,y in zip(d,c)), **_directions(delta))


def _rank(rows, rank, models):
    result = _rank_days(rows)
    dist = rank["distribution"]
    seeds, values = models["seeds"], dist["values"]
    _check(tuple(seeds) == tuple(73001+977*i for i in range(64))
           and len(values) == dist["total"] == 64,
           "需要保留原有 64 組置換。")
    eligible = sum(r["candidates"] > 0 for r in rows)
    _check(result["days"] == rank["common_days"]
           and eligible <= rank["eligible_days"] <= eligible + 11
           and all(_count(x) for x in rank["excluded"].values())
           and result["days"] + sum(rank["excluded"].values()) == rank["eligible_days"]
           and _same(result["C"], rank["control"]) and _same(result["D"], dist["observed"]),
           "逐日排名與原來總表不符。")
    _check(all(x is None or (_finite(x) and abs(x) <= 1+_TOL) for x in values)
           and dist["n"] == sum(x is not None for x in values) == (64 if result["days"] else 0),
           "置換排名不完整或超出範圍。")
    if dist["n"] == 64:
        _check(_same(_mean(values),result["E_mean"]), "64 個平均排名與每日置換平均不符。")
    complete = bool(result["days"] and dist["complete"] and dist["n"] == 64
                    and not rank["missing_folds"]
                    and all(models["complete_by_arm"].get(name) is True
                            for name in ["C","D",*(f"E_{i}" for i in range(64))]))
    exceed = tail = None
    if complete:
        # Use the original full-precision aggregate when deciding an exact tie.
        exceed = sum(x >= dist["observed"] for x in values)
        tail = (exceed+1)/65
        _check(exceed == dist["not_lower"] and _same(tail,dist["right_tail"]),
               "置換尾率與登記結果不符。")
    return dict(**result, E=list(values), seeds=list(seeds), complete=complete, not_lower=exceed,
                right_tail=tail, missing_folds=list(rank["missing_folds"]),
                eligible_days=rank["eligible_days"], excluded=dict(rank["excluded"]))


def _daily(payload, days, k, stride):
    signal = payload["signal"]["signals"]
    series = {a:signal[a]["daily"] for a in _ARMS}
    dates = days[:-stride]
    _check(all([r["day"] for r in series[a]] == dates for a in _ARMS), "原池訊號日曆不完整。")
    calendar = set(dates)
    draws = _indexed(payload["draws"]["daily"], "signal", calendar)
    ranks = _indexed(payload["rank"]["daily"], "day", calendar)
    result = []
    for i,day in enumerate(dates):
        raw = {a:series[a][i] for a in _ARMS}
        _check(all(r["entry_day"] == days[i+1] and r["scheduled_exit_day"] == days[i+stride]
                   for r in raw.values()), "訊號入場或到期日期不同。")
        n = raw["A"]["candidates"]
        full, reason = _pool(raw, k)
        draw = draws.get(day)
        slots, common = _opportunity(draw, raw, k)
        ranked = ranks.get(day)
        ic = None
        if ranked is not None:
            _check(n == ranked["pool"] and n >= 3 and reason != "incomplete_pool" and
                   all(_finite(ranked[a]) and abs(ranked[a]) <= 1+_TOL for a in ("C","D","placebo_mean")),
                   "共同排名缺少完整公式池或成對排名。")
            ic = dict(C=ranked["C"], D=ranked["D"], E_mean=ranked["placebo_mean"])
        result.append(dict(day=day, entry_day=days[i+1], exit_day=days[i+stride], offset=i % stride,
                           candidates=n, full=full, exclusion=reason, slots=slots, common=common,
                           common_candidates=draw["candidates"] if draw else 0, rank_ic=ic))
    return result


def summary(payload, cfg, days, first_failure=None):
    """Use signal dates for the failure split. Return null for unavailable estimates."""
    try:
        k, h, fee = cfg["top_k"], cfg["horizon"], cfg["cost_bps"]
        stride = h + 1
        scope, models, draws = payload["signal"]["scope"], payload["models"], payload["draws"]
        _check(type(h) is int and h == 10 and _count(k) and k > 0 and _finite(fee)
               and len(days) >= stride and list(days) == sorted(set(days))
               and all(date.fromisoformat(d).isoformat() == d for d in days)
               and (first_failure is None or first_failure in days), "評估日期、名額或持有期無效。")
        _check(scope["dates"] == len(days) and scope["signal_days"] == len(days)-stride
               and scope["horizon"] == h and scope["cost_bps"] == fee and scope["top_k"] == k
               and scope["witness_included"] is False, "附件樣本、日期或成本與登記不同。")
        daily = _daily(payload, days, k, stride)
        full = [r for r in daily if r["full"] is not None]
        usable = [r for r in daily if r["common"] is not None]
        paired = [r for r in usable if r["full"] is not None]
        coverage = _coverage(daily)
        _check(coverage["days"] == draws["dates"] and coverage["slots"] == draws["slots"]
               and coverage["usable_days"] == draws["usable_dates"]
               and coverage["usable_slots"] == draws["usable_slots"]
               and all(_same(draws["means"][a], _mean(r["common"][a] for r in usable)) for a in _ARMS),
               "共同名額、完整日數或報酬與原表不符。")
        coverage.update(exclusions=dict(Counter(r["exclusion"] for r in daily if r["exclusion"])),
                        before_failure=None, on_or_after_failure=None, exit_before_failure=None)
        if first_failure:
            coverage.update(before_failure=_coverage([r for r in daily if r["day"] < first_failure]),
                            on_or_after_failure=_coverage([r for r in daily if r["day"] >= first_failure]),
                            exit_before_failure=_coverage([r for r in daily if r["exit_day"] < first_failure]))
        # Slice the original calendar before discarding incomplete dates. The
        # eleven paths overlap one another, never observations within a path.
        offsets = []
        for i in range(stride):
            block = daily[i::stride]
            observed = [r for r in block if r["full"] is not None]
            offsets.append(dict(offset=i, start=days[i] if block else None, scheduled=len(block),
                                rank_ic=_rank_days(block), **_basket(observed,"full",k)))
        return dict(schema=1, post_hoc=True, promotion_allowed=False, execution_authorized=False,
                    model=models["model"], first_failure=first_failure, calendar_days=len(days),
                    signal_days=len(daily), top_k=k, horizon=h, cost_bps=fee, coverage=coverage,
                    full_pool=_basket(full,"full",k), matched_full=_basket(paired,"full",k),
                    matched_slots=_basket(paired,"common",k), all_usable_slots=_basket(usable,"common",k),
                    offsets=offsets, rank_ic=_rank(daily,payload["rank"],models), daily=daily,
                    notes=[
                        "使用原附件的公式正分池與固定來回成本。單次事件回報以小數列示。入選只按排序，不限預測正負。",
                        "原程式令 A、C、D 使用同一公式池。附件保存每日彙總，能核對人數、標籤及均值，無法逐一還原當日股票名單。",
                        "共同名額取 A、C、D 當日同時可買的股票。日等權按日期平均，名額加權按入選檔數平均。",
                        "首次缺口以訊號日切分。另列預定退出也早於缺口的機會。日期區間按完整交易日曆排列。",
                        "各起點內的持有期不重疊，不同起點彼此重疊。報酬勝負按 D 減 C，排名勝負按 D 減每日 64 組平均，絕對差不逾 1e-12 計為同分。",
                        "附件只提供每個 E 的全期平均排名及每日跨 E 平均。分起點不另算置換尾率。這些結果不能代替完整帳戶績效或獨立驗證。"])
    except (KeyError, TypeError, IndexError, AttributeError, OverflowError) as exc:
        raise ValueError("缺少必要的排名附件欄位或欄位類型錯誤。") from exc
