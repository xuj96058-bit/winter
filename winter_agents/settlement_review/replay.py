"""Read-only settlement sensitivity on a previously sealed Phase 10 instruction set."""
from __future__ import annotations

from collections import defaultdict
import math

import numpy as np

from ..alpha_lab.events import CLOCK
from ..alpha_lab.phase10 import ten_execution
from ..alpha_lab.phase10.ten_exec_book import Account, Market
from ..alpha_lab.phase10.ten_exec_cost import SCENARIOS
from ..alpha_lab.protocol import digest


_FIELDS = ("close", "high", "low", "volume", "_quote")
_COMMITMENTS = {"execution_digest": "orders", "trades_sha256": "ledger",
                "curve_sha256": "daily", "intent_digest": "decisions"}


def _check(condition, message):
    if not condition:
        raise ValueError(message)


def _difference(a, b):
    """Exact structural comparison apart from small numeric rounding differences."""
    if isinstance(a, dict) and isinstance(b, dict):
        if a.keys() != b.keys():
            return math.inf
        return max((_difference(v, b[k]) for k, v in a.items()), default=0.)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        if len(a) != len(b):
            return math.inf
        return max((_difference(x, y) for x, y in zip(a, b)), default=0.)
    if type(a) is float and type(b) is float:
        return abs(a-b) if math.isclose(a, b, abs_tol=1e-11, rel_tol=1e-12) else math.inf
    return 0. if type(a) is type(b) and a == b else math.inf


def _patches(panel, marked):
    _check(panel.columns.is_unique and panel.columns.equals(marked.columns)
           and panel.index.equals(marked.index) and set(_FIELDS) <= set(panel),
           "補充面板的證券日、欄位或次序不同。")
    fixed = [k for k in panel if k not in _FIELDS]
    _check(panel[fixed].equals(marked[fixed]), "不可改開盤價、成分、時鐘或訊號欄位。")
    old, new = (p[list(_FIELDS)].to_numpy(dtype=float) for p in (panel, marked))
    change = ~((old == new) | (np.isnan(old) & np.isnan(new)))
    _check(np.all(np.isnan(old[change]) & np.isfinite(new[change]) & (new[change] > 0)),
           "只可為缺失日線欄位補上有效正值，不可覆寫原有資料。")
    changed = change.any(axis=1)
    if not changed.any():
        return 0, None
    quotes = new[changed]
    close, high, low = quotes[:, :3].T
    _check(np.isfinite(quotes).all() and (quotes > 0).all()
           and np.all(low <= close * (1 + 1e-7)) and np.all(high >= close * (1 - 1e-7))
           and np.all(high >= low), "補充日線的價量不完整或最高最低價不符。")
    return int(changed.sum()), panel.day[changed].min().date().isoformat()


def _original(market, variant, saved, tick):
    """Recreate the original slot snapshots from the signed picks alone.

    No score or alternative candidate is supplied to the account. A new
    opening, changed eligibility, cash, position, clock or budget fails here.
    """
    selected = defaultdict(list)
    for x in saved["decisions"]:
        i = x["event"]
        _check(type(i) is int and 0 <= i < len(market.known) and market.known[i],
               "原始委託不在訊號日的可交易範圍內。")
        selected[int(market.entry_day[i])].append(i)
    baseline = Account(market, variant, "base").run(selected, tick)
    slots = {str(k): v for k, v in baseline["slots"].items()}
    error = max(_difference(slots, saved["slots"]),
                _difference(baseline["decisions"], saved["decisions"]))
    _check(math.isfinite(error), "原有現金、名額、候選或下單預算沒有重現。")
    return error


def _verify(saved, replayed, scenario):
    _check(saved.get("basis") == ("independent" if scenario == "base" else "frozen"),
           "封存帳戶的來源不符。")
    for signature, field in _COMMITMENTS.items():
        _check(digest(saved[field]) == saved[signature], "封存交易、持倉、日終或委託指紋不符。")
    # Frozen base reuses the independently checked original selection. The
    # separate Phase 9 comparison and delay's paired benchmark are not replayed.
    error = 0.
    for key, value in replayed.items():
        if key in ("basis", "slots") or key in _COMMITMENTS:
            continue
        _check(key in saved, "封存帳本缺少核對欄位。")
        delta = _difference(saved[key], value)
        _check(math.isfinite(delta), f"{scenario} 原面板未能重現封存的 {key}。")
        error = max(error, delta)
    return error


def _evidence(book, market, instructions):
    """Rebuild the dated audit trail independently of any final performance mask."""
    entries, auctions, closing = {}, defaultdict(list), defaultdict(list)
    missing = 0
    for order in book["orders"]:
        i, day = order["event"], order["step"] // CLOCK
        _check(i in instructions, "重播出現未登記的交易事件。")
        x = instructions[i]
        _check(order["clock"] == x["clock"] and order["symbol"] == x["symbol"],
               "重播改變了委託的證券或訊號時點。")
        if order["side"] == "buy":
            _check(i not in entries and order["step"] == x["start"] + CLOCK * int(book["scenario"] == "delay")
                   and 0 <= order["budget"] <= x["budget"] + 1e-12
                   and order["original_budget"] == x["budget"]
                   and order["notional"] + order["cost"] <= order["budget"] + 1e-12,
                   "重播重複買入、改動入場時點或超過原含費預算。")
            entries[i] = bool(order["filled"])
        # A same-day close can change only the ex-post quoted-unit conversion,
        # never an opening fill, its ADV, or the price paid that morning.
        auctions[day].append({k: v for k, v in order.items() if k != "conversion"})
        closing[day].append((i, order["conversion"]))
    _check(len(entries) == book["comparable_intents"], "重播遺漏原有委託。")
    for row in book["ledger"]:
        first = row["start"] // CLOCK
        end = row["finish"] // CLOCK if row["finish"] is not None else len(market.days)
        code = market.tape.codes[row["event"]]
        marks = market.tape.close[first:end, code]
        for idx in np.flatnonzero(~np.isfinite(marks) | (marks <= 0)):
            closing[first+int(idx)].append(("missing_mark", row["event"]))
            missing += 1
    _check(missing == book["stale_marks"], "持倉缺失估值的日期核對失敗。")
    for row in book["daily"]:
        # Account.report masks the entire net/gross series if any date cannot
        # settle. Compare actual state, not that retrospective disclosure mask.
        closing[row["index"]].append({k: v for k, v in row.items() if k not in ("net", "gross")})
    return entries, auctions, closing


def _case(old, new, before, after, first, instructions):
    left, op1, end1 = _evidence(before, old, instructions)
    right, op2, end2 = _evidence(after, new, instructions)
    _check(left.keys() == right.keys() and not any(fill and not left[i] for i, fill in right.items()),
           "補充資料新增了原帳戶未曾買入的交易。")
    changed = opening = kind = None
    for day in range(old.cfg["train_days"], len(old.days)):
        date = old.days[day]
        for label, a, b in (("open", op1[day], op2[day]), ("close", end1[day], end2[day])):
            if math.isfinite(_difference(a, b)):
                continue
            _check(first and (date > first or (date == first and label == "close")),
                   "重播在首個補充收市時點之前已經改動交易或估值。")
            if changed is None:
                changed, kind = date, label
            if label == "open" and opening is None:
                opening = date
    return dict(before=ten_execution.public(before), after=ten_execution.public(after),
                first_difference=changed, first_difference_at=kind, first_execution_difference=opening,
                same_intents=True, new_entries=0, budget_verified=True, prior_verified=True,
                lost_entries=sum(fill and not right[i] for i, fill in left.items()))


def compare(events, panel, marked, fold, witness, cfg, saved, tick=lambda: None):
    """Verify one sealed A/B/C/D/F journal, then vary only completed daily marks."""
    count, first = _patches(panel, marked)
    variant = saved.get("variant")
    _check(variant in ten_execution.STRESSED and set(saved.get("scenarios", {})) == set(SCENARIOS),
           "只接受具備五組壓測的封存 A、B、C、D 或 F 帳戶。")
    tick()
    old = Market(events, panel, fold, witness, cfg)
    new = Market(events, marked, fold, witness, cfg)
    _check(old.pool == new.pool and old.days == new.days and old.symbols == new.symbols,
           "補充帳戶改變了可用交易日或候選池。")
    # Keep selection and its history-coverage denominators at their original
    # vintage. Only the mark and the execution cost model see the completion.
    new.known = old.known
    new.history_excluded, new.history_eligible = old.history_excluded, old.history_eligible
    error = _original(old, variant, saved, tick)
    frozen = saved["decisions"]
    instructions = {x["event"]: x for x in frozen}
    _check(len(instructions) == len(frozen), "原委託含重複事件。")
    cases = {}
    for scenario in ("base", *SCENARIOS):
        tick()
        sealed = saved if scenario == "base" else saved["scenarios"][scenario]
        before = Account(old, variant, scenario, frozen=frozen).run(None, tick)
        error = max(error, _verify(sealed, before, scenario))
        after = Account(new, variant, scenario, frozen=frozen).run(None, tick)
        _check(before["intent_digest"] == after["intent_digest"] == saved["intent_digest"]
               and sealed["intent_digest"] == saved["intent_digest"], "重播更改了原始委託。")
        cases[scenario] = _case(old, new, before, after, first, instructions)
    return dict(original_verified=True, variant=variant, max_error=error, cases=cases,
                first_patch=first, patched_rows=count, intent_digest=saved["intent_digest"],
                frozen=True, research_only=True, execution_authorized=False)
