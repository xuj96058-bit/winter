"""Phase 10 frozen-intent stress replays and optional, offline fill reconciliation."""
from __future__ import annotations

from collections import defaultdict
import re

from ..protocol import SEED, digest
from .ten_exec_book import Account, Market
from .ten_exec_cost import SCENARIOS, spec, valid


STRESSED = ("A", "B", "C", "D", "F")
PRIVATE = frozenset(("ledger", "slots", "daily", "orders", "decisions", "attribution", "daily_returns"))


def tie_key(symbol, clock):
    """Same deterministic equal-score ordering as replay.Tape.offers."""
    return (int(digest([SEED, str(symbol)])[:8], 16) ^ (int(clock) * 2654435761)) % 4294967291


def public(book):
    """Compact metrics and commitments. No symbol-level or event-level payload."""
    out = {k: v for k, v in book.items() if k not in PRIVATE and k != "scenarios"}
    if "scenarios" in book:
        out["scenarios"] = {key: public(row) for key, row in book["scenarios"].items()}
    return out


def detail(book):
    """Serialisable full audit, retaining all instructions and actual holdings.

    E controls and reduced runs retain their summaries and evidence digests only.
    """
    row = {k: v for k, v in book.items() if k != "scenarios"}
    if "slots" in row:
        row["slots"] = {str(clock): slot for clock, slot in row["slots"].items()}
    if "scenarios" in book:
        row["scenarios"] = {k: detail(v) for k, v in book["scenarios"].items()}
    return row


def _phase9(market, scores, variant, tick):
    # This independently replans with the original Phase 9 choices. It must
    # not acquire the new pre-decision cost-history filter or frozen budgets.
    old, _, _ = market.tape.run(scores, method=variant, tick=tick)
    matched = bool(old["matched"] and not old["rejected"].get("no_fill"))
    fields = ("trades", "intents", "cost", "turnover", "stale_marks", "quality_issues",
              "unresolved", "rejected", "trades_sha256", "curve_sha256")
    out = {k: old[k] for k in fields}
    out.update(basis="phase9_independent", matched=matched, cost_bps=market.cfg["cost_bps"])
    for k in ("net", "gross", "drawdown", "positive_folds", "fold_returns", "concentration"):
        out[k] = old[k] if matched else None
    return out


def evaluate(events, panel, predictions, witness, cfg, plan, *, tick=lambda: None, reduced=False):
    """Run independent baseline accounts and replay each one's frozen orders.

    No event target is used. Witness names remain excluded. A stress book has
    its own inventory and buying power, but never scans for substitute orders.
    Delay is compared with *exactly* the surviving intent subset.
    """
    requested = (plan["primary"], plan["control"])
    if (not predictions.columns.is_unique or "fold" not in predictions
            or not predictions.index.equals(events.index)
            or not all(k in predictions and k != "fold" for k in requested)):
        raise ValueError("成交重播需要對齊的訊號、分段、主案及對照。")
    market = Market(events, panel, predictions["fold"], witness, cfg)
    variants = requested if reduced else [k for k in predictions if k != "fold"]
    books = {}
    for variant in variants:
        tick()
        scores = predictions[variant].to_numpy(dtype=float)
        compact = reduced or variant.startswith("E_")
        base = Account(market, variant, "base", compact=compact).run(market.offers(scores, variant), tick)
        books[variant] = base
        if reduced or variant not in STRESSED:
            continue
        base["phase9"] = _phase9(market, scores, variant, tick)
        scenarios = {}
        for key in SCENARIOS:
            tick()
            account = Account(market, variant, key, frozen=base["decisions"])
            stress = account.run(None, tick)
            if stress["intent_digest"] != base["intent_digest"]:
                raise ArithmeticError("壓測更改了基準買入意圖。")
            if key == "delay":
                subset = [x for batch in account.schedule.values() for x in batch]
                if account.boundary:
                    paired = Account(market, variant, "base", frozen=subset, compact=True).run(None, tick)
                else:
                    paired = base
                stress["paired_base"] = public(paired)
                stress["comparable_digest"] = digest(subset)
                stress["paired_evaluable"] = bool(
                    stress["matched"] and paired["matched"] and stress["trades"] and paired["trades"])
            scenarios[key] = stress
        base["scenarios"] = scenarios
    return {"variants": books, "spec": spec()}


def _tca_report(book):
    """Translate adjusted quantities back to quoted units strictly after settlement."""
    if (book.get("basis") != "independent" or book.get("scenario") != "base"
            or not book.get("matched") or "orders" not in book or "decisions" not in book
            or digest(book["orders"]) != book.get("execution_digest")
            or digest(book["decisions"]) != book.get("intent_digest")):
        raise ValueError("只能核對已完整結算且保留原始委託的獨立基準。")
    group = book["variant"]
    dates = defaultdict(dict)
    excluded = 0
    for row in book["orders"]:
        if not row["requested"]:
            continue
        factor = row["conversion"]
        if factor is None or not valid(factor):
            excluded += 1
            continue
        symbol = row["symbol"]
        if not re.fullmatch(r"[A-Z0-9][A-Z0-9.~-]{0,31}", symbol):
            raise ValueError("核對標的識別碼格式錯誤。")
        if symbol in dates[row["day"]]:
            raise ValueError("同日同股重複委託，不能合併核對。")
        leg = {k: row[k] / factor for k in ("requested", "filled", "cap", "effective_adv")}
        leg.update(opening_price=row["opening_price"] * factor,
                   lagged_sigma=row["lagged_sigma"], spread_bps=row["spread_bps"])
        dates[row["day"]][symbol] = leg
    if not dates:
        raise ValueError("沒有可換算為未復權報價單位的成交。")
    events = [{}]  # Evidence forward's first record is a non-trading registration.
    for day, legs in sorted(dates.items()):
        events.append(dict(day=day, settled={group: {"base": {"legs": legs}}}))
    data = dict(id=book["intent_digest"], head=book["execution_digest"], events=events,
                plan=dict(groups=[group], rates=spec()["rates"]))
    return data, excluded


def template(book):
    """De-identified, blank CSV. Does not output simulated fills as observations."""
    from ... import evidence_forward_tca
    report, _ = _tca_report(book)
    return evidence_forward_tca.template(report, book["variant"])


def reconcile(book, raw_csv):
    """Validate and compare self-reported quotes. No order or strategy is changed."""
    from ... import evidence_forward_tca
    report, excluded = _tca_report(book)
    result = evidence_forward_tca.reconcile(report, book["variant"], raw_csv)
    result.update(excluded_conversion=excluded, price_basis="quoted_inferred_from_close_ratio")
    return result
