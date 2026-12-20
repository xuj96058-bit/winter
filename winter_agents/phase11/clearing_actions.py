"""Opening entitlements and the separate release of usable USD. No data access."""
from __future__ import annotations

from copy import deepcopy
from datetime import time
import math

from .clearing_lots import name, number, portions, quantity, stamp


KINDS = ("dividend", "split", "halt", "resume", "delist", "cash", "liquidation", "exchange")


def known_at_open(row, day):
    """An explicit announcement time overrides a conflicting same-day flag."""
    known = row.get("known_on")
    legal = row.get("legal_effective", day)
    if not stamp(known) or known > day or not stamp(legal) or legal > day:
        return False
    if known < day:
        return True
    if row.get("before_open") is not True:
        return False
    published = row.get("published_et")
    if published is None:
        return True  # independently certified before-open notice
    try:
        observed = time.fromisoformat(published)
    except (TypeError, ValueError):
        return False
    return observed.tzinfo is None and observed < time(9, 30)


def ordered(actions, day, seen):
    """A dividend and split together use cash per pre-split legal share."""
    batch = list(actions or ())
    ids, symbols = set(), {}
    for row in batch:
        if (not isinstance(row, dict) or not name(row.get("symbol"))
                or not isinstance(row.get("id"), str) or not row["id"].strip()
                or row["id"] in seen or row["id"] in ids or row.get("kind") not in KINDS
                or row.get("effective") != day):
            raise ValueError("公司行動代號、類別、生效日或唯一識別碼無效。")
        ids.add(row["id"])
        kinds = symbols.setdefault(row["symbol"], set())
        if row["kind"] in kinds or (kinds and not (kinds | {row["kind"]}) <= {"split", "dividend"}):
            raise ValueError("同一生效日有重複或先後次序不明的公司行動。")
        kinds.add(row["kind"])
    for row in batch:
        if row["kind"] == "exchange" and row.get("successor") in symbols:
            raise ValueError("換股後繼代號同日另有公司行動，順序未確認。")
    return sorted(batch, key=lambda x: (KINDS.index(x["kind"]), x["symbol"]))


class Actions:
    """Mixin for Account. Facts at the open can use only prior-close unit factors."""

    def _basis_for(self, s):
        return self._basis.get(s, self.basis)

    def _factor(self, symbol, row, field, basis):
        observed = 1. if basis == "raw" else self._factors.get(symbol)
        if basis == "adjusted" and field == "old_factor" and row.get("last_trade"):
            last, frozen = self._last_factors.get(symbol, (None, None))
            if not stamp(last) or last != row["last_trade"] or last >= self.day:
                return None
            observed = frozen
        explicit = row.get(field)
        if explicit is None:
            return observed
        if not number(explicit, positive=True) or (observed is not None and not math.isclose(
                explicit, observed, rel_tol=1e-9, abs_tol=1e-12)):
            return None
        return float(explicit)

    def _block(self, event, reason):
        s = event["symbol"]
        self._status[s] = reason
        event["status"] = "frozen"
        if "reason" in event:
            event["source_reason"] = event["reason"]
        event["reason"] = reason
        if s in self._lots or s in self._buys:
            self._issue(reason, s)

    def _accrue(self, event, amount, available):
        if not amount:
            return
        if not number(amount, positive=True):
            raise ArithmeticError("公司行動金額無效。")
        if not stamp(available) or available < self.day:
            available = None
            self._issue("payment_date_unknown", event["symbol"])
        event.update(accrued=amount, available_on=available)
        self._dues.append(dict(id=event["id"], symbol=event["symbol"], amount=amount,
                               effective=self.day, available_on=available))

    def _release(self):
        pending = []
        for right in self._dues:
            if right["available_on"] is None or right["available_on"] > self.day:
                pending.append(right)
                continue
            self.cash += right["amount"]
            self._events.append(dict(day=self.day, kind="release", status="available",
                                     released=right["amount"], **right))
        self._dues = pending

    def _exchange(self, row, event, lots, qty, factor, dollars):
        s, dest = row["symbol"], row.get("successor")
        ratio, basis = row.get("ratio"), row.get("successor_basis", "raw")
        fraction, tradable = row.get("fraction", "keep"), row.get("tradable_on")
        if (not name(dest) or dest == s or not number(ratio, positive=True)
                or basis not in ("raw", "adjusted") or fraction not in ("keep", "cash")
                or (dest in self._lots and basis != self._basis_for(dest))
                or (tradable is not None and (not stamp(tradable) or tradable < self.day))):
            return self._block(event, "exchange_terms_unknown")
        dest_factor = self._factor(dest, row, "successor_factor", basis)
        if dest_factor is None:
            return self._block(event, "successor_factor_unknown")
        legal = qty / factor * float(ratio)
        if not number(legal, positive=True):
            return self._block(event, "exchange_quantity_unknown")
        remainder = 0.
        if fraction == "cash":
            # Whole legal shares are determined for the entire account, before
            # distributing the entitlement among the predecessor tax lots.
            if abs(legal-round(legal)) <= 8 * math.ulp(legal):
                legal = float(round(legal))
            remainder = legal - math.floor(legal)
            if remainder and not number(row.get("fraction_price"), positive=True):
                return self._block(event, "fraction_price_unknown")
        fractional_cash = remainder * float(row["fraction_price"]) if remainder else 0.
        dollars += fractional_cash
        new_units = (legal-remainder) * dest_factor
        event.update(successor=dest, successor_factor=dest_factor, successor_basis=basis,
                     ratio=float(ratio), tradable_on=tradable, fraction=fraction,
                     fractional_shares=remainder, fractional_cash=fractional_cash)
        if not new_units:
            return self._retire(event, lots, qty, dollars, row.get("available_on"))
        if tradable is None:
            self._issue("tradable_date_unknown", dest)
        carried = max(0., qty * self._marks[s] - dollars)
        existing = quantity(self._lots.get(dest, ()))
        # Last known value is retained only as an explicitly invalid diagnostic
        # if the successor's own closing mark is absent.
        self._marks[dest] = (self._marks.get(dest, 0.) * existing + carried) / (existing + new_units)
        self._basis[dest] = basis
        for lot, amount in zip(lots, portions(dollars, [x.units for x in lots])):
            lot.income += amount
            lot.resize(new_units / qty)
            if tradable is None or lot.tradable is None:
                lot.tradable = None
            else:
                lot.tradable = max(lot.tradable, tradable)
            if lot.sell:
                lot.reason = "exchange_exit"
        self._lots.setdefault(dest, []).extend(lots)
        del self._lots[s]
        self._status[s] = "retired"
        event.update(status="converted", quantity_change={s: -qty, dest: new_units})
        self._accrue(event, dollars, row.get("available_on"))

    def _retire(self, event, lots, qty, dollars, available):
        s = event["symbol"]
        for lot, amount in zip(lots, portions(dollars, [x.units for x in lots])):
            self._closed.append(lot.close(s, self.day, self._index, lot.units, amount, 0.,
                                          event["kind"], event_id=event["id"]))
        self._status[s] = "retired"
        del self._lots[s]
        event.update(status="retired", quantity_change={s: -qty})
        self._accrue(event, dollars, available)

    def _apply(self, row):
        s, kind = row["symbol"], row["kind"]
        known, source = row.get("known_on"), row.get("source")
        prior = known_at_open(row, self.day)
        confirmed = row.get("confirmed") is True
        basis = self._basis_for(s)
        event = dict(day=self.day, effective=self.day, id=row["id"], kind=kind, symbol=s,
                     known_on=known if stamp(known) else None, confirmed=confirmed, basis=basis,
                     source=source if isinstance(source, str) else None,
                     before_open=row.get("before_open") is True, known_at_open=prior)
        for key in ("references", "legal_effective", "last_trade", "published_et", "locked",
                    "reason", "conditional", "settlement_assumption", "fraction_assumption"):
            if key in row:
                event[key] = deepcopy(row[key])
        self._events.append(event)
        self._seen.add(row["id"])
        if kind in ("dividend", "split") and basis == "adjusted":
            event["status"] = "included_in_adjusted_price"
            return
        if not prior or not confirmed or not isinstance(source, str) or not source.strip():
            return self._block(event, "unconfirmed_action")
        if kind not in ("halt", "delist") and row.get("locked") is True:
            return self._block(event, "locked_action")
        if kind in ("halt", "delist", "resume"):
            if kind == "resume":
                if self._status.get(s) == "halt":
                    del self._status[s]
                elif s in self._status:
                    return self._block(event, "unresolved_identity")
            else:
                self._status[s] = kind
                if kind == "delist" and s in self._lots:
                    self._issue("unresolved_delisting", s)
            event["status"] = kind
            return
        lots = self._lots.get(s, [])
        qty = quantity(lots)
        if not qty:
            if kind in ("cash", "exchange", "liquidation"):
                self._status[s] = "retired"
            event["status"] = "no_entitlement"
            return
        if kind == "split":
            ratio = row.get("ratio")
            if not number(ratio, positive=True):
                return self._block(event, "split_ratio_unknown")
            ratio = float(ratio)
            for lot in lots:
                lot.resize(ratio)
            self._marks[s] /= ratio
            event.update(status="split", ratio=ratio, quantity_change={s: qty * (ratio-1.)})
            return
        factor = self._factor(s, row, "old_factor", basis)
        if factor is None:
            return self._block(event, "unit_factor_unknown")
        cash = row.get("cash", 0. if kind == "exchange" else None)
        if not number(cash, positive=kind in ("cash", "dividend")):
            return self._block(event, "cash_terms_unknown")
        dollars = qty / factor * float(cash)
        event.update(old_factor=factor, legal_units=qty/factor, cash=float(cash))
        if kind == "exchange":
            self._exchange(row, event, lots, qty, factor, dollars)
        elif kind == "dividend":
            for lot, amount in zip(lots, portions(dollars, [x.units for x in lots])):
                lot.income += amount
            event["status"] = "dividend"
            self._accrue(event, dollars, row.get("available_on"))
        else:
            self._retire(event, lots, qty, dollars, row.get("available_on"))
