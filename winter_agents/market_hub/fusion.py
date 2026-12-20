"""Optional read-only dataset for Winter. Retrospective research, no simulated fills."""
import hashlib
import json
import os
import re
from datetime import date
from pathlib import Path

import duckdb

from .query import canonical, parse_date
from .store import json_text


INSTALL = Path(__file__).resolve().parents[2]
# Fixed relation, supports symbol, optional metric field, order. Never accept SQL or paths.
TABLES = {
    "coverage": ("coverage_by_year", False, None, "year desc"),
    "comparison": ("regime_comparison", False, "cohort", "first_day desc"),
    "info": ("build_info", False, None, "version"),
    **{t: (t, True, None, "day desc, symbol") for t in (
        "membership", "daily", "research_daily", "identifiers", "earnings", "dividends",
        "splits", "short_volume", "exit_review", "quote_status", "action_references",
        "action_context", "quote_additions"
    )},
    "sic": ("industry_sic", True, None, "day desc, symbol"),
    "borrow": ("borrow_indications", True, None, "day desc, observed_at desc, symbol"),
    "macro": ("macro", False, "series", "day desc, series"),
    "volatility": ("volatility", False, "index_code", "day desc, index_code"),
    "put_call": ("put_call", False, None, "day desc"),
    "treasury": ("treasury", False, "tenor", "day desc, tenor"),
    "market": ("market", False, "cohort", "day desc, cohort"),
    "beta": ("beta", True, "cohort", "day desc, symbol, cohort"),
}

def _sha(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()

def _snapshot(root):
    if os.getenv("WINTER_ISOLATED_TEST") == "1" or Path(root).resolve() != INSTALL / "data/market_hub":
        raise ValueError("No fusion data in isolated or alternative stores")
    folder = Path(root) / "fusion"
    path = folder / "Winter-US-A.duckdb"
    meta = json.loads((folder / "manifest.json").read_bytes())
    if path.resolve() != path or _sha(path) != meta["sha256"]:
        raise ValueError("Changed fusion snapshot")
    for item in meta["linked_files"].values():
        source = (INSTALL / item["relative_path"]).resolve()
        if not source.is_relative_to(INSTALL / "data") or not source.is_file():
            raise ValueError("Missing fusion dependency")
        stat = source.stat()
        if stat.st_size != item["bytes"] or (stat.st_mtime_ns != item["mtime_ns"] and _sha(source) != item["sha256"]):
            raise ValueError("Changed fusion input")
    return path, meta

def query_fusion(root, params):
    name = params["table"]
    key = name.removeprefix("fusion_")
    if key not in TABLES:
        raise ValueError("Unknown fusion dataset")
    if set(params) - {"table", "symbol", "metric", "start", "end", "limit"}:
        raise ValueError("Retrospective only. No knowledge cutoff, execution or extra filters.")
    table, symbol_ok, metric, order = TABLES[key]
    filters, args = [], []
    if "symbol" in params:
        symbol = params["symbol"]
        if not symbol_ok or not isinstance(symbol, str) or not re.fullmatch("[a-zA-Z0-9][a-zA-Z0-9.~_-]{0,32}", symbol):
            raise ValueError("Expected a Winter security identifier on a stock table")
        filters.append("symbol=?")
        args.append(symbol.upper().removeprefix("US.").replace(".", "-"))
    if "metric" in params:
        val = params["metric"]
        if not metric or not isinstance(val, str) or not re.fullmatch("[a-zA-Z0-9_]{1,50}", val):
            raise ValueError("Use a metric supported by the dataset")
        filters.append(metric + "=?")
        args.append(val.upper() if key == "volatility" else val.lower())
    if "start" in params or "end" in params:
        if key in ("coverage", "comparison", "info"):
            raise ValueError("This summary has no day filter")
        a = parse_date(params.get("start", "2017-01-01"))
        b = parse_date(params.get("end", "2026-12-18"))
        if not date(2017,1,1) <= a <= b <= date(2026,12,18):
            raise ValueError("Out of coverage or reversed dates")
        filters.append(("through_day>=? and day<=?" if key == "sic" else "day between ? and ?"))
        args.extend((a,b))
    if key == "exit_review":
        filters.append("day >= date '2017-01-01'")
    limit = params.get("limit", 100)
    if type(limit) is not int or not 1 <= limit <= 500:
        raise ValueError("Use a limit of 1 to 500")
    path, meta = _snapshot(root)
    sql = "select * from " + table
    if filters:
        sql += " where " + " and ".join(filters)
    sql += " order by " + order + " limit ?"
    config = {"threads": 3, "memory_limit": "1500MB", "autoinstall_known_extensions": False,
              "autoload_known_extensions": False, "allow_unsigned_extensions": False}
    with duckdb.connect(str(path), read_only=True, config=config) as connection:
        connection.execute("SET TimeZone='UTC'")
        cur = connection.execute(sql, args + [limit + 1])
        cols = [d[0] for d in cur.description]
        values = cur.fetchall()
    records = [dict(zip(cols, map(canonical, r), strict=True)) for r in values[:limit]]
    out = dict(table=name, cutoff="2026-12-18", truncated=len(values)>limit, rows=records,
               inputs={meta["version"]: meta["sha256"]}, request=params, mode="retrospective",
               execution_approved=False, point_in_time_verified=False, research_only=True,
               notices=["Local research snapshot. Check quote basis, disclosure time and review flags.",
                        "No point-in-time guarantee. Economic rights do not represent trades or settlements."])
    out["id"] = hashlib.sha256(json_text(out).encode()).hexdigest()
    return out
