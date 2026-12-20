"""Independent history reconstructions are candidates, never executable rosters."""

from __future__ import annotations

import bisect
import csv
import json
import re
from collections import Counter, defaultdict
from datetime import date, timedelta

import pyarrow as pa

from .acquire import AUTO, REVS, SP
from .equities import HASHES
from .members_meta import ENDS
from .store import Store

SOURCES = {"auto": AUTO, "th": SP}


def read_snapshots(path, cap, index):
    dates = defaultdict(list)
    future = []
    with path.open(encoding="utf-8-sig", newline="") as f:
        for row in csv.DictReader(f):
            day = date.fromisoformat(row["date"])
            names = row["tickers"].split(",")
            if (
                len(set(names)) != len(names)
                or not all(re.fullmatch(r"[0-9A-Z.\-]{1,18}", v) for v in names)
                or not (80 <= len(names) <= 120 if index == "NDX" else 450 <= len(names) <= 540)
            ):
                raise ValueError("Invalid roster " + str(day))
            if day > cap:
                future.append(day.isoformat())
            else:
                dates[day].append(frozenset(names))
    if not dates:
        raise ValueError("No valid constituent records")
    # A source can publish multiple changes with one date. The last row is
    # the end-of-batch candidate, not proof of same-day tradability.
    return dates, future


def compress(dates, cap, source, index):
    previous = set()
    starts = {}
    out = []
    for dt in sorted(dates):
        active = dates[dt][-1]
        for t in sorted(previous - active):
            out.append((t, index, source, starts.pop(t), dt - timedelta(days=1), "removed"))
        for t in active - previous:
            starts[t] = dt
        previous = active
    out.extend((t, index, source, d, cap, "snapshot_end") for t, d in sorted(starts.items()))
    return out


def build(root, raw, install):
    with Store(root, "membership") as s:
        c = s.conn
        all_rows = []
        sources = {}
        changes = []
        for p, repo in SOURCES.items():
            cap = min(date.today(), date.fromisoformat(ENDS[p]))
            for idx in ("NDX", "SPX"):
                name = p + "_" + idx.lower() + ".csv"
                path = raw / name
                s.source(path, "https://github.com/" + repo + "/tree/" + REVS[repo], HASHES[name])
                snaps, skipped = read_snapshots(path, cap, idx)
                all_rows.extend(compress(snaps, cap, p, idx))
                ordered = sorted(snaps)
                sources[idx, p] = (snaps, ordered, cap)
                s.audit[name] = dict(
                    from_day=ordered[0],
                    to_day=cap,
                    last_event=ordered[-1],
                    excluded_future=skipped,
                    dates=len(snaps),
                    repeated_days=[str(d) for d, v in snaps.items() if len(v) > 1],
                )
                for day in ordered:
                    row = snaps[day]
                    for seq, entry in enumerate(row):
                        changes.append(
                            dict(
                                symbol=idx,
                                day=day,
                                provider=p,
                                sequence=seq + 1,
                                entries=len(row),
                                components=len(entry),
                                candidate_final=seq == len(row),
                                tickers=",".join(sorted(entry)),
                            )
                        )
        cols = ["symbol", "index_id", "provider", "day", "valid_to", "ending"]
        c.register("segments", pa.table(dict(zip(cols, zip(*all_rows, strict=True), strict=True))))
        c.register("changes", pa.Table.from_pylist(changes))
        lineage = "thuningxu + floyds1995 · overlapping Wikipedia sources"
        s.add(
            "index_intervals",
            "select *,day available_on from segments order by symbol,day",
            provider=lineage,
            basis="Inclusive candidates through source vintage · membership only",
        )
        s.add(
            "index_snapshots",
            "select *,day available_on from changes order by symbol,day,provider,sequence",
            provider=lineage,
            basis="Each raw roster · repeated dates kept separately",
        )

        def at(idx, p, d):
            snaps, days, cap = sources[idx, p]
            i = bisect.bisect_right(days, d) - 1
            return None if i < 0 or d > cap else snaps[days[i]][-1]

        both = []
        for idx in ("NDX", "SPX"):
            days = sorted(set(sources[idx, "th"][1]) | set(sources[idx, "auto"][1]))
            for d in days:
                a = at(idx, "auto", d)
                b = at(idx, "th", d)
                if a is None or b is None:
                    continue
                both.append(
                    dict(
                        day=d,
                        symbol=idx,
                        auto_count=len(a),
                        th_count=len(b),
                        common=len(a & b),
                        auto_only=",".join(sorted(a - b)),
                        th_only=",".join(sorted(b - a)),
                        agree=a == b,
                    )
                )
        c.register("pairs", pa.Table.from_pylist(both))
        s.add(
            "index_crosscheck",
            "select *,day available_on from pairs",
            provider=lineage,
            basis="Event-date comparisons inside overlapping coverage only",
        )
        ref = install / "data/evidence_data/ndx-reference.json"
        review = install / "data/evidence_repair/events/ndx-event-review.json"
        if ref.is_file() and review.is_file():
            s.source(ref, "Winter frozen NDX roster")
            s.source(review, "Winter source review")
            w = json.loads(ref.read_bytes())
            evidence = json.loads(review.read_bytes())
            checks = []
            for ds in w["sessions"]:
                d = date.fromisoformat(ds)
                members = {
                    r["code"][3:]
                    for r in w["episodes"]
                    if r["first_included"] <= ds and (not r["last_included"] or ds <= r["last_included"])
                }
                for src in SOURCES:
                    other = at("NDX", src, d)
                    checks.append(
                        dict(
                            symbol="NDX",
                            day=d,
                            provider=src,
                            covered=other is not None,
                            agree=members == other if other is not None else None,
                            winter_only=",".join(sorted(members - other)) if other is not None else None,
                            github_only=",".join(sorted(other - members)) if other is not None else None,
                        )
                    )
            s.audit["winter_overlap"] = {
                k: dict(
                    Counter(
                        "beyond_vintage" if not r["covered"] else "same" if r["agree"] else "different"
                        for r in checks
                        if r["provider"] == k
                    )
                )
                for k in SOURCES
            }
            c.register("checks", pa.Table.from_pylist(checks))
            s.add(
                "ndx_compare",
                "select *,day available_on from checks order by day,provider",
                provider="Winter vs GitHub",
                basis="Candidate roster comparison · empty coverage excluded",
            )
            rows = []
            for ev in evidence["rows"]:
                item = {
                    k: ev.get(k)
                    for k in (
                        "symbol",
                        "action",
                        "candidate_date",
                        "source_date",
                        "status",
                        "published_at_utc",
                        "timing",
                    )
                }
                item.update(
                    day=date.fromisoformat(ev["candidate_date"]),
                    reference=evidence["documents"].get(ev["primary"], {}).get("url"),
                )
                rows.append(item)
            c.register("checked_events", pa.Table.from_pylist(rows))
            s.add(
                "ndx_events",
                "select *,day available_on from checked_events",
                provider="Nasdaq + SEC · Winter review",
                basis="Candidate vs documentary evidence · retrospective",
            )
            s.audit["review"] = evidence["summary"]
        return s.publish()
