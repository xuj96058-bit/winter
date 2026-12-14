"""Rebuild observed five-minute bars for the 2,564 missing NDX security-days.

Usage from the Winter root
python -m winter_agents.evidence_repair DAILY_ZIP INTRADAY_ZIP ARCHIVE_DIR OUTPUT_DIR

Raw minute files stay in the research directory. No broker or production writes.
No daily anchor, interpolation, splice or cross-vendor substitution is used to
construct a bar. End-of-day figures are used only as independent checks.
"""
from __future__ import annotations

import argparse
from datetime import datetime, UTC
import hashlib
import io
import json
from pathlib import Path
import re

import numpy as np
import pandas as pd

from .evidence_data_audit import _bundle, _DAILY, _INTRADAY


CALENDAR_SHA = "54e7cf5d0255314817d3dac10829765a142cd0562df1821c4f4b43a486fedbd2"
VENDORS = {
    "syncster": ("eff0dac55d843b3b83caec819efa213021a3e3e5",
                 "syncster-data/historical-market-data", "data/stocks/1m/{first}/{ticker}.parquet"),
    "liang": ("79458172fb5190d72ab539e658e428c6810772f7",
              "Liangzhi-Li/quant-papers-vs-baselines-data", "r3_data/us_min/1m/{ticker}.parquet"),
}
OHLC = ["open", "high", "low", "close"]
KEYS = ["date", "code"]
NY = "America/New_York"
BEGIN = "2025-08-15"
END = "2026-09-18"
TOL = 10
SNDK_EVENT = dict(symbol="SNDK", effective_et="2026-11-19T16:01:00-05:00",
                  ratio=8, first_session="2026-11-20", announcement="2026-10-29",
                  filing="https://www.sec.gov/Archives/edgar/data/2023554/000162828026075127/sndk-20261119.htm",
                  announcement_url="https://www.sec.gov/Archives/edgar/data/2023554/000162828026068243/sndk-20261029.htm",
                  purpose="Post-sample split comparison only, never a signal or a change to the observed bars.")
THIRD_REV = "776328445b7ac6e7815ef3a483e9c8ded1eb6d56"
THIRD = {"2025-08":["EA"],"2025-09":["EA"],"2025-10":["ADSK"],"2025-11":["EA"],"2025-12":["EA"],
         "2026-01":["EA"],"2026-02":["EA","FER"],"2026-03":["EA"]}


def digest(path):
    with Path(path).open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def _write(path, obj):
    path.write_text(json.dumps(obj, ensure_ascii=False, indent=2, allow_nan=False), encoding="utf-8")


def targets(daily_zip, intraday_zip, calendar):
    if digest(calendar) != CALENDAR_SHA:
        raise ValueError("expected original exchange calendar")
    times = pd.read_parquet(calendar)
    with _bundle(daily_zip, _DAILY) as daily, _bundle(intraday_zip, _INTRADAY) as minutes:
        status = pd.read_csv(minutes.open("daily_intraday.csv"), parse_dates=["date"])
        gaps = status.loc[status.status.eq("no_5m") & status.date.between(BEGIN, END), KEYS]
        quote = pd.read_parquet(io.BytesIO(daily.read("daily_candidate.parquet")))
        earlier = pd.read_csv(minutes.open("archived_1m_diagnostics.csv"), parse_dates=["date"])
        prior = earlier.loc[earlier.supported, KEYS].assign(previous_review=True)
    joined = (gaps.merge(quote, on=KEYS, validate="one_to_one")
              .merge(times, on="date", validate="many_to_one")
              .merge(prior, on=KEYS, how="left", validate="one_to_one"))
    if len(gaps) != 2564 or len(joined) != len(gaps) or joined.code.nunique() != 21:
        raise ValueError("reference security sessions differ")
    # Undo the original daily OHLC normalization only on the comparison side.
    # Do not multiply any observed bar by this ratio.
    conversion = joined.raw_close / joined.close
    for name in OHLC:
        joined["ref_" + name] = joined[name] * conversion
        joined["adj_" + name] = joined[name]
    if not np.isfinite(joined[["ref_" + k for k in OHLC]]).all().all() or not conversion.gt(0).all():
        raise ValueError("unexpected daily basis")
    joined["previous_review"] = joined.previous_review.eq(True)
    return joined[KEYS + ["close_minute", "previous_review", *["ref_" + name for name in OHLC],
                          *["adj_" + name for name in OHLC]]]


def aggregate(minutes, expected, ticker):
    """Slot observed UTC minutes by New York bar start. Retain missing-slot evidence."""
    if not expected.code.eq("US." + ticker).all() or expected.date.duplicated().any():
        raise ValueError("inconsistent expected sessions")
    if "symbol" in minutes and not minutes.symbol.eq(ticker).all():
        raise ValueError("minute identifiers differ")
    if minutes.ts.dt.tz is None or minutes.ts.isna().any():
        raise ValueError("timezone required")
    if "session" in minutes:
        minutes = minutes[minutes.session.eq("rth")]
    minutes = minutes[["ts", *OHLC, "volume"]].copy()
    local = minutes.ts.dt.tz_convert(NY)
    minutes["date"] = local.dt.tz_localize(None).dt.normalize()
    minutes["minute"] = local.dt.hour*60 + local.dt.minute
    m = minutes.merge(expected[["date","close_minute"]], on="date", validate="many_to_one")
    m = m[m.minute.ge(570) & m.minute.lt(m.close_minute)].sort_values("ts").copy()
    if m.ts.duplicated().any() or not m.ts.eq(m.ts.dt.floor("min")).all():
        raise ValueError("duplicate minute or invalid timestamp")
    if not m.close_minute.isin([780,960]).all():
        raise ValueError("unrecognized session end")
    m["valid"] = (np.isfinite(m[OHLC + ["volume"]]).all(axis=1) & (m.low > 0) & (m.volume > 0)
                  & (m.low <= m[["open","close"]].min(axis=1)) & (m.high >= m[["open","close"]].max(axis=1)))
    m["bar_end"] = m.ts.dt.tz_convert(NY).dt.floor("5min") + pd.Timedelta(minutes=5)
    bars = m.groupby(["date","bar_end"], as_index=False).agg(
        open=("open","first"), high=("high","max"), low=("low","min"), close=("close","last"),
        volume=("volume","sum"), observations=("ts","size"), valid=("valid","all"))
    bars["code"] = "US." + ticker
    b = bars.groupby("date", as_index=False).agg(
        agg_open=("open","first"), agg_high=("high","max"), agg_low=("low","min"),
        agg_close=("close","last"), valid=("valid","all"), n5=("bar_end","size"),
        n1=("observations","sum"), minimum=("observations","min"))
    result = expected.merge(b, on="date", how="left", validate="one_to_one")
    for col in ("n5", "n1", "minimum"):
        result[col] = result[col].fillna(0).astype(int)
    result["expected1"] = result.close_minute - 570
    result["observed"] = result.n1.gt(0)
    result["all_slots"] = result.valid.eq(True) & result.n5.eq(result.expected1//5)
    result["complete"] = result.all_slots & result.minimum.eq(5) & result.n1.eq(result.expected1)
    for k in OHLC:
        result[k+"_bps"] = 1e4*(result["agg_"+k] / result["ref_"+k]-1)
    result["max_abs_bps"] = result[[k+"_bps" for k in OHLC]].abs().max(axis=1, skipna=False)
    result["pass_raw"] = result.complete & result.max_abs_bps.le(TOL)
    # SNDK's independently documented November split affects the December
    # retrospective daily reference, but not either archive frozen before it.
    # In particular the observed minute prices and volumes remain untouched.
    factor = np.where(result.code.eq("US.SNDK") & result.date.lt(SNDK_EVENT["first_session"]), 8.0, 1.0)
    result["reference_multiplier"] = factor
    result["basis_bps"] = np.column_stack([
        (1e4*(result["agg_"+k] / (result["ref_"+k]*factor)-1)).abs() for k in OHLC]).max(axis=1)
    result["pass_basis"] = result.complete & result.basis_bps.le(TOL)
    result["sparse_review"] = result.all_slots & ~result.complete & result.basis_bps.le(TOL)
    # This separate dividend-adjusted comparison never promotes a failed session.
    result["adjusted_reference_bps"] = np.column_stack([
        (1e4*(result["agg_"+k] / result["adj_"+k]-1)).abs() for k in OHLC]).max(axis=1)
    result["adjusted_review"] = result.complete & result.adjusted_reference_bps.le(TOL)
    # Historical method, kept separate. The opening price was forced to match.
    ratio = result.ref_open / result.agg_open
    legacy = np.column_stack([(1e4*(result["agg_"+k]*ratio/result["ref_"+k]-1)).abs() for k in OHLC[1:]])
    result["legacy_scaled"] = result.complete & (legacy <= TOL).all(axis=1)
    return result, bars


def _source(archive, ticker, vendor):
    revision, owner, pattern = VENDORS[vendor]
    url = "https://huggingface.co/datasets/" + owner + "/resolve/" + revision + "/" + pattern.format(
        ticker=ticker, first=ticker[0])
    prefix = "second-" if vendor == "liang" else ""
    path = archive / (prefix + ticker + ".parquet")
    receipt = json.loads(path.with_suffix(".parquet.json").read_bytes())
    if (receipt["url"] != url or receipt["bytes"] != path.stat().st_size
            or digest(path) != receipt["sha256"] or receipt["sha256"] != receipt["upstream_hash"]):
        raise ValueError("unexpected minute source or checksum")
    frame = pd.read_parquet(path, filters=[("ts", ">=", datetime(2025,8,15,tzinfo=UTC)),
                                          ("ts", "<", datetime(2026,9,19,tzinfo=UTC))])
    return frame, dict(receipt, ticker=ticker, vendor=vendor)


def _third(archive, month, tickers):
    path = archive / f"third-{month}.parquet"
    receipt = json.loads(path.with_suffix(".parquet.json").read_bytes())
    url = f"https://huggingface.co/datasets/mito0o852/OHLCV-1m/resolve/{THIRD_REV}/data/ohlcv_{month}.parquet"
    if (receipt["url"] != url or receipt["tickers"] != tickers or digest(path) != receipt["sha256"]
            or not receipt["ranges"] or any(not (0 <= a <= b < receipt["size"] and
                     re.fullmatch("[a-f0-9]{64}", sig)) for a,b,sig in receipt["ranges"])):
        raise ValueError("monthly archive checksum mismatch")
    data = pd.read_parquet(path).rename(columns={"timestamp":"ts","ticker":"symbol"})
    if set(data.symbol) != set(tickers):
        raise ValueError("monthly symbol mismatch")
    # A conflict at even one timestamp disqualifies that source's entire
    # security-session. Never choose a preferred duplicate or sum both volumes.
    dates = data.ts.dt.tz_convert(NY).dt.strftime("%Y-%m-%d")
    keys = data.symbol + "-" + dates
    rejected = sorted(set(keys[data.duplicated(["symbol","ts"],keep=False)]))
    return data[~keys.isin(rejected)], dict(receipt, vendor="finnhub_archive", month=month,
                                             duplicate_sessions_quarantined=rejected)


def _compare(verified):
    """Maximum OHLC range between all qualifying sources within each observed bar."""
    keys = KEYS + ["bar_end"]
    if verified.duplicated(keys + ["vendor"]).any():
        raise ValueError("duplicate research bar")
    grouped = verified.groupby(keys)
    spread = (1e4 * (grouped[OHLC].max() / grouped[OHLC].min() - 1)).max(axis=1)
    overlap = spread[grouped.size().ge(2)].rename("bar_max_bps").reset_index()
    return overlap.groupby(KEYS, as_index=False).agg(max_bar_bps=("bar_max_bps","max"),
                                                     paired_bars=("bar_end","size"))


def verify(daily_zip, intraday_zip, archive, calendar, out):
    """Audit full minute files from both public snapshots. Write a separate review packet."""
    archive, out = Path(archive), Path(out)
    if out.exists() and any(out.iterdir()):
        raise ValueError("use an empty review directory")
    out.mkdir(parents=True, exist_ok=True)
    needed = targets(daily_zip, intraday_zip, calendar)
    sources, details, frames, sparse = [], [], [], []
    def add(data, sessions, ticker, vendor):
        diagnostics, bars = aggregate(data, sessions, ticker)
        keys = diagnostics.loc[diagnostics.pass_basis, KEYS]
        passing = bars.merge(keys, on=KEYS, validate="many_to_one")
        frames.append(passing.assign(vendor=vendor))
        secondary = bars.merge(diagnostics.loc[diagnostics.sparse_review, KEYS], on=KEYS, validate="many_to_one")
        sparse.append(secondary.assign(vendor=vendor))
        details.append(diagnostics.assign(vendor=vendor))

    for code, sessions in needed.groupby("code", sort=True):
        ticker = code[3:]
        for vendor in VENDORS:
            if vendor == "syncster" and ticker == "EA":
                continue
            data, receipt = _source(archive, ticker, vendor)
            sources.append(receipt)
            add(data, sessions, ticker, vendor)
    for month, tickers in THIRD.items():
        data, receipt = _third(archive, month, tickers)
        sources.append(receipt)
        for ticker in tickers:
            sessions = needed.loc[needed.date.dt.strftime("%Y-%m").eq(month) & needed.code.eq("US." + ticker)]
            add(data[data.symbol.eq(ticker)], sessions, ticker, "finnhub_archive")
    report = pd.concat(details, ignore_index=True)
    verified = pd.concat(frames, ignore_index=True)
    both = _compare(verified)
    daily = report.groupby(KEYS, as_index=False).agg(previous_review=("previous_review","first"),
        observed=("observed","any"), all_slots=("all_slots","any"), complete=("complete","any"),
        expected1=("expected1","first"), accepted_sources=("pass_basis","sum"), direct=("pass_raw","any"),
        sparse_review=("sparse_review","any"), adjusted_review=("adjusted_review","any"),
        best_basis_error_bps=("basis_bps","min"), legacy_scaled=("legacy_scaled","any"))
    daily = daily.merge(both, on=KEYS, how="left", validate="one_to_one")
    daily["basis_match"] = daily.accepted_sources.ge(1)
    daily["split_reconciled"] = daily.basis_match & ~daily.direct
    daily["adjusted_only"] = daily.adjusted_review & ~daily.basis_match
    daily["sparse_only"] = daily.sparse_review & ~daily.basis_match
    daily["paired_match"] = (daily.accepted_sources.ge(2) & daily.max_bar_bps.le(TOL)
                              & daily.paired_bars.eq(daily.expected1//5))
    daily["status"] = np.select([~daily.observed, ~daily.all_slots, ~daily.complete,
                                 ~daily.basis_match, daily.paired_match, daily.accepted_sources.ge(2)],
                                ["absent","missing_5m_interval","incomplete_minute_series",
                                 "ohlc_mismatch","both_agree","bar_conflict"], default="single_match")
    if len(daily) != 2564 or daily.duplicated(KEYS).any():
        raise ValueError("unexpected denominator")
    primary = verified.sort_values(["date","code","bar_end","vendor"],ascending=[True,True,True,False])
    # Choose one whole session. No switching vendors within the day.
    primary = primary.drop_duplicates(KEYS+["bar_end"]).merge(daily[KEYS+["status"]],on=KEYS,validate="many_to_one")
    if primary.groupby(KEYS).vendor.nunique().gt(1).any():
        raise ValueError("unexpected splice")
    if len(primary) != daily.loc[daily.basis_match,"expected1"].sum()//5:
        raise ValueError("incomplete accepted series")
    # Sparse observations are listed for gap analysis only, with the exact
    # number of observed minutes retained for every five-minute slot.
    partial = pd.concat(sparse, ignore_index=True).merge(daily.loc[daily.sparse_only,KEYS],on=KEYS,validate="many_to_one")
    partial.to_parquet(out/"sparse-review-only.parquet", compression="zstd", index=False)
    report.to_csv(out/"per-source.csv", index=False)
    daily.to_csv(out/"per-session.csv", index=False)
    primary.to_parquet(out/"observed-5m-research.parquet", compression="zstd", index=False)
    verified.to_parquet(out/"per-source-5m.parquet", compression="zstd", index=False)
    _write(out/"minute-sources.json", sources)
    from .evidence_repair_actions import verify_actions
    notices = verify_actions(archive, out)
    flags = ["observed","all_slots","complete","direct","split_reconciled","basis_match","paired_match",
             "previous_review","legacy_scaled","sparse_only","adjusted_only"]
    summary = dict(total=len(daily), **{k:int(daily[k].sum()) for k in flags}, bars=len(primary),
                   statuses=daily.status.value_counts().to_dict(),
                   previous_and_current=int((daily.previous_review & daily.basis_match).sum()),
                   new_vs_previous=int((~daily.previous_review & daily.basis_match).sum()),
                   prior_only=int((daily.previous_review & ~daily.basis_match).sum()),
                   remaining_basis=int((~daily.basis_match).sum()), remaining_paired=int((~daily.paired_match).sum()),
                   by_code=daily.groupby("code")[flags].sum().astype(int).to_dict("index"),
                   by_source=report.groupby("vendor")[["observed","complete","pass_raw","pass_basis"]].sum().astype(int).to_dict("index"),
                   basis="Observed minute OHLC versus a separate daily quote, with only the documented SNDK split correction on the reference.",
                   split=SNDK_EVENT,
                   limits=["Research only. The archives can share upstream trades.",
                           "No closing auction, tradable notional, archival release time or independent provider guarantee.",
                           "The former open-anchored test is a separate diagnostic."],
                   checked_halt_feeds=sum(r["state"]!="not_observed" for r in notices["slot_gaps"]),
                   matching_halt_starts=sum(len(r.get("matching_starts", [])) for r in notices["slot_gaps"]),
                   corporate_events=len(notices["events"]),
                   provider_files=len(sources), start=BEGIN, end=END, max_basis_points=TOL,
                   production_changed=False, strategy_replayed=False, point_in_time_verified=False,
                   execution_approved=False, reference=dict(daily=_DAILY, intraday=_INTRADAY, calendar=CALENDAR_SHA),
                   outputs={p.name:digest(p) for p in sorted(out.iterdir()) if p.is_file()})
    _write(out/"repair-summary.json", summary)
    return summary


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    for label in ("daily_zip","intraday_zip","archive","out"):
        cli.add_argument(label, type=Path)
    cli.add_argument("--calendar", type=Path, default=Path("engine/data/intraday/calendar.parquet"))
    result = verify(**vars(cli.parse_args()))
    print(json.dumps({k:v for k,v in result.items() if k != "by_code"}, ensure_ascii=False, indent=2))
