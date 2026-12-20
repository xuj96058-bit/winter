"""Recreate the control masks and expand only the preassigned input blocks. No held-out symbols."""
from __future__ import annotations

import numpy as np
import pandas as pd

from ..alpha_lab import learning, protocol, validation
from ..alpha_lab.phase10 import ten_models

MODELS = {
    "D": ("xgboost", ()),
    "U": ("xgboost", ("filing",)),
    "V": ("xgboost", ("lab",)),
    "R": ("xgboost", ("context",)),
    "X": ("xgboost", ("filing", "lab", "context")),
    "Y": ("lightgbm", ("filing", "lab", "context")),
}
TITLES = {"A": "原始公式", "C": "全池 XGBoost 只買公式入選股", "D": "公式子群 XGBoost",
          "U": "原模型加財報與機構", "V": "原模型加模型因子組", "R": "原模型加市場與風險",
          "X": "三類新資料與 XGBoost", "Y": "三類新資料與 LightGBM"}


def forecast(doc, frame, original, basic, extra, tick, notify):
    cfg = doc["config"]
    args = dict(train_days=cfg["train_days"], folds=cfg["folds"], witness=(),
                seed=protocol.SEED, reduced=True, tick=tick)
    if (not frame.index.equals(extra.index) or not extra.columns.is_unique or set(extra) & set(frame)
            or any(not k.startswith(("f_filing_", "f_lab_", "f_context_")) for k in extra)):
        raise ValueError("額外輸入與原有模型重疊或含未登記來源。")
    combined = pd.concat([frame, extra], axis=1)
    labels = frame[["target","label_end","entry","exit","eligible","formula"]].copy(deep=True)
    scores = pd.DataFrame(index=frame.index)
    details = {}
    arms = {}
    for key, (algorithm, sets) in MODELS.items():
        notify(f"滾動擬合 {key} 組 · {TITLES[key]}。只用已成熟標籤。")
        keys = [*original, *(name for name in extra if name.split("_", 2)[1] in sets)]
        if not 1 <= len(keys) <= 128:
            raise ValueError("模型超出固定特徵上限。")
        temp, audit = ten_models.predict(combined, model=algorithm, features=keys, basic=basic, **args)
        if (not audit["complete"] or not audit["identical_C_D_rows"] or not audit["c_reuse_verified"]
                or audit["witness"] or not temp.index.equals(frame.index)):
            raise ValueError("模型無法在全部時間段完成配對，禁止以其他分組補替。")
        cal = validation.calendar(combined, keys, basic, cfg["train_days"], cfg["folds"], ())
        eligible = (cal.fold > 0) & cal.eligible
        passed = eligible & (cal.formula > 0)
        if (not np.array_equal(cal.fold, temp.fold) or np.isinf(temp.to_numpy()).any()
                or not np.array_equal(np.where(passed, temp.B, np.nan), temp.C, equal_nan=True)
                or np.isfinite(temp.D[~passed]).any() or np.isfinite(temp.B[~eligible]).any()):
            raise ValueError("評分超出已登記候選、使用了訓練期或篩選條件已改動。")
        if key == "D":
            scores["fold"] = temp.fold
            scores["A"] = np.where(eligible, frame.formula, np.nan)
            scores["C"] = temp.C
        elif not scores.fold.equals(temp.fold):
            raise ValueError("模型使用了不同的時間邊界。")
        scores[key] = temp.D
        for i, f in enumerate(audit["folds"]):
            for arm in ("B", "D"):
                view = f["views"][arm]
                if (view["training_clock_verified"] is not True or not view["eligible_nonwitness_only"]
                        or pd.Timestamp(view["label_end"]) >= pd.Timestamp(cal.days[cal.first[i]-1])):
                    raise ValueError("訓練標籤尚未成熟，或離測試起點過近。")
        details[key] = audit
        arms[key] = dict(backend=algorithm, blocks=list(sets), requested=len(keys), fits=audit["fitted_models"],
                         folds=[dict(end=f["views"]["D"]["label_end"], train=f["views"]["D"]["fit_rows"],
                                     features=len(f["views"]["D"]["features"]), seed=f["seed"])
                                for f in audit["folds"]],
                         new_used=sorted({k for f in audit["folds"] for k in f["views"]["D"]["features"]
                                          if k in extra}), effects=audit["effects"][:12])
    if not labels.equals(combined[labels.columns]) or not labels.equals(frame[labels.columns]):
        raise ValueError("模型改動了價格、候選或標籤。")
    hashes = learning._fingerprints(scores)
    reference = doc["results"]["xgboost"]["scores_sha256"]
    matches = {k: hashes[k] == reference.get(k) for k in ("A", "C", "D")}
    info = dict(arms=arms, hashes=hashes, source_matches=matches,
                score_count={k: int(scores[k].notna().sum()) for k in TITLES},
                trials=sum(v["trials"] for v in details.values()),
                timestamps_checked=True, original_labels_unchanged=True, witnesses_read=0)
    return scores, details, info


def asof(frame, scores, members, scored, permitted):
    """Return only scores known by each close with sufficient cost history, independent of t+1."""
    first = (frame.day.nunique()-len(scored))*len(members)
    index = pd.MultiIndex.from_product([pd.DatetimeIndex(scored), members])
    active = frame.iloc[first:]
    if (not index.equals(pd.MultiIndex.from_frame(active[["day", "symbol"]])) or
            len(scores) != len(frame) or not (scores.fold.iloc[first:] > 0).all()):
        raise ValueError("評估日與成員次序不同。")
    symbols = np.asarray(members, dtype=object)
    out = {}
    for method in TITLES:
        matrix = scores[method].iloc[first:].to_numpy(float).reshape(len(scored), len(members))
        out[method] = {
            day: {s: float(x) for s, x in zip(symbols, matrix[i]) if np.isfinite(x) and s in permitted[day]}
            for i, day in enumerate(scored)}
    return out
