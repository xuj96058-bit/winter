"""Rebuild the registered daily placebo inputs without loading or fitting a booster."""
from __future__ import annotations

from hashlib import sha256

import numpy as np

from .. import alpha_models as ml
from .. import learning, validation
from .design import SEEDS


_REPEATS = tuple(f"E_{i}" for i in range(len(SEEDS)))
_REQUIRED = ("A", "B", "C", "D", *_REPEATS)
_ARMS = (*_REQUIRED, "G", "market", "stock", "F")


def _check(ok, message):
    if not ok:
        raise ValueError("模型核對失敗。" + message)


def _digest(a, dtype="<i8"):
    return sha256(np.ascontiguousarray(a, dtype=dtype).tobytes()).hexdigest()


def _match(actual, expected, name):
    _check(all(actual.get(k) == v and k in actual for k,v in expected.items()),
           f"{name} 與重建的樣本或置換紀錄不符。")


def _empty(block, name, values):
    _check(name in block["errors"] and name not in block["fits"] and name not in block["fitted"]
           and not np.isfinite(values).any(), f"{name} 缺少有效訓練卻產生評分。")


def _verify_fold(rows, scores, audit, cal, number, block):
    history, test, purged, missing = cal.split(number)
    phase = learning._fold(cal, number, history, test, purged, missing)
    seed = (audit["seed"] + number) % 2**31
    passed = history[cal.formula[history] > 0]
    _match(block, {k:v for k,v in phase.items() if k not in
                   ("status","features","excluded","views","fits","fitted")}, "分折時鐘")
    _match(block, dict(seed=seed, filtered_train_rows=len(passed)), "分折種子與准入池")
    positions = np.flatnonzero(cal.fold == number)

    def values(name):
        return scores[name].to_numpy(dtype=float)[positions]

    view = block["views"]["D"]
    try:
        # Recreate the post-cap, nonblank history. A mask on the original frame
        # alone would incorrectly include rows that never reached the booster.
        design = ml.design(rows, cal, passed, audit["features"], seed)
    except ml.Insufficient:
        _check(view.get("error") and not block["shuffles"], "訓練量不足時不得列出完成的置換。")
        for name in ("D", *_REPEATS, "G"):
            _empty(block, name, values(name))
        return
    ids = design.ids
    source = _digest(ids)
    _match(view, dict(**design.report(), train_rows_sha256=source,
                      label_end=str(cal.end[ids].max())), "D 訓練矩陣")
    # Scoring support uses only eligible passed rows with at least one observed
    # feature after the training screen. No test outcome enters this calculation.
    candidates = test[cal.formula[test] > 0]
    available = np.zeros(len(candidates), dtype=bool)
    for key in design.columns:
        available |= np.isfinite(validation.numbers(rows[key].iloc[candidates]))
    predicted = candidates[available]
    ordinary = predicted[~cal.witness[predicted]]
    y = cal.y[ids]
    label_hash = _digest(y, "<f8")
    shared = dict(view="D", rows=len(ids), seed=seed, backend=audit["model"],
                  design_sha256=view["design_sha256"], predictions=len(ordinary),
                  witness_predictions=len(predicted)-len(ordinary), ordinary_rows_sha256=_digest(ordinary))

    def verify_fit(name, target_hash):
        _match(block["fits"][name], dict(**shared, target_sha256=target_hash), name)
        _check(name in block["fitted"] and (name in block["errors"]) == (len(ordinary) == 0)
               and np.array_equal(positions[np.isfinite(values(name))], predicted),
               f"{name} 的實際評分範圍不符。")

    verify_fit("D", label_hash)
    _check(set(block["shuffles"]) == {*_REPEATS, "G"}, "缺少已登記的種子或額外新增了置換。")
    days = cal.session[ids]
    ends = np.r_[0, np.flatnonzero(days[1:] != days[:-1])+1, len(days)]
    spans = list(zip(ends[:-1], ends[1:]))
    sequential = np.arange(len(ids))
    seen = {label_hash}
    for name, base in [*zip(_REPEATS, SEEDS), ("G", audit["seed"])]:
        # Independently repeat each registered draw within its original day
        # boundaries. A different seed can legitimately give the same labels.
        draw = (base + number) % 2**31
        rng = np.random.default_rng(draw)
        if name == "G":
            order = rng.permutation(sequential)
        else:
            order = np.empty_like(sequential)
            for left, right in spans:
                order[left:right] = rng.permutation(sequential[left:right])
        target = y[order]
        target_hash = _digest(target, "<f8")
        crossing = int(np.count_nonzero(days[order] != days))
        changed = target != y
        verified = bool(changed.any() and target_hash not in seen and (name != "G" or crossing))
        _match(block["shuffles"][name], dict(
            seed=draw, rows=len(ids), days=len(spans), singleton_days=int((np.diff(ends)==1).sum()),
            kind="global" if name == "G" else "within_day", same_day=not crossing,
            cross_day_rows=crossing, bijective=True, moved_rows=int(np.count_nonzero(order!=sequential)),
            changed_rows=int(changed.sum()), changed_days=int(np.unique(days[changed]).size),
            row_sha256=source, source_row_sha256=_digest(ids[order]), target_sha256=target_hash,
            verified=verified), name)
        if not verified:
            # A recorded failed draw remains in the 64-arm experiment. It
            # cannot be deleted, replaced with another draw or counted as valid.
            _empty(block, name, values(name))
            continue
        seen.add(target_hash)
        verify_fit(name, target_hash)


def validate_audit(rows, scores, audit):
    """Validate the complete registered experiment, including documented failures.

    True means the records are internally consistent. The admission layer must
    separately require complete coverage before making any statistical claim.
    """
    try:
        _check(tuple(audit["seeds"]) == SEEDS and not audit["reduced"]
               and tuple(audit["variants"]) == _ARMS and tuple(audit["required"]) == _REQUIRED
               and scores.columns.is_unique and set(scores) == {*_ARMS, "fold"}
               and rows.index.equals(scores.index), "原定版本、種子或資料列不一致。")
        cal = validation.calendar(rows, audit["features"], audit["basic"], audit["train_days"],
                                  len(audit["folds"]), audit["witness"])
        _check(np.array_equal(cal.fold, scores.fold.to_numpy())
               and not any(np.isinf(scores[k].to_numpy(dtype=float)).any() for k in _ARMS),
               "評分日曆或分數無效。")
        _check(audit["score_sha256"] == learning._fingerprints(scores)
               and audit["ordinary_score_sha256"] == learning._fingerprints(scores, ~cal.witness),
               "實際評分與全組或開發組指紋不同。")
        for number, block in enumerate(audit["folds"], 1):
            _verify_fold(rows, scores, audit, cal, number, block)
        ok = {k:all(k not in f["errors"] for f in audit["folds"]) for k in _ARMS}
        ordinary = ~cal.witness
        paired = all(f["comparison"].get("identical_C_D_rows", False) for f in audit["folds"])
        _check(not paired or np.array_equal(np.isfinite(scores.C.to_numpy()[ordinary]),
                                             np.isfinite(scores.D.to_numpy()[ordinary])),
               "C 與 D 的共同候選範圍紀錄不符。")
        _check(audit["complete_by_arm"] == ok and audit["identical_C_D_rows"] == paired
               and audit["complete"] == (paired and all(ok[k] for k in _REQUIRED)),
               "未完整的模型或置換被誤標成可評估。")
    except (KeyError, AttributeError, TypeError, IndexError, OverflowError) as exc:
        raise ValueError("模型核對所需的欄位不齊全或格式無效。") from exc
    return True
