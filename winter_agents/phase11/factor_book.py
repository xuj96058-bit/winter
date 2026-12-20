"""The immutable research inventory is a routing table, never a source of trade outcomes."""
from __future__ import annotations

from collections import Counter
import hashlib
import json
import re
from pathlib import Path

import numpy as np
import pandas as pd

BOOK_SHA = "bc2cfd424f5ebafe3562ed55716d10e4716d27839d2be4f5e9437f09dd771e0d"
NATIVE, PAPER, BAR, AUX, ZOO = "原生模型", "文獻與組合", "原有策略", "風險與驗證", "因子目錄"
COUNTS = {NATIVE: 45, PAPER: 44, BAR: 25, AUX: 14, ZOO: 478}
EXCLUDED = {
    "fund_leverage": "缺少同口徑有息總債務，不用負債總額代替。",
}
PRICE_CHECKS = {"fund_book_to_market", "fund_earnings_yield", "fund_fcf_yield"}


def load(folder):
    path = Path(folder) / "factor_book.json"
    raw = path.read_bytes()
    if hashlib.sha256(raw).hexdigest() != BOOK_SHA:
        raise ValueError("606 項目錄與已核實版本不同。")
    records = json.loads(raw)
    if (Counter(x["section"] for x in records) != COUNTS or len({x["uid"] for x in records}) != 606
            or len({x["key"] for x in records}) != 606):
        raise ValueError("模型身份重複或數量改變。")
    return records


def _group(r):
    key, area = r["key"], r["section"]
    if area == AUX:
        return None
    if area == NATIVE:
        return "native_" + r["scope"]
    if area == PAPER:
        return "formula_" + r["scope"].split("、")[0]
    if area == BAR:
        base = key[4:]
        if base.startswith(("h4_", "d1_")):
            return "bar_higher" if base.endswith("_ret") else "bar_events"
        if base in {"rel_volume", "volume_shock", "pressure"}:
            return "bar_volume"
        if base in {"gap", "daily_return", "intraday", "distance_vwap"}:
            return "bar_session"
        if base in {"stretch", "vol12", "range_pct", "upper_wick", "lower_wick"}:
            return "bar_shape"
        return "bar_trend"
    if area != ZOO or "equity_us" not in r["universe"] or key in EXCLUDED:
        return None
    if r["zoo"] == "qlib158":
        base = re.sub(r"[0-9]+$", "", key.split("_", 1)[1])
        return "qlib_" + ("candle" if base.startswith("k") else base)
    return r["zoo"] + "_" + r["theme"][0]


def routing(r):
    group = _group(r)
    if group is None:
        if r["section"] == AUX:
            return "diagnostic", "只供風險、成交或驗證診斷。", None
        if r["key"] in EXCLUDED:
            return "dependency", EXCLUDED[r["key"]], None
        return "market", "套件沒有登記為美股因子。", None
    if not re.fullmatch("[a-z0-9_]{1,48}", group):
        raise ValueError("研究欄位名稱無效。")
    return "pending", "", "f_lab_" + group


def _rank(frame, mask):
    x = frame.where(mask & np.isfinite(frame))
    n = x.count(axis=1)
    ranks = x.rank(axis=1, method="average")
    denom = (n - 1).where(n >= 5)
    # Never turn a tied binary signal or a constant market series into an artificial direction.
    return ((ranks - 1).div(denom, axis=0) * 2 - 1).where(x.max(axis=1) > x.min(axis=1), axis=0)


class Book:
    """Collect finite observations, their provenance and equal-weight cross-sectional composites."""

    def __init__(self, records, member):
        if (not isinstance(member, pd.DataFrame) or not member.index.is_monotonic_increasing or
                not member.index.is_unique or not member.columns.is_unique or member.isna().values.any()
                or member.values.dtype.kind != "b"):
            raise ValueError("股票池必須是已對齊的布林矩陣。")
        self.mask = member
        self.rows = {}
        self.size = Counter()
        self.sums = {}
        self.counts = {}
        self.partition = {}
        for r in records:
            status, why, column = routing(r)
            k = r["key"]
            if k in self.rows:
                raise ValueError("模型重複。")
            self.rows[k] = dict(key=k, uid=r["uid"], section=r["section"], title=r["title"],
                                group=column, status=status, reason=why, observations=0,
                                dates=0, symbols=0, ranked=0, contributing=0)
            if column and k not in PRICE_CHECKS:
                self.size[column] += 1
                self.partition[k] = column
        self.valid = {}

    def add(self, key, x, *, sampled=False, note="", detail=None):
        r = self.rows[key]
        if r["status"] != "pending" or not isinstance(x, pd.DataFrame):
            raise ValueError("未登記或重複的模型輸入。")
        if (not x.columns.equals(self.mask.columns) or not x.index.is_monotonic_increasing or
                not x.index.is_unique or not x.index.isin(self.mask.index).all()
                or not sampled and not x.index.equals(self.mask.index)):
            raise ValueError("因子向量及時間錯位。")
        mask = self.mask.loc[x.index]
        raw = x.where(mask & np.isfinite(x))
        finite = raw.notna().to_numpy()
        r.update(observations=int(finite.sum()), dates=int(finite.any(1).sum()),
                 symbols=int(finite.any(0).sum()), cadence="10_sessions" if sampled else "close",
                 reason=note)
        if detail:
            r["computation"] = detail
        if key in PRICE_CHECKS:
            r.update(group=None, status="indicative" if finite.any() else "missing",
                     reason="僅作觀察。以多價格欄一致且財年末後未見拆股的樣本試算，稀釋加權股數與完整資本變動仍未獨立驗證。")
            return
        if not finite.any():
            r.update(status="missing", reason=note or "已要求計算，當期未取得足夠且可用的原始欄位或暖機歷史。")
            return
        ranks = _rank(raw, mask)
        arr = ranks.to_numpy()
        ok = np.isfinite(arr)
        r.update(ranked=int(ok.sum()), status="ranked" if ok.any() else "flat")
        if not ok.any():
            r["reason"] = note or "每日少於五個可比觀察值，或截面沒有差異。"
            return
        g = r["group"]
        if g not in self.sums:
            self.sums[g] = pd.DataFrame(np.zeros(arr.shape), index=x.index, columns=x.columns)
            self.counts[g] = np.zeros(arr.shape, dtype=np.int16)
        if not self.sums[g].index.equals(x.index):
            raise ValueError("同一組使用了不同的時間索引。")
        self.sums[g] = self.sums[g] + ranks.fillna(0.)
        self.counts[g] += ok
        self.valid[key] = np.packbits(ok, axis=None)

    def finish(self):
        if any(x["status"] == "pending" for x in self.rows.values()):
            raise ValueError("尚有模型沒有逐項說明。")
        result = {}
        for g, n in sorted(self.size.items()):
            if g not in self.sums:
                continue
            # Membership is fixed before examining outcomes, with a documented availability threshold.
            count = self.counts[g]
            usable = count >= (n + 2)//3
            num = self.sums[g]
            v = num / np.where(usable, count, np.nan)
            # Carry only within the current snapshot block. A new, missing snapshot resets the value.
            if not v.index.equals(self.mask.index):
                starts = self.mask.index.get_indexer(v.index)
                if len(starts) < 1 or np.any(np.diff(starts) != 10) or starts[0] >= 10:
                    raise ValueError("外部因子時鐘不一致。")
                ids = np.searchsorted(starts, np.arange(len(self.mask)), side="right") - 1
                if len(ids)-1-starts[-1] >= 10:
                    raise ValueError("外部因子快照過期。")
                held = v.to_numpy()[np.maximum(ids, 0)].copy()
                held[ids < 0] = np.nan
                ok = self.mask.to_numpy().copy()
                for i in range(1, len(ok)):
                    if ids[i] == ids[i-1]:
                        ok[i] &= ok[i-1]
                v = pd.DataFrame(np.where(ok, held, np.nan), index=self.mask.index, columns=self.mask.columns)
            result[g] = v.to_numpy().reshape(-1)
            for k, dest in self.partition.items():
                if dest == g and k in self.valid:
                    ok = np.unpackbits(self.valid[k], count=usable.size).reshape(usable.shape)
                    self.rows[k]["contributing"] = int(np.count_nonzero(ok & usable))
        # Entirely missing groups are explicitly recorded and never imputed here.
        return pd.DataFrame(result, index=pd.RangeIndex(self.mask.size)), list(self.rows.values())


def finalise(rows, forecasts, diagnostics):
    for row in rows:
        if row["section"] == AUX:
            result = diagnostics[row["key"]]
            row.update(status="audited" if result["active"] else "diagnostic_unavailable", reason=result["reason"])
        row["fits"] = {}
        if row["contributing"]:
            for name, audit in forecasts.items():
                group = row["group"]
                count = sum(group in f["views"]["D"].get("features", ()) for f in audit["folds"])
                if count:
                    row["fits"][name] = count
    return dict(records=rows, status=dict(Counter(r["status"] for r in rows)),
                sections={s: dict(total=sum(r["section"] == s for r in rows),
                                   numeric=sum(r["section"] == s and r["observations"] > 0 for r in rows),
                                   contributing=sum(r["section"] == s and r["contributing"] > 0 for r in rows),
                                   fitted_group=sum(r["section"] == s and bool(r["fits"]) for r in rows))
                          for s in COUNTS},
                composite_rule="同日最少五個可比觀察且非全相同，百分位轉為正負 1、同組等權，至少三分一成員有效。",
                caveat="擬合列只證明所在組進入某折訓練。沒有逐因子獨立獲利或每棵樹都採用的含義。")
