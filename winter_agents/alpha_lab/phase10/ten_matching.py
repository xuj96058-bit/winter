"""Audited training controls for the daily Phase 10 experiment."""
from __future__ import annotations

from dataclasses import replace
from hashlib import sha256
from types import SimpleNamespace

import numpy as np

from .. import alpha_models as ml
from .. import validation


def index_hash(ids):
    return sha256(np.ascontiguousarray(ids, dtype="<i8").tobytes()).hexdigest()


def market_conflicts(frame, cal, ids, keys):
    """Common inputs may be absent, but cannot identify individual ordinary names."""
    ordinary = ids[~cal.witness[ids]]
    ordered = ordinary[np.argsort(cal.session[ordinary], kind="stable")]
    days = cal.session[ordered]
    same = days[1:] == days[:-1]
    bad = np.zeros(len(same), dtype=bool)
    for key in keys:
        values = validation.numbers(frame[key].iloc[ordered])
        a, b = values[:-1], values[1:]
        bad |= (a != b) & ~(np.isnan(a) & np.isnan(b))
    return np.unique(days[1:][same & bad])


def permutation(days, seed, *, within_day):
    """Return positions in the screened design, preserving canonical row order."""
    rng = np.random.default_rng(seed)
    order = np.arange(len(days))
    if within_day:
        # Calendar.split orders by trading day then symbol. Sampling and missing
        # row removal must retain this order. Singleton days stay in the design.
        if np.any(days[1:] < days[:-1]):
            raise ValueError("置換樣本沒有按決策日排序。")
        start = 0
        for stop in np.r_[np.flatnonzero(days[1:] != days[:-1]) + 1, len(days)]:
            rng.shuffle(order[start:stop])
            start = stop
    else:
        rng.shuffle(order)
    return order


def shuffled(cal, ids, seed, *, within_day):
    """Permute only D's actual training labels. Verify a bijection before fitting."""
    days, y = cal.session[ids], cal.y[ids]
    if (not np.isfinite(y).all() or not (cal.formula[ids] > 0).all()
            or cal.witness[ids].any() or not cal.eligible[ids].all()):
        raise ValueError("置換包含未通過公式、未實現或不合資格的事件。")
    order = permutation(days, seed, within_day=within_day)
    if (order.shape != days.shape or not np.issubdtype(order.dtype, np.integer)
            or np.any(order < 0) or np.any(order >= len(ids))
            or not np.all(np.bincount(order, minlength=len(ids)) == 1)):
        raise ValueError("置換未能一對一保留訓練樣本。")
    crossing = int(np.count_nonzero(days[order] != days))
    if within_day and crossing:
        raise ValueError("同日安慰劑錯誤地交換了不同日期的標籤。")
    # The bijection and identical day vector above imply identical label
    # multisets on every day, including label ties. Moved rows alone are not
    # evidence that a label actually changed.
    target = y[order]
    changed = target != y
    counts = np.bincount(days)
    info = dict(kind="within_day" if within_day else "global", seed=seed,
                rows=len(ids), days=int(np.count_nonzero(counts)),
                singleton_days=int(np.count_nonzero(counts == 1)),
                moved_rows=int(np.count_nonzero(order != np.arange(len(order)))),
                changed_rows=int(changed.sum()), changed_days=int(np.count_nonzero(np.bincount(days[changed]))),
                cross_day_rows=crossing, same_day=not crossing, bijective=True,
                row_sha256=index_hash(ids), source_row_sha256=index_hash(ids[order]),
                target_sha256=sha256(ml._bytes(target)).hexdigest())
    return target, info


def filtered_design(cal, broad, available):
    """F keeps B's statistics, selected columns and any training sample cap."""
    take = cal.formula[broad.ids] > 0
    ids = broad.ids[take]
    ml._enough(cal, ids)
    return replace(broad, x=np.ascontiguousarray(broad.x[take]), ids=ids, history_rows=available)


def matched_fit(model, data, y, native, fit_seed, broad_fit):
    """Train F with B's native tree parameters and its own filtered outcomes.

    Phase 9 adapts the leaf minimum to sample size. Intercept this one native
    training argument so both arms use B's value. XGBoost's starting prediction
    must still be the mean of the filtered labels, never the unfiltered mean.
    """
    lib = native[model]
    leaf = "min_child_weight" if model == "xgboost" else "min_data_in_leaf"
    fixed = broad_fit["params"][leaf]
    logged = {}

    def train(params, *args, **kwargs):
        logged["natural_leaf_minimum"] = params[leaf]
        params[leaf] = fixed
        return lib.train(params, *args, **kwargs)

    constructor = {"DMatrix": lib.DMatrix} if model == "xgboost" else {"Dataset": lib.Dataset}
    fitted = ml.fit(model, data, y, {model: SimpleNamespace(train=train, **constructor)}, fit_seed)
    expected = dict(broad_fit["params"])
    if model == "xgboost":
        expected["base_score"] = float(y.mean())
    if fitted.details["params"] != expected or fitted.details["rounds"] != broad_fit["rounds"]:
        raise ValueError("配對模型與全樣本模型的樹參數不一致。")
    fitted.details.update(**logged, fixed_leaf_minimum=fixed, preprocessing_from="B",
                          matched_parameters=True, training_labels="filtered")
    return fitted
