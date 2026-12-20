"""Historical ticker conflicts for the sample ledger only.

The transitive union is deliberately conservative across the requested window.
Neither these aliases nor the existence of a later rename may enter a predictor,
security selection ranking, disclosure join, price lookup or order simulation.
"""
from __future__ import annotations

from datetime import date
import re

from ..continuous import samples


def _code(value):
    # samples._symbol stringifies its input. Never turn None or a NaN into
    # the perfectly plausible tickers NONE and NAN, or use a shared empty key.
    if not isinstance(value, str) or not value.isascii():
        return ""
    return samples._symbol(re.sub(r"~[0-9]{6}\Z", "", value.strip()))


def keys(name, alias_map) -> frozenset[str]:
    """Canonical conflict keys, including self. An invalid name has no keys."""
    code = _code(name)
    if not code:
        return frozenset()
    return alias_map.get(code, frozenset((code,)))


def aliases(root, lo: str, hi: str) -> dict[str, frozenset[str]]:
    """Connect historical and vendor names on intervals overlapping [lo, hi]."""
    import pyarrow.dataset as ds
    from .hub_io import Snapshot, iso

    first, last = iso(lo), iso(hi)
    if first > last:
        raise ValueError("證券代號核對時段不成立。")
    src = Snapshot(root)
    graph = {}
    for table, fields in (("us_identifiers", ("symbol", "index_ticker", "yahoo_ticker")),
                          ("us_segments", ("symbol", "vendor_code"))):
        if src.missing(table):
            continue
        # The interval can start well before lo. A missing endpoint provides
        # no evidence that the alias expired, so keep it for conflict checks.
        end = ds.field("through_day")
        scan = src.dataset(table, fields, date.min, last, extra=end.is_null() | (end >= first))
        for batch in scan.to_batches():
            for row in batch.to_pylist():
                names = {_code(row[col]) for col in fields} - {""}
                for name in names:
                    graph.setdefault(name, set()).update(names)

    # A renamed issue and a later reuse of its ticker can both be in the
    # requested window. Share one immutable set per connected component.
    result = {}
    for name in graph:
        if name in result:
            continue
        pending, component = [name], {name}
        while pending:
            unseen = graph[pending.pop()] - component
            pending.extend(unseen)
            component.update(unseen)
        group = frozenset(component)
        result.update(dict.fromkeys(component, group))
    return result
