"""Historical issuer links, fiscal statements and SIC. All operations are as of a close."""
from __future__ import annotations

import numpy as np
import pandas as pd

from .filings_base import ACCESSION, CIK, FORM_WINDOW, YEAR_WINDOW, keys, sic_division
from .filings_pack import FORMS, TAGS


ANNUAL = tuple("f_" + name + suffix for name in TAGS for suffix in ("", "_change", "_yoy"))
LATEST = ("f_filing_cash_assets", "f_filing_liabilities_assets", "f_q_net_margin", "f_q_operating_margin")
FEATURES = (*ANNUAL, *LATEST)


def _counts(days, timestamps):
    x = np.sort(timestamps.to_numpy(dtype="datetime64[D]"))
    start = days - np.timedelta64(FORM_WINDOW, "D")
    return np.searchsorted(x, days, side="right") - np.searchsorted(x, start, side="right")


def identity(aliases, anchors, names, dates, tick=lambda: None):
    """Two original Form 4 accessions plus no conflicting CIK in a trailing year.

    A Form 4/A is never an additional confirmation. A new conflicting CIK,
    even on an amendment, is sufficient to quarantine the identity.
    """
    grid = pd.MultiIndex.from_product([dates, names], names=["day", "symbol"]).to_frame(index=False)
    shape = len(dates), len(names)
    ticks = np.full(shape, "", dtype=object)
    issuers = np.full(shape, "", dtype=object)
    conflicts = np.zeros(shape, bool)
    id_pos = {name: i for i, name in enumerate(names)}
    days = dates.to_numpy(dtype="datetime64[D]")
    valid = keys(anchors.cik, CIK) & keys(anchors.accession, ACCESSION)
    valid &= (anchors.day < anchors.available_on) & anchors.form.isin(("4", "4/A"))
    rows = anchors.loc[valid].sort_values("available_on")
    rows = rows.drop_duplicates(["ticker", "cik", "accession"])
    by_symbol = dict(tuple(rows.groupby("ticker", sort=False)))
    for n, row in enumerate(aliases.itertuples(index=False)):
        if n % 32 == 0:
            tick()
        if row.symbol not in id_pos or not row.ticker:
            continue
        j = id_pos[row.symbol]
        mask = (dates >= row.since) & (dates <= row.through_day)
        conflicts[:, j] |= mask & (ticks[:, j] != "") & (ticks[:, j] != row.ticker)
        ticks[mask, j] = row.ticker
        audit = by_symbol.get(row.ticker)
        if audit is None:
            continue
        recent = audit.loc[audit.day >= row.since]
        total = _counts(days, recent.available_on)
        for cik, records in recent.groupby("cik", sort=False):
            same = _counts(days, records.available_on)
            confirmed = _counts(days, records.loc[records.form == "4", "available_on"])
            ok = mask & (same == total) & (confirmed >= 2)
            conflicts[:, j] |= ok & (issuers[:, j] != "") & (issuers[:, j] != cik)
            issuers[ok, j] = cik
    grid["ticker"] = ticks.ravel()
    duplicate = grid.ticker.ne("") & grid.duplicated(["day", "ticker"], keep=False)
    failed = duplicate.to_numpy() | conflicts.ravel()
    grid.loc[failed, "ticker"] = ""
    issuers.ravel()[failed] = ""
    grid["cik"] = issuers.ravel()
    return grid, int(failed.sum())


def _ratio(a, b):
    return a / b if pd.notna(a) and pd.notna(b) and b > 0 else np.nan


def _valid_record(records):
    if len(records) != 1 or records[0].form.endswith("/A"):
        return None
    return records[0]


def _snapshot(cik, known, annual, disclosed):
    """A newer report supersedes a period. An amendment quarantines that period."""
    row = dict(cik=cik, available_on=disclosed, sector=None, sector_end=pd.NaT, report_end=pd.NaT)
    newest = _valid_record(known[max(known)])
    if newest:
        row.update(sector=sic_division(newest.sic), sector_end=newest.report_period,
                   f_filing_cash_assets=_ratio(newest.cash, newest.total_assets),
                   f_filing_liabilities_assets=_ratio(newest.total_liabilities, newest.total_assets))
        if newest.form == "10-Q" and newest.fp in ("Q1", "Q2", "Q3"):
            row.update(f_q_net_margin=_ratio(newest.net_income, newest.revenue),
                       f_q_operating_margin=_ratio(newest.operating_income, newest.revenue))
    if not annual:
        return row
    last = max(annual)
    regular = _valid_record(annual[last])
    if regular is None or regular.fp != "FY":
        return row
    row["report_end"] = last
    prior_period = max((p for p in annual if p < last), default=None)
    previous = None
    if prior_period is not None and 350 <= (last - prior_period).days <= 380:
        previous = _valid_record(annual[prior_period])
    for field in TAGS:
        value = getattr(regular, field)
        row["f_" + field] = value
        if previous is None or previous.fp != "FY" or pd.isna(value):
            continue
        prior = getattr(previous, field)
        if pd.notna(prior):
            row["f_" + field + "_change"] = value - prior
            if prior != 0:
                row["f_" + field + "_yoy"] = (value - prior) / abs(prior)
    return row


def _events(reports, tick):
    good = (keys(reports.cik, CIK) & keys(reports.accession, ACCESSION) & reports.form.isin(FORMS)
            & (reports.report_period <= reports.filed_at) & (reports.filed_at < reports.available_on)
            & (reports.accepted_et < reports.available_on))
    events = []
    for i, (cik, entry) in enumerate(reports[good].groupby("cik", sort=False)):
        if not i % 24:
            tick()
        known, annual = {}, {}
        items = entry.sort_values(["available_on", "report_period", "accession"])
        for row in items.itertuples(index=False):
            known.setdefault(row.report_period, []).append(row)
            if row.form.startswith("10-K"):
                annual.setdefault(row.report_period, []).append(row)
            events.append(_snapshot(cik, known, annual, row.available_on))
    frame = pd.DataFrame(events, columns=["cik", "available_on", "sector", "sector_end", "report_end", *FEATURES])
    return frame.drop_duplicates(["cik", "available_on"], keep="last")


def finance(grid, reports, tick=lambda: None):
    if not grid.day.is_monotonic_increasing or grid.duplicated(["day", "symbol"]).any():
        raise ValueError("財報必須依不重複的證券及交易日排列。")
    table = _events(reports, tick)
    src = grid[["day", "symbol", "cik"]].copy()
    src["day"] = src.day.astype("datetime64[ns]")
    if len(table):
        table["available_on"] = table.available_on.astype("datetime64[ns]")
        merged = pd.merge_asof(src, table.sort_values("available_on"), left_on="day",
                               right_on="available_on", by="cik", direction="backward")
        if (merged.available_on > merged.day).any():
            raise ArithmeticError("申報使用日越過交易日。")
    else:
        merged = src.copy()
        merged["sector"] = None
        merged["sector_end"] = merged["report_end"] = pd.NaT
        merged[list(FEATURES)] = np.nan
    age = (merged.day - merged.sector_end).dt.days
    annual_age = (merged.day - merged.report_end).dt.days
    merged.loc[~annual_age.between(0, YEAR_WINDOW), ["report_end", *ANNUAL]] = np.nan
    merged.loc[~age.between(0, YEAR_WINDOW), "sector"] = None
    merged.loc[~age.between(0, 185), list(LATEST)] = np.nan
    fx = merged[list(FEATURES)].astype(float)
    merged[list(FEATURES)] = fx.where(np.isfinite(fx))
    return merged[["day", "symbol", "sector", "report_end", *FEATURES]]
