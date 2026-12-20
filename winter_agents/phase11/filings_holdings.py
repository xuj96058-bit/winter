"""Quarter-specific long common-stock positions from audited Form 13F reports.

Holdings are historical disclosures in the original units, never split-adjusted
or divided by the shares outstanding today. A manager's whole contribution to a
quarter is withdrawn prospectively on the first amendment or competing report,
including when the new report no longer lists this security.
"""
from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.dataset as ds

from .filings_base import ACCESSION, CIK, digest, file_sha, keys
from .filings_cusip import WAIT, cusip_ok


ID = ["cik", "accession", "filed_at", "day", "form", "available_on"]
CHECKS = [*ID, "period_end", "amendment_type", "amendment", "report_type", "confidential_omitted",
          "submitted_lines", "submitted_value", "value_unit_usd", "n", "total", "missing", "agrees", "scale_check"]
LINES = [*ID, "entry_id", "share_class", "cusip", "shares", "share_unit", "option_side",
         "discretion", "other_manager", "reported_value", "usd"]
STORE = ["period", "cusip", "cik", "accession", "entry_id", "class_id", "filed_at", "known",
         "until", "replaced_by", "shares", "usd"]
FEATURES = ("f_13f_managers", "f_13f_shares", "f_13f_reported_usd", "f_13f_concentration", "f_13f_age_days")
MANIFEST = "filings_13f.json"
COMMON = r"(?:(?:COM(?:MON)?|ORD(?:INARY)?|CMN)(?: STOCK| STK| SHS| SHARES| NEW)?|SHS)"
LETTER = r"(?:(?:COM(?:MON)?|ORD) )?CL(?:ASS)? ?([A-Z])(?: COM(?:MON)?| STOCK| SHS| NEW)?"


def reports(checks):
    """Reconcile totals and clocks before considering the manager's positions."""
    data = checks[CHECKS].copy()
    times = (keys(data.cik, CIK) & data.cik.ne("0000000000")
             & data.form.isin(("13F-HR", "13F-HR/A")) & data.day.eq(data.period_end)
             & data.day.dt.is_quarter_end & data.day.le(data.filed_at)
             & data.filed_at.lt(data.available_on))
    # Include all amendments when determining the stop date, even a rejected
    # replacement or one with no matching line in the holdings projection.
    data = data.loc[times].sort_values(["available_on", "accession"])
    group = data.groupby(["cik", "day"], sort=False)
    data["until"] = group.available_on.shift(-1)
    data["replaced_by"] = group.accession.shift(-1)
    scale = np.where(data.filed_at < pd.Timestamp("2023-01-03"), 1000, 1)
    ok = (group.cumcount().eq(0) & data.form.eq("13F-HR")
          & keys(data.accession, ACCESSION) & ~data.accession.duplicated(False)
          & data.amendment.isin(["", "N"]) & data.amendment_type.eq("")
          & data.report_type.eq("13F HOLDINGS REPORT") & data.confidential_omitted.eq("N")
          & data.n.eq(data.submitted_lines) & data.n.gt(0)
          & data.submitted_value.eq(data.total) & data.missing.eq(0) & data.agrees.eq(True)
          & data.scale_check.eq("consistent") & data.value_unit_usd.eq(scale)
          & (data.until.isna() | data.until.gt(data.available_on)))
    return data.loc[ok, [*ID, "until", "replaced_by", "value_unit_usd"]]


def entries(lines, filings):
    """Only identified, sole discretion, non-option ordinary share disclosures."""
    if lines.empty or filings.empty:
        return pd.DataFrame(columns=STORE)
    good = (lines.share_unit.eq("SH") & lines.option_side.eq("") & lines.discretion.eq("SOLE")
            & lines.other_manager.eq("") & keys(lines.entry_id, r"\d+"))
    matched = lines.loc[good].merge(filings, on=ID, validate="many_to_one")
    title = matched.share_class.str.upper().str.strip().str.replace(r"[\s.]+", " ", regex=True).str.strip()
    matched["class_id"] = title.str.extract("^" + LETTER + "$", expand=False).fillna("")
    valid = title.str.fullmatch(COMMON, na=False) | matched.class_id.ne("")
    for field in ("shares", "usd", "reported_value"):
        amount = pd.to_numeric(matched[field], errors="coerce").astype(float)
        matched[field] = amount
        valid &= np.isfinite(amount) & (amount > 0)
    valid &= matched.usd.eq(matched.reported_value * matched.value_unit_usd)
    valid &= matched.cusip.isin([x for x in matched.cusip.unique() if cusip_ok(x)])
    return matched.loc[valid].rename(columns={"day": "period", "available_on": "known"})[STORE]


def unique(rows):
    """Do not aggregate competing lines or assume duplicate amounts are additive."""
    return rows.loc[~rows.duplicated(["accession", "entry_id"], keep=False)
                    & ~rows.duplicated(["accession", "cusip"], keep=False)].reset_index(drop=True)


def _lines(batch):
    # Convert decimal arrays before pandas so large projections stay bounded.
    for key in ("reported_value", "shares", "usd"):
        n = batch.schema.get_field_index(key)
        batch = batch.set_column(n, key, batch.column(n).cast(pa.float64()))
    return batch.to_pandas(use_threads=False, date_as_object=False)


def _allow(links):
    return links.groupby(["period", "cusip"], as_index=False).day.max().sort_values(["period", "cusip"])


def fingerprint(links):
    return digest([(q.date().isoformat(), c, t.date().isoformat())
                   for q, c, t in _allow(links).itertuples(index=False, name=None)])


def project(src, links, tick=lambda: None):
    """Read only historically confirmed CUSIP and period pairs within the allowed window."""
    if links.empty:
        return pd.DataFrame(columns=STORE), {"status": "no_verified_identifiers"}
    allowed = _allow(links)
    periods = [q.date() for q in allowed.period.unique()]
    criteria = None
    for period, last in allowed.groupby("period").day.max().items():
        mask = (ds.field("day") == period.date()) & (ds.field("available_on") <= last.date())
        criteria = mask if criteria is None else criteria | mask
    checks = src.read("checks13f", CHECKS, min(periods), max(periods), extra=criteria)
    checked = reports(checks)
    batches, count = [], 0
    expression = None
    for (period, day), part in allowed.groupby(["period", "day"]):
        mask = ((ds.field("day") == period.date()) & ds.field("cusip").isin(list(part.cusip))
                & (ds.field("available_on") <= day.date()))
        expression = mask if expression is None else expression | mask
    scan = src.dataset("holdings13f", LINES, min(periods), max(periods), ids=sorted(allowed.cusip.unique()),
                       key="cusip", extra=expression & ds.field("accession").isin(list(checked.accession)))
    by_quarter = {k: v for k, v in checked.groupby("day", sort=False)}
    for batch in scan.to_batches():
        tick()
        if not len(batch):
            continue
        count += len(batch)
        lines = _lines(batch)
        eligible = pd.concat([by_quarter[q] for q in lines.day.unique()], ignore_index=True)
        subset = entries(lines, eligible)
        if len(subset):
            batches.append(subset)
    combined = pd.concat(batches, ignore_index=True) if batches else pd.DataFrame(columns=STORE)
    selected = unique(combined)
    detail = dict(status="verified" if len(selected) else "no_eligible_disclosures",
                  reports_checked=len(checks), reports_qualified=len(checked),
                  selected_report_lines=count, duplicate_lines_excluded=len(combined) - len(selected),
                  verified_positions=len(selected), distinct_filers=int(selected.cik.nunique()),
                  matched_accessions=int(selected.accession.nunique()), terminated_positions=int(selected.until.notna().sum()))
    return selected, detail


def _changes(samples):
    """Sparse signed deltas. No future change is applied to an earlier day."""
    parts = []
    labels = sorted(x for x in samples.class_id.unique() if x)
    for start, sign in (("known", 1), ("until", -1)):
        group = samples.loc[samples[start].notna()]
        if not len(group):
            continue
        group = group[["period", "cusip", start, "shares", "usd", "class_id"]].rename(columns={start: "event"})
        group["squared"] = group.shares ** 2
        keys = ["period", "cusip", "event"]
        totals = group.groupby(keys, sort=False)[["shares", "usd", "squared"]].sum()
        totals["managers"] = group.groupby(keys, sort=False).size()
        if labels:
            explicit = group.loc[group.class_id.ne("")].groupby([*keys, "class_id"], sort=False).size()
            classes = explicit.unstack("class_id").reindex(columns=labels)
            totals = totals.join(classes).fillna(0)
        parts.append(totals * sign)
    series = pd.concat(parts).groupby(level=[0, 1, 2]).sum().sort_index()
    running = series.groupby(level=[0, 1], sort=False).cumsum().reset_index()
    running["class_id"] = ""
    uncertain = np.zeros(len(running), dtype=bool)
    for label in labels:
        current = running[label].gt(0)
        uncertain |= current & running.class_id.ne("")
        running.loc[current, "class_id"] = label
    running.loc[uncertain, "class_id"] = "conflict"
    return running.drop(columns=labels)


def aggregate(links, positions, tick=lambda: None):
    """As-of portfolio sums are for the verified reporting subset only."""
    empty = pd.DataFrame(columns=["day", "symbol", *FEATURES])
    if links.empty or positions.empty:
        return empty, {"holding_rows": 0, "class_conflict_days": 0}
    if len(unique(positions)) != len(positions) or positions.duplicated(["cik", "period", "cusip"]).any():
        raise ValueError("同一機構在相同季度及證券有重複的 13F 紀錄。")
    if (positions.known.isna().any() or positions.known.le(positions.period).any()
            or positions.filed_at.isna().any() or positions.filed_at.lt(positions.period).any()
            or positions.known.le(positions.filed_at).any()
            or positions.until.le(positions.known).any() or not positions.period.dt.is_quarter_end.all()):
        raise ValueError("13F 時鐘與季結日不符。")
    if links.duplicated(["symbol", "day"]).any() or (links.day - links.period).dt.days.lt(WAIT).any():
        raise ValueError("當日證券未到可用時間或代號不唯一。")
    days = links[["day", "period", "ticker", "symbol", "cusip"]].copy()
    days["day"] = days.day.astype("datetime64[ns]")
    days["period"] = days.period.astype("datetime64[ns]")
    groups = []
    for _, sample in positions.groupby("period", sort=False):
        tick()
        groups.append(_changes(sample))
    series = pd.concat(groups, ignore_index=True)
    series["event"] = series.event.astype("datetime64[ns]")
    series["period"] = series.period.astype("datetime64[ns]")
    merged = pd.merge_asof(days.sort_values("day"), series.sort_values("event"), left_on="day", right_on="event",
                           by=["period", "cusip"], direction="backward")
    if (merged.event > merged.day).any():
        raise ArithmeticError("13F 使用了未來申報。")
    explicit = merged.ticker.str.extract(r"[.]([A-Z])$", expand=False)
    conflict = merged.class_id.eq("conflict") | (
        explicit.notna() & merged.class_id.notna() & merged.class_id.ne("") & explicit.ne(merged.class_id))
    ok = (~conflict & merged.managers.ge(2) & merged.shares.gt(0) & merged.usd.gt(0))
    out = merged.loc[ok, ["day", "symbol"]].copy()
    out["f_13f_managers"] = merged.loc[ok, "managers"]
    out["f_13f_shares"] = merged.loc[ok, "shares"]
    out["f_13f_reported_usd"] = merged.loc[ok, "usd"]
    out["f_13f_age_days"] = (merged.loc[ok, "day"] - merged.loc[ok, "period"]).dt.days
    out["f_13f_concentration"] = merged.loc[ok, "squared"] / (merged.loc[ok, "shares"] ** 2)
    if not np.isfinite(out[list(FEATURES)]).all().all() or not out.f_13f_concentration.between(0, 1).all():
        raise ArithmeticError("13F 投影無效。")
    return out[["day", "symbol", *FEATURES]], dict(holding_rows=len(out), class_conflict_days=int(conflict.sum()),
                                                   holding_symbols=int(out.symbol.nunique()))


def save(target, key, rows, details, links, tick=lambda: None):
    """A deliberate offline write. Runtime build() never creates a cache."""
    result = {"links_sha256": fingerprint(links), "diagnostics": details, "rows": len(rows)}
    if len(rows):
        path = (target / f"filings-{key[:16]}-13f.parquet").resolve()
        if not path.is_relative_to(target):
            raise ValueError("持倉存檔路徑不符。")
        rows[STORE].to_parquet(path, engine="pyarrow", compression="zstd", index=False)
        result["sha256"] = file_sha(path, tick)
    return result


def load(src, pack, key, links, dependencies, tick=lambda: None, trace_day=None, issue=None):
    """Authenticated scope-specific projection. A trace need not materialize the whole panel."""
    base = Path(pack).resolve()
    path = (base / MANIFEST).resolve()
    if not path.is_relative_to(base):
        raise ValueError("持倉收據路徑錯誤。")
    obj = json.loads(path.read_bytes())
    if (obj["snapshot"] != src.version or obj["schema"] != 1 or obj["dependencies"] != dependencies
            or key not in obj["scopes"]):
        raise ValueError("13F 收據或資料集版本不匹配。")
    for name, source in obj["tables"].items():
        if not all(src.tables[name].get(k) == source[k] for k in ("sha256", "version")):
            raise ValueError("持倉來源批次與存檔不匹配。")
    entry = obj["scopes"][key]
    if entry["links_sha256"] != fingerprint(links):
        raise ValueError("13F 投影與當時有效的證券清單不符。")
    receipt = dict(manifest_sha256=file_sha(path, tick), tables=obj["tables"],
                   projection_sha256=entry.get("sha256"), identifier_sha256=entry["links_sha256"])
    rows = pd.DataFrame(columns=STORE)
    if entry["rows"]:
        path = (base / f"filings-{key[:16]}-13f.parquet").resolve()
        if not path.is_relative_to(base) or file_sha(path, tick) != entry["sha256"]:
            raise ValueError("13F 持倉存檔指紋錯誤。")
        filters = None
        if trace_day is not None:
            if issue is None:
                return rows, entry["diagnostics"], receipt
            filters = [("known", "<=", trace_day), ("cusip", "==", issue)]
        rows = pd.read_parquet(path, columns=STORE, engine="pyarrow", filters=filters)
        if filters is None and len(rows) != entry["rows"]:
            raise ValueError("13F 存檔列數不符。")
    return rows, entry["diagnostics"], receipt
