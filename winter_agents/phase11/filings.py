"""As-of issuer, fiscal, historical SIC and institutional disclosure features.

Offline imports are deliberately separate from read-only research. A portable
pack has a scoped SEC filing projection, N-PORT evidence and an optional
manager-level 13F projection, all bound to a historical Market Hub snapshot.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd

from ..alpha_lab.hub_io import Snapshot, iso
from . import filings_cusip as issues, filings_finance as finance, filings_holdings as holders, filings_pack
from .filings_base import FORM_WINDOW, YEAR_WINDOW, calendar, count_features, file_sha


FEATURES = (*finance.FEATURES, *holders.FEATURES)
ANNUAL_FIELDS = tuple("f_" + field for field in filings_pack.TAGS)
HOLDING_FIELDS = holders.FEATURES
prepare = filings_pack.prepare


def _match(src, names, days, pack, tick):
    key, dates = calendar(names, days)
    data, sec = filings_pack.load(src, pack, key, tick)
    history_days = dates.union(issues.quarters(dates).unique()).sort_values()
    history, _ = finance.identity(data["aliases"], data["anchors"], names, history_days, tick)
    grid = history.loc[history.day.isin(dates)].reset_index(drop=True)
    nport, votes = {}, pd.DataFrame(columns=["period", "accession_number"])
    periods = set()
    if (pack / "nport_manifest.json").exists():
        reports, positions, periods, nport = issues.load(pack, data["aliases"].ticker.unique(), dates, tick)
        votes = issues.observations(reports, positions)
    links, coverage = issues.match(grid, history, votes, periods)
    dependencies = dict(sec=sec["manifest_sha256"], nport=nport.get("manifest_sha256"))
    return key, data, grid, votes, links, coverage, dependencies, dict(sec=sec, nport=nport)


def prepare_positions(root, windows, *, pack, tick=lambda: None):
    """Offline-only. Each explicit window carries its own registered names and sessions."""
    target = Path(pack).resolve()
    src = Snapshot(root, tick)
    manifest = dict(schema=1, snapshot=src.version, tables={}, scopes={})
    for window in windows.values():
        key, _, _, _, links, _, deps, _ = _match(src, window["names"], window["days"], target, tick)
        if not deps["nport"] or manifest.setdefault("dependencies", deps) != deps:
            raise ValueError("N-PORT 申報或財報在匯入期間缺少或被更換。")
        if key in manifest["scopes"]:
            raise ValueError("13F 匯入窗口重複。")
        positions, info = holders.project(src, links, tick)
        manifest["scopes"][key] = holders.save(target, key, positions, info, links, tick)
    manifest["tables"] = src.used
    path = (target / holders.MANIFEST).resolve()
    if not path.is_relative_to(target) or not manifest["scopes"]:
        raise ValueError("13F 匯入設定或路徑無效。")
    path.write_text(json.dumps(manifest, sort_keys=True, allow_nan=False), encoding="utf-8")
    return manifest


def _load_positions(src, pack, key, links, deps, tick, trace_day=None, issue=None):
    if (pack / holders.MANIFEST).exists():
        return holders.load(src, pack, key, links, deps, tick, trace_day, issue)
    if links.empty or src.missing("checks13f", "holdings13f"):
        status = "no_verified_identifiers" if links.empty else "missing_13f_source"
        return pd.DataFrame(columns=holders.STORE), {"status": status}, {}
    inputs = links
    if trace_day is not None:
        inputs = links.loc[links.day.eq(trace_day) & links.cusip.eq(issue)]
    positions, details = holders.project(src, inputs, tick)
    return positions, details, {"tables": src.used}


def _metadata(src, key, out, grid, info, coverage, sources):
    filled = count_features(out)
    return dict(
        schema=1, snapshot=src.version, scope=key, rows=len(out), requested_symbols=out.symbol.nunique(),
        availability=dict(issuer=int(grid.cik.ne("").sum()), sector=int(out.sector.notna().sum()),
                          report_end=int(out.report_end.notna().sum()), holding_rows=info["holding_rows"]),
        non_null=filled, valid_links=coverage["valid_links"], links=coverage, holdings=info, sources=sources,
        sector_counts={str(k): int(v) for k, v in out.sector.value_counts().items()},
        rules=dict(
            as_of="Daily close. Original SEC filings only after the public date. No backfill of later amendments.",
            issuer=f"Historical index ticker + two original Form 4 accessions in a trailing {FORM_WINDOW} days. "
                   "Competing issuer CIKs or simultaneous aliases are quarantined.",
            sector="SEC SIC A-J from the latest eligible 10-K/10-Q as filed, no current map.",
            financials=f"Latest annual 10-K, fiscal end at most {YEAR_WINDOW} days old. "
                       "USD except diluted weighted-average shares. No comparative, segment or co-filer data.",
            change="Current minus immediate previous FY, 350-380 days apart. YoY divides by absolute prior, except zero.",
            quarterly="Latest report no older than 185 days. Single-quarter margins require 10-Q, qtrs=1.",
            alignment=f"At least {issues.MIN_FUNDS} N-PORT registrant CIKs with distinct accessions, matching "
                      "ticker/CUSIP at same quarter end. Issuer and ticker must still agree at signal time.",
            wait_days_inclusive=issues.WAIT, wait="Strictly after quarter end + 61 days AND after both filings.",
            holdings="At least two reconciled 13F-HR managers, no omitted confidential positions, ordinary SH, "
                     "positive shares and reported USD, no options, sole discretion, no other manager.",
            amendments="First subsequent report removes the original manager/series prospectively, no restatement.",
            concentration="Sum of squared reported-share fractions among qualifying managers."),
        limitations=[
            "Historical ticker coverage depends on reconstructed constituent intervals and public reporting activity.",
            "N-PORT identifiers come from a pinned public mirror. No lookup of current ticker or CUSIP mappings.",
            "Pre-coverage quarters or missing confirmations are unknown, not zero positions.",
            "13F totals cover only the verified public subset. These are neither ownership rates nor current holdings.",
            "Sparse SEC concepts remain null. Revenue synonyms must agree. Liabilities do not represent funded debt.",
        ])


def build(root, names, days, *, pack, tick=lambda: None):
    """One row per registered symbol and session, in session-major order."""
    src, base = Snapshot(root, tick), Path(pack).resolve()
    key, data, grid, _, links, coverage, deps, sources = _match(src, names, days, base, tick)
    out = finance.finance(grid, data["reports"], tick)
    positions, stats, sources["holdings"] = _load_positions(src, base, key, links, deps, tick)
    daily, totals = holders.aggregate(links, positions, tick)
    if daily.empty:
        out[list(HOLDING_FIELDS)] = np.nan
    else:
        out = out.merge(daily, how="left", on=["day", "symbol"], validate="one_to_one", sort=False)
        out[list(HOLDING_FIELDS)] = out[list(HOLDING_FIELDS)].astype(float)
    if len(out) != len(names) * len(days) or out.duplicated(["day", "symbol"]).any():
        raise ArithmeticError("每日申報面板的股票數量或日期不一致。")
    out = out[["day", "symbol", "sector", "report_end", *FEATURES]]
    return out, _metadata(src, key, out, grid, {**stats, **totals}, coverage, sources)


def _date(value):
    return None if pd.isna(value) else pd.Timestamp(value).date().isoformat()


def _proof(rows, columns, all_evidence):
    from .filings_base import digest
    selected = rows[columns].drop_duplicates().sort_values(columns, kind="stable")
    records = [{name: (_date(v) if isinstance(v, pd.Timestamp) else None if pd.isna(v) else str(v))
                for name, v in zip(columns, values)}
               for values in selected.itertuples(index=False, name=None)]
    return dict(total=len(records), proof_sha256=digest(records), records=records if all_evidence else records[:5])


def _issuer_trace(pack, data, row, all_evidence):
    anchors = data["anchors"]
    aliases = data["aliases"]
    active = aliases.loc[aliases.symbol.eq(row.symbol) & aliases.ticker.eq(row.ticker)
                         & aliases.since.le(row.day) & aliases.through_day.ge(row.day)]
    recent = anchors.loc[anchors.ticker.eq(row.ticker) & anchors.available_on.le(row.day)
                         & anchors.available_on.gt(row.day - pd.Timedelta(days=FORM_WINDOW))
                         & anchors.day.ge(active.since.min())]
    reports = data["reports"]
    public = reports.loc[reports.cik.eq(row.cik) & reports.available_on.le(row.day)]
    # Show the latest report(s) and the two most recent annual periods.
    fiscal = public.loc[public.form.str.startswith("10-K")]
    review = {public.report_period.max(), *sorted(set(fiscal.report_period), reverse=True)[:2]}
    source = json.loads((pack / filings_pack.MANIFEST).read_bytes())["inputs"]
    statements = []
    for r in public.loc[public.report_period.isin(review)].sort_values("available_on").itertuples():
        statements.append(dict(accession=r.accession, form=r.form, report_end=_date(r.report_period),
                               filed_at=_date(r.filed_at), accepted_et=r.accepted_et.isoformat(),
                               available_on=_date(r.available_on), quarter=r.part, source_sha256=source[r.part],
                               sic=str(r.sic) if pd.notna(r.sic) else None))
    proof = _proof(recent, ["cik", "accession", "form", "day", "available_on"], all_evidence)
    return proof, statements


def trace(root, symbol, day, *, pack, names, days, tick=lambda: None, all_evidence=False):
    """Audit one historical observation. No prices, protected names or future amendment dates.

    Hashes cover all evidence. By default each record list shows the first five
    sorted proofs. Use all_evidence=True for every as-of supporting accession.
    """
    if symbol not in names or day not in days:
        raise ValueError("查證代號或日期超出登記區間。")
    when = pd.Timestamp(iso(day))
    src, base = Snapshot(root, tick), Path(pack).resolve()
    key, data, grid, votes, links, _, deps, sources = _match(src, names, days, base, tick)
    point = grid.loc[grid.symbol.eq(symbol) & grid.day.eq(when)]
    row = point.iloc[0]
    anchor, statements = _issuer_trace(base, data, row, all_evidence)
    fiscal = finance.finance(point, data["reports"].loc[data["reports"].cik.eq(row.cik)], tick).iloc[0]
    selected = links.loc[links.day.eq(when) & links.symbol.eq(symbol)]
    period = issues.quarters(pd.DatetimeIndex([when]))[0]
    issue = selected.cusip.iloc[0] if len(selected) else None
    positions, _, sources["holdings"] = _load_positions(src, base, key, links, deps, tick, when, issue)
    if len(positions):
        positions = positions.loc[positions.period.eq(period) & positions.cusip.eq(issue)
                                  & positions.known.le(when)
                                  & (positions.until.isna() | positions.until.gt(when))]
    totals, detail = holders.aggregate(selected, positions, tick)
    manager_sources = _proof(positions, ["cik", "accession", "entry_id", "period", "filed_at",
                                         "known", "class_id"], all_evidence)
    funds = None
    if len(votes):
        confirming = votes.loc[votes.period.eq(period) & votes.ticker.eq(row.ticker) & votes.known.le(when)
                               & (votes.until.isna() | votes.until.gt(when))]
        funds = _proof(confirming, ["cik", "accession_number", "holding_id", "cusip", "period",
                                    "published", "known", "source_sha256"], all_evidence)
    features = {k: float(fiscal[k]) if pd.notna(fiscal[k]) else None for k in finance.FEATURES}
    features.update({k: float(totals[k].iloc[0]) if len(totals) else None for k in HOLDING_FIELDS})
    if not row.cik:
        condition = "issuer_unconfirmed"
    elif not issue:
        condition = "no_unique_cross_confirmed_issue"
    elif detail["class_conflict_days"]:
        condition = "conflicting_issue_class"
    elif not len(totals):
        condition = "insufficient_verified_managers"
    else:
        condition = "verified_subset"
    return dict(schema=1, scope=key, day=day, symbol=symbol, ticker=row.ticker or None,
                issuer_cik=row.cik or None, sector=None if pd.isna(fiscal.sector) else fiscal.sector,
                report_end=_date(fiscal.report_end), cusip=issue, holdings_quarter=_date(period),
                holdings_status=condition, form4=anchor, statements=statements, nport=funds,
                managers=manager_sources, features=features, sources=sources)
