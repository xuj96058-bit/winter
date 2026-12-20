"""Purged, expanding-window model comparison on pre-registered development data.

The last untouched validation block must be isolated by the caller, not passed
to predict. Even development witnesses do not participate in training. Scores
represent estimated *net* event returns except for the three rule controls.
"""
from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, replace
from hashlib import sha256
import json

import numpy as np
import pandas as pd

from . import alpha_models as ml
from . import validation


MODELS = ("ridge", "elastic", "lightgbm", "xgboost")
CONTROLS = ("raw", "formula", "simple")
VIEWS = {
    "all": {"ridge":"ridge", "elastic":"elastic", "lightgbm":"lightgbm",
            "xgboost":"xgboost", "shuffled":"lightgbm", "xgb_shuffled":"xgboost"},
    "filtered": {"filtered":"lightgbm", "filtered_shuffled":"lightgbm",
                 "xgb_filtered":"xgboost", "xgb_filtered_shuffled":"xgboost"},
    "basic": {"basic":"lightgbm", "xgb_basic":"xgboost"},
}
EXPLAIN = {"lightgbm":"", "filtered":"filtered_", "xgboost":"xgb_", "xgb_filtered":"xgb_filtered_"}
PLACEBO = {"lightgbm":"shuffled", "filtered":"filtered_shuffled",
           "xgboost":"xgb_shuffled", "xgb_filtered":"xgb_filtered_shuffled"}
BATCH = 32_768


def _plan(variants, seed):
    valid = {*CONTROLS, *(k for rows in VIEWS.values() for k in rows)}
    if (type(seed) is not int or not 0 <= seed < 2**31
            or not isinstance(variants, (tuple, list))
            or any(type(k) is not str or k not in valid for k in variants)
            or not set(variants).difference(CONTROLS) or len(set(variants)) != len(variants)):
        raise ValueError("研究版本或種子無效。")
    views = {k: {name:backend for name, backend in v.items() if name in variants}
             for k,v in VIEWS.items()}
    models = [m for m in MODELS if any(m in v.values() for v in views.values())]
    return views, models


def _versions(native):
    return {**{k:v.__version__ for k,v in native.items()},
            "numpy":np.__version__, "pandas":pd.__version__}


def _fold(cal, number, train, test, purged, pending):
    at = cal.first[number-1]
    stop = cal.first[number] if number < len(cal.first) else len(cal.days)
    held = cal.witness[test]
    vote = cal.formula[test]
    return dict(fold=number, train_rows=len(train), test_rows=len(test),
                train_start=str(cal.days[cal.session[train[0]]]) if len(train) else None,
                train_end=str(cal.days[cal.session[train[-1]]]) if len(train) else None,
                label_end=str(cal.end[train].max()) if len(train) else None,
                embargo=str(cal.days[at-1]), test_start=str(cal.days[at]) if at < stop else None,
                test_end=str(cal.days[stop-1]) if at < stop else None, purged_rows=purged, pending_rows=pending,
                train_symbols=int(np.unique(cal.symbol[train]).size),
                witness_rows=int(held.sum()), ordinary_rows=int((~held).sum()),
                formula_available=int(np.isfinite(vote[~held]).sum()), formula_pass=int((vote[~held] > 0).sum()),
                witness_formula_available=int(np.isfinite(vote[held]).sum()),
                witness_formula_pass=int((vote[held] > 0).sum()),
                features=[], excluded={}, fitted=[], views={}, fits={}, status="ok")


def _controls(out, cal):
    test = cal.eligible & (cal.fold > 0)
    if "raw" in out:
        out["raw"][test] = 1.
    if "formula" in out:
        out["formula"][test] = cal.formula[test]
    if "simple" in out:
        out["simple"][test] = ((cal.session[test] - cal.first[0]) % 5 == 0).astype(float)


def _subset(view, cal, rows):
    return rows[cal.formula[rows] > 0] if view == "filtered" else rows


def _train(data, cal, name, kind, native, seed):
    target = cal.y[data.ids]
    # The placebo shares the primary's screened design and permutes only its own
    # mature training targets. Both backends use the same permutation within a view.
    if name in PLACEBO.values():
        target = np.random.default_rng(seed).permutation(target)
    return ml.fit(kind, data, target, native, seed)


def _explain(fold, data, model, prefix):
    fold[prefix+"gain"] = model.gain
    tests = ml.interactions(data, model)
    fold[prefix+"interactions"] = [dict(left=a, right=b, interaction_bp=value)
                                   for (a,b), value in tests.items()]
    return len(tests)


def _score(frame, data, rows, model, out, witness, tick):
    scored = held = 0
    ordinary = sha256()
    for start in range(0, len(rows), BATCH):
        tick()
        ids, x = data.apply(frame, rows[start:start+BATCH])
        if len(ids):
            out[ids] = model.score(x)
            scored += len(ids)
            diagnostic = witness[ids]
            held += int(diagnostic.sum())
            ordinary.update(np.ascontiguousarray(ids[~diagnostic], dtype="<i8").tobytes())
    return scored - held, held, ordinary.hexdigest()


def _fingerprints(scores, mask=None):
    out = {}
    for k in scores:
        values = scores[k].to_numpy()
        if mask is not None:
            values = values[mask]
        out[k] = sha256(np.ascontiguousarray(values, dtype="<f8").tobytes()).hexdigest()
    return out


def _aggregate(audit, name, prefix):
    gains, probes = defaultdict(list), defaultdict(list)
    fits = 0
    for fold in audit["folds"]:
        if name not in fold["fitted"]:
            continue
        fits += 1
        for key, value in fold[prefix+"gain"].items():
            gains[key].append(value)
        for row in fold[prefix+"interactions"]:
            probes[row["left"], row["right"]].append(row["interaction_bp"])
    # Include zero contributions from folds where a feature did not split.
    audit[prefix+"effects"] = sorted(
        [dict(feature=k, importance=float(sum(v)/fits), folds=len(v)) for k,v in gains.items()],
        key=lambda row: (-row["importance"], row["feature"]))
    audit[prefix+"interactions"] = sorted(
        [dict(left=a, right=b, interaction_bp=float(np.mean(v)), folds=len(v),
              positive_folds=sum(x > 0 for x in v)) for (a,b), v in probes.items()],
        key=lambda row: (-abs(row["interaction_bp"]), row["left"], row["right"]))


def _finish(audit, cal, out, tick):
    scores = pd.DataFrame(out, copy=False)
    scores["fold"] = cal.fold
    for name, prefix in EXPLAIN.items():
        _aggregate(audit, name, prefix)
    audit["trials"] = sum(audit["trial_detail"].values())
    audit["complete"] = all(row["status"] == "ok" for row in audit["folds"])
    audit["score_sha256"] = _fingerprints(scores)
    audit["ordinary_score_sha256"] = (_fingerprints(scores, ~cal.witness) if cal.witness.any()
                                      else dict(audit["score_sha256"]))
    tick()
    audit["metrics"] = validation.metrics(cal, scores)
    tick()
    audit["witness_metrics"] = validation.metrics(cal, scores, witness=True)
    return scores, audit


def predict(frame: pd.DataFrame, *, features: list[str], basic: list[str], train_days: int=252,
            folds: int=3, witness: tuple=(), seed: int=42, tick=lambda: None,
            models: tuple=MODELS) -> tuple[pd.DataFrame, dict]:
    """Higher is better. Non-positive rejects, NaN abstains, fold 0 is fit-only.

    A label is usable only once its exit is observed strictly before the one-session
    embargo. Each test block is scored once with frozen preprocessing and weights.
    Subsequent blocks may learn from newly matured non-witness outcomes. Calendar
    and witness identities must be fixed independently of outcomes by the caller.
    """
    if (not isinstance(models, (tuple, list)) or not models
            or any(k not in MODELS for k in models) or len(models) != len(set(models))):
        raise ValueError("模型或種子無效。")
    names = [*CONTROLS, *(k for d in VIEWS.values() for k,v in d.items() if v in models)]
    return _rolling(frame, features, basic, train_days, folds, witness, seed, tick, names)


def _rolling(frame, features, basic, train_days, folds, witness, seed, tick, names):
    views, models = _plan(names, seed)
    cal = validation.calendar(frame, features, basic, train_days, folds, witness)
    native = ml.backends(models)
    out = {k: np.full(len(frame), np.nan) for k in names}
    _controls(out, cal)
    detail = dict(controls=len(set(names).intersection(CONTROLS)),
                  fits=0, feature_checks=0, regime_splits=0, interaction_probes=0)
    audit = dict(schema=1, research_only=True, execution_authorized=False,
                 mode="development_expanding_with_cross_symbol_diagnostic",
                 train_days=train_days, embargo_sessions=1, seed=seed, requested=list(models),
                 decision="positive_net_except_rule_controls", simple_every=5,
                 objective="realized_event_return_after_cost", preprocess=dict(ml.POLICY),
                 versions=_versions(native),
                 trial_detail=detail, folds=[], regimes=[], warnings=[],
                 witness=sorted(witness), variants=list(names),
                 notes=[
                     "滾動分段為開發診斷，跨股票組只作事後對照。兩者均不屬最終獨立驗證。",
                     "正分淨收益按已知候選事件平均，未模擬資金及重疊持倉。",
                     "Rank IC 按每日各股票平均事件分數與平均淨收益計算，至少三隻且排名有變化。價差採上下四分位。",
                     "重要度按各提升樹版本的訓練期分裂總增益計算佔比。交互效應為訓練資料兩因子的四點預測差，不證明因果。",
                     "探索次數保守納入每次特徵檢查、模型擬合、狀態分組和交互探測，包含失敗嘗試。"])
    if witness and not cal.witness.any():
        audit["warnings"].append("預先指定的跨股票對照組沒有觀察。")
    for number in range(1, folds+1):
        tick()
        train, test, purged, pending = cal.split(number)
        fold = _fold(cal, number, train, test, purged, pending)
        audit["folds"].append(fold)
        if not len(test):
            fold["status"] = "insufficient"
            audit["warnings"].append(f"第 {number} 段沒有可評分事件。")
            continue
        fold_seed = (seed + number) % (2**31)
        for view, estimators in views.items():
            if not estimators:
                continue
            tick()
            history, future = _subset(view, cal, train), _subset(view, cal, test)
            keys = basic if view == "basic" else features
            detail["fits"] += len(estimators)
            detail["feature_checks"] += len(keys)
            try:
                data = ml.design(frame, cal, history, keys, fold_seed)
            except ml.Insufficient as exc:
                fold["views"][view] = dict(error=str(exc), available_rows=len(history))
                fold["status"] = "partial"
                audit["warnings"].append(f"第 {number} 段 {view} 暫停擬合。{exc}")
                continue
            fold["views"][view] = data.report()
            if len(history) > ml.MAX_SAMPLES:
                audit["warnings"].append(f"第 {number} 段 {view} 依種子抽樣，訓練上限 {ml.MAX_SAMPLES} 筆。")
            if view == "all":
                fold.update(features=data.columns, excluded=data.excluded)
                groups = ml.regimes(frame, cal, data.ids, features, number)
                detail["regime_splits"] += len(groups)//2
                audit["regimes"].extend(groups)
            for name, kind in estimators.items():
                tick()
                fitted = _train(data, cal, name, kind, native, fold_seed)
                if name in EXPLAIN:
                    detail["interaction_probes"] += _explain(fold, data, fitted, EXPLAIN[name])
                n, held, rows_hash = _score(frame, data, future, fitted, out[name], cal.witness, tick)
                fold["fits"][name] = dict(**fitted.details, view=view, seed=fold_seed,
                                          design_sha256=fold["views"][view]["design_sha256"],
                                          ordinary_rows_sha256=rows_hash,
                                          predictions=n, witness_predictions=held)
                fold["fitted"].append(name)
                if n == 0:
                    fold["status"] = "partial"
                    audit["warnings"].append(f"第 {number} 段 {name} 開發組沒有可評分事件。")
                del fitted
            del data
        if not fold["fitted"]:
            fold["status"] = "insufficient"
    return _finish(audit, cal, out, tick)


@dataclass(frozen=True, repr=False)
class Frozen:
    """Ephemeral predictors and preprocessing. No fitting or target reads at score time."""
    _record: bytes
    _models: tuple

    @property
    def audit(self):
        # Return a fresh copy. UI/report changes cannot alter feature bounds or weights.
        return json.loads(self._record)

    def predict(self, blind, *, tick=lambda: None):
        """Score the one later block. Neither target nor label_end is required or inspected."""
        locked = self.audit
        cal = validation.calendar(blind, locked["features"], locked["basic"],
                                  None, None, locked["witness"], mode="blind")
        if cal.days[0] <= np.datetime64(locked["development_end"]):
            raise ValueError("盲測日期必須在已鎖定的開發期之後。")
        out = {name: np.full(len(blind), np.nan) for name in locked["variants"]}
        _controls(out, cal)
        candidates = np.flatnonzero(cal.eligible)
        for name, view, spec, fitted in self._models:
            rows = _subset(view, cal, candidates)
            _score(blind, spec, rows, fitted, out[name], cal.witness, tick)
        counts = {k:int(np.isfinite(v[~cal.witness]).sum()) for k,v in out.items()}
        held = {k:int(np.isfinite(v[cal.witness]).sum()) for k,v in out.items()}
        scores = pd.DataFrame(out, copy=False)
        scores["fold"] = cal.fold
        audit = dict(mode="frozen_forward_prediction", signature=locked["signature"],
                     research_only=True, execution_authorized=False,
                     trials=locked["trials"], variants=locked["variants"],
                     test_start=str(cal.days[0]), test_end=str(cal.days[-1]),
                     test_rows=len(candidates), predictions=counts, witness_predictions=held,
                     complete=all(counts.values()), refits=0,
                      score_sha256=_fingerprints(scores),
                      ordinary_score_sha256=_fingerprints(scores, ~cal.witness))
        return scores, audit


def freeze(dev, *, features, basic, variants=("lightgbm","basic"), witness=(), seed=42,
           tick=lambda: None):
    """Commit a selected contrast before the caller opens a single future observation.

    Uses the same fit as a one-block walk-forward study. The last development
    session is embargoed, including every event whose exit falls on that day.
    No target, feature matrix, row selection or future session list is retained.
    """
    views, models = _plan(variants, seed)
    cal = validation.calendar(dev, features, basic, None, None, witness, mode="freeze")
    train, test, purged, pending = cal.split(1)
    fold = _fold(cal, 1, train, test, purged, pending)
    native = ml.backends(models)
    fit_seed = (seed + 1) % (2**31)
    detail = dict(controls=len(set(variants).intersection(CONTROLS)), fits=0, feature_checks=0,
                  interaction_probes=0)
    objects = []
    for view, estimators in views.items():
        if not estimators:
            continue
        tick()
        history = _subset(view, cal, train)
        keys = basic if view == "basic" else features
        detail["feature_checks"] += len(keys)
        # Unlike exploratory runs, fail the whole lock if a required arm cannot be fit.
        data = ml.design(dev, cal, history, keys, fit_seed)
        fold["views"][view] = data.report()
        if not fold["features"]:
            fold.update(features=data.columns, excluded=data.excluded)
        transform = replace(data, ids=None, x=None)
        for name, kind in estimators.items():
            tick()
            fitted = _train(data, cal, name, kind, native, fit_seed)
            objects.append((name, view, transform, fitted))
            detail["fits"] += 1
            if name in EXPLAIN:
                detail["interaction_probes"] += _explain(fold, data, fitted, EXPLAIN[name])
            fold["fits"][name] = dict(**fitted.details, view=view, seed=fit_seed,
                                      design_sha256=fold["views"][view]["design_sha256"])
            fold["fitted"].append(name)
        del data
    record = dict(schema=1, mode="locked_development_fit", research_only=True,
                  execution_authorized=False, seed=seed, variants=list(variants), witness=sorted(witness),
                  development_start=str(cal.days[0]), development_end=str(cal.days[-1]),
                  train_days=len(cal.days), embargo_sessions=1, versions=_versions(native),
                  features=list(features), basic=list(basic), preprocess=dict(ml.POLICY),
                  trials=sum(detail.values()), trial_detail=detail, folds=[fold])
    for name, prefix in EXPLAIN.items():
        _aggregate(record, name, prefix)
    record["signature"] = sha256(ml._json(record)).hexdigest()
    return Frozen(ml._json(record), tuple(objects))


def ablate(frame, *, features, basic, variants=("lightgbm","basic"), train_days=252, folds=3,
           witness=(), seed=42, omit_symbol=None, omit_feature=None, tick=lambda: None):
    """One development sensitivity per invocation, with all requested arms retrained.

    Keep the event calendar and external admission rules fixed. A feature removal
    acts only on learner inputs. A formula using that feature is deliberately
    unchanged, and must not be described as a full economic exposure removal.
    """
    if (omit_symbol is None) == (omit_feature is None):
        raise ValueError("每次只可移除一個股票識別碼或一個模型輸入。")
    if omit_symbol is not None:
        if type(omit_symbol) is not str or not (frame.symbol.eq(omit_symbol) & frame.eligible).any():
            raise ValueError("移除的股票沒有合資格候選事件。")
        frame = frame.assign(eligible=frame.eligible & frame.symbol.ne(omit_symbol))
    else:
        if type(omit_feature) is not str or omit_feature not in features:
            raise ValueError("移除的特徵未在原有訓練清單內。")
        features = [k for k in features if k != omit_feature]
        basic = [k for k in basic if k != omit_feature]
    scores, audit = _rolling(frame, features, basic, train_days, folds, witness, seed, tick, variants)
    audit["ablation"] = dict(omit_feature=omit_feature, omit_symbol=omit_symbol,
                             external_formula_unchanged=True, development_only=True)
    audit["trial_detail"]["ablation"] = 1
    audit["trials"] += 1
    return scores, audit

