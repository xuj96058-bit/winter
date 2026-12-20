"""Export a small, portable, receipt-bound SEC filing archive for registered windows.

Raw SUB and NUM are the historical SEC Financial Statement Data Sets mirrors.
Only accessions scoped by as-filed issuer identifiers are projected from NUM.
No roster snapshot, historical trade, or later price is used to resolve a link.
"""
from __future__ import annotations

from datetime import date, timedelta
import json
from pathlib import Path
import re

import numpy as np
import pandas as pd
import pyarrow.dataset as ds

from ..alpha_lab.hub_io import Snapshot, iso
from .filings_base import ACCESSION, CIK, FORM_WINDOW, LOOKBACK, SHA, file_sha, keys, scope, ticker


TAGS = {
    "cash": ("CashAndCashEquivalentsAtCarryingValue",),
    "total_assets": ("Assets",),
    "total_equity": ("StockholdersEquity",),
    "total_liabilities": ("Liabilities",),
    "net_income": ("NetIncomeLoss",),
    "gross_profit": ("GrossProfit",),
    "revenue": ("RevenueFromContractWithCustomerExcludingAssessedTax", "Revenues", "SalesRevenueNet"),
    "cfo": ("NetCashProvidedByUsedInOperatingActivities",),
    "capex": ("PaymentsToAcquirePropertyPlantAndEquipment",),
    "operating_income": ("OperatingIncomeLoss",),
    "shares_diluted": ("WeightedAverageNumberOfDilutedSharesOutstanding",),
}
INSTANT = frozenset(("cash", "total_assets", "total_equity", "total_liabilities"))
METRICS = {tag: name for name, tags in TAGS.items() for tag in tags}
FORMS = ("10-Q", "10-K", "10-Q/A", "10-K/A")
MANIFEST = "filings_manifest.json"


def _links(src, names, start, end):
    """The interval is the one supplied by the historical constituent source."""
    lo, hi = iso(start), iso(end)
    alias = src.read("us_identifiers", ["symbol", "index_ticker", "day", "available_on", "through_day"],
                     date.min, hi, ids=names)
    alias["ticker"] = alias.index_ticker.map(ticker)
    alias["since"] = alias[["day", "available_on"]].max(axis=1, skipna=False)
    alias = alias.loc[(alias.through_day >= pd.Timestamp(lo)) & (alias.since <= pd.Timestamp(hi))
                      & alias.ticker.ne(""), ["symbol", "ticker", "since", "through_day"]].drop_duplicates()
    alias["through_day"] = alias["through_day"].clip(upper=pd.Timestamp(hi))
    symbols = sorted(set(alias.ticker).union(x.replace(".", "-") for x in alias.ticker))
    if not symbols:
        raise ValueError("登記期間缺少可核對的歷史代號。")
    # The issuer's trading symbol and issuer CIK are as printed on Form 4.
    # Reporting persons can repeat one accession. They must not add votes.
    anchors = src.read("form4_owners", ["symbol", "cik", "day", "available_on", "form", "accession"],
                       lo - timedelta(days=FORM_WINDOW), hi, ids=symbols, clock="available_on")
    anchors["ticker"] = anchors.symbol.map(ticker)
    anchors = anchors.loc[keys(anchors.cik, CIK) & keys(anchors.accession, ACCESSION)
                          & anchors.form.isin(("4", "4/A")) & (anchors.day < anchors.available_on)
                          & anchors.ticker.isin(alias.ticker), ["ticker", "cik", "day", "available_on",
                                                               "form", "accession"]].drop_duplicates()
    # Enforce the issuer's own interval, even for a reused ticker or renamed listing.
    joined = anchors.merge(alias, on="ticker")
    joined = joined.loc[(joined.day >= joined.since) & (joined.available_on <= joined.through_day)]
    anchors = joined[list(anchors.columns)].drop_duplicates()
    if anchors.empty:
        raise ValueError("登記期間沒有可核實的歷史 Form 4 發行人。")
    fields = ["cik", "accession", "form", "report_period", "filed_at", "accepted_et", "available_on", "fp"]
    reports = src.read("sec_reports", fields, lo - timedelta(days=LOOKBACK), hi,
                       ids=sorted(anchors.cik.unique()), key="cik", clock="available_on")
    reports = reports.loc[reports.form.isin(FORMS) & keys(reports.accession, ACCESSION)
                          & (reports.report_period <= reports.filed_at)
                          & (reports.filed_at < reports.available_on)
                          & (reports.accepted_et < reports.available_on)].drop_duplicates()
    if reports.accession.duplicated().any():
        raise ValueError("申報編號的發行人或報告期間不唯一。")
    return {"aliases": alias, "anchors": anchors, "reports": reports}


def _parts(src):
    """Read filenames and SHA from the already authenticated SEC archive receipt."""
    src.path("sec_reports")
    table = src.tables["sec_reports"]
    receipt = src._receipt(table["group"], table["version"])
    parts = {}
    for row in receipt["inputs"]:
        found = re.search(r"/financial_statements/(sub|num)/(\d{4}q[1-4])\.parquet$", row["source"])
        if not found:
            continue
        kind, period = found.groups()
        if kind in parts.setdefault(period, {}):
            raise ValueError("SEC 季度檔案收據重複。")
        parts[period][kind] = row["sha256"]
    if not parts or any(row.keys() != {"sub", "num"} for row in parts.values()):
        raise ValueError("缺少 SEC SUB 或 NUM 原始檔案的對應收據。")
    return parts


def _raw(sec_root, kind, part, sha, accessions, columns, tick):
    path = (sec_root / "financial_statements" / kind / (part + ".parquet")).resolve()
    if not path.is_relative_to(sec_root) or file_sha(path, tick) != sha:
        raise ValueError("SEC 原始申報副本與市場中心收據不符。")
    condition = ds.field("adsh").isin(sorted(accessions))
    if kind == "num":
        condition &= ds.field("tag").isin(list(METRICS))
    scan = ds.dataset(str(path), format="parquet").scanner(
        columns=columns, filter=condition, use_threads=False, batch_size=65536,
        batch_readahead=1, fragment_readahead=1)
    result = scan.to_table().to_pandas(use_threads=False)
    return result.rename(columns={"adsh": "accession"})


def extract_metrics(numbers, reports):
    """No comparative columns, dimensional facts, segment totals or invented Q4."""
    if numbers.empty:
        return pd.DataFrame(columns=["accession", *TAGS])
    data = numbers.merge(reports[["accession", "report_period", "form"]], on="accession", validate="many_to_one")
    data["metric"] = data.tag.map(METRICS)
    shares = data.metric.eq("shares_diluted")
    quarter = np.where(data.metric.isin(INSTANT), 0, np.where(data.form.eq("10-K"), 4, 1))
    ok = (data.metric.notna() & data.form.isin(["10-K", "10-Q"])
          & data.version.str.startswith("us-gaap/", na=False)
          & data.uom.eq(np.where(shares, "shares", "USD")) & data.segments.fillna("").eq("")
          & data.coreg.fillna("").eq("") & data.ddate.eq(data.report_period.dt.strftime("%Y%m%d"))
          & pd.to_numeric(data.qtrs, errors="coerce").eq(quarter))
    lines = data.loc[ok, ["accession", "metric", "value"]].copy()
    lines["amount"] = pd.to_numeric(lines.value, errors="coerce").astype(float)
    # A conflicting duplicate or alias is not a choice between candidates.
    grouped = lines.groupby(["accession", "metric"]).amount.agg(["min", "max", "size", "count"])
    clean = grouped.loc[(grouped["min"] == grouped["max"]) & (grouped["count"] == grouped["size"])
                        & np.isfinite(grouped["min"]), "min"]
    output = clean.unstack("metric").reindex(columns=list(TAGS)).reset_index()
    for name in ("total_assets", "shares_diluted"):
        output[name] = output[name].where(output[name] > 0)
    return output


def _statements(src, sec_root, reports, tick):
    chunks, sources = [], {}
    accessions = set(reports.accession)
    lower = reports.filed_at.min().year
    upper = reports.available_on.max().year
    sub_cols = ["adsh", "cik", "sic", "filed", "accepted", "period", "form", "nciks"]
    num_cols = ["adsh", "tag", "version", "ddate", "uom", "qtrs", "segments", "coreg", "value"]
    for part, sums in sorted(_parts(src).items()):
        if not lower <= int(part[:4]) <= upper or not accessions:
            continue
        tick()
        sub = _raw(sec_root, "sub", part, sums["sub"], accessions, sub_cols, tick)
        if sub.empty:
            continue
        if sub.accession.duplicated().any():
            raise ValueError("原始 SUB 同一申報編號有多列。")
        sub["report_period"] = pd.to_datetime(sub.period, format="%Y%m%d", errors="coerce")
        sub["accepted_et"] = pd.to_datetime(sub.accepted, format="mixed", errors="coerce")
        sub["filed_at"] = pd.to_datetime(sub.filed, format="%Y%m%d", errors="coerce")
        sub["cik"] = sub.cik.str.zfill(10)
        verified = reports.merge(sub, on=["accession", "cik", "filed_at", "accepted_et", "report_period", "form"],
                                 validate="one_to_one")
        if len(verified) != len(sub):
            raise ValueError("SEC 申報日期、時間、編號或發行人無法和原始檔案交叉核實。")
        numbers = _raw(sec_root, "num", part, sums["num"], sub.accession, num_cols, tick)
        single = verified.loc[verified.nciks.eq("1")]
        metrics = extract_metrics(numbers, single)
        labels = verified[["accession", "sic"]].copy()
        labels["part"] = part
        labels.loc[~verified.nciks.eq("1"), "sic"] = None
        chunks.append(labels.merge(metrics, on="accession", how="left", validate="one_to_one"))
        sources[part] = sums
        accessions.difference_update(sub.accession)
    if accessions or not chunks:
        raise ValueError(f"無法從 SEC 原始檔核實 {len(accessions)} 份申報。")
    return pd.concat(chunks, ignore_index=True), sources


def prepare(root, windows, *, pack, sec_root, tick=lambda: None):
    """Explicit offline import. A window carries names, start and end only."""
    src, target = Snapshot(root, tick), Path(pack).resolve()
    target.mkdir(parents=True, exist_ok=True)
    scopes = {}
    for row in windows.values():
        names, lo, hi = row["names"], row["start"], row["end"]
        scopes[scope(names, lo, hi)] = _links(src, names, lo, hi)
    reports = pd.concat([row["reports"] for row in scopes.values()], ignore_index=True).drop_duplicates()
    if reports.empty or reports.accession.duplicated().any():
        raise ValueError("登記期間無法確定唯一申報。")
    metrics, inputs = _statements(src, Path(sec_root).resolve(), reports, tick)
    manifest = dict(schema=1, snapshot=src.version, tables=src.used, inputs=inputs, scopes={})
    for key, group in scopes.items():
        group["reports"] = group["reports"].merge(metrics, on="accession", validate="one_to_one", how="left")
        files = {}
        for kind, rows in group.items():
            path = target / f"filings-{key[:16]}-{kind}.parquet"
            rows.to_parquet(path, engine="pyarrow", compression="zstd", index=False)
            files[kind] = dict(sha256=file_sha(path, tick), rows=len(rows))
        manifest["scopes"][key] = files
    (target / MANIFEST).write_text(json.dumps(manifest, sort_keys=True, allow_nan=False), encoding="utf-8")
    return manifest


def load(src, pack, key, tick):
    base = Path(pack).resolve()
    path = (base / MANIFEST).resolve()
    if not path.is_relative_to(base):
        raise ValueError("申報收據路徑不符。")
    manifest = json.loads(path.read_bytes())
    if (manifest.get("schema") != 1 or manifest.get("snapshot") != src.version
            or key not in manifest["scopes"]):
        raise ValueError("申報來源版本或開發代號與登記範圍不符。")
    if set(manifest["tables"]) != {"sec_reports", "form4_owners", "us_identifiers"}:
        raise ValueError("發行人交叉核對來源不完整。")
    for name, source in manifest["tables"].items():
        if not all(src.tables[name].get(k) == source[k] for k in ("sha256", "version")):
            raise ValueError("SEC 資料來源版本與封存時不符。")
    for quarter, parts in manifest["inputs"].items():
        if (not re.fullmatch(r"\d{4}q[1-4]", quarter) or set(parts) != {"sub", "num"}
                or not all(re.fullmatch(SHA, h) for h in parts.values())):
            raise ValueError("原始財報的季度或檔案指紋不完整。")
    files = manifest["scopes"][key]
    out = {}
    for kind in ("aliases", "anchors", "reports"):
        path = (base / f"filings-{key[:16]}-{kind}.parquet").resolve()
        if not path.is_relative_to(base) or file_sha(path, tick) != files[kind]["sha256"]:
            raise ValueError("歷史申報副本指紋不符。")
        out[kind] = pd.read_parquet(path, engine="pyarrow")
        if len(out[kind]) != files[kind]["rows"]:
            raise ValueError("申報數量與匯入紀錄不符。")
    reports = out["reports"]
    if (reports.accession.duplicated().any() or out["anchors"].accession.duplicated().any()
            or not reports.part.isin(manifest["inputs"]).all()):
        raise ValueError("申報編號或原始季度無法唯一核實。")
    return out, dict(files=files, manifest_sha256=file_sha(base / MANIFEST, tick),
                     raw_partitions=len(manifest["inputs"]), tables=manifest["tables"])
