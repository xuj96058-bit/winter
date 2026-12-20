"""Close-time disclosure research. Keep issuers, filers and dated security IDs distinct.

Read by release date inside the allowed window. Never assume that a reporting
period, transaction date, current issuer directory or revised statement was
public at the time of a decision. No percentages of institutional ownership
are inferred from counts of filings.
"""
from __future__ import annotations

from datetime import date

import numpy as np
import pandas as pd
import pyarrow.dataset as ds


XBRL = ("f_cash_assets", "f_debt_assets", "f_net_margin")
INSIDER = ("f_insider_flow20",)
INSTITUTIONS = ("f_13f_activity", "f_13f_breadth")


def _release(src, name, fields, days, **kwargs):
    return src.dataset(name, fields, days[0].date(), days[-1].date(), clock="available_on", **kwargs)


def _consistent(df, filed):
    return (
        df.cik.str.fullmatch(r"\d{10}", na=False) & df.cik.ne("0000000000")
        & df.accession.fillna("").str.strip().ne("")
        & (df.day <= df[filed]) & (df.available_on > df[filed])
    )


def _conflicts(history, key, value):
    """First date when one identifier had two *distinct* public counterparts."""
    pairs = history.sort_values("available_on").drop_duplicates([key,value])
    return pairs.loc[pairs.duplicated(key)].groupby(key,sort=False).available_on.min()


def _dates(keys, dates):
    # Reindex preserves NaT when the datetime lookup table has no entries.
    return dates.reindex(keys).set_axis(keys.index)


def _form4(src, days, ids, need_flow, linkage):
    """Use contemporaneous as-filed Form 4 symbol/CIK pairs as issuer evidence.

    Never infer an old alias by stripping the archived-issue suffix. When a
    second CIK is first seen, earlier decisions stand and later ones abstain.
    """
    identity, flow = [], []
    cols = ["symbol", "cik", "day", "accession", "form", "filing_day", "available_on"]
    if need_flow:
        cols += ["entry_id", "derivative", "direction", "code", "security", "shares", "price"]
    for b in _release(src, "form4", cols, days, ids=ids).to_batches():
        if not b.num_rows:
            continue
        src.tick()
        x = b.to_pandas(use_threads=False, date_as_object=False)
        x = x.loc[_consistent(x, "filing_day") & x.form.isin(["4", "4/A"])].copy()
        identity.append(x[["symbol", "cik", "accession", "available_on", "form"]].drop_duplicates())
        if need_flow:
            # Only the disclosed P/A and S/D non-derivative stock transactions.
            buy = (x.code == "P") & (x.direction == "A")
            sell = (x.code == "S") & (x.direction == "D")
            stock = x.security.str.contains(r"\b(?:common|ordinary)\b", case=False, na=False)
            ok = (buy | sell) & stock & (x.form == "4") & x.derivative.eq(False) & x.entry_id.notna()
            shares, price = x.shares.astype(float), x.price.astype(float)
            ok &= (shares > 0) & (price > 0)
            y = x.loc[ok, ["symbol", "cik", "available_on", "accession", "entry_id"]].copy()
            y["value"] = shares[ok] * price[ok]
            y["direction"] = np.where(buy[ok], 1., -1.)
            flow.append(y.loc[(y.value > 0) & np.isfinite(y.value)])
    events = {}
    if flow:
        values = pd.concat(flow, ignore_index=True)
        if values.duplicated(["accession", "entry_id"]).any():
            raise ValueError("Form 4 重複交易行未能核對。")
        events = dict(tuple(values.groupby("symbol", sort=False)))
    output = np.full((len(days), len(ids)), np.nan)
    seen = {}
    if not identity:
        return seen, output
    disclosures = pd.concat(identity, ignore_index=True).drop_duplicates().sort_values("available_on")
    conflicted = _conflicts(disclosures,"accession","cik")
    places = {s: j for j, s in enumerate(ids)}
    for sym, hist in disclosures.groupby("symbol", sort=False):
        issuer = hist.cik.iat[0]
        public = pd.DatetimeIndex(hist.available_on)
        pos = public.searchsorted(days, side="right") - 1
        ok = (pos >= 0) & ((days - public[pos]).days <= 365)
        # A second issuer on the ticker, or two issuers on one accession, makes
        # the link unreliable from the conflicting release onward.
        disputed = _dates(hist.accession,conflicted)
        # Do not connect the ticker to an older dispute until its own row arrives.
        disputed = disputed.where(~(disputed < hist.available_on),hist.available_on)
        conflicts = pd.concat([hist.available_on[hist.cik != issuer], disputed]).min()
        if pd.notna(conflicts):
            ok &= days < conflicts
            linkage["form4_conflict_symbols"] += 1
        linkage["form4_verified_symbols"] += int(ok.any())
        seen[sym] = (issuer, ok)
        if sym not in events:
            continue
        trades = events[sym]
        trades = trades.loc[trades.cik.eq(issuer)]
        k = days.searchsorted(trades.available_on)
        sums = np.zeros((len(days), 3))
        np.add.at(sums[:, 0], k, trades.value * trades.direction)
        np.add.at(sums[:, 1], k, trades.value)
        # A 4/A cannot be reliably mapped to its original rows. Quarantine
        # the window at publication instead of adding the revision a second time.
        sums[days.searchsorted(hist.available_on[hist.form.eq("4/A")]), 2] = 1
        signal, gross, amended = pd.DataFrame(sums).rolling(20).sum().to_numpy().T
        eligible = ok & (gross > 0) & (amended == 0)
        output[eligible, places[sym]] = signal[eligible] / gross[eligible]
    return seen, output


def _xbrl(src, days, ids, seen, out, linkage):
    """Same-accession, same-period USD ratios. Latest public vintage, no hindsight."""
    if not seen:
        return
    cols = ["symbol", "cik", "day", "period_start", "quarters", "accession", "form", "amount",
            "metric", "unit", "available_on", "filed_at", "accepted_utc"]
    names = ["assets", "cash", "long_term_debt", "revenue", "net_income"]
    condition = (ds.field("unit") == "USD") & ds.field("metric").isin(names)
    scanner = _release(src, "xbrl_metrics", cols, days, ids=list(seen), extra=condition)
    rows, identity = [], []
    for b in scanner.to_batches():
        if not b.num_rows:
            continue
        src.tick()
        x = b.to_pandas(use_threads=False, date_as_object=False)
        published = pd.to_datetime(x.accepted_utc.astype("string").str.slice(0, 10), errors="coerce")
        x["period_start"] = pd.to_datetime(x.period_start)
        forms = x.form.str.fullmatch(r"(?:10-Q|10-K|20-F|40-F)(?:/A)?", na=False)
        ids_ok = x.cik == x.symbol.map({s: v[0] for s, v in seen.items()})
        instant = x.metric.isin(names[:3]) & x.quarters.eq(0) & x.period_start.isna()
        quarter = (x.metric.isin(names[3:]) & x.quarters.eq(1)
                   & ((x.day - x.period_start).dt.days + 1).between(80, 101))
        valid = (_consistent(x, "filed_at") & forms & (instant | quarter)
                 & (x.accepted_utc.isna() | (x.available_on > published)))
        linkage["xbrl_mismatch_rows"] += int((valid & ~ids_ok).sum())
        identity.append(x.loc[valid,["accession","cik","available_on"]].drop_duplicates())
        x = x.loc[valid & ids_ok].copy()
        x["amount"] = x.amount.astype(float)
        x["period_start"] = x.period_start.fillna(x.day)
        rows.append(x.loc[np.isfinite(x.amount)])
    if not rows:
        return
    conflicted = _conflicts(pd.concat(identity,ignore_index=True),"accession","cik")
    linkage["xbrl_conflict_accessions"] = len(conflicted)
    raw = pd.concat(rows, ignore_index=True)
    if raw.empty:
        return
    key = ["symbol", "available_on", "day", "period_start", "quarters", "accession"]
    if raw.duplicated([*key, "metric"]).any():
        raise ValueError("申報文件中同一財務指標出現重複數值。")
    v = raw.pivot(index=key, columns="metric", values="amount").reindex(columns=names).reset_index()
    if v.empty:
        return
    assets, revenue = v.assets.where(v.assets > 0), v.revenue.where(v.revenue > 0)
    v["f_cash_assets"] = v.cash.where(v.cash >= 0) / assets
    v["f_debt_assets"] = v.long_term_debt.where(v.long_term_debt >= 0) / assets
    v["f_net_margin"] = v.net_income / revenue
    places = {s: j for j, s in enumerate(ids)}
    for (sym, q), g in v.groupby(["symbol", "quarters"], sort=False):
        # Do not regress the accounting clock if a later filing also supplies
        # trailing comparative periods. Conflicting same-date releases abstain.
        g = g.sort_values(["available_on", "day", "accession"])
        g = g.loc[g.day == g.day.cummax()].copy()
        g.loc[g.duplicated(["available_on", "day"], keep=False), list(XBRL)] = np.nan
        g = g.drop_duplicates("available_on", keep="last")
        pos = pd.DatetimeIndex(g.available_on).searchsorted(days, side="right") - 1
        ok = (pos >= 0) & seen[sym][1] & ((days - pd.DatetimeIndex(g.day)[pos]).days <= 200)
        if not conflicted.empty:
            conflict = pd.DatetimeIndex(_dates(g.accession,conflicted))[pos]
            ok &= conflict.isna() | (days < conflict)
        for name in (XBRL[:2] if q == 0 else XBRL[2:]):
            out[name][ok, places[sym]] = g[name].to_numpy()[pos[ok]]


def _first_reports(src, days):
    # Count the arrival of original public reports, not their eventual
    # amendments or the sum of their values (reporting units can differ).
    cols = ["cik", "accession", "day", "period_end", "filed_at", "available_on",
            "form", "amendment", "confidential_omitted", "agrees"]
    scan = _release(src, "checks13f", cols, days)
    df = scan.to_table().to_pandas(use_threads=False, date_as_object=False)
    valid = (_consistent(df, "filed_at") & (df.day == df.period_end) & df.day.dt.is_quarter_end
             & df.form.eq("13F-HR") & df.agrees.eq(True))
    for col in ("amendment", "confidential_omitted"):
        valid &= df[col].astype("string").str.upper().isin(["N", "0", "NO", "FALSE"])
    return (df.loc[valid].sort_values(["available_on", "accession"])
            .drop_duplicates(["cik", "day"], keep="first"))


def _quarter_links(src, days, ids, quarters, linkage):
    """Only identity metadata can precede the filing window, never a holding.

    Restricting the reference table to the selected tickers before checking
    uniqueness would hide other owners of a CUSIP. Retain identity conflicts
    from older directories, with no effect before they first became public.
    """
    cols = ["day", "available_on", "symbol", "cusip", "alternatives"]
    scan = src.dataset("cusip_reference", cols, date.min, days[-1].date(), clock="available_on")
    refs = scan.to_table().to_pandas(use_threads=False, date_as_object=False)
    refs = refs.loc[refs.day <= refs.available_on].copy()
    if refs.empty:
        return pd.DataFrame()
    # Use normalized names to find collisions. An invalid or ambiguous row can
    # veto a link, but never supply a new one.
    for field in ("symbol","cusip"):
        refs[field] = refs[field].astype("string").str.strip().str.upper().fillna("")
    selected = refs.symbol.isin(ids)
    if not selected.any():
        return pd.DataFrame()
    shared = _conflicts(refs,"cusip","symbol")
    multiple = _conflicts(refs,"symbol","cusip")
    uncertain = refs.loc[~refs.alternatives.eq(1).fillna(False) | refs.symbol.eq("")
                         | ~refs.cusip.str.fullmatch("[A-Z0-9]{9}",na=False)]
    direct = refs.loc[selected].sort_values("available_on").drop_duplicates("symbol").copy()
    direct["blocked_at"] = pd.concat([
        _dates(direct.symbol,multiple), _dates(direct.cusip,shared),
        _dates(direct.symbol,uncertain.groupby("symbol").available_on.min()),
        _dates(direct.cusip,uncertain.groupby("cusip").available_on.min()),
    ],axis=1).min(axis=1)
    linkage["cusip_candidate_symbols"] = len(direct)
    linkage["cusip_ambiguous_symbols"] = int(direct.blocked_at.notna().sum())
    linkage["cusip_shared_codes"] = int(shared.index.isin(refs.loc[selected,"cusip"]).sum())
    links = []
    for quarter in quarters:
        ok = (direct.available_on <= quarter) & (direct.blocked_at.isna() | (direct.blocked_at > quarter))
        links.append(direct.loc[ok,["symbol","cusip","blocked_at"]].assign(day=quarter))
    result = pd.concat(links, ignore_index=True)
    linkage["cusip_quarter_links"] = len(result)
    return result


def _institutional(src, days, ids, out, linkage):
    if src.missing("checks13f"):
        return "缺少可核對申報日期和原始持倉表的 checks13f。"
    reports = _first_reports(src, days)
    if reports.empty:
        return "本時段沒有通過核對的 13F 原始申報。"
    counts = np.bincount(days.searchsorted(reports.available_on), minlength=len(days))
    s = pd.Series(counts, dtype=float)
    s.iloc[:np.flatnonzero(counts)[0]] = np.nan
    n20, n126 = s.rolling(20).sum(), s.rolling(126).sum()
    out["f_13f_activity"][:] = (n20 / n126.where(n126 > 0)).to_numpy()[:, None]
    skipped = "只用全市場原始 13F 申報頻率，沒有當時已知且唯一的 CUSIP 對照可計算個股申報廣度。"
    if src.missing("cusip_reference", "holdings13f"):
        return skipped
    ref = _quarter_links(src, days, ids, reports.day.unique(), linkage)
    if ref.empty:
        return skipped
    cols = ["cik", "day", "accession", "filed_at", "available_on", "cusip", "shares"]
    filt = ((ds.field("share_unit") == "SH") & (ds.field("form") == "13F-HR")
            & (ds.field("option_side").is_null() | (ds.field("option_side") == "")))
    portfolio = _release(src, "holdings13f", cols, days, key="cusip",
                         ids=ref.cusip.unique(), extra=filt)
    entries = []
    for b in portfolio.to_batches():
        if b.num_rows:
            src.tick()
            g = b.to_pandas(use_threads=False, date_as_object=False)
            shares = g.shares.astype(float)
            entries.append(g.loc[(shares > 0) & np.isfinite(shares), cols[:-1]].drop_duplicates())
    if not entries:
        return skipped
    # First submissions count once per issuer even if several share rows appear.
    keys = ["cik", "day", "accession", "filed_at", "available_on"]
    valid = pd.concat(entries).merge(reports[keys], on=keys, validate="many_to_one")
    valid = valid.merge(ref, on=["day", "cusip"], validate="many_to_one").drop_duplicates(["accession", "symbol"])
    valid = valid.loc[valid.blocked_at.isna() | (valid.available_on < valid.blocked_at)]
    linkage["linked_13f_filings"] = len(valid)
    if valid.empty:
        return skipped
    for j, name in enumerate(ids):
        g = valid.loc[valid.symbol.eq(name)]
        if not g.empty:
            arrives = np.bincount(days.searchsorted(g.available_on), minlength=len(days))
            num = pd.Series(arrives, dtype=float).rolling(20).sum()
            values = (num.where(num > 0) / n20.where(n20 > 0)).to_numpy()
            # A ticker can become ambiguous during the 20-day rolling window.
            conflict = g.blocked_at.iat[0]
            ok = days < conflict if pd.notna(conflict) else slice(None)
            out["f_13f_breadth"][ok, j] = values[ok]
    return ""


def disclosures(src, selected, days, symbols, left, *, linkage=None):
    """Return optional features with distinct, explicit availability reasons."""
    result = {}
    if linkage is None:
        linkage = {}

    def empty(names):
        return {n: np.full((len(days), len(symbols)), np.nan) for n in names}

    def record(key, cols, reason):
        result[key] = ({k: x[left:] for k, x in cols.items()}, reason)

    if "form4" in selected or "xbrl" in selected:
        linkage.update(form4_conflict_symbols=0, form4_verified_symbols=0)
        seen = {}
        flow = empty(INSIDER)
        if "form4" in src.tables:
            seen, flow[INSIDER[0]] = _form4(src, days, symbols, "form4" in selected, linkage)
        if "form4" in selected:
            record("form4", flow, "" if seen else "無法核對當時的 Form 4 發行人與股票代號。")
        if "xbrl" in selected:
            linkage.update(xbrl_mismatch_rows=0, xbrl_conflict_accessions=0)
            values = empty(XBRL)
            reason = ""
            if not seen:
                reason = "缺少已公開的 Form 4 發行人佐證，不以現時股票代號追溯財報。"
            elif src.missing("xbrl_metrics"):
                reason = "缺少原始報告期財務指標。"
            else:
                _xbrl(src, days, symbols, seen, values, linkage)
            record("xbrl", values, reason)
    if "13f" in selected:
        linkage.update(cusip_candidate_symbols=0, cusip_ambiguous_symbols=0, cusip_shared_codes=0,
                       cusip_quarter_links=0, linked_13f_filings=0)
        values = empty(INSTITUTIONS)
        record("13f", values, _institutional(src, days, symbols, values, linkage))
    return result
