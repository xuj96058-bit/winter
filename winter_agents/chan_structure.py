"""A causal, testable interpretation of Chan-style setups, not a canonical decomposition.

One symbol, 5-minute regular US bars labelled by OPEN. Every result is known only
after that bar CLOSES. Shift for next-open execution in the simulator. No signal
is written to a pivot's own timestamp or revised if a later swing extends it.

Containment uses directional high/high, low/low merging. Three strictly ordered
ranges confirm a fractal. Alternate fractals at least min_stroke compressed bars
apart (inclusive) form strokes. Three strokes with rising/falling highs AND lows
are a segment proxy. The positive-width intersection of the last three strokes
is a center candidate. Only an already observed center can trigger a setup.

MACD divergence compares positive (negative) histogram area of successive up
(down) legs at a higher high (lower low). On 30m, a divergent extreme beyond
the prior center is buy1 or its bearish mirror, exit. The first pullback after
a buy1 rebound can give buy2. Buy3 requires a close above the old center and
then a confirmed peak and pullback without losing that same center's upper edge.
The close variant checks all subsequent completed half-hour closes, the strict
variant all subsequent half-hour lows. Entry events do not include daily or 5m
filters. Structural stops are candidate invalidation prices, not fill prices.
"""
from dataclasses import dataclass
from datetime import timedelta

import numpy as np
import pandas as pd

from .lab_data_sources import close_hour


METHOD = (
    "以下是可重複檢驗的纏論近似規則。美東常規時段自 09:30 起，每 6 根完整的 5 分鐘 K 線合成一根 30 分鐘線。"
    "日線方向比較前兩個完整交易日的收盤價。缺失常規時段行情即重新累計盤中指標。"
    "收線後確認訊號，最快下一根 5 分鐘線開盤才可成交。\n\n"
    "30 分鐘線有包含時，上行取較高高點及較高低點，下行反之。中間一根的高、低均低於左右兩根才確認底分型，頂分型反之。"
    "反向分型中心含首尾預設至少 5 根去包含 K 線成一筆。三筆高低點同向推進作線段近似，最近三筆有正寬度的重疊區作中樞。\n\n"
    "同方向兩段比較 MACD（12、26、9）柱面積。每個週期先累計 34 根，從前一轉折的下一根至本次轉折，"
    "下跌累計負柱絕對值，上漲累計正柱，兩段面積均須大於零。"
    "5 分鐘用三根原始 K 線確認分型，創新低或新高而同向面積縮小為背馳，預設確認當根及其後 5 根內有效，不跨日。\n\n"
    "一買須下跌筆創新低、低於前中樞下沿且負柱面積縮小，以上述低點作失效位。二買須反彈後下一筆回踩未破一買低點。"
    "三買須收盤突破前中樞上沿，再成頂及回踩成底。自突破後下一根 30 分鐘線起，影線版看最低價，收盤版看收盤價，"
    "均不得跌破鎖定的上沿。三類買點皆待底分型成筆。對稱地，上漲筆創新高、超出前中樞上沿且正柱面積縮小，確認頂分型後退出。"
)


def _validate(bars):
    if not isinstance(bars, pd.DataFrame):
        raise ValueError("請提供單一標的的五分鐘 OHLCV 行情。")
    index = bars.index
    columns = ["open", "high", "low", "close", "volume"]
    if (not isinstance(index, pd.DatetimeIndex) or index.tz is None or index.hasnans
            or not index.is_monotonic_increasing or not index.is_unique
            or not bars.columns.is_unique or not set(columns).issubset(bars)):
        raise ValueError("五分鐘 OHLCV 行情須按時間遞增，不得重複，且須包含時區。")
    local = index.tz_convert("America/New_York")
    minute = (local.hour * 60 + local.minute - 570).to_numpy(dtype=int)
    if (np.any(minute < 0) or np.any(minute % 5) or not local.equals(local.floor("min"))):
        raise ValueError("時間戳須以美東 09:30 為起點，對齊每根五分鐘線的開盤時間。")
    values = bars[columns].to_numpy(dtype=float)
    op, hi, lo, cl, volume = values.T
    if (not np.isfinite(values).all() or np.any(lo <= 0) or np.any(volume < 0)
            or np.any(np.minimum(op, cl) < lo) or np.any(np.maximum(op, cl) > hi)):
        raise ValueError("五分鐘線的價格或成交量無效。")
    return local, minute, values


def _sessions(local, minute, close):
    """Freeze previous-day direction and separate data holes from scheduled closures."""
    direction = np.zeros(len(close), dtype=np.int8)
    gaps = np.zeros(len(close), dtype=bool)
    if not len(close):
        return direction, gaps
    gaps[1:] = np.diff(minute) != 5
    days = local.normalize()
    starts = np.flatnonzero(~days.duplicated())
    history = []
    prior = None
    prior_close = 0
    for start, end in zip(starts, np.r_[starts[1:], len(days)]):
        day = days[start].date()
        hour = close_hour("XNYS", day)
        if not hour or minute[end - 1] >= hour * 60 - 570:
            raise ValueError(f"{day} 的資料含美股常規交易時段以外的 K 線。")
        if prior:
            gaps[start] = minute[start - 1] != prior_close - 5 or minute[start] != 0
            missing = prior + timedelta(days=1)
            while missing < day:
                if close_hour("XNYS", missing):
                    history.clear()
                    gaps[start] = True
                    break
                missing += timedelta(days=1)
        if len(history) >= 2:
            direction[start:end] = np.sign(history[-1] - history[-2])
        if end - start == (hour * 60 - 570) // 5:
            history.append(close[end - 1])
        else:
            # Never infer the closing price of a truncated session.
            history.clear()
        prior, prior_close = day, hour * 60 - 570
    return direction, gaps


def _half_hours(local, minute, values):
    # Unique 5-minute opens and a 25-minute span prove all six slots are present.
    ends = np.flatnonzero(minute % 30 == 25)
    ends = ends[ends >= 5]
    ends = ends[(local[ends] - local[ends - 5]) == pd.Timedelta(minutes=25)]
    chunks = values[ends[:, None] + np.arange(-5, 1)]
    return ends, np.column_stack((chunks[:, 0, 0], chunks[:, :, 1].max(axis=1),
                                  chunks[:, :, 2].min(axis=1), chunks[:, -1, 3],
                                  chunks[:, :, 4].sum(axis=1)))


def _histogram(close):
    x = pd.Series(close)
    fast = x.ewm(span=12, adjust=False, min_periods=12).mean()
    slow = x.ewm(span=26, adjust=False, min_periods=26).mean()
    dif = fast - slow
    return (dif - dif.ewm(span=9, adjust=False, min_periods=9).mean()).to_numpy()


@dataclass(frozen=True)
class _Point:
    side: int       # -1 bottom, +1 top
    price: float
    raw: int        # original position of the relevant price extreme
    rank: int       # position in the compressed sequence


class _Swings:
    """Only the latest endpoint extends. Previously emitted decisions stay frozen."""
    def __init__(self, histogram, minimum):
        self.points = []
        self.minimum = minimum
        self.histogram = histogram
        self.mass = {s: np.cumsum(np.maximum(0, s * np.nan_to_num(histogram))) for s in (-1, 1)}

    def accept(self, point):
        """Return True for a newly completed leg, never for a same-side extension."""
        last = self.points[-1] if self.points else None
        if not last:
            self.points.append(point)
            return False
        if point.side * (point.price - last.price) <= 0:
            return False
        if point.side == last.side:
            self.points[-1] = point
            return False
        if point.rank - last.rank + 1 < self.minimum:
            return False
        self.points.append(point)
        return True

    def divergence(self):
        if len(self.points) < 4:
            return False
        a, b, c, d = self.points[-4:]
        if not np.isfinite(self.histogram[a.raw]) or d.side * (d.price - b.price) <= 0:
            return False
        mass = self.mass[d.side]
        # Opposite turning point excluded, current turning point included.
        return 0 < mass[d.raw] - mass[c.raw] < mass[b.raw] - mass[a.raw]

    def structure(self):
        if len(self.points) < 4:
            return 0, None
        a, b, c, d = self.points[-4:]
        sign = d.side
        segment = sign if sign * (c.price - a.price) > 0 and sign * (d.price - b.price) > 0 else 0
        # The three legs alternate, so their intersection is bounded by
        # the higher of the two troughs and the lower of the two peaks.
        low = max(p.price for p in (a, b, c, d) if p.side < 0)
        high = min(p.price for p in (a, b, c, d) if p.side > 0)
        return segment, (low, high) if low < high else None


def _five_minute(local, values, out):
    """Three-bar pivots without containment on the lower timeframe."""
    hi, lo = values[:, 1], values[:, 2]
    swings = _Swings(_histogram(values[:, 3]), 2)
    # A high and a low must both turn in the same direction.
    up = (np.diff(hi) > 0) & (np.diff(lo) > 0)
    down = (np.diff(hi) < 0) & (np.diff(lo) < 0)
    contiguous = (local[2:] - local[:-2]) == pd.Timedelta(minutes=10)
    out["top5"][2:] = up[:-1] & down[1:] & contiguous
    out["bottom5"][2:] = down[:-1] & up[1:] & contiguous
    for i in np.flatnonzero(out["bottom5"] | out["top5"]):
        side = 1 if out["top5"][i] else -1
        point = _Point(side, (hi if side > 0 else lo)[i - 1], i - 1, i - 1)
        if swings.accept(point) and swings.divergence():
            name = "bear5" if side > 0 else "bull5"
            out[name + "_event"][i] = True
    # Measure age from the most recent confirmation at or before each close.
    positions = np.arange(len(local))
    for name in ("bull5", "bear5"):
        last = np.maximum.accumulate(np.where(out[name + "_event"], positions, -1))
        age = local - local[np.maximum(last, 0)]
        out[name][:] = (last >= 0) & (age < pd.Timedelta(minutes=30))


@dataclass
class _Range:
    high: float
    low: float
    peak: int
    trough: int


def _compress(ranges, bars, i):
    """Return a confirmed pivot only on appending a non-containing right range."""
    high, low = bars[i, 1:3]
    if ranges:
        prev = ranges[-1]
        if (high <= prev.high and low >= prev.low) or (high >= prev.high and low <= prev.low):
            up = prev.high > ranges[-2].high if len(ranges) > 1 else bars[i, 3] >= bars[i - 1, 3]
            if (up and high >= prev.high) or (not up and high <= prev.high):
                prev.high, prev.peak = high, i
            if (up and low >= prev.low) or (not up and low <= prev.low):
                prev.low, prev.trough = low, i
            return None
    ranges.append(_Range(high, low, i, i))
    if len(ranges) < 3:
        return None
    left, pivot, right = ranges[-3:]
    rank = len(ranges) - 2
    if (pivot.high > max(left.high, right.high) and pivot.low > max(left.low, right.low)):
        return _Point(1, pivot.high, pivot.peak, rank)
    if (pivot.high < min(left.high, right.high) and pivot.low < min(left.low, right.low)):
        return _Point(-1, pivot.low, pivot.trough, rank)
    return None


def _setups(ends, bars, out, minimum):
    histogram = _histogram(bars[:, 3])
    out["macd30"][ends] = histogram
    out["ready30"][ends] = True
    swings = _Swings(histogram, minimum)
    ranges = []
    center = first_low = breakout = None
    crossed, held_wick = -1, False
    for i, row in enumerate(ends):
        low, close = bars[i, 2:4]
        if center is not None:
            out["center_low"][row], out["center_high"][row] = center
        if first_low is not None and low < first_low:
            first_low = None
        if breakout is not None:
            if close < breakout[1]:
                breakout = None
            elif low < breakout[1]:
                held_wick = False
        if breakout is None and center and bars[i - 1, 3] <= center[1] < close:
            breakout, crossed, held_wick = center, i, True
            out["breakout30"][row] = True

        point = _compress(ranges, bars, i)
        if point is None:
            continue
        out["bottom30" if point.side < 0 else "top30"][row] = True
        if not swings.accept(point):
            continue
        out["stroke30"][row] = point.side
        segment, candidate = swings.structure()
        out["segment30"][row] = segment
        divergent = swings.divergence()
        if divergent:
            out["div30"][row] = -point.side
        if point.side < 0:
            if first_low is not None:
                out["buy2"][row], out["stop2"][row] = True, first_low
                first_low = None
            if divergent and center and point.price < center[0] and low >= point.price:
                first_low = point.price
                out["buy1"][row], out["stop1"][row] = True, first_low
            if breakout and swings.points[-2].raw >= crossed:
                out["center_low"][row], out["center_high"][row] = breakout
                out["buy3_close"][row] = True
                out["buy3"][row] = held_wick
                out["stop3"][row] = out["stop3_close"][row] = breakout[1]
                breakout = None
        elif divergent and center and point.price > center[1]:
            out["exit"][row] = True
        if candidate is not None:
            center = candidate


def features(bars: pd.DataFrame, *, min_stroke=5) -> pd.DataFrame:
    """Return same-index decision features. Numeric half-hour diagnostics are sparse.

    ready30 marks every complete half-hour. stroke30/segment30 encode +1 up,
    -1 down, 0 absent. div30 encodes +1 bullish, -1 bearish. center_high/low
    report the reference used for that decision, including the frozen retest
    center. stop3 is shared by both third-entry variants. bull5 and bear5 are
    filters valid for six regular 5m bars including the confirmation bar.
    """
    if type(min_stroke) is not int or min_stroke < 3:
        raise ValueError("每筆最少須包含三根去包含後的 K 線，請使用整數。")
    local, minute, values = _validate(bars)
    n = len(bars)
    out = {name: np.zeros(n, dtype=bool) for name in (
        "ready30", "bottom30", "top30", "bottom5", "top5", "bull5", "bear5", "bull5_event",
        "bear5_event", "breakout30", "buy1", "buy2", "buy3", "buy3_close", "exit")}
    out.update({name: np.zeros(n, dtype=np.int8) for name in ("stroke30", "segment30", "div30")})
    out.update({name: np.full(n, np.nan) for name in (
        "macd30", "center_high", "center_low", "stop1", "stop2", "stop3", "stop3_close")})
    daily, gaps = _sessions(local, minute, values[:, 3])
    out["daily_up"], out["daily_down"] = daily > 0, daily < 0
    # Reset all intraday state after a data hole. A missing interval could have
    # invalidated the retest, and its high, low or MACD cannot be reconstructed.
    boundaries = np.r_[0, np.flatnonzero(gaps), n]
    for start, end in zip(boundaries, boundaries[1:]):
        if end - start < 3:
            continue
        window = slice(start, end)
        view = {k: v[window] for k, v in out.items()}
        _five_minute(local[window], values[window], view)
        ends, half_hours = _half_hours(local[window], minute[window], values[window])
        _setups(ends, half_hours, view, min_stroke)
    return pd.DataFrame(out, index=bars.index)
