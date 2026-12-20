"""Cross-confirmed historical issue links from public Form N-PORT disclosures.

An issuer's CIK alone does not distinguish classes of shares. Require the exact
historical ticker and same-period CUSIP, distinct registrants and accessions.
No fuzzy name matching and no contemporary ticker reference.
"""
from __future__ import annotations

import json
from pathlib import Path
import re

import numpy as np
import pandas as pd
import pyarrow.parquet as pq

from .filings_base import ACCESSION, CIK, SHA, as_day, digest, file_sha, keys, ticker


REPORT = ["accession_number", "filing_date", "report_date", "sub_type", "cik", "series_id", "source_sha256"]
ISSUE = ["holding_id", "issuer_title", "issuer_cusip", "asset_cat", "currency_code",
         "identifier_ticker", "identifier_isin", "issuer_type"]
# First session strictly after period end + 61 calendar days.
WAIT = 62
MIN_FUNDS = 2


def cusip_ok(value):
    """Validate the standard nine-character issue identifier, including check digit."""
    if not isinstance(value, str) or not re.fullmatch(r"[A-Z0-9]{8}[0-9]", value):
        return False
    if value[:6] in ("000000", "999999"):
        return False
    digits = [int(s, 36) * (1 + j % 2) for j, s in enumerate(value[:-1])]
    return (-sum(x // 10 + x % 10 for x in digits)) % 10 == int(value[-1])


def _isin_ok(isin, cusip):
    if not isin:
        return True
    if not re.fullmatch(r"[A-Z]{2}[0-9A-Z]{9}[0-9]", isin):
        return False
    if isin[:2] in ("US", "CA") and isin[2:-1] != cusip:
        return False
    digits = "".join(str(int(x, 36)) for x in isin)
    doubled = [int(x) * (1 + i % 2) for i, x in enumerate(digits[::-1])]
    return sum(x // 10 + x % 10 for x in doubled) % 10 == 0


def quarters(dates):
    """One comparable reference quarter, never an older quarter if coverage is absent."""
    ref = (dates - pd.Timedelta(days=WAIT)).normalize()
    return pd.DatetimeIndex([pd.offsets.QuarterEnd(0).rollback(d) for d in ref])


def _known_files(pack, tick):
    base = Path(pack).resolve()
    manifest = (base / "nport_manifest.json").resolve()
    if not manifest.is_relative_to(base):
        raise ValueError("N-PORT 來源路徑不符。")
    obj = json.loads(manifest.read_bytes())
    proofs, periods = {}, set()
    for receipt in obj["quarters"]:
        content = {k: receipt[k] for k in ("repository", "revision", "quarter", "files")}
        proof, period = receipt["source_sha256"], receipt["quarter"]
        if (digest(content) != proof or not re.fullmatch(r"\d{4}q[1-4]", period)
                or period in periods or not content["files"] or not content["repository"]
                or not re.fullmatch(r"[a-f0-9]{40}|[a-f0-9]{64}", content["revision"])
                or not all(re.fullmatch(SHA, f["sha256"]) for f in content["files"].values())):
            raise ValueError("N-PORT 來源季度或原始檔案指紋不符。")
        proofs[proof] = period
        periods.add(period)
    paths = {}
    for name in ("nport", "nport_reports"):
        path = (base / (name + ".parquet")).resolve()
        row = obj["files"][name]
        if (not path.is_relative_to(base) or file_sha(path, tick) != row["sha256"]
                or pq.ParquetFile(path).metadata.num_rows != row["rows"]):
            raise ValueError("N-PORT 投影檔案或列數與收據不符。")
        paths[name] = path
    return paths, proofs, periods, dict(files=obj["files"], manifest_sha256=file_sha(manifest, tick),
                                       quarters=sorted(periods))


def load(pack, tickers, days, tick):
    paths, proofs, periods, detail = _known_files(pack, tick)
    start, stop = quarters(days)[0], quarters(days)[-1]
    aliases = sorted(set(tickers) | {t.replace(".", "-") for t in tickers})
    criteria = [("report_date", ">=", start.date().isoformat()), ("report_date", "<=", stop.date().isoformat()),
                ("filing_date", "<", days[-1].date().isoformat())]
    filings = pd.read_parquet(paths["nport_reports"], columns=REPORT, filters=criteria, engine="pyarrow")
    issues = pd.read_parquet(paths["nport"], columns=REPORT + ISSUE,
                             filters=criteria + [("identifier_ticker", "in", aliases)], engine="pyarrow")
    for rows in (filings, issues):
        unique = rows[["source_sha256", "filing_date"]].drop_duplicates()
        reported = as_day(unique.filing_date).dt.to_period("Q").astype(str).str.lower()
        if not (unique.source_sha256.isin(proofs) & reported.eq(unique.source_sha256.map(proofs))).all():
            raise ValueError("申報的公開日期與原始季度指紋不符。")
    return filings, issues, periods, detail


def observations(reports, issues):
    """Original filings only. Stop each series' evidence at any later amendment."""
    form = reports[REPORT].drop_duplicates().copy()
    if form.accession_number.duplicated().any():
        raise ValueError("基金報告編號與發行時間不能唯一對應。")
    form["period"] = as_day(form.report_date)
    form["published"] = as_day(form.filing_date)
    series = keys(form.series_id, "S[0-9]{9}")
    # When an amendment identifies the registrant but not its series, retire
    # all of that registrant's affected quarter votes. Never infer a series.
    ambiguous = form.loc[~series & form.sub_type.eq("NPORT-P/A") & keys(form.cik, CIK)]
    stop = ambiguous.groupby(["cik", "period"], as_index=False).published.min()
    stop["stop"] = stop.published + pd.Timedelta(days=1)
    good = (keys(form.accession_number, ACCESSION) & keys(form.cik, CIK)
            & series & keys(form.source_sha256, SHA)
            & form.period.dt.is_quarter_end & (form.published >= form.period)
            & form.sub_type.isin(["NPORT-P", "NPORT-P/A"]))
    form = form.loc[good].sort_values(["published", "accession_number"])
    group = form.groupby(["cik", "series_id", "period"], sort=False)
    # Termination is effective only from the date the correction is public.
    form["until"] = group.published.shift(-1) + pd.Timedelta(days=1)
    form = form.loc[group.cumcount().eq(0) & form.sub_type.eq("NPORT-P")].copy()
    form["known"] = form.published + pd.Timedelta(days=1)
    if len(stop):
        form = form.merge(stop[["cik", "period", "stop"]], on=["cik", "period"], how="left", validate="many_to_one")
        form["until"] = form[["until", "stop"]].min(axis=1)
        form = form.loc[form.until.isna() | form.known.lt(form.until)]
    eligible = (issues.asset_cat.eq("EC") & issues.currency_code.eq("USD") & issues.issuer_type.eq("CORP")
                & issues.holding_id.notna() & issues.issuer_title.str.strip().ne(""))
    joined = issues.loc[eligible].merge(form, on=REPORT, validate="many_to_one")
    if joined.empty:
        return pd.DataFrame(columns=["ticker", "cusip", "period", "cik", "accession_number", "known", "until"])
    joined = joined.loc[~joined.duplicated(["accession_number", "holding_id"], keep=False)].copy()
    joined["cusip"] = joined.issuer_cusip.str.strip().str.upper()
    joined["isin"] = joined.identifier_isin.fillna("").str.strip().str.upper()
    joined["ticker"] = joined.identifier_ticker.map(ticker)
    codes = joined[["cusip", "isin"]].drop_duplicates()
    valid = [cusip_ok(c) and _isin_ok(i, c) for c, i in codes.itertuples(index=False, name=None)]
    consistent = joined.merge(codes.loc[valid], on=["cusip", "isin"], validate="many_to_one")
    keep = ["ticker", "cusip", "period", "cik", "accession_number", "known", "until",
            "holding_id", "published", "source_sha256"]
    return consistent.loc[consistent.ticker.ne(""), keep].drop_duplicates()


def _votes(rows, days):
    """Count a registrant once even if it has several series or holdings."""
    pairs = rows[["ticker", "cusip"]].drop_duplicates().reset_index(drop=True)
    votes = rows.merge(pairs.reset_index(names="pair"), on=["ticker", "cusip"], validate="many_to_one")
    voters = votes[["pair", "cik"]].drop_duplicates().reset_index(drop=True)
    ix = votes.merge(voters.reset_index(names="voter"), on=["pair", "cik"], validate="many_to_one")
    offsets = np.zeros((len(voters), len(days) + 1), dtype="int32")
    np.add.at(offsets, (ix.voter.to_numpy(), days.searchsorted(ix.known)), 1)
    np.add.at(offsets, (ix.voter.to_numpy(), days.searchsorted(ix.until)), -1)
    alive = offsets[:, :-1].cumsum(axis=1, dtype="int32") > 0
    counts = np.zeros((len(pairs), len(days)), dtype="int32")
    np.add.at(counts, voters.pair.to_numpy(), alive)
    unambiguous = np.ones(counts.shape, dtype=bool)
    for field in ("ticker", "cusip"):
        code, ids = pd.factorize(pairs[field])
        observed = np.zeros((len(ids), len(days)), dtype="int32")
        np.add.at(observed, code, counts > 0)
        unambiguous &= observed[code] == 1
    eligible = counts >= MIN_FUNDS
    p, d = np.nonzero(eligible & unambiguous)
    approved = pairs.iloc[p].assign(day=days[d], confirmations=counts[p, d])
    return approved, int((eligible & ~unambiguous).sum())


def match(grid, history, observations, posted):
    """Only the same issue and issuer at quarter end and on the decision date."""
    dates = pd.DatetimeIndex(grid.day.unique())
    periods = quarters(dates)
    source = history.loc[history.cik.ne("") & history.day.isin(set(periods))].rename(columns={"day": "period"})
    assigned = grid.loc[grid.cik.ne(""), ["symbol", "day", "ticker", "cik"]].copy()
    assigned["period"] = periods[dates.get_indexer(assigned.day)]
    assigned = assigned.merge(source[["symbol", "ticker", "cik", "period"]],
                              on=["symbol", "ticker", "cik", "period"], validate="many_to_one")
    links, rejected = [], 0
    for period, rows in observations.groupby("period", sort=False):
        sessions = dates[periods == period]
        sessions = sessions[[str(d.to_period("Q")).lower() in posted for d in sessions]]
        if not len(sessions) or str((period + pd.Timedelta(days=WAIT)).to_period("Q")).lower() not in posted:
            continue
        approved, count = _votes(rows, sessions)
        rejected += count
        if len(approved):
            links.append(approved)
    if links:
        valid = assigned.merge(pd.concat(links, ignore_index=True), on=["ticker", "day"], validate="one_to_one")
    else:
        valid = assigned.iloc[:0].assign(cusip=None, confirmations=0)
    meta = dict(valid_links=int(len(valid)), covered_symbols=int(valid.symbol.nunique()),
                unique_issues=int(valid.cusip.nunique()), conflict_pair_days=rejected,
                distinct_funds_min=int(valid.confirmations.min()) if len(valid) else None,
                distinct_sources=int(observations.accession_number.nunique()),
                pending_or_unlinked=int(len(grid) - len(valid)))
    return valid, meta
