"""Training-only transforms, fixed CPU estimators and explanatory probes.

No test labels, automatic hyperparameter search, external programs or deserialized
models enter a fit. All native model objects live only in the research worker.
"""
from __future__ import annotations

from dataclasses import dataclass
from hashlib import sha256
from itertools import combinations
import json

import numpy as np

from ..quant_science import estimators
from .validation import numbers


MAX_SAMPLES = 250_000
ROUNDS = 48
MIN_ROWS, MIN_DAYS = 60, 20
POLICY = dict(missing="train_median", min_coverage=.20, min_present=24,
              quantiles=[.005, .995], max_corr=.995, max_samples=MAX_SAMPLES,
              train_only=True, min_rows=MIN_ROWS, min_days=MIN_DAYS)


class Insufficient(ValueError):
    """A documented data limitation. Programming/dependency failures propagate."""


def _bytes(a):
    return np.ascontiguousarray(a, dtype="<f8").tobytes()


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False).encode()


def backends(models):
    packages = {}
    if "lightgbm" in models or "xgboost" in models:
        try:
            from . import dependencies
            dependencies.enable()
            if "lightgbm" in models:
                import lightgbm
                packages["lightgbm"] = lightgbm
            if "xgboost" in models:
                import xgboost
                packages["xgboost"] = xgboost
        except (ImportError, OSError) as exc:
            raise ValueError("指定的本機提升樹套件無法載入，請檢查研究執行環境。") from exc
    return packages


def _enough(cal, ids):
    if len(ids) < MIN_ROWS or np.unique(cal.session[ids]).size < MIN_DAYS:
        raise Insufficient("已實現的訓練標籤或交易日不足。")
    if np.unique(cal.symbol[ids]).size < 2:
        raise Insufficient("跨股票訓練至少需要兩隻股票。")
    y = cal.y[ids]
    if np.ptp(y) <= 1e-12:
        raise Insufficient("訓練標籤沒有可辨識的變化。")


@dataclass
class Design:
    columns: list
    excluded: dict
    limits: dict
    x: np.ndarray
    ids: np.ndarray
    history_rows: int

    def apply(self, frame, ids):
        """No choice about a test observation depends on any other test observation."""
        x = np.empty((len(ids), len(self.columns)), dtype=float)
        seen = np.zeros(len(ids), dtype=bool)
        for j, column in enumerate(self.columns):
            z = numbers(frame[column].iloc[ids])
            lo, fill, hi = self.limits[column]
            present = np.isfinite(z)
            seen |= present
            x[:, j] = np.where(present, np.clip(z, lo, hi), fill)
        # Median filling individual missing cells is allowed. Entirely blank rows abstain.
        return ids[seen], np.ascontiguousarray(x[seen])

    def report(self):
        h = sha256(_json([self.columns, self.limits]))
        h.update(_bytes(self.ids))
        h.update(_bytes(self.x))
        return dict(features=self.columns, excluded=self.excluded, bounds=self.limits,
                    available_rows=self.history_rows, fit_rows=len(self.ids), design_sha256=h.hexdigest())


def design(frame, cal, train, keys, seed):
    """One independent screen per training population, including the hard filter."""
    _enough(cal, train)
    ids = train
    if len(ids) > MAX_SAMPLES:
        # Fixed-size uniform sampling only inside the purged, mature history.
        rng = np.random.default_rng(seed)
        ids = train[np.sort(rng.choice(len(train), MAX_SAMPLES, replace=False))]
    n = len(ids)
    exclusions, limits, names, cols = {}, {}, [], []
    for k in keys:
        values = numbers(frame[k].iloc[ids])
        valid = np.isfinite(values)
        if valid.sum() < max(n * POLICY["min_coverage"], POLICY["min_present"]):
            exclusions[k] = "sparse"
            continue
        lo, middle, hi = np.quantile(values[valid], [.005, .50, .995])
        if hi - lo <= 1e-12 or max(abs(lo), abs(hi)) > 1e30:
            exclusions[k] = "constant_or_extreme"
            continue
        names.append(k)
        limits[k] = [float(lo), float(middle), float(hi)]
        cols.append(np.where(valid, np.clip(values, lo, hi), middle))
    if not names:
        raise Insufficient("未找到合格的歷史特徵。")
    x = np.column_stack(cols)
    del cols
    take = []
    if len(names) > 1:
        corr = np.abs(np.corrcoef(x, rowvar=False))
        for j, key in enumerate(names):
            other = next((i for i in take if corr[i, j] >= POLICY["max_corr"]), None)
            if other is None:
                take.append(j)
            else:
                exclusions[key] = "redundant:" + names[other]
                del limits[key]
    else:
        take = [0]
    names = [names[j] for j in take]
    seen = np.zeros(len(ids), dtype=bool)
    for name in names:
        seen |= frame[name].iloc[ids].notna().to_numpy()
    if len(take) != x.shape[1] or not seen.all():
        x = x[np.ix_(seen, take)]
        ids = ids[seen]
        _enough(cal, ids)
    return Design(names, exclusions, limits, x, ids, len(train))


@dataclass
class Fit:
    predict: object
    details: dict
    gain: dict

    def score(self, x):
        p = np.asarray(self.predict(x), dtype=float)
        if p.shape != (len(x),) or not np.isfinite(p).all():
            raise ValueError("研究模型回傳無效分數。")
        return p


def _xgb_gain(booster, columns):
    """Map summed split gains back to the screened, ordered design.

    XGBoost omits unused features. Its positional f0, f1, ... names refer to
    the matrix *after* screening, even when only a few columns get splits.
    """
    labels = booster.feature_names
    if labels is not None and list(labels) != list(columns):
        raise ValueError("XGBoost 欄位次序與訓練矩陣不符。")
    lookup = {f"f{i}": k for i, k in enumerate(columns)}
    gains = {}
    for name, value in booster.get_score(importance_type="total_gain").items():
        key = lookup.get(name, name)
        if key not in columns or key in gains or not np.isfinite(value) or value < 0:
            raise ValueError("XGBoost 的分裂增益或欄位識別無效。")
        gains[key] = float(value)
    return {k: gains.get(k, 0.) for k in columns}


def fit(kind, data, y, packages, seed):
    x = data.x
    details = dict(backend=kind, rows=len(x), target_sha256=sha256(_bytes(y)).hexdigest())
    if kind in ("ridge", "elastic"):
        model = estimators._fit(x, y, kind)
        beta, center, scale = (np.asarray(model[key]) for key in ("coef", "center", "scale"))
        if not all(np.isfinite(a).all() for a in (beta, center, scale)) or (scale <= 0).any():
            raise ValueError("線性模型參數不穩定。")
        details.update(model=model, model_sha256=sha256(_json(model)).hexdigest())
        return Fit(lambda z: (z - center) / scale @ beta + model["intercept"], details, {})
    leaf = int(np.clip(len(x) // 100, 12, 200))
    package = packages[kind]
    if kind == "lightgbm":
        params = dict(objective="regression", metric="None", verbosity=-1, num_threads=1,
                      max_depth=3, num_leaves=7, min_data_in_leaf=leaf, max_bin=63,
                      learning_rate=.06, lambda_l2=2., seed=seed,
                      deterministic=True, force_col_wise=True)
        train = package.Dataset(x, label=y, feature_name=data.columns)
        booster = package.train(params, train, num_boost_round=ROUNDS)
        gain = dict(zip(data.columns, map(float, booster.feature_importance(importance_type="gain"))))
        raw = booster.model_to_string().encode()
        def predict(z):
            return booster.predict(z, num_threads=1)
    elif kind == "xgboost":
        params = dict(booster="gbtree", objective="reg:squarederror", tree_method="hist",
                      max_depth=3, max_bin=63, min_child_weight=leaf,
                      eta=.06, reg_lambda=2., base_score=float(y.mean()),
                      nthread=1, seed=seed, device="cpu", verbosity=0)
        train = package.DMatrix(x, label=y, feature_names=data.columns, nthread=1)
        booster = package.train(params, train, num_boost_round=ROUNDS)
        gain = _xgb_gain(booster, data.columns)
        raw = booster.save_raw(raw_format="ubj")
        def predict(z):
            return booster.inplace_predict(z)
    else:
        raise ValueError("未知研究模型。")
    details.update(params=params, rounds=ROUNDS, model_sha256=sha256(raw).hexdigest())
    total = sum(gain.values())
    if not np.isfinite(total):
        raise ValueError("模型分裂增益總數無效。")
    shares = {k: float(v/total) for k,v in gain.items() if v > 0 and total > 0}
    return Fit(predict, details, shares)


def interactions(data, model):
    """Signed high-high minus high-low minus low-high plus low-low, all else fixed.

    Counterfactual grid points are synthetic. A large contrast is a hypothesis,
    never causal evidence. Use at most six probes and 128 historical rows.
    """
    columns = sorted(model.gain, key=lambda k: (-model.gain[k], k))[:4]
    if len(columns) < 2:
        return {}
    x = data.x
    base = x[np.linspace(0, len(x)-1, min(128, len(x)), dtype=int)]
    idx = {name: data.columns.index(name) for name in columns}
    q = {k: np.quantile(x[:, idx[k]], [.25, .75]) for k in columns}
    pairs, grid = [], []
    for a, b in combinations(sorted(columns), 2):
        if q[a][0] == q[a][1] or q[b][0] == q[b][1]:
            continue
        pairs.append((a,b))
        for aa in q[a]:
            for bb in q[b]:
                block = base.copy()
                block[:, idx[a]], block[:, idx[b]] = aa, bb
                grid.append(block)
    if not grid:
        return {}
    vals = model.score(np.concatenate(grid)).reshape(len(pairs), 4, len(base)).mean(axis=2)
    return {key: float((ll - lh - hl + hh) * 1e4) for key, (ll, lh, hl, hh) in zip(pairs, vals)}


def regimes(frame, cal, ids, features, number):
    """Gross market hypotheses are evaluated against *net* training outcomes."""
    result = []
    for name in ("f_vol20", "f_mom20"):
        if name not in features:
            continue
        x = numbers(frame[name].iloc[ids])
        if np.isfinite(x).sum() < 24:
            continue
        threshold = float(np.nanmedian(x))
        low, high = x <= threshold, x > threshold
        if min(low.sum(), high.sum()) < 12:
            continue
        for label, keep in (("low",low), ("high",high)):
            result.append(dict(fold=number, feature=name, threshold=threshold, state=label,
                               rows=int(keep.sum()), net_bp=float(cal.y[ids[keep]].mean() * 1e4)))
    return result
