"""Development-only, single-clock cross-sectional signal diagnostics.

Choose the pool, order, capacity and groups before consulting outcomes. Overlapping
holding-period labels are descriptive observations, never compound portfolio returns.
"""
from __future__ import annotations

from collections import defaultdict
import math

import numpy as np


def mean(values):
    observed = [x for x in values if x is not None]
    return float(math.fsum(observed) / len(observed)) if observed else None


def monthly(rows, summarize):
    groups = defaultdict(list)
    for item in rows:
        groups[item["day"][:7]].append(item)
    return [dict(month=month, **summarize(group)) for month, group in groups.items()]


def _strict(values):
    return float(values.mean()) if len(values) and np.isfinite(values).all() else None


def _ranks(x):
    """Average ranks for ties. A monotone relabeling of dates cannot change this."""
    ix = np.argsort(x, kind="stable")
    ends = np.r_[0, np.flatnonzero(x[ix][1:] != x[ix][:-1]) + 1, len(x)]
    ranks = np.empty(len(x), dtype=float)
    ranks[ix] = np.repeat((ends[:-1] + ends[1:] + 1.) / 2., np.diff(ends))
    return ranks


def _correlation(x, y):
    if len(x) < 2 or x.min() == x.max() or y.min() == y.max():
        return None
    x, y = x - x.mean(), y - y.mean()
    scale = np.linalg.norm(x) * np.linalg.norm(y)
    if not math.isfinite(scale) or scale <= 0:
        return None
    return float(np.clip((x @ y) / scale, -1., 1.))


def _rank_ic(x, y):
    return _correlation(_ranks(x), _ranks(y)) if len(x) >= 2 else None


def order(ids, score, tie):
    """Negative scores are allowed in signal diagnostics. Only the book places orders."""
    ids = ids[np.isfinite(score[ids])]
    return ids[np.lexsort((tie[ids], -score[ids]))]


def _winner_credit(pool, picks, y, k):
    # Give a fractional hit at the realized cutoff, rather than using the
    # forecaster's tie-break to make a tied outcome look like a correct call.
    if k < 1 or len(pool) <= k or not np.isfinite(y[pool]).all() or len(picks) < k:
        return None
    actual = y[pool]
    threshold = np.partition(actual, -k)[-k]
    weight = (k - np.sum(actual > threshold)) / np.sum(actual == threshold)
    chosen = y[picks[:k]]
    return float(np.sum(chosen > threshold) + weight * np.sum(chosen == threshold))


def _buckets(ranked):
    """Five groups, best first, with exactly floor(n/5) in each tail."""
    if len(ranked) < 5:
        return []
    edge = len(ranked) // 5
    return [ranked[:edge], *np.array_split(ranked[edge:-edge], 3), ranked[-edge:]]


def observe(arm, day, pool, score, tie, net, gross, k, available, common, capacity,
            intents, filled, earned, check):
    """One OOS decision session. Position indices are local to this session."""
    # The following assignments use only decision-time information.
    ranked = order(pool, score, tie)
    top = ranked[:k]
    buckets = _buckets(ranked)
    possible = order(available, score, tie)
    buyable = possible[score[possible] > 0]
    jointly = order(common, score, tie)
    shared_top = jointly[:capacity]
    shared_scored = len(jointly) == len(common)
    shared_buy = jointly[score[jointly] > 0][:capacity]
    # No re-selection below this line. IC can use available pairs, with the
    # number and coverage explicitly reported. A missing pick spoils its mean.
    paired = ranked[np.isfinite(gross[ranked])]
    shared_pairs = jointly[np.isfinite(gross[jointly])]
    ic = _correlation(score[paired], gross[paired])
    ric = _rank_ic(score[paired], gross[paired])
    shared_ic = _rank_ic(score[shared_pairs], gross[shared_pairs])
    groups = [_strict(net[ids]) for ids in buckets]
    complete = bool(len(pool) and len(paired) == len(pool))
    spread = average = quintiles = None
    if complete and buckets:
        n = len(buckets[0])
        # Qlib breaks both extremes by its input order. Suppress this extra
        # group check when a boundary cuts a tie, while retaining tied Rank IC.
        if (score[ranked[n-1]] != score[ranked[n]]
                and score[ranked[-n]] != score[ranked[-n-1]]):
            spread = float(gross[buckets[0]].mean() - gross[buckets[-1]].mean())
            average = float(gross[ranked].mean())
            if all(score[left[-1]] > score[right[0]] for left, right in zip(buckets, buckets[1:])):
                quintiles = tuple(float(gross[ids].mean()) for ids in buckets)
    # The worker gets neither the ordering nor the local group assignments.
    original = np.sort(paired)
    check.add(arm, score[original], gross[original], ic, ric, spread, average, quintiles=quintiles)
    winners = _winner_credit(pool, top, net, k)
    return dict(day=day, candidates=len(pool), scored=len(ranked), pairs=len(paired),
                labels=int(np.isfinite(net[pool]).sum()), complete=complete, ic=ic, rank_ic=ric,
                mean_net=_strict(net[pool]), top_n=len(top), top_labels=int(np.isfinite(net[top]).sum()),
                top_net=_strict(net[top]), group_net=groups,
                clear_tails=spread is not None, clear_groups=quintiles is not None,
                spread=(groups[0] - groups[-1] if groups and None not in (groups[0], groups[-1]) else None),
                winners=k if winners is not None else 0, winners_hit=winners,
                available=len(available), buyable=len(buyable), buyable_net=_strict(net[buyable]),
                common_candidates=len(common), common_slots=capacity,
                common_pairs=len(shared_pairs), common_rank_ic=shared_ic,
                common_top_net=_strict(net[shared_top]) if shared_scored else None,
                common_orders=len(shared_buy), common_buy_net=_strict(net[shared_buy]) if shared_scored else None,
                intents=len(intents), intent_signal_net=_strict(net[intents]),
                fills=len(filled), fill_labels=int(np.isfinite(net[filled]).sum()),
                filled_signal_net=_strict(net[filled]), realized_net=earned)


def rollup(rows):
    totals = {k: int(sum(r[k] for r in rows)) for k in (
        "candidates", "scored", "pairs", "labels", "top_n", "top_labels", "winners", "history_excluded",
        "available", "buyable", "common_candidates", "common_slots", "common_pairs",
        "common_orders", "intents", "fills", "fill_labels")}
    averages = {k: mean(r[k] for r in rows) for k in (
        "ic", "rank_ic", "mean_net", "top_net", "spread", "buyable_net", "common_rank_ic",
        "common_top_net", "common_buy_net", "intent_signal_net", "filled_signal_net", "realized_net")}
    hits = math.fsum(r["winners_hit"] for r in rows if r["winners_hit"] is not None)
    ic = [r["rank_ic"] for r in rows if r["rank_ic"] is not None]
    return dict(**totals, **averages, days=len(rows), complete_days=sum(r["complete"] for r in rows),
                rank_days=len(ic), positive_rank_days=int(sum(v > 0 for v in ic)),
                common_days=sum(r["common_top_net"] is not None for r in rows),
                intent_days=sum(r["intents"] > 0 for r in rows),
                fill_days=sum(r["fills"] > 0 for r in rows),
                realized_days=sum(r["realized_net"] is not None for r in rows),
                spread_days=sum(r["spread"] is not None for r in rows),
                top_days=sum(r["top_net"] is not None for r in rows),
                winners_hit=hits, winner_recall=hits / totals["winners"] if totals["winners"] else None)


def _groups(rows):
    groups = []
    for i in range(5):
        sample = [r["group_net"][i] for r in rows if r["group_net"]]
        groups.append(dict(group=i + 1, days=len(sample), known=sum(x is not None for x in sample),
                           mean_net=mean(sample)))
    return groups


def summarize(rows):
    return dict(overall=rollup(rows), groups=_groups(rows), daily=rows,
                monthly=monthly(rows, lambda items: dict(**rollup(items), groups=_groups(items))))
