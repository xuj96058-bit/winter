"""Reconcile frozen NDX membership against a separate, single-basis daily panel.

No credentials, account connections, forward fills or writes to an installed panel.
This is a daily data audit, not a new backtest. Download only with --collect.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import time
from datetime import datetime, timezone
from pathlib import Path

import numpy as np
import pandas as pd

from step6_rebuild_pit_inputs import build_daily_eligible_universe, sha256_file

START, VALIDATE, END = "2024-08-13", "2025-08-15", "2026-09-18"
ACTIONS = Path(__file__).with_name("pit_gap_actions.json")
KEYS = ["date", "code"]
OHLC = ["open", "high", "low", "close"]
SA = "https://stockanalysis.com/api/symbol/s/{}/history?range=5Y"
YAHOO = "https://query1.finance.yahoo.com/v8/finance/chart/"
EA_ARCHIVE = "https://huggingface.co/datasets/Liangzhi-Li/quant-papers-vs-baselines-data/resolve/f0f01322316e17cf8db152d7fbd28c672a0a0d31/r3_data/us_min/30m/EA.parquet"
EA_HASH = "1c10e2fb8960242ffefb67e8cb876b74d0b97e0828bc985941ae64fefb0cc89c"
LIMIT = 2_000_000
TOL = .001  # Price disagreement above 10 bps triggers review.


def write_json(path, value):
    path.write_text(json.dumps(value, allow_nan=False, indent=2, ensure_ascii=False) + "\n", encoding="utf8")


def safe_symbol(symbol):
    if not re.fullmatch("[A-Z][A-Z0-9.-]{0,11}", symbol):
        raise ValueError("Invalid ticker")
    return symbol


def collect(symbols, cache):
    """Bounded single attempts. Preserve immutable receipts and stop on throttling."""
    import requests
    cache.mkdir(parents=True, exist_ok=True)
    for sym in sorted(symbols):
        response_file = cache / (safe_symbol(sym) + ".sa.json")
        receipt = response_file.with_suffix(".receipt")
        if response_file.exists() or receipt.exists():
            continue
        url = SA.format(sym)
        time.sleep(1)
        try:
            with requests.get(url, timeout=(5, 15), allow_redirects=False, stream=True,
                              headers={"User-Agent":"Mozilla/5.0 (compatible; Winter research)"}) as r:
                if r.status_code in (401, 403, 429):
                    break
                if r.status_code != 200:
                    continue
                blob = r.raw.read(LIMIT + 1, decode_content=True)
                if len(blob) > LIMIT or not json.loads(blob).get("data"):
                    continue
        except (requests.RequestException, ValueError, AttributeError):
            continue
        with response_file.open("xb") as f:
            f.write(blob)
        with receipt.open("x", encoding="utf8") as f:
            json.dump(dict(source=url, fetched_utc=datetime.now(timezone.utc).isoformat(),
                           sha256=hashlib.sha256(blob).hexdigest()), f)


def load_receipt(path, url):
    receipt = json.loads(path.with_suffix(".receipt").read_bytes())
    if receipt["source"] != url or datetime.fromisoformat(receipt["fetched_utc"]).utcoffset() is None:
        raise ValueError(f"Source/time mismatch in {path.name}")
    if path.stat().st_size > LIMIT:
        raise ValueError("Oversized daily history")
    data = path.read_bytes()
    if hashlib.sha256(data).hexdigest() != receipt["sha256"]:
        raise ValueError(f"Checksum mismatch in {path.name}")
    return json.loads(data), {k: receipt[k] for k in ("source", "fetched_utc", "sha256")}


def normalize(symbol, rows, calendar, actions):
    # Respect share class and regular-way trading dates. Never alias a successor.
    df = pd.DataFrame(rows).rename(columns=dict(t="date", o="open", h="high", l="low",
                                               c="raw_close", a="close", v="volume"))
    df = df[["date", *OHLC, "raw_close", "volume"]].copy()
    df["date"] = pd.to_datetime(df.date, format="%Y-%m-%d", errors="raise").dt.strftime("%Y-%m-%d")
    if df.date.isna().any() or df.date.duplicated().any():
        raise ValueError(f"Invalid or duplicate daily sessions for {symbol}")
    lo = actions["regular_way_start"].get(symbol, ["0001-01-01"])[0]
    hi = actions["last_trade"].get(symbol, [END])[0]
    df = df[df.date.isin(calendar) & df.date.between(lo, min(END, hi))].copy()
    fields = [*OHLC, "raw_close", "volume"]
    df[fields] = df[fields].apply(pd.to_numeric, errors="coerce").astype(float)
    good = (np.isfinite(df[fields]).all(axis=1) & df[fields].gt(0).all(axis=1)
            & (df.low <= df[["open", "raw_close"]].min(axis=1))
            & (df.high >= df[["open", "raw_close"]].max(axis=1)))
    df = df[good].copy()
    # One adjustment formula for every symbol. Preserve the published close separately.
    for field in ("open", "high", "low"):
        df[field] *= df.close / df.raw_close
    df["code"] = "US." + safe_symbol(symbol)
    df["turnover"] = df.raw_close * df.volume
    if not np.isfinite(df[fields + ["turnover"]]).all().all():
        raise ValueError(f"Overflow for {symbol}")
    return df.sort_values("date"), int((~good).sum())


def apply_removals(membership, sessions, actions):
    """Only exchange-noticed pre-open changes get an exclusive end date."""
    membership = membership.copy()
    edits = []
    days = sorted(set(sessions))
    for when, removed, url in actions["before_open_removals"]:
        for sym in removed:
            mask = membership.code.eq("US." + sym) & membership.end.eq(when)
            if not mask.any():
                continue
            if when not in days or days[0] >= when or mask.sum() != 1:
                raise ValueError("Ambiguous effective date in supplied membership")
            prior = days[days.index(when) - 1]
            membership.loc[mask, "end"] = prior
            edits.append(dict(code="US." + sym, preopen_removal=when, last_included=prior, source=url))
    return membership, edits


def reference(market, cache, symbols):
    """Read a pinned independent snapshot. It is never used to back-fill prices."""
    meta = json.loads((market / "metadata.json").read_bytes())
    if meta["price_source"] != YAHOO + "{symbol}" or "adjusted-close" not in meta["price_basis"]:
        raise ValueError("Unknown cross-check price source or basis")
    if sha256_file(market / "daily.parquet") != meta["panel_sha256"]:
        raise ValueError("Cross-check market checksum mismatch")
    df = pd.read_parquet(market / "daily.parquet", columns=KEYS + ["raw_close", "close"])
    df["date"] = pd.to_datetime(df.date).dt.strftime("%Y-%m-%d")
    parts = [df]
    evidence = {"capture": meta["capture"], "panel_sha256": meta["panel_sha256"],
                "fetched_at":meta["fetched_at"], "additional":{}}
    for sym in sorted(symbols):
        path = cache / (sym + ".json")
        if not path.exists():
            continue
        url = json.loads(path.with_suffix(".receipt").read_bytes())["source"]
        if not url.startswith(YAHOO + sym + "?"):
            raise ValueError("Invalid independent source")
        raw, receipt = load_receipt(path, url)
        data = raw["chart"]["result"][0]
        m = data["meta"]
        if (m["symbol"] != sym or m["currency"] != "USD" or m["exchangeTimezoneName"] != "America/New_York"
                or m["dataGranularity"] != "1d" or m["instrumentType"] != ("ETF" if sym == "QQQ" else "EQUITY")):
            raise ValueError("Unexpected cross-check security identity")
        dates = pd.to_datetime(data["timestamp"], unit="s", utc=True).tz_convert("America/New_York")
        parts.append(pd.DataFrame(dict(date=dates.strftime("%Y-%m-%d"), code="US." + sym,
            raw_close=data["indicators"]["quote"][0]["close"],
            close=data["indicators"]["adjclose"][0]["adjclose"])))
        evidence["additional"][sym] = receipt
    ref = pd.concat(parts, ignore_index=True)
    ref = ref.loc[ref.date.between(START, END) & ref.code.isin(["US."+s for s in symbols])]
    if ref.duplicated(KEYS).any() or not np.isfinite(ref[["raw_close", "close"]]).all().all() or (
            ref[["raw_close", "close"]] <= 0).any().any():
        raise ValueError("Invalid independent series")
    return ref.rename(columns={"raw_close":"ref_raw", "close":"ref_adj"}), evidence


def reconcile(panel, ref, actions):
    """Reject unresolved disagreements. No adjustments from the reference enter prices."""
    x = panel.merge(ref, on=KEYS, how="left", validate="one_to_one")
    raw_match = (x.raw_close / x.ref_raw - 1).abs() <= TOL
    adj_match = (x.close / x.ref_adj - 1).abs() <= TOL
    x["check"] = np.select([x.ref_raw.isna(), raw_match & adj_match, raw_match, adj_match],
                           ["unpaired", "both", "raw_only", "adjusted_only"], default="conflict")
    for sym, effective, shares, _ in actions["consolidations"]:
        # Test the exchange-published ratio without modifying either price series.
        match = (x.code.eq("US." + sym) & x.date.lt(effective) & x.check.eq("conflict")
                 & (x.raw_close * shares / x.ref_raw - 1).abs().le(TOL))
        x.loc[match, "check"] = "exchange_ratio"
    x.loc[x.code.isin(["US."+s for s in actions["quarantine"]]), "check"] = "identity_hold"
    return x


def summary(df):
    valid = df.accepted
    return dict(member_sessions=len(df), session_count=int(df.date.nunique()),
                old_missing=int((~df.has_price).sum()), old_pct=round(100*df.has_price.mean(), 5),
                candidate_missing=int((~valid).sum()), candidate_pct=round(100*valid.mean(), 5),
                newly_covered=int((valid & ~df.has_price).sum()),
                previously_covered_now_held=int((~valid & df.has_price).sum()),
                checks={k:int(v) for k,v in df.check.value_counts().items()},
                missing_by_symbol={k:int(v) for k,v in df[~valid].code.value_counts().items()})


def delisted_check(base, candidate, ea_archive, out):
    """Cross-check otherwise unpaired closes, never fill or infer prices from these checks."""
    check = candidate.loc[candidate.code.isin(["US.WBD", "US.EA"]) &
                          candidate.date.between(VALIDATE, END), KEYS + ["raw_close", "close"]].copy()
    wbd = base.loc[base.code.eq("US.WBD"), KEYS + ["close"]].copy()
    wbd["date"] = pd.to_datetime(wbd.date).dt.strftime("%Y-%m-%d")
    references = [wbd.rename(columns={"close": "alternate"})]
    meta = {"WBD": "Frozen vendor daily close versus published close."}
    if ea_archive:
        if sha256_file(ea_archive) != EA_HASH:
            raise ValueError("Unverified EA intraday source")
        ea = pd.read_parquet(ea_archive, columns=["ts", "session", "close"])
        ea = ea.loc[ea.session.eq("rth")].sort_values("ts")
        ea["date"] = ea.ts.dt.tz_convert("America/New_York").dt.strftime("%Y-%m-%d")
        ea = ea.drop_duplicates("date", keep="last").assign(code="US.EA")
        references.append(ea[KEYS + ["close"]].rename(columns={"close": "alternate"}))
        meta.update(EA="Last regular-session 30-minute bar versus adjusted close. "
                        "This corroborates levels, not the closing auction.",
                    ea_url=EA_ARCHIVE, ea_sha256=EA_HASH)
    comp = check.merge(pd.concat(references), on=KEYS, how="left", validate="one_to_one")
    comp["difference_bps"] = 10000*(comp.alternate / comp.close.where(comp.code.eq("US.EA"), comp.raw_close)-1)
    comp.to_csv(out / "delisted_checks.csv", index=False)
    meta["validation"] = {c: dict(rows=len(group), paired=int(group.alternate.notna().sum()),
                                within_10bps=int(group.difference_bps.abs().le(10).sum()))
                          for c,group in comp.groupby("code")}
    return meta


def audit(membership, baseline, market, cache, out, *, download=False, ea_archive=None):
    if out.exists() and any(out.iterdir()):
        raise ValueError("Provide a fresh output directory")
    out.mkdir(parents=True, exist_ok=True)
    inputs = [membership, baseline, ACTIONS, market / "metadata.json", market / "daily.parquet"]
    hashes = {str(i)+":"+p.name:sha256_file(p) for i,p in enumerate(inputs)}
    actions = json.loads(ACTIONS.read_bytes())
    base = pd.read_parquet(baseline)
    old, _ = build_daily_eligible_universe([membership], base)
    days = sorted(set(pd.to_datetime(base.loc[base.code.eq("US.QQQ"), "date"]).dt.strftime("%Y-%m-%d")))
    old = old[old.date.between(START, END)]
    sessions = [d for d in days if START <= d <= END]
    if (len(sessions) != 527 or len(old) != 53330 or len(old[old.date >= VALIDATE]) != 27879
            or set(sessions) != set(old.date)):
        raise ValueError("Expected the original 527-session v0.4 calendar and membership. Do not shrink the denominator.")
    symbols = {safe_symbol(c.removeprefix("US.")) for c in old.code} | {"QQQ"}
    if download:
        collect(symbols, cache)
    frames, sources, missing = [], {}, []
    for sym in sorted(symbols):
        path = cache / (sym + ".sa.json")
        if not path.exists():
            missing.append(sym)
            continue
        envelope, receipt = load_receipt(path, SA.format(sym))
        if envelope.get("status") != 200 or not envelope.get("data"):
            raise ValueError(f"Bad history response for {sym}")
        frame, rejected = normalize(sym, envelope["data"], days, actions)
        sources[sym] = dict(**receipt, invalid_records=rejected, retained_before_crosscheck=len(frame))
        if len(frame):
            frames.append(frame)
    ref, evidence = reference(market, cache, symbols)
    checked = reconcile(pd.concat(frames, ignore_index=True), ref, actions)
    checked = checked.sort_values(KEYS)
    accepted = checked[~checked.check.isin(["identity_hold", "conflict"])].copy()
    if set(accepted.loc[accepted.code.eq("US.QQQ") & accepted.date.ge(START), "date"]) != set(sessions):
        raise ValueError("Incomplete QQQ calendar. Stop before building any candidate panel.")
    comparison = old.merge(checked[KEYS + ["check"]], on=KEYS, how="left", validate="one_to_one")
    comparison["check"] = comparison.check.fillna("missing")
    comparison["accepted"] = ~comparison.check.isin(["missing", "identity_hold", "conflict"])
    comparison.to_csv(out / "member_checks.csv", index=False)
    checked[checked.date.ge(START) & ~checked.check.isin(["both","unpaired"])].to_csv(
        out / "price_review.csv", index=False)
    membership_df, edits = apply_removals(pd.read_csv(membership), sessions, actions)
    candidate_members = out / "membership_candidate.csv"
    membership_df.to_csv(candidate_members, index=False)
    write_json(out / "boundary_edits.json", edits)
    write_json(out / "actions.json", actions)
    write_json(out / "sources.json", dict(primary=sources, independent=evidence, unavailable=missing))
    alternate = delisted_check(base, accepted, ea_archive, out)
    panel = accepted[KEYS+OHLC+["volume","raw_close","turnover"]].copy()
    panel.date = pd.to_datetime(panel.date)
    panel.to_parquet(out / "daily_candidate.parquet", index=False)
    new, _ = build_daily_eligible_universe([candidate_members], panel)
    new = new[new.date.between(START, END)]
    matched = new[KEYS+["has_price"]].merge(comparison, on=KEYS, validate="one_to_one",
                                             how="left", suffixes=("_rebuilt", ""))
    if (len(matched) != len(old) - len(edits) or not matched.has_price_rebuilt.eq(matched.accepted).all()):
        raise ValueError("Independent membership rebuild did not match accepted rows")
    new.to_csv(out / "daily_eligible_527.csv", index=False)
    residual = matched[~matched.accepted][KEYS+["check"]].copy()
    residual["reason"] = residual.code.map(lambda c:actions["quarantine"].get(c[3:],["Review source discrepancy"])[0])
    residual.to_csv(out / "residual.csv", index=False)
    if hashes != {str(i)+":"+p.name:sha256_file(p) for i,p in enumerate(inputs)}:
        raise ValueError("Original inputs changed during audit")
    report = dict(
        replay_start=START, validation_start=VALIDATE, end=END, research_only=True, replay_certified=False,
        point_in_time_vintage_verified=False, strategy_replayed=False, original_prices_modified=False,
        scope="Membership coverage on the original QQQ calendar. No pricing substitution or intraday certification.",
        price_basis="Stock Analysis USD daily OHLC multiplied by adjusted close / quoted close. "
                    "Volume as supplied. Turnover approximated by quoted close times volume.",
        comparison_rule="Yahoo for checks only. Accept raw or adjusted close within 10 bps or a documented ratio. "
                        "Unpaired rows are single-source. Identity holds override comparisons.",
        limitations=["Later histories can include retrospective corporate action corrections.",
                     "Universe evidence is incomplete for spin-offs, halts and index event timing.",
                     "The 126-symbol candidate is scoped to the replay, not a full pre-2024 index history.",
                     "Reconcile daily and intraday adjustment bases before research replay. No return is inferred."],
        frozen_validation=summary(comparison[comparison.date.ge(VALIDATE)]),
        frozen_replay=summary(comparison), before_open_corrections=len(edits),
        revised_validation=summary(matched[matched.date.ge(VALIDATE)]), revised_replay=summary(matched),
        sources_requested=len(symbols), sources_received=len(sources), delisted_crosscheck=alternate,
        inputs=hashes, outputs={f.name:sha256_file(f) for f in sorted(out.iterdir()) if f.is_file()},
        builder_sha256=sha256_file(Path(__file__)))
    write_json(out / "result.json", report)
    return report


def main():
    p = argparse.ArgumentParser(description=__doc__)
    for flag in ("membership","baseline","market","cache","out"):
        p.add_argument("--"+flag, required=True, type=Path)
    p.add_argument("--collect", action="store_true", help="Fetch absent public Stock Analysis daily histories.")
    p.add_argument("--ea-archive", type=Path, help="Optional SHA-pinned independent 30-minute EA archive.")
    args = p.parse_args()
    result = audit(args.membership, args.baseline, args.market, args.cache, args.out,
                   download=args.collect, ea_archive=args.ea_archive)
    print(json.dumps(result["frozen_validation"], indent=2))


if __name__ == "__main__":
    main()
