"""Reconcile the existing Winter daily and intraday audits, without extracting ZIPs."""
from collections import Counter, defaultdict
import csv
import hashlib
import io
import math
from pathlib import Path
from zipfile import ZipFile

from .evidence_data import _day, _metric


_DAILY = "8db785b51b1dec70a355569911a6b5bd5b22bcf743b4810dd890a6529f53f62d"
_INTRADAY = "ccbbe05c6fd4d4eb44d2266b323d2b0fb1581709ee189deff3be74a15a7f3ed6"


def _bundle(source, expected):
    if isinstance(source, (str, Path)):
        if Path(source).stat().st_size > 24 * 1024**2:
            raise ValueError("unexpected size of historical bundle")
        source = Path(source).read_bytes()
    if hashlib.sha256(source).hexdigest() != expected:
        raise ValueError("historical bundle differs from the December 2026 reference")
    return ZipFile(io.BytesIO(source))


def _rows(archive, name):
    with archive.open(name) as file:
        yield from csv.DictReader(io.TextIOWrapper(file, encoding="utf-8-sig"))


def _flag(value):
    if value not in ("True", "False"):
        raise ValueError("invalid boolean in historical audit")
    return value == "True"


def reconcile(daily, intraday, *, start, end):
    """Recount by security/session key, including days without prices.

    Input rows are audit flags and precomputed basis-point differences, not
    raw minute bars. An absent intraday audit row is counted as a gap.
    """
    if _day(start) > _day(end):
        raise ValueError("reversed date range")
    target, seen = {}, set()
    total = accepted = 0
    for row in daily:
        key = (_day(row["date"]), row["code"])
        if key in target:
            raise ValueError("duplicate constituent date")
        valid = _flag(row["eligible"])
        if valid and (not _flag(row["has_price"]) or _flag(row["halted"])):
            raise ValueError("inconsistent daily eligibility")
        target[key] = valid
        if start <= key[0] <= end:
            total += 1
            accepted += int(valid)
    gaps = defaultdict(Counter)
    counts = Counter()
    for row in intraday:
        key = (_day(row["date"]), row["code"])
        if key in seen or key not in target:
            raise ValueError("unmatched or duplicate intraday key")
        seen.add(key)
        if not start <= key[0] <= end:
            continue
        if not target[key]:
            reason = "daily_quarantine"
        elif row["status"] == "no_5m":
            reason = "missing_intraday"
        elif row["status"] != "within_10bps":
            reason = "not_matched"
        else:
            bp = [float(row[k]) for k in ("new_bps", "high_bps", "low_bps")]
            reason = "matched" if all(math.isfinite(v) and abs(v) <= 10 for v in bp) else "not_matched"
        if _flag(row["all_ohlc"]) != (reason == "matched"):
            raise ValueError("intraday flag inconsistent with basis-point evidence")
        counts[reason] += 1
        if reason != "matched":
            gaps[key[1]][reason] += 1
    for day, sid in set(target) - seen:
        if start <= day <= end:
            reason = "missing_intraday" if target[(day, sid)] else "daily_quarantine"
            counts[reason] += 1
            gaps[sid][reason] += 1
    if not total:
        raise ValueError("no constituent dates in selected range")
    return dict(start=start, end=end, daily=_metric(accepted, total, 99.5),
                all_sessions=_metric(sum(target.values()), len(target), 99.5),
                intraday=dict(met=counts["matched"], due=total, pct=round(100*counts["matched"]/total, 3)),
                statuses=dict(counts), gaps=[dict(security_id=k, total=sum(c.values()),
                daily_quarantine=c["daily_quarantine"], missing_intraday=c["missing_intraday"],
                not_matched=c["not_matched"]) for k, c in sorted(gaps.items(), key=lambda t: (-sum(t[1].values()), t[0]))],
                point_in_time_verified=False, strategy_replayed=False)


def audit_legacy(daily_zip, intraday_zip):
    """Digest-locked read-only audit of the supplied 2026-12 bundles."""
    with _bundle(daily_zip, _DAILY) as daily, _bundle(intraday_zip, _INTRADAY) as intraday:
        report = reconcile(_rows(daily, "daily_eligible_527.csv"), _rows(intraday, "daily_intraday.csv"),
                           start="2025-08-15", end="2026-09-18")
        legacy = [r for r in _rows(daily, "member_checks.csv") if report["start"] <= r["date"] <= report["end"]]
        report["original"] = _metric(sum(_flag(r["eligible"]) for r in legacy), len(legacy), 99.5)
        report["daily_sha256"] = _DAILY
        report["intraday_sha256"] = _INTRADAY
        return report
