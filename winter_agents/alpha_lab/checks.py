"""Prefixed research gates. Never release results for execution, even when all tests pass."""
from __future__ import annotations

import re

import numpy as np

from .protocol import GUARDS, SEED
from .alpha_models import MIN_ROWS
from .learning import EXPLAIN, PLACEBO, VIEWS
from .. import quant_statistics as stats


def paired(x, trials, width):
    """Circular moving blocks for paired *daily portfolio* differences, Bonferroni upper tail."""
    if len(x) < 3*width or not np.isfinite(x).all() or x.std() <= 1e-12:
        return dict(lower_excess=None, p_adjusted=None, samples=0, block=width)
    draws = min(99_999, max(GUARDS["bootstrap"], 40*trials-1))
    prefix = np.r_[0., np.cumsum(np.r_[x, x[:width]])]
    full, tail = divmod(len(x), width)
    rng = np.random.default_rng(SEED)
    out = np.empty(draws)
    for start in range(0, draws, 256):
        m = min(256, draws-start)
        i = rng.integers(len(x),size=(m,full))
        sums = (prefix[i+width]-prefix[i]).sum(axis=1)
        if tail:
            j = rng.integers(len(x),size=m)
            sums += prefix[j+tail]-prefix[j]
        out[start:start+m] = sums / len(x)
    mean = float(np.mean(x))
    p = (1+int((out-mean >= mean).sum()))/(draws+1)
    return dict(lower_excess=float(np.quantile(out,.05)), mean_excess=mean, p_value=p,
                p_adjusted=min(1., p*trials), samples=draws, block=width)


def _settled(book):
    return (book.get("matched") and book.get("trades",0)>0 and "rejected" in book
            and not any(book["rejected"].get(k) for k in ("no_fill", "missing_exit", "exit_already_due"))
            and not book.get("unresolved") and not book.get("stale_marks") and not book.get("quality_issues"))


def _path(r, length=None):
    return (isinstance(r,np.ndarray) and r.ndim==1 and len(r)>0 and (length is None or len(r)==length)
            and np.isfinite(r).all() and (r > -1.).all())


def statistical(returns, books, primary, trials, control, horizon):
    if not _path(returns.get(primary)) or not _path(returns.get(control),len(returns[primary])):
        return dict(candidates=[], omitted=list(returns), dsr=None, pbo=None,
                    errors=["主要版本或指定對照的日收益缺失、無效或未對齊。"],
                    lower_excess=None, p_adjusted=None, samples=0, block=max(5,horizon))
    eligible,seen = [],set()
    for k in dict.fromkeys([primary,control,*returns]):
        r=returns[k]
        if not _path(r, len(returns[primary])):
            continue
        path=np.asarray(r,dtype="<f8").round(14).tobytes()
        book = books.get(k, {})
        if (_settled(book)
                and book.get("trades",0)>=2 and len(r)>=2 and np.std(r)>1e-12
                and path not in seen):
            eligible.append(k)
            seen.add(path)
    result = dict(candidates=eligible, omitted=[k for k in returns if k not in eligible],
                  dsr=None,pbo=None,errors=[])
    if len(eligible)>=2 and primary in eligible and len(returns[primary])>=80:
        x = np.column_stack([returns[k] for k in eligible])
        try:
            result["dsr"] = stats._dsr(returns[primary], stats._scores(x), trials)
        except ValueError as exc:
            result["errors"].append(str(exc))
        try:
            result["pbo"] = stats._pbo(x, eligible)
        except ValueError as exc:
            result["errors"].append(str(exc))
    else:
        result["errors"].append("完整且有變動的策略或交易日不足。")
    result.update(paired(returns[primary]-returns[control], trials, max(5, horizon)))
    return result


def _fingerprint(value):
    return isinstance(value,str) and re.fullmatch("[0-9a-f]{64}",value) is not None


def _paired_fit(fold, primary, placebo):
    # Equal counts alone cannot distinguish different securities or decision times.
    if placebo not in fold.get("fitted",[]) or primary not in PLACEBO:
        return False
    view = "filtered" if primary in VIEWS["filtered"] else "all"
    left, right = (fold.get("fits",{}).get(k,{}) for k in (primary,placebo))
    return (left.get("backend")==VIEWS[view][primary] and left.get("view")==view
            and type(left.get("seed")) is int and left.get("rows",0)>=MIN_ROWS and left.get("predictions",0)>0
            and all(left.get(k)==right.get(k) for k in
                    ("backend","view","seed","rows","predictions","design_sha256","ordinary_rows_sha256"))
            and all(_fingerprint(h) for h in (left.get("design_sha256"),left.get("ordinary_rows_sha256"),
                                              left.get("target_sha256"),right.get("target_sha256")))
            and left["target_sha256"]!=right["target_sha256"])


def _feature_removed(learning, sensitivity, primary):
    # A different control, a different witness score, or a successful refit alone
    # cannot establish that removing the primary's leading input changed its scores.
    if primary not in EXPLAIN:
        return False
    effects = learning.get(EXPLAIN[primary]+"effects") or []
    gain = effects[0].get("importance") if effects else None
    if type(gain) not in (float,int) or not 0 < gain <= 1 or not effects[0].get("feature"):
        return False
    feature = [s for s in sensitivity if s.get("omit_feature") and not s.get("omit_symbol")]
    if len(feature)!=1 or feature[0]["omit_feature"]!=effects[0]["feature"] or feature[0].get("changed") is not True:
        return False
    before, after = ((s.get("ordinary_score_sha256") or {}).get(primary) for s in (learning, feature[0]))
    return before!=after and _fingerprint(before) and _fingerprint(after)


def gate(report, returns, prior_trials):
    """A pre-registered pair, never whichever arm looks best afterwards."""
    proposal, cfg = report["agenda"], report["config"]
    primary, control = proposal.get("primary"), proposal.get("control")
    books = report["portfolio"]
    challenger, benchmark = books.get(primary,{}), books.get(control,{})
    # Count visible variant replays, costs, diagnostic splits, decay probes and all refits.
    attempts = int(report["learning"]["trials"]) + len(books)*3 + 4 + len(report["decay"])
    attempts += sum(int(item.get("trials",0)) for item in report.get("sensitivity",[]))
    attempts += int(report.get("diagnostics",{}).get("trials",0))
    trials = max(2, attempts + prior_trials)
    metrics = statistical(returns, books, primary, trials, control, 1 if cfg["mode"]=="breakout" else cfg["horizon"])
    result = dict(**metrics, trials=trials, new_trials=attempts, previous_trials=prior_trials,
                  research_only=True, execution_authorized=False)
    required = {"matched","rejected","trades","net","drawdown"}
    main = {"positive_folds","concentration","active_names","stress_matched","stress_net"}
    if (primary not in PLACEBO or not control or control==primary or not required.issubset(benchmark)
            or not (required|main).issubset(challenger)
            or not _path(returns.get(primary)) or not _path(returns.get(control),len(returns[primary]))):
        return dict(**result,passed=False,reasons=["主要版本或指定對照缺少完整的成交、估值與日收益。"])
    fails = []
    if metrics["samples"] and trials/(metrics["samples"]+1)>=.05:
        fails.append("累計搜尋次數已超出分塊抽樣可分辨的校正門檻。")
    def require(ok, why):
        if not ok:
            fails.append(why)
    folds = report["learning"].get("folds") or []
    require([f.get("fold") for f in folds]==list(range(1,cfg["folds"]+1)) and
            all(primary in f.get("fitted",[]) and f.get("fits",{}).get(primary,{}).get("predictions",0)>0
                and (f.get("formula_pass",0)>0 if control=="formula" else
                     control in f.get("fitted",[]) and f.get("fits",{}).get(control,{}).get("predictions",0)>0)
                for f in folds), "主要比較有未能訓練的分段。")
    require(len(returns[primary])>=100, "可評估的交易日少於 100 日。")
    require(all(_settled(row) for row in (challenger,benchmark)), "有未能核實的成交、退出或持倉估值。")
    require(all(not row["rejected"].get("no_fill") for row in (challenger,benchmark)), "有計劃買單無法核實開盤成交。")
    require(min(challenger["trades"],benchmark["trades"])>=GUARDS["min_trades"], "主要比較有一方少於 30 筆已平倉交易。")
    require(cfg["cost_bps"]>0, "零成本只可作敏感度對照。")
    require(challenger["net"]>max(benchmark["net"],0), "未能同時盈利和超越指定對照。")
    require(challenger["drawdown"]<=min(benchmark["drawdown"],GUARDS["maximum_drawdown"]), "日終最大回撤較對照高或超過 15%。")
    require(challenger["positive_folds"]*2>cfg["folds"], "正收益分段未過半。")
    require(challenger["concentration"]<=GUARDS["max_concentration"] and challenger["active_names"]>=3,
            "盈利貢獻集中或交易股票過少。")
    require(challenger["stress_matched"] and challenger["stress_net"]>0, "雙倍成本下表現不足。")
    require(challenger.get("delayed_matched") and challenger.get("delayed_net",0)>0, "延後成交測試不足。")
    turnover = books.get("turnover",{})
    require(_settled(turnover) and _path(returns.get("turnover"),len(returns[primary]))
            and challenger["net"]>turnover.get("net",np.inf),
            "未能超越相同下單名額的簡單對照或其成交不完整。")
    placebo = PLACEBO[primary]
    shuffled = books.get(placebo, {})
    require(_settled(shuffled) and _path(returns.get(placebo),len(returns[primary]))
            and challenger["net"]>shuffled.get("net",np.inf)
            and all(_paired_fit(f, primary, placebo) for f in folds),
            "主要模型未勝過同一候選組的打亂標籤對照，或該對照的評分、成交與結算不完整。")
    require((metrics.get("lower_excess") or 0)>0 and metrics["p_adjusted"] is not None and metrics["p_adjusted"]<.05,
            "成對日收益差的分塊抽樣或多次搜尋校正未達標。")
    require((metrics["dsr"] or {}).get("probability",0)>=.95, "調整搜尋偏差後的夏普比率證據不足。")
    require((metrics["pbo"] or {}).get("probability",1)<.5, "候選組過擬合風險偏高或無法估計。")
    sensitivity = report.get("sensitivity",[])
    require(_feature_removed(report["learning"], sensitivity, primary),
            "未能核實移除主要模型最高正增益特徵後，開發組評分有改變。")
    require(len(sensitivity)==2 and any(s.get("omit_symbol") and not s.get("omit_feature") for s in sensitivity)
            and all(s.get("matched") and s.get("net",0)>0 and s["net"]>s.get("control_net",np.inf)
                    for s in sensitivity), "移除主要股票或重要特徵後，未重現相對改善。")
    return dict(**result, passed=not fails, reasons=fails)
