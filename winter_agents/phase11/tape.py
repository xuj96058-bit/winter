"""Materialize the execution calendar and committed successor identities. These prices never enter learning."""
from __future__ import annotations

from collections import Counter, defaultdict
from datetime import date
import hashlib
import math
import numpy as np
import pandas as pd

from ..alpha_lab import protocol
from ..alpha_lab.phase10.ten_exec_cost import Liquidity, WINDOW
from ..settlement_review import quote_check
from . import clearing_history
from .observations import dimensions

# The vendor security key can differ from the exchange symbol. Require a dated identity in all cases.
MAPPING = {"DWDP": "DD", "AET": "AET~201811"}
UNPROVEN = {"ACT", "IGT", "ENB"}
SUPPLEMENT = (("XEL", "2018-06-08"), ("FISV", "2025-11-12"))


def successors(names, days):
    chosen = set()
    for batch in clearing_history.calendar(names, days).values():
        for row in batch:
            if row["kind"] == "exchange" and row["successor"] not in UNPROVEN:
                key = row["successor"]
                chosen.add(MAPPING.get(key, key))
    return sorted(chosen - set(names))


def _identity(src, ids, dates):
    if not ids:
        return {}
    frame = src.read("us_identifiers", ["symbol", "index_ticker", "day", "through_day", "available_on"],
                     date.min, dates[-1].date(), ids=sorted(ids))
    return {s: f for s, f in frame.groupby("symbol", sort=False)}


def _stamp(mapping, key, exchange, at):
    f = mapping.get(key)
    if f is None:
        return None
    t = pd.Timestamp(at)
    active = f.loc[(f.day <= t) & (f.available_on <= t) & (f.through_day >= t)]
    if set(active.index_ticker) != {exchange.split("~")[0]}:
        return None
    return active[["day", "available_on"]].max(axis=1).min().date().isoformat()


def actions(src, names, sessions, scored, *, conditional):
    raw = clearing_history.calendar(names, scored, conditional=conditional)
    extra = successors(names, scored)
    dests = {MAPPING.get(x["successor"], x["successor"]) for rows in raw.values() for x in rows
             if x["kind"] == "exchange" and x["successor"] not in UNPROVEN}
    identity = _identity(src, dests, sessions)
    all_days = sessions.strftime("%Y-%m-%d").tolist()
    routes = {}
    checks = []
    for day, rows in raw.items():
        for item in rows:
            if item["kind"] != "exchange":
                continue
            ticker = item["successor"]
            key = MAPPING.get(ticker, ticker)
            first = None if ticker in UNPROVEN else _stamp(identity, key, ticker, day)
            note = dict(day=day, symbol=item["symbol"], ticker=ticker, security_key=key, identity_start=first,
                        verified=bool(first), candidate=key in names, settlement_only=key in extra)
            checks.append(note)
            if first is None:
                item.update(confirmed=False, locked=True, reason="接續代號未在入帳日前取得唯一的歷史身分。")
                continue
            item.update(successor=key)
            if key in names:
                # Account checks the previous closing conversion. Missing conversions cannot default to one.
                item["successor_basis"] = "adjusted"
            elif key in extra:
                if key in routes:
                    raise ValueError("同一外部接續證券有多個入帳起點。")
                routes[key] = (day, first, ticker)
                # Shares are counted in legal units at handoff. Subsequent marks are anchored total-return
                # units, not today's factor applied retrospectively to earlier open auctions.
                item["successor_basis"] = "raw"
                if conditional and item.get("tradable_on"):
                    cutoff = max(all_days.index(day)+2, int(np.searchsorted(all_days, first)) + WINDOW + 1)
                    sale = all_days[cutoff] if cutoff < len(all_days) else None
                    item.update(tradable_on=sale,
                                settlement_assumption=item["settlement_assumption"]+
                                "外部後繼證券另須滿足同身分至少二十一個已過交易日才允許賣出。")
                    note.update(earliest_sale=sale)
            else:
                raise ValueError("接續證券不屬於已批准的清算清單。")
    return raw, routes, checks


def _liquidity(panel, days):
    liq = Liquidity(panel, days)
    shape = liq.adv.shape
    ok = (np.isfinite(liq.adv) & (liq.adv > 0) & np.isfinite(liq.sigma)
          & (liq.sigma >= 0) & np.isfinite(liq.spread) & (liq.spread > 0))
    close = panel.close.to_numpy(float).reshape(shape)
    price = panel["_quote"].to_numpy(float).reshape(shape)
    with np.errstate(divide="ignore", invalid="ignore"):
        factor = price / close
    # Repeat the trailing formulas at t rather than looking at t+1's row.
    dollars = pd.DataFrame(price * panel.volume.to_numpy(float).reshape(shape)).where(lambda f: f > 0)
    vol = np.log(pd.DataFrame(close).where(lambda f: f > 0)).diff().rolling(WINDOW).std()
    high, low = [panel[k].to_numpy(float).reshape(shape) for k in ("high", "low")]
    spread = pd.DataFrame(np.where((high >= low) & (low > 0), high/low, np.nan))
    can_order = (np.isfinite(dollars.rolling(WINDOW).mean()) & np.isfinite(vol)
                 & np.isfinite(spread.rolling(WINDOW).median())).to_numpy()
    if not np.array_equal(ok[1:], can_order[:-1]):
        raise ValueError("成交依據未嚴格落後開盤一個收市。")
    return liq, factor, can_order


def _openings(f, keys):
    # Read the observed opening field without conditioning it on the rest of this session.
    # An incomplete daily row may still lead to an unverified close, never to a retroactive no-fill.
    visible = f.available_on.le(f.day) & f.aopen.gt(0) & np.isfinite(f.aopen)
    return f.loc[visible].set_index(["day", "symbol"]).aopen.reindex(keys).to_numpy(float)


def _external(src, dates, routes):
    if not routes:
        return {}, {}
    symbols = sorted(routes)
    columns = ["symbol", "day", "available_on", "aopen", "aclose", "ahigh", "alow", "close", "volume", "valid"]
    f = src.read("us_history", columns, dates[0].date(), dates[-1].date(), ids=symbols)
    if f.duplicated(["day", "symbol"]).any():
        raise ValueError("清算專用接續行情有重複鍵。")
    fields = ["aopen", "aclose", "ahigh", "alow", "volume", "close"]
    valid = (f.valid.eq(True) & f.available_on.le(f.day) & f[fields].gt(0).all(axis=1)
             & np.isfinite(f[fields]).all(axis=1) & f.alow.le(f[["aopen", "aclose"]].min(axis=1))
             & f.ahigh.ge(f[["aopen", "aclose"]].max(axis=1)))
    source = f.loc[valid].set_index(["day", "symbol"])[fields].rename(columns={
        "aopen":"open", "aclose":"close", "ahigh":"high", "alow":"low", "close":"_quote"})
    out, audit = defaultdict(dict), {}
    identity = _identity(src, symbols, dates)
    for key, (day, since, ticker) in sorted(routes.items()):
        keys = pd.MultiIndex.from_product([dates, [key]])
        p = source.reindex(keys).reset_index(drop=True)
        live = np.zeros(len(dates), dtype=bool)
        conflict = np.zeros_like(live)
        for row in identity[key].itertuples():
            visible = (dates >= max(row.day, row.available_on)) & (dates <= row.through_day)
            if row.index_ticker == ticker.split("~")[0]:
                live |= visible
            else:
                conflict |= visible
        ok = live & ~conflict & (dates >= pd.Timestamp(since))
        p.loc[~ok, :] = np.nan
        opens = np.where(ok, _openings(f, keys), np.nan)
        liq, factor, _ = _liquidity(p, dates)
        first = dates.get_loc(pd.Timestamp(day))
        anchor = factor[first, 0]
        audit[key] = dict(start=day, identity_start=since, first_close_known=bool(np.isfinite(anchor) and anchor > 0),
                          observations=int(p.close.iloc[first:].notna().sum()), settlement_only=True,
                          identity_gaps=int((~ok[first:]).sum()),
                          opening_hash=hashlib.sha256(np.asarray(opens, dtype="<f8").tobytes()).hexdigest(),
                          quote_hash=hashlib.sha256(p.to_numpy(dtype="<f8").tobytes()).hexdigest())
        for i in range(first, len(dates)):
            # The handoff close is used for valuation only. No same-day sale can reference its conversion.
            at = dates[i].date().isoformat()
            op = float(opens[i] * anchor) if i > first else None
            close = float(p.close.iat[i] * anchor)
            out[at][key] = quote(op, close, 1., liq.history(i, 0), dates[i-1].date().isoformat())
    return out, audit


def quote(op, close, factor, history, prior):
    def price(x):
        return float(x) if x is not None and math.isfinite(x) and x > 0 else None
    adv, sigma, spread = history or (None, None, None)
    return dict(open=price(op), close=price(close), unit_factor=price(factor),
                dollar_adv=adv, sigma=sigma, spread_bps=spread, history_day=prior)


def build(src, panel, scored, admitted, tick=lambda: None):
    dates, symbols = dimensions(panel)
    days = dates.strftime("%Y-%m-%d").tolist()
    if days[-len(scored):] != scored or days[0] == scored[0]:
        raise ValueError("帳戶交易日或暖機區間有誤。")
    if successors(symbols, scored) != list(admitted) or set(admitted) & set(symbols):
        raise ValueError("清算證券與可選股票未妥善隔離。")
    strict, routes, checks = actions(src, symbols, dates, scored, conditional=False)
    whatif, other, conditional = actions(src, symbols, dates, scored, conditional=True)
    if routes != other or not set(routes) <= set(admitted):
        raise ValueError("兩種到帳情境的身分有誤。")
    requests = [[s, d] for s, d in SUPPLEMENT if s in symbols and d in scored]
    marked, changes = quote_check.apply_close(panel.copy(), src, requests) if requests else (panel, [])
    if (not panel.drop(columns=["high", "low", "volume", "close", "_quote"]).equals(
            marked.drop(columns=["high", "low", "volume", "close", "_quote"])) or len(changes) != len(requests)):
        raise ValueError("補充結算資料改動了決策或開盤價。")
    # A validated supplemental close can mark shares and supply a lagged cost history for an existing sale.
    # The purchase filter uses the original source all the way through; an audit never becomes a new signal.
    liq, factor, _ = _liquidity(marked, dates)
    _, _, can_order = _liquidity(panel, dates)
    external, ext_note = _external(src, dates, routes)
    f = src.read("us_history", ["day", "symbol", "available_on", "aopen"],
                 dates[0].date(), dates[-1].date(), ids=list(symbols))
    if f.duplicated(["day", "symbol"]).any():
        raise ValueError("開盤報價主鍵重複。")
    raw = _openings(f, pd.MultiIndex.from_frame(panel[["day", "symbol"]])).reshape(factor.shape)
    previous = marked.open.to_numpy(float).reshape(factor.shape)
    if not np.array_equal(raw[np.isfinite(previous)], previous[np.isfinite(previous)]):
        raise ValueError("開盤報價與原始記錄不一致。")
    close = marked.close.to_numpy(float).reshape(factor.shape)
    tape, eligible = {}, {}
    for i in range(len(days)-len(scored), len(days)):
        if i % 32 == 0:
            tick()
        t = days[i]
        tape[t] = {s: quote(raw[i, j], close[i, j], factor[i, j], liq.history(i, j), days[i-1])
                   for j, s in enumerate(symbols)}
        tape[t].update(external.get(t, {}))
        eligible[t] = set(symbols[can_order[i]])
    terms = src.read("us_actions", ["day", "symbol", "split", "dividend", "available_on"],
                     date.fromisoformat(scored[0]), date.fromisoformat(scored[-1]), ids=list(symbols))
    if terms.duplicated(["day", "symbol"]).any():
        raise ValueError("重複的股息與拆股記錄。")
    # The adjusted price already incorporates ordinary distributions. No cash or extra shares are created.
    qa = dict(confirmed_ex_dates=int((terms.available_on <= terms.day).sum()),
              dividends=int(terms.dividend.gt(0).sum()), splits=int((terms.split.gt(0) & terms.split.ne(1)).sum()),
              separate_distribution_credit=False)
    audit = dict(original_names=len(symbols), supplemental=changes, identity=checks, conditional_identity=conditional,
                 opens_without_complete_ohlc=int((np.isfinite(raw) & ~np.isfinite(previous)).sum()),
                 opening_hash=hashlib.sha256(np.asarray(raw, dtype="<f8").tobytes()).hexdigest(),
                 successors=ext_note, adjustments=qa, tables=dict(src.used), scenarios=["strict", "conditional"],
                 strict_hash=protocol.digest(strict), conditional_hash=protocol.digest(whatif),
                 event_counts=dict(Counter(x["kind"] for batch in strict.values() for x in batch)),
                 terms=[x for batch in strict.values() for x in batch], no_new_signals=True,
                 pricing="原池以復權價入帳。外部接續股只可清算，入帳日按原價計一股，往後以當日封存比率重設復權路徑。")
    return tape, eligible, {"strict": strict, "conditional": whatif}, audit
