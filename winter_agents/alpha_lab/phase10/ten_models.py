"""Development-only, purged comparisons of filtering, scoring and refitting.

A is the decision-time formula. B fits all eligible histories and C simply
masks B. D fits the passed subset, E repeats day-preserving label permutations
on the exact D matrix, and G uses the earlier global shuffle. F and the two
feature partitions are secondary diagnostics. No holdout is accessed here.
"""
from __future__ import annotations

from collections import defaultdict

import numpy as np
import pandas as pd

from .. import alpha_models as ml
from .. import learning, validation
from . import ten_matching as matching


SEEDS = tuple(73001 + 977*i for i in range(64))
_SECONDARY = ("G", "market", "stock", "F")
_MODULUS = 2**31


def _plan(model, seed, seeds, reduced):
    if type(model) is not str or model not in ("xgboost", "lightgbm") or type(reduced) is not bool:
        raise ValueError("請使用已登記的提升樹與診斷模式。")
    if type(seed) is not int or not 0 <= seed < _MODULUS:
        raise ValueError("訓練種子無效。")
    if reduced:
        return ["B", "C", "D"], []
    if (not isinstance(seeds, (list, tuple)) or not 1 <= len(seeds) <= len(SEEDS)
            or any(type(i) is not int or not 0 <= i < _MODULUS for i in seeds)
            or len(set(seeds)) != len(seeds) or seed in seeds):
        raise ValueError("安慰劑須使用獨立且不重複的已登記種子。")
    return ["A", "B", "C", "D", *(f"E_{i}" for i in range(len(seeds)))], list(_SECONDARY)


def _summary(scores, cal, audit):
    blocks = audit["folds"]
    ok = {name: all(name not in b["errors"] for b in blocks) for name in audit["variants"]}
    aligned = all(b["comparison"].get("identical_C_D_rows", False) for b in blocks)
    audit.update(complete_by_arm=ok, complete=aligned and all(ok[name] for name in audit["required"]),
                 identical_C_D_rows=aligned, fitted_models=sum(len(b["fits"]) for b in blocks),
                 optional_failures=[k for k in audit["optional"] if not ok[k]],
                 trials=sum(audit["trial_detail"].values()),
                 c_reuse_verified=all(b["controls"]["C"]["verified"] for b in blocks))
    audit["score_sha256"] = learning._fingerprints(scores)
    audit["ordinary_score_sha256"] = (learning._fingerprints(scores, ~cal.witness) if cal.witness.any()
                                      else dict(audit["score_sha256"]))
    # Average only the actual D fits. Unused columns count as zero for that fold.
    gains = defaultdict(list)
    n = 0
    for fold in blocks:
        if "D" in fold["fits"]:
            n += 1
            for k,v in fold["gain"].items():
                if v > 0:
                    gains[k].append(v)
    effects = [dict(feature=k, importance=float(sum(v)/n), folds=len(v)) for k,v in gains.items()]
    audit["effects"] = sorted(effects, key=lambda row: (-row["importance"], row["feature"]))
    audit["top_feature"] = audit["effects"][0]["feature"] if effects and ok["D"] else ""


class _Block:
    """Short-lived state for one expanding fold. No fitted object crosses folds."""

    def __init__(self, frame, cal, out, audit, number, native, tick):
        self.frame, self.cal, self.out, self.audit = frame, cal, out, audit
        self.native, self.tick, self.model = native, tick, audit["model"]
        self.seed = (audit["seed"] + number) % _MODULUS
        train, test, purged, pending = cal.split(number)
        self.train, self.test = train, test
        self.passed = learning._subset("filtered", cal, train)
        self.candidates = learning._subset("filtered", cal, test)
        self.fold = learning._fold(cal, number, train, test, purged, pending)
        self.fold.update(seed=self.seed, filtered_train_rows=len(self.passed), controls={},
                         errors={}, shuffles={}, gain={}, comparison={})
        audit["folds"].append(self.fold)

    def _error(self, names, reason):
        for name in names:
            self.fold["errors"][name] = reason

    def _view(self, name, data):
        # Recheck the post-screening matrix, including any capped sample, rather
        # than assuming every transform retained the registered population.
        ids, cal = data.ids, self.cal
        cutoff = cal.days[cal.first[self.fold["fold"]-1]-1]
        if (not len(ids) or len(ids) != len(data.x) or np.any(ids < 0) or np.any(ids >= len(cal.y))
                or len(np.unique(ids)) != len(ids) or not cal.eligible[ids].all() or cal.witness[ids].any()
                or not np.isfinite(cal.y[ids]).all() or not (cal.end[ids] < cutoff).all()
                or (name != "B" and not (cal.formula[ids] > 0).all())):
            raise ValueError("篩選後的訓練矩陣含重複、越界、未到期或不屬於該組的事件。")
        info = data.report()
        info.update(train_rows_sha256=matching.index_hash(ids), training_clock_verified=True,
                    eligible_nonwitness_only=True, formula_only=name != "B",
                    train_days=int(np.unique(self.cal.session[data.ids]).size),
                    train_symbols=int(np.unique(self.cal.symbol[data.ids]).size),
                    label_end=str(self.cal.end[data.ids].max()),
                    sampled=data.history_rows > ml.MAX_SAMPLES)
        self.fold["views"][name] = info
        if name == "D":
            self.fold.update(features=data.columns, excluded=data.excluded)
        return data

    def _design(self, name, history, keys, related):
        self.tick()
        self.audit["trial_detail"]["feature_checks"] += len(keys)
        try:
            if not keys:
                raise ml.Insufficient("沒有指定分組的模型欄位。")
            data = ml.design(self.frame, self.cal, history, keys, self.seed)
            if name == "market" and matching.market_conflicts(self.frame, self.cal, history, keys).size:
                raise ml.Insufficient("共同市場欄位在同日具有不同的股票值。")
        except ml.Insufficient as exc:
            self.fold["views"][name] = dict(error=str(exc), available_rows=len(history))
            self._error(related, str(exc))
            return None
        return self._view(name, data)

    def _fit(self, name, view, data, rows, y, *, cache=None):
        self.tick()
        if name == "F":
            fit = matching.matched_fit(self.model, data, y, self.native, self.seed, self.fold["fits"]["B"])
        else:
            fit = ml.fit(self.model, data, y, self.native, self.seed)
        output = self.out[name]
        if cache is None:
            n, held, rows_hash = learning._score(self.frame, data, rows, fit, output, self.cal.witness, self.tick)
        else:
            # The same D test matrix can be transformed once, before any repeats.
            ids, x = cache
            for i in range(0, len(ids), learning.BATCH):
                self.tick()
                output[ids[i:i+learning.BATCH]] = fit.score(x[i:i+learning.BATCH])
            ordinary = ids[~self.cal.witness[ids]]
            n, held, rows_hash = len(ordinary), len(ids)-len(ordinary), matching.index_hash(ordinary)
        item = dict(**fit.details, view=view, seed=self.seed, predictions=n, witness_predictions=held,
                    ordinary_rows_sha256=rows_hash, design_sha256=self.fold["views"][view]["design_sha256"])
        if view == name:
            item["gain"] = fit.gain
        if name == "D":
            self.fold["gain"] = fit.gain
        if name in self.fold["shuffles"]:
            base = self.fold["fits"]["D"]
            if (item["target_sha256"] != self.fold["shuffles"][name]["target_sha256"]
                    or any(item[k] != base[k] for k in ("rows", "design_sha256", "ordinary_rows_sha256",
                                                         "predictions", "witness_predictions", "backend", "seed"))):
                raise ValueError("安慰劑與 D 的樣本、訓練設定或預測範圍不符。")
        self.fold["fits"][name] = item
        self.fold["fitted"].append(name)
        if not n:
            self._error([name], "開發組沒有可評分事件。")
        return item

    def _broad(self):
        full = not self.audit["reduced"]
        if full:
            self.out["A"][self.test] = self.cal.formula[self.test]
            self.fold["controls"]["A"] = dict(predictions=self.fold["formula_available"],
                                               passed=self.fold["formula_pass"])
            if not self.fold["formula_pass"]:
                self._error(["A"], "開發組沒有通過公式的候選。")
        data = self._design("B", self.train, self.audit["features"], ["B", "C", "F"] if full else ["B", "C"])
        if data is not None:
            self._fit("B", "B", data, self.test, self.cal.y[data.ids])
        # No call to fit, apply or score for C. Preserve every included B value,
        # including a negative prediction, a tied zero or an abstention.
        b, c, ids = self.out["B"], self.out["C"], self.candidates
        c[ids] = b[ids]
        expected = np.where(self.cal.formula[self.test] > 0, b[self.test], np.nan)
        if not np.array_equal(expected, c[self.test], equal_nan=True):
            raise ValueError("C 未能逐值重用 B 的公式內評分。")
        kept = ids[np.isfinite(c[ids]) & ~self.cal.witness[ids]]
        self.fold["controls"]["C"] = dict(source="B", predictions=len(kept), verified=bool(len(kept)),
                                           ordinary_rows_sha256=matching.index_hash(kept), refits=0)
        if not len(kept):
            self._error(["C"], "公式內沒有可重用的開發組 B 評分。")
        if full and data is not None:
            try:
                restricted = matching.filtered_design(self.cal, data, len(self.passed))
            except ml.Insufficient as exc:
                self._error(["F"], str(exc))
                self.fold["views"]["F"] = dict(error=str(exc), available_rows=len(self.passed))
                return
            self._view("F", restricted)
            self.fold["views"]["F"].update(sampled=self.fold["views"]["B"]["sampled"],
                                             parent_design_sha256=self.fold["views"]["B"]["design_sha256"])
            item = self._fit("F", "F", restricted, ids, self.cal.y[restricted.ids])
            if item["ordinary_rows_sha256"] != matching.index_hash(kept):
                raise ValueError("固定前處理對照的評分範圍與 C 不同。")

    def _filtered(self):
        repeats = {f"E_{i}":(s+self.fold["fold"]) % _MODULUS for i,s in enumerate(self.audit["seeds"])}
        if not self.audit["reduced"]:
            repeats["G"] = self.seed
        data = self._design("D", self.passed, self.audit["features"], ["D", *repeats])
        if data is None:
            return
        # Bound the additional test cache to 64 MiB. Larger folds use streaming.
        cache = None
        if repeats and len(self.candidates)*len(data.columns) <= 8_388_608:
            cache = data.apply(self.frame, self.candidates)
        d = self._fit("D", "D", data, self.candidates, self.cal.y[data.ids], cache=cache)
        other = self.fold["views"]["B"]
        if "features" in other:
            self.fold["comparison"] = dict(
                B_only=sorted(set(other["features"])-set(data.columns)),
                D_only=sorted(set(data.columns)-set(other["features"])),
                identical_features=other["features"] == data.columns,
                identical_bounds=other["bounds"] == data.limits,
                identical_C_D_rows=self.fold["controls"]["C"]["ordinary_rows_sha256"] == d["ordinary_rows_sha256"])
            if not self.fold["comparison"]["identical_C_D_rows"]:
                self.fold["status"] = "partial"
                self.audit["warnings"].append(f"第 {self.fold['fold']} 段 C 和 D 可評分的開發組候選不同，僅供診斷。")
        if "F" in self.fold["fits"]:
            leaf = "min_child_weight" if self.model == "xgboost" else "min_data_in_leaf"
            f = self.fold["fits"]["F"]
            views = self.fold["views"]
            self.fold["comparison"].update(
                identical_D_F_train_rows=views["D"]["train_rows_sha256"] == views["F"]["train_rows_sha256"],
                identical_D_F_leaf=d["params"][leaf] == f["params"][leaf])
        seen = {d["target_sha256"]}
        for name, seed in repeats.items():
            self.tick()
            y, info = matching.shuffled(self.cal, data.ids, seed, within_day=name != "G")
            self.fold["shuffles"][name] = info
            if (not info["changed_rows"] or info["target_sha256"] in seen
                    or (name == "G" and info["same_day"])):
                info["verified"] = False
                self._error([name], "置換無有效變化或標籤排列重複。")
                continue
            seen.add(info["target_sha256"])
            self._fit(name, "D", data, self.candidates, y, cache=cache)
            info["verified"] = True

    def run(self):
        self._broad()
        self._filtered()
        if not self.audit["reduced"]:
            for name in ("market", "stock"):
                data = self._design(name, self.passed, self.audit[name], [name])
                if data is not None:
                    rows = self.candidates
                    if name == "market":
                        # Withhold only the affected sessions. A later data error
                        # must never change a previous day's predictions.
                        bad = matching.market_conflicts(self.frame, self.cal, rows, data.columns)
                        if bad.size:
                            rows = rows[~np.isin(self.cal.session[rows], bad)]
                            self._error([name], "評分時發現共同市場欄位在同日具有不同的股票值。")
                    self._fit(name, name, data, rows, self.cal.y[data.ids])
                del data
        errors = self.fold["errors"]
        if any(k in errors for k in self.audit["required"]):
            self.fold["status"] = "partial" if self.fold["fitted"] else "insufficient"
        for reason in dict.fromkeys(errors.values()):
            names = [k for k in errors if errors[k] == reason]
            group = ", ".join(names) if len(names) <= 5 else f"{names[0]} 等 {len(names)} 組"
            self.audit["warnings"].append(f"第 {self.fold['fold']} 段 {group} 缺少可用對照。{reason}")


def predict(frame, *, features, basic=(), market=(), train_days=252, folds=3, witness=(),
            model="xgboost", seed=81823, seeds=SEEDS, tick=lambda: None, reduced=False):
    """Emit raw scores on the supplied development calendar, without any orders.

    Each E seed controls label assignment only. Model seeds, features, screened
    training and prediction populations stay paired to D. Optional diagnostics
    never replace a failed primary comparison. Reduced mode is for sensitivities.
    """
    required, optional = _plan(model, seed, seeds, reduced)
    names = required + optional
    cal = validation.calendar(frame, features, basic, train_days, folds, witness)
    if frame.duplicated(["day","symbol"]).any():
        raise ValueError("日線置換要求每隻股票在每個決策日只出現一次。")
    if len(frame)*(len(names)+len(features)) > 180_000_000:
        raise ValueError("同步預測矩陣超出資料預算。")
    if (not isinstance(market, (tuple,list))
            or any(type(k) is not str or k != "f_13f_activity" and k not in features for k in market)
            or len(set(market)) != len(market)):
        raise ValueError("市場欄位必須是預先登記且沒有重複的模型輸入。")
    common = [k for k in features if k == "f_13f_activity" or k in market]
    stock = [k for k in features if k not in common]
    native = ml.backends([model])
    # Count every scheduled estimator, including failed/insufficient designs.
    # fitted_models separately counts estimators actually trained.
    detail = dict(controls=1 if reduced else 2, fits=(len(names)-(1 if reduced else 2))*folds, feature_checks=0)
    audit = dict(schema=1, research_only=True, execution_authorized=False, mode="development",
                 model=model, seed=seed, seeds=[] if reduced else list(seeds), reduced=reduced,
                 versions=learning._versions(native), features=list(features), basic=list(basic),
                 market=common, stock=stock, witness=sorted(witness), train_days=train_days,
                 variants=names, required=required, optional=optional, trial_detail=detail,
                 embargo_sessions=1, preprocess=dict(ml.POLICY), folds=[], warnings=[])
    out = {name:np.full(len(frame), np.nan) for name in names}
    for number in range(1, folds+1):
        tick()
        _Block(frame, cal, out, audit, number, native, tick).run()
    scores = pd.DataFrame(out, copy=False)
    scores["fold"] = cal.fold
    tick()
    _summary(scores, cal, audit)
    return scores, audit
