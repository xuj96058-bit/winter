"""Bounded, single-symbol research. Freeze on development data before one holdout per invocation."""
from __future__ import annotations

from copy import deepcopy
from datetime import date
from hashlib import sha256
import json
import math
from typing import Callable

import numpy as np
import pandas as pd


_PHASES = ("train", "validation", "holdout")
_LABEL = dict(train="訓練期", validation="驗證期", holdout="最終測試期")
_MIN_DAYS, _FULL_DAYS, _MAX_VARIANTS, _MAX_DD = 15, 30, 6, 10.
_COUNTS = ("trades", "signal_count")
_METRICS = (*_COUNTS, "return_pct", "drawdown_pct", "cost_pct", "exposure_pct")


class _Blocked(ValueError):
    pass


def _scalar(value):
    if isinstance(value, np.generic):
        return value.item()
    if isinstance(value, date) and not pd.isna(value):
        return value.isoformat()
    raise TypeError


def _encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True, default=_scalar,
                      separators=(",", ":"))


def _number(x):
    return type(x) in (int, float) and math.isfinite(x)


def _check_spec(spec):
    if not isinstance(spec, dict) or not isinstance(spec.get("params"), dict) or not isinstance(spec.get("tuning", {}), dict):
        raise _Blocked("需要原始參數 params 及可選的調整範圍 tuning。")
    params = spec["params"]
    for mode in ("trend_mode", "retest_mode"):
        if mode in params and (type(params[mode]) is not int or params[mode] not in (0, 1)):
            raise _Blocked("趨勢及回踩判斷模式只接受整數 0 或 1。")
    for name, choices in spec.get("tuning", {}).items():
        if name not in params or not _number(params[name]) or not isinstance(choices, list):
            raise _Blocked("只能為已定義的數值參數列出候選值。")
        for n in choices:
            if (not _number(n) or (name in ("max_hold", "trend_bars", "confirm_bars", "cooldown")
                                    and (type(n) is not int or n < (0 if name == "cooldown" else 1)))
                    or (name in ("trend_mode", "retest_mode") and (type(n) is not int or n not in (0, 1)))
                    or (name in ("risk_pct", "allocation_pct") and not 0 < n <= 100)):
                raise _Blocked("候選參數超出範圍，未改動原始交易規則。")


def _periods(bars):
    if not isinstance(bars, pd.DataFrame) or not isinstance(bars.index, pd.DatetimeIndex) or bars.index.tz is None:
        raise _Blocked("需要附時區的五分鐘開盤時間索引。")
    idx = bars.index.tz_convert("America/New_York")
    if idx.hasnans or not idx.is_unique or not idx.is_monotonic_increasing or not idx.equals(idx.floor("5min")):
        raise _Blocked("五分鐘時間戳必須順序正確、無重複並對齊開盤時間。")
    sessions = idx.normalize()
    days = sessions.unique()
    n = len(days)
    if n < _MIN_DAYS:
        raise _Blocked(f"只有 {n} 個交易日，至少需要 {_MIN_DAYS} 日才能進行探索性分段測試。")
    cuts = (0, 3*n//5, 4*n//5, n)
    periods, spans = {}, {}
    for phase, lo, hi in zip(_PHASES, cuts[:-1], cuts[1:], strict=True):
        start = int(sessions.searchsorted(days[lo]))
        stop = int(sessions.searchsorted(days[hi])) if hi < n else len(idx)
        periods[phase] = dict(start=days[lo].date().isoformat(), end=days[hi-1].date().isoformat(),
                              days=hi-lo, bars=stop-start)
        spans[phase] = slice(start, stop)
    return periods, spans, n


def _issues(m, minimum):
    issues = {}
    if m["signal_count"] == 0:
        issues["silent"] = "沒有符合全部條件的訊號，需核對資料覆蓋與訊號定義。"
    if m["trades"] < minimum:
        issues["sparse"] = (f"只有 {m['trades']} 筆交易，未達每段 {minimum} 筆。"
                            if m["trades"] else "沒有成交，無法估計策略表現。")
    if m["trades"] and m["return_pct"] <= 0:
        issues["loss"] = f"扣除成本後回報 {m['return_pct']:.2f}%，未能獲利。"
    if m["drawdown_pct"] > _MAX_DD:
        issues["drawdown"] = f"最大回撤 {m['drawdown_pct']:.2f}%，超過研究上限 {_MAX_DD:g}%。"
    if m["cost_pct"] > 0 and m["return_pct"] <= m["cost_pct"]:
        issues["cost"] = f"額外扣一次已報成本 {m['cost_pct']:.2f}% 後，估算回報不再為正。"
    return issues


def _proposals(spec, issues):
    """Single-parameter directions are fixed in advance. Never relax Boolean signal rules."""
    directions = []
    if "sparse" in issues or "silent" in issues:
        directions += [("trend_mode", 1, "比較日線方向判斷，將前日收市高於前兩日收市改為前日收市高於截至前日的五日均線"),
                       ("retest_mode", 1, "比較三買回踩條件，將下影線守住前中樞上緣改為收市價守住"),
                       ("confirm_bars", 1, "延長同日五分鐘背馳確認窗口，仍須有背馳"),
                       ("trend_bars", -1, "縮短趨勢回看期，檢查訊號是否仍稀少")]
        if "silent" not in issues:
            directions += [("cooldown", -1, "縮短交易冷卻期，檢查有訊號但成交稀少的原因"),
                           ("max_hold", -1, "縮短最長持倉，檢查是否有訊號被持倉阻擋")]
    if "drawdown" in issues or "loss" in issues:
        directions += [("allocation_pct", -1, "調低倉位，檢查回撤與淨損失"),
                       ("risk_pct", -1, "收緊止損，檢查回撤和換手成本")]
    if "cost" in issues or "loss" in issues:
        directions += [("cooldown", 1, "延長交易冷卻期，檢查換手成本"),
                       ("trend_bars", 1, "拉長趨勢回看期，檢查短期雜訊的影響")]
    if "cost" in issues:
        directions.append(("max_hold", 1, "延長持倉上限，檢查換手成本是否降低"))
    if "loss" in issues and "sparse" not in issues:
        directions.append(("max_hold", -1, "縮短最長持倉，檢查虧損是否收窄"))
    options = []
    for key, sign, reason in directions:
        allowed = spec.get("tuning", {}).get(key)
        if not allowed:
            continue
        current = spec["params"][key]
        choices = sorted({x for x in allowed if sign*(x-current) > 0}, reverse=sign < 0)
        for rank, value in enumerate(choices[:_MAX_VARIANTS]):
            options.append((rank, key, value, f"{reason}（{key} {current:g} → {value:g}）。"))
    # First try the nearest permitted value along each direction, then the next nearest.
    return [({k: v}, note) for _, k, v, note in sorted(options, key=lambda r: r[0])[:_MAX_VARIANTS]]


def _run(simulate, bars, spec, phase, ident):
    try:
        # Separate mutable inputs for every run. The simulation starts flat on this slice.
        result = simulate(bars.copy(deep=True), deepcopy(spec))
        m = json.loads(_encode(result["metrics"]))
        if (not isinstance(result["trades"], list) or not isinstance(result["equity"], list)
                or not all(_number(m[k]) for k in _METRICS)
                or not all(type(m[k]) is int and m[k] >= 0 for k in _COUNTS)
                or not 0 <= m["exposure_pct"] <= 100 or m["cost_pct"] < 0 or m["drawdown_pct"] < 0):
            raise ValueError
        return m, json.loads(_encode(result)) if phase == "holdout" else None
    except Exception:
        raise _Blocked(f"{ident} 的{_LABEL[phase]}模擬失敗或指標不完整，已停止，未自動重試。") from None


def _evaluate(candidate, baseline, splits, minimum):
    """Require adequate evidence in both periods and improvement on independent validation."""
    scores, reasons = {}, []
    for phase in ("train", "validation"):
        m = candidate[phase]
        reasons.extend(_LABEL[phase] + "　" + issue for issue in _issues(m, minimum).values())
        scores[phase] = (m["return_pct"] - m["cost_pct"] - .5*m["drawdown_pct"]) / splits[phase]["days"]
    candidate["score"] = min(scores.values())
    candidate["scores"] = scores
    candidate["validation_delta"] = {key: candidate["validation"][key] - baseline["validation"][key] for key in _METRICS}
    if candidate is not baseline and baseline["validation"]["trades"] >= minimum:
        if scores["validation"] <= baseline["scores"]["validation"]:
            reasons.append("驗證期計入額外成本與回撤後，評分未高於原版。")
    candidate.update(eligible=not reasons, reasons=reasons)


def study(bars: pd.DataFrame, spec: dict, simulate: Callable, *, min_trades=10) -> dict:
    """Explore permitted changes only. One holdout per call, with no deployment authority."""
    log, warnings, candidates = [], [], []
    out = dict(status="blocked", reasons=[], diagnosis=[], splits={}, candidates=candidates, selected_id=None,
               original_spec={}, selected_spec={}, train={}, validation={}, holdout={}, final={},
               execution_authorized=False, exploratory=False, log=log, warnings=warnings, lock={}, freeze_hash="",
               limits=dict(min_days=_FULL_DAYS, exploratory_min_days=_MIN_DAYS, max_variants=_MAX_VARIANTS,
                           max_drawdown_pct=_MAX_DD, cost_stress_multiplier=2,
                           selection="取訓練及驗證兩段較低的日均評分。每段以淨回報再減一次成本及一半最大回撤，除以交易日數。"))
    try:
        if type(min_trades) is not int or min_trades < 1:
            raise _Blocked("每段最低交易筆數必須為正整數。")
        out["limits"]["min_trades"] = min_trades
        original = json.loads(_encode(spec))
        _check_spec(original)
        out["original_spec"] = original
        splits, spans, n = _periods(bars)
        out.update(splits=splits, exploratory=n < _FULL_DAYS)
        if out["exploratory"]:
            warnings.append(f"只有 {n} 個交易日，未滿 {_FULL_DAYS} 日。此次只供探索，不能判定通過。")
        warnings += ["成本壓力只按已報成本作線性近似，沒有重新模擬成交。",
                     "每次研究只開啟一次最終測試期。重複使用同一時段會削弱獨立性，結果不代表未來績效。"]
        log.append(f"按紐約交易日先後切分 {n} 日，各段獨立空倉開始。")
        versions = {"baseline": deepcopy(original)}
        m, _ = _run(simulate, bars.iloc[spans["train"]], original, "train", "baseline")
        issues = _issues(m, min_trades)
        out["diagnosis"] = list(issues.values())
        candidates.append(dict(id="baseline", changes={}, reason="原始策略", train=m))
        proposals = _proposals(original, issues)
        log.append(f"只依原版訓練期診斷提出 {len(proposals)} 個單參數改版。" if proposals else
                   "沒有符合診斷且獲允許的調整，保留原版。" if issues else "原版訓練期通過篩選，未調參。")
        for i, (changes, reason) in enumerate(proposals, 1):
            ident = f"v{i}"
            revised = deepcopy(original)
            revised["params"].update(changes)
            versions[ident] = revised
            m, _ = _run(simulate, bars.iloc[spans["train"]], revised, "train", ident)
            candidates.append(dict(id=ident, changes=changes, reason=reason, train=m))
        for trial in candidates:
            ident = trial["id"]
            trial["validation"], _ = _run(simulate, bars.iloc[spans["validation"]], versions[ident], "validation", ident)
            _evaluate(trial, candidates[0], splits, min_trades)
        eligible = [trial for trial in candidates if trial["eligible"]]
        chosen = max(eligible, key=lambda trial: trial["score"]) if eligible else candidates[0]
        if not eligible:
            log.append("沒有版本同時通過訓練與驗證篩選，最終只測原版作診斷。")
        selected = versions[chosen["id"]]
        lock = dict(protocol="chan-validation-v1", selected_id=chosen["id"], selected_spec=selected,
                    splits=splits, limits=out["limits"], candidates_hash=sha256(_encode(candidates).encode()).hexdigest())
        signature = sha256(_encode(lock).encode()).hexdigest()
        out.update(selected_id=chosen["id"], selected_spec=selected, train=chosen["train"],
                   validation=chosen["validation"], freeze_hash=signature, lock=lock)
        log.append(f"完成驗證，鎖定 {chosen['id']}（{signature[:12]}），只測試此版本一次。")
        metrics, final = _run(simulate, bars.iloc[spans["holdout"]], selected, "holdout", chosen["id"])
        out.update(holdout=metrics, final=final)
        reasons = warnings[:1] if out["exploratory"] else []
        reasons.extend(chosen["reasons"])
        reasons.extend("最終測試期　" + issue for issue in _issues(metrics, min_trades).values())
        sparse = any(out[k]["trades"] < min_trades or not out[k]["signal_count"] for k in _PHASES)
        status = "insufficient" if sparse or out["exploratory"] else "failed" if reasons else "passed"
        out.update(status=status, reasons=reasons or ["三段均符合本次研究篩選條件，仍需獨立樣本複核。"])
        log.append("最終測試完成，未根據該段表現再選版或調整參數。")
        _encode(out)
    except _Blocked as exc:
        out.update(status="blocked", reasons=[str(exc)])
    except (TypeError, ValueError, OverflowError, KeyError):
        out.update(status="blocked", reasons=["資料或參數格式無效，無法完成分段驗證。"])
    return out
