"""Decision clocks and *descriptive* development diagnostics for Alpha Lab.

The caller supplies a pre-registered candidate calendar, known-at-decision features
and exit-matched, net decimal targets. Unlabelled candidates still receive scores.
No fitting or strategy selection is performed by the diagnostic functions.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

import numpy as np
import pandas as pd


def _days(s, *, missing=False):
    if (not pd.api.types.is_datetime64_any_dtype(s.dtype)
            or isinstance(s.dtype, pd.DatetimeTZDtype)
            or not missing and s.isna().any()
            or not s.dropna().eq(s.dropna().dt.normalize()).all()):
        raise ValueError(f"{s.name} 須為無時區的交易日期。")
    return s.to_numpy(dtype="datetime64[D]")


def numbers(s):
    if (not pd.api.types.is_numeric_dtype(s.dtype)
            or pd.api.types.is_complex_dtype(s.dtype)
            or pd.api.types.is_bool_dtype(s.dtype)):
        raise ValueError(f"{s.name} 必須是實數欄位。")
    values = s.to_numpy(dtype=np.float64, na_value=np.nan)
    if np.isinf(values).any():
        raise ValueError(f"{s.name} 含無窮值。")
    return values


@dataclass(frozen=True)
class Calendar:
    # Session numbers and boundaries are a function of the supplied dates alone.
    days: np.ndarray
    session: np.ndarray
    first: tuple[int, ...]
    fold: np.ndarray
    eligible: np.ndarray
    witness: np.ndarray
    formula: np.ndarray
    y: np.ndarray
    end: np.ndarray
    symbol: np.ndarray

    def split(self, number):
        """Only outcomes known before the empty session preceding this test."""
        first = self.first[number - 1]
        history = self.eligible & ~self.witness & (self.session < first)
        finished = np.isfinite(self.y) & (self.end < self.days[first - 1])
        train = np.flatnonzero(history & finished)
        # Stable by date, symbol, then time order supplied for repeated events.
        order = np.lexsort((self.symbol[train], self.session[train]))
        test = np.flatnonzero(self.eligible & (self.fold == number))
        purged = np.count_nonzero(history & ~finished & np.isfinite(self.y))
        missing = np.count_nonzero(history & ~np.isfinite(self.y))
        return train[order], test, int(purged), int(missing)


def calendar(frame, features, basic, train_days, folds, witness, *, mode="development"):
    required = {"day", "symbol", "eligible", "formula"}
    if mode not in ("development", "freeze", "blind"):
        raise ValueError("未知的研究時鐘。")
    if mode != "blind":
        required.update(("target", "label_end"))
    if (not isinstance(frame, pd.DataFrame) or not frame.columns.is_unique
            or not isinstance(frame.index, pd.RangeIndex)
            or not frame.index.equals(pd.RangeIndex(len(frame)))
            or not required.issubset(frame.columns)):
        raise ValueError("候選事件必須有唯一欄位、完整研究時鐘及從零開始的連續索引。")
    if (not isinstance(features, (list, tuple)) or not isinstance(basic, (list, tuple))
            or not 1 <= len(features) <= 128
            or any(type(k) is not str or not re.fullmatch(r"f_[a-zA-Z0-9_]{1,80}", k)
                   or re.match(r"f_(target|label|future|exit|next|mae|mfe|pnl|forward)(_|$)", k)
                   or k not in frame for k in features)
            or len(features) != len(set(features)) or any(k not in features for k in basic)
            or len(basic) != len(set(basic))):
        raise ValueError("只可使用預先指定、當時可得的 f_ 特徵。")
    if len(frame) > 4_000_000 or len(frame) * len(features) > 180_000_000:
        raise ValueError("單次訓練超出資料預算，請分批研究。")
    if (not pd.api.types.is_bool_dtype(frame.eligible) or frame.eligible.isna().any()
            or not isinstance(witness, (list, tuple))
            or any(type(s) is not str or not s or s != s.strip() for s in witness)
            or len(set(witness)) != len(witness) or frame.symbol.isna().any()
            or any(not isinstance(s, str) or not s or s != s.strip() for s in frame.symbol.unique())):
        raise ValueError("候選資格或證券識別碼無效。")
    day = _days(frame.day)
    days, session = np.unique(day, return_inverse=True)
    if not len(days):
        raise ValueError("缺少交易日。")
    if mode == "blind":
        # Never read hidden outcomes. Their columns need not exist.
        end = np.full(len(day), np.datetime64("NaT","D"))
        y = np.full(len(day), np.nan)
        first = (0,)
        by_day = np.ones(len(days), dtype=np.int16)
    else:
        end = _days(frame.label_end, missing=True)
        y = numbers(frame.target)
        if np.any(end < day) or np.any(np.isfinite(y) & np.isnat(end)):
            raise ValueError("標籤須有實際已知日期，且不得早於決策日。")
        by_day = np.zeros(len(days), dtype=np.int16)
        if mode == "freeze":
            first = (len(days),)
        else:
            if type(train_days) is not int or train_days < 2 or type(folds) is not int or not 1 <= folds <= 24:
                raise ValueError("開發及滾動期間數無效。")
            if len(days) < train_days + folds:
                raise ValueError("開發期不足以完成預定的滾動分段。")
            tests = np.array_split(np.arange(train_days, len(days)), folds)
            first = tuple(int(x[0]) for x in tests)
            for i, ids in enumerate(tests, start=1):
                by_day[ids] = i
    sym = pd.factorize(frame.symbol, sort=True)[0]
    return Calendar(days, session, first, by_day[session],
                    frame.eligible.to_numpy(dtype=bool), frame.symbol.isin(witness).to_numpy(),
                    numbers(frame.formula), y, end, sym)


def _mean(x, multiplier=1.):
    return float(x.mean() * multiplier) if len(x) else None


def _rank_stats(cal, which, values):
    """Equal-weight daily rank IC. Multiple signals aggregate to one stock-day."""
    n_folds = len(cal.first)
    blank = dict(rank_ic=None, ic_days=0, spread_bp=None, fold_ic=[None] * n_folds)
    if which.size < 3 or np.ptp(values) == 0:
        return blank
    panel = pd.DataFrame({"day": cal.session[which], "stock": cal.symbol[which],
                          "pred": values, "real": cal.y[which]})
    if panel.duplicated(["day", "stock"]).any():
        panel = panel.groupby(["day", "stock"], sort=False, as_index=False)[["pred", "real"]].mean()
    idx = panel.day.to_numpy()
    # Average ranks for ties. Constant cross sections have undefined correlation.
    ranks = panel.groupby("day", sort=False)[["pred", "real"]].rank().to_numpy(copy=True)
    count = np.bincount(idx, minlength=len(cal.days))
    q = ranks[:, 0].copy()
    ranks -= (count[idx, None] + 1.) / 2
    x, y = ranks.T
    def sums(a):
        return np.bincount(idx, weights=a, minlength=len(cal.days))
    divisor = np.sqrt(sums(x*x) * sums(y*y))
    enough = (divisor > 0) & (count >= 3)
    ic = np.divide(sums(x*y), divisor, where=enough, out=np.zeros_like(divisor))
    # Upper versus lower stock-day quartiles. Boundary ties are never split.
    k = count[idx] // 4
    high, low = q >= count[idx] - k + 1, q <= k
    nh, nl = sums(high), sums(low)
    valid = (nh > 0) & (nl > 0)
    z = panel.real.to_numpy()
    spread = sums(z * high)[valid] / nh[valid] - sums(z * low)[valid] / nl[valid]
    blocks = np.split(ic, cal.first)[1:]
    masks = np.split(enough, cal.first)[1:]
    return dict(rank_ic=_mean(ic[enough]), ic_days=int(enough.sum()), spread_bp=_mean(spread, 1e4),
                fold_ic=[_mean(i[m]) for i, m in zip(blocks, masks)])


def metrics(cal, scores, *, witness=False):
    """Never send derived evaluations back into the learning/decision path."""
    population = cal.eligible & (cal.fold > 0) & (cal.witness == witness)
    known = np.isfinite(cal.y) & (cal.end <= cal.days[-1])
    result = {}
    for name in scores:
        if name == "fold":
            continue
        pred = scores[name].to_numpy()
        scored = population & np.isfinite(pred)
        labeled = scored & known
        positive = scored & (pred > 0.)
        actual = cal.y[positive & known]
        ids = np.flatnonzero(labeled)
        result[name] = dict(candidates=int(population.sum()), scored=int(scored.sum()),
                            labeled=int(labeled.sum()), positive=int(positive.sum()),
                            positive_labeled=len(actual), positive_net_bp=_mean(actual, 1e4),
                            **_rank_stats(cal, ids, pred[ids]))
    return result
