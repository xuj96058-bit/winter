"""Offline, resumable, in-sample factor research. No model, adjustments, or broker."""
from __future__ import annotations

from collections import defaultdict
from hashlib import sha256
import math
from pathlib import Path

import numpy as np
import pandas as pd

from . import quant_factor_cache as cache
from .quant_factor_worker import _panel, _select

HORIZONS = (1, 5, 20)
TOTAL = 478
METHOD = {
    "mode": "in_sample_reconstruction", "out_of_sample": False, "trade_authority": False,
    "signals": "Fixed stride from first panel session. Formula receives prefix through signal close only.",
    "return": "Next observed session open to close of session h. No forward fill or missing-price substitution.",
    "ic": "Cross-sectional Spearman with average ties, >=5 names. ICIR is mean / sample SD, unannualized.",
    "p_value": "Two-sided exact sign test of median IC, non-overlapping windows, zeros removed, >=10 signs. "
               "Signs may remain serially dependent. Exploratory only.",
    "q_value": "Benjamini-Yekutieli across 478 × 3 tests within this configuration. Untested slots count as p=1.",
    "regime": "Trailing 20-session median return across observed panel names, >3% up or <-3% down.",
    "turnover": "Mean one-way target turnover at adjacent signals, equal top quintile, fractional cutoff ties. Excludes drift.",
    "net": "Mean 20-session top-quintile round trip, fees at both ends. No compounding. Windows can overlap.",
    "duplicates": "Absolute cosine of aligned centered ranks >=0.90, at least 5 common names on 10 dates.",
    "screen": "Complete family only. At least 20 scored 20-session windows spanning two years, stride >=20, "
              "positive mean IC, BY q<=0.05, complete positive net basket outcomes, no earlier similar selection.",
    "limits": "Historical panel vintages and fixed universes may have selection, corporate-action or revision bias. "
              "CN quotes unadjusted. No independent validation. Reruns on other configurations add tests.",
}


def _mean(values):
    return round(float(np.mean(values)), 8) if len(values) else None


def _test(values, positions, horizon):
    # Skip overlapping windows by their entry dates, never by the sign or size of a return.
    selected, after = [], -1
    for value, point in zip(values, positions):
        if point >= after:
            after = point + horizon
            if abs(value) > 1e-12:
                selected.append(value > 0)
    n = len(selected)
    if n < 10:
        return n, None
    tail = min(sum(selected), n - sum(selected))
    return n, min(1., 2 * sum(math.comb(n, i) for i in range(tail + 1)) / (2 ** n))


def _stats(values, points=(), horizon=20):
    n = len(values)
    std = np.std(values, ddof=1) if n > 1 else 0.
    independent, p = _test(values, points, horizon)
    return {"n": n, "rank_ic": _mean(values),
            "icir": round(float(np.mean(values) / std), 8) if std > 1e-12 else None,
            "positive_pct": round(100 * sum(x > 1e-12 for x in values) / n, 4) if n else None,
            "sign_n": independent, "p_value": p, "q_value": None}


def _correct(cards):
    tests = sorted((item for card in cards for item in card["metrics"].values()
                    if item["p_value"] is not None), key=lambda item: item["p_value"])
    family = TOTAL * len(HORIZONS)
    factor = family * math.fsum(1 / i for i in range(1, family + 1))
    best = 1.
    for i in range(len(tests), 0, -1):
        item = tests[i-1]
        best = min(best, factor * item["p_value"] / i)
        item["q_value"] = best


def _rank(values):
    """Centered unit rank vectors. Invalid or constant rows remain entirely missing."""
    rank = pd.DataFrame(values).rank(axis=1, method="average")
    centered = rank.sub(rank.mean(axis=1), axis=0)
    norm = np.sqrt((centered ** 2).sum(axis=1))
    return centered.div(norm.where((norm > 0) & (rank.count(axis=1) >= 5)), axis=0).to_numpy()


def _market(name, config):
    days, symbols, fields = _panel(name, config)
    op, close, volume = (np.array(fields[k], float) for k in ("open", "close", "volume"))
    active = np.isfinite(close) & (volume > 0)
    liquid = active & np.isfinite(op)
    returns = {}
    for h in HORIZONS:
        ret = np.full_like(close, np.nan)
        ok = liquid[1:len(days)-h+1] & active[h:]
        ret[:-h] = np.where(ok, close[h:] / op[1:len(days)-h+1] - 1, np.nan)
        returns[h] = ret
    trend = pd.DataFrame(close).pct_change(20, fill_method=None)
    med = trend.median(axis=1).where(trend.count(axis=1) >= 5)
    regimes = ["unknown" if pd.isna(x) else "up" if x > .03 else "down" if x < -.03 else "range" for x in med]
    masks = {k: pd.notna(np.array(v, dtype=object)) for k,v in fields.items()}
    return dict(days=days, symbols=symbols, returns=returns, regimes=regimes, active=active, masks=masks)


def _basket(score, targets, points, n_days, fee, stride):
    turnover, net, gross = [], [], []
    previous, prior_point, missed = None, None, 0
    for row, realized, point in zip(score, targets, points):
        valid = np.flatnonzero(np.isfinite(row))
        if len(valid) < 5 or np.ptp(row[valid]) == 0:
            continue
        count = math.ceil(len(valid) / 5)
        cutoff = np.partition(row[valid], -count)[-count]
        above = row > cutoff
        ties = row == cutoff
        weight = np.zeros(len(row))
        weight[above] = 1 / count
        weight[ties] = (count - above.sum()) / (count * ties.sum())
        names = np.flatnonzero(weight > 0)
        if prior_point is not None and point - prior_point == stride:
            turnover.append(50 * np.abs(weight - previous).sum())
        previous, prior_point = weight, point
        if point + 20 >= n_days:
            continue
        if not np.isfinite(realized[names]).all():
            missed += 1
            continue
        move = weight[names] @ realized[names]
        gross.append(100 * move)
        net.append(100 * ((1 + move) * (1 - fee) / (1 + fee) - 1))
    return dict(turnover_pct=_mean(turnover), net_return_pct=_mean(net), gross_return_pct=_mean(gross),
                net_n=len(net), missing_baskets=missed)


def _evaluate(card, raw, meta, market, stride):
    points = np.array(raw["points"], dtype=int)
    days = market["days"]
    if raw["symbols"] != market["symbols"] or raw["dates"] != [days[i] for i in points]:
        raise ValueError("checkpoint_panel_mismatch")
    score = np.array(raw["values"], dtype=float)
    valid = market["active"][points].copy()
    # Do not let a formula's implicit fill turn an absent required field into a usable score.
    for field in cache.zoo.required_fields(meta):
        valid &= market["masks"][field][points]
    score[~valid | ~np.isfinite(score)] = np.nan
    ranks = _rank(score)
    card.update(signals=int(np.isfinite(ranks).any(axis=1).sum()), first_signal=raw["dates"][0],
                last_signal=raw["dates"][-1], symbols=len(raw["symbols"]))
    groups = {"yearly": defaultdict(list), "regimes": defaultdict(list)}
    for h in HORIZONS:
        outcomes = market["returns"][h][points]
        available = np.isfinite(outcomes) & np.isfinite(score)
        x = _rank(np.where(available, score, np.nan))
        y = _rank(np.where(available, outcomes, np.nan))
        observed = np.isfinite(x).any(axis=1) & np.isfinite(y).any(axis=1)
        ic = np.nansum(x * y, axis=1)[observed].clip(-1, 1)
        positions = points[observed]
        metric = _stats(ic, positions, h)
        metric["mean_names"] = _mean(available[observed].sum(axis=1))
        metric["missing_outcomes"] = int((np.isfinite(score) & ~np.isfinite(outcomes)
                                           & (points[:, None] + h < len(days))).sum())
        card["metrics"][str(h)] = metric
        for group, labels in (("yearly", [days[i][:4] for i in positions]),
                              ("regimes", [market["regimes"][i] for i in positions])):
            for label in sorted(set(labels)):
                values = ic[np.array(labels) == label]
                groups[group][label].append((str(h), {"n": len(values), "rank_ic": _mean(values)}))
    for group, values in groups.items():
        card[group] = {k: dict(v) for k, v in values.items()}
    card.update(_basket(score, market["returns"][20][points], points, len(days), card["cost_bps"]/10000, stride))
    if min(m["n"] for m in card["metrics"].values()) < 10:
        card.update(status="insufficient", reason="fewer_than_10_rank_dates")
    else:
        card.update(status="evaluated", reason="exploratory_only")
    aligned = np.full((math.ceil(len(days)/stride), score.shape[1]), np.nan)
    aligned[points // stride] = ranks
    return aligned


def _deduplicate(pairs):
    if len(pairs) < 2:
        return
    # Order never depends on which batch finished first. Use only common observed
    # cells in both norms. Absent cells contribute neither a rank nor a weight.
    pairs.sort(key=lambda p: (not p[0]["eligible"], p[0]["id"]))
    cube = np.stack([matrix for _, matrix in pairs])
    product = np.zeros((len(pairs), len(pairs)))
    norms, shared = np.zeros_like(product), np.zeros_like(product)
    for snapshot in cube.transpose(1, 0, 2):
        mask = np.isfinite(snapshot).astype(float)
        enough = mask @ mask.T >= 5
        ranks = np.nan_to_num(snapshot)
        product += (ranks @ ranks.T) * enough
        norms += ((ranks ** 2) @ mask.T) * enough
        shared += enough
    divisor = np.sqrt(norms * norms.T)
    correlations = np.divide(product, divisor, where=divisor > 0, out=np.zeros_like(norms))
    retained = []
    for i, (card, _) in enumerate(pairs):
        candidates = [j for j in retained if shared[i,j] >= 10 and abs(correlations[i,j]) >= .9]
        if candidates:
            j = max(candidates, key=lambda j: abs(correlations[i,j]))
            card.update(duplicate_of=pairs[j][0]["id"], rank_similarity=round(float(correlations[i,j]), 6),
                        eligible=False, reason="similar_rankings")
        else:
            retained.append(i)


def _summary(root, config, cost_bps):
    receipt = cache.checkpoint_digest(root)
    catalogue = cache.load(root / "catalog.json") or []
    cards, matrices, markets = [], defaultdict(list), {}
    for meta in catalogue:
        key = meta["id"]
        raw = cache.checkpoint(root, config, key)
        if not raw:
            continue
        panel = _select(meta, config)
        if panel != raw["panel"]:
            raise ValueError("checkpoint_panel_mismatch")
        card = dict(id=key, name=meta.get("name_zh") or meta.get("nickname", key), zoo=meta["zoo"],
                    panel=panel, status="insufficient", reason=raw.get("reason"), signals=0, cost_bps=cost_bps,
                    turnover_pct=None, net_return_pct=None, gross_return_pct=None, yearly={}, regimes={},
                    metrics={str(h): _stats([]) for h in HORIZONS}, duplicate_of=None, eligible=False,
                    source_sha256=meta["source_sha256"], panel_sha256=config["panels"].get(panel),
                    score_sha256=cache.digest(raw), fields=sorted(cache.zoo.required_fields(meta)),
                    missing=raw.get("missing", []), in_sample=True, universe=meta["universe"],
                    formula_notes=meta.get("notes", ""), min_warmup_bars=meta.get("min_warmup_bars"))
        if raw["status"] == "computed":
            if panel not in markets:
                markets[panel] = _market(panel, config)
            ranks = _evaluate(card, raw, meta, markets[panel], config["stride"])
            if card["status"] == "evaluated":
                matrices[panel].append((card, ranks))
        cards.append(card)
    _correct(cards)
    complete = len(cards) == TOTAL
    for card in cards:
        metric = card["metrics"]["20"]
        if (complete and config["stride"] >= 20 and card["status"] == "evaluated"
                and metric["n"] >= 20 and sum("20" in v for v in card["yearly"].values()) >= 2
                and metric["rank_ic"] > 0 and metric["q_value"] is not None and metric["q_value"] <= .05
                and card["net_n"] >= 20 and not card["missing_baskets"] and card["net_return_pct"] > 0):
            card.update(eligible=True, reason="in_sample_candidate")
    for pairs in matrices.values():
        _deduplicate(pairs)
    evaluated = sum(card["status"] == "evaluated" for card in cards)
    method = dict(METHOD, **{k: v for k,v in config.items() if k != "data_dir"}, cost_bps=cost_bps,
                  analysis_sha256=sha256(Path(__file__).read_bytes()).hexdigest())
    return dict(status="complete" if complete else "partial" if cards else "empty",
                total=TOTAL, completed=len(cards), pending=TOTAL-len(cards), evaluated=evaluated,
                insufficient=len(cards)-evaluated, eligible=sum(card["eligible"] for card in cards),
                duplicates=sum(bool(card["duplicate_of"]) for card in cards),
                cards=cards, method=method, run_id=cache.digest(method), checkpoint_sha256=receipt)


def _config(panel, stride, cost_bps, output_dir, data_dir):
    if type(cost_bps) not in (int, float) or not 0 <= cost_bps <= 100:
        raise ValueError("invalid per-side cost")
    return cache.prepare(panel, stride, output_dir, data_dir)


def report(*, panel="auto", stride=20, cost_bps=10, output_dir=None, data_dir=None):
    """Read stored checkpoints for exactly this panel, data hash and worker version."""
    root, config = _config(panel, stride, cost_bps, output_dir, data_dir)
    path = root / ("summary-" + cache.digest(float(cost_bps))[:16] + ".json")
    saved = cache.load(path)
    if (saved and saved["method"]["analysis_sha256"] == sha256(Path(__file__).read_bytes()).hexdigest()
            and saved["checkpoint_sha256"] == cache.checkpoint_digest(root)):
        return saved
    return _summary(root, config, cost_bps)


def run_batch(*, limit=12, panel="auto", stride=20, cost_bps=10, workers=2,
              output_dir=None, data_dir=None, factor_ids=None):
    """Resume unseen IDs. A checksum-bound checkpoint survives interruptions between chunks."""
    root, config = _config(panel, stride, cost_bps, output_dir, data_dir)
    if type(limit) is not int or not 1 <= limit <= TOTAL or type(workers) is not int or not 1 <= workers <= 8:
        raise ValueError("invalid batch size or worker count")
    cache.populate(root, config, limit=limit, workers=workers, factor_ids=factor_ids)
    result = _summary(root, config, cost_bps)
    cache._save(root / ("summary-" + cache.digest(float(cost_bps))[:16] + ".json"), result)
    return result


def strategy_candidates(**options):
    """Only pass complete, de-duplicated, cost-screened hypotheses to the research desk."""
    result = report(**options)
    if result["status"] != "complete":
        return []
    return [dict(id=c["id"], direction="high", horizon_sessions=20, panel=c["panel"],
                 run_id=result["run_id"], score_sha256=c["score_sha256"],
                 q_value=c["metrics"]["20"]["q_value"], net_return_pct=c["net_return_pct"],
                 research_only=True, out_of_sample=False)
            for c in result["cards"] if c["eligible"]]
