"""Bounded parameterized API for all departments. Users cannot send SQL or paths."""

from __future__ import annotations

import hashlib
import json
import re
from datetime import UTC, date, datetime
from decimal import Decimal

from .store import catalog, changed_inputs, connect, json_text, sqlfile, table_path

SPECIAL = (
    "universe",
    "roster",
    "roster_diff",
    "manager_changes",
    "insiders",
    "fundamentals",
    "compare_daily",
    "minute_review",
    "hk_prices",
    "direct_comparison",
    "price_sources",
    "issuer_lookup",
    "manager_lookup",
)
ALLOWED = {
    "table",
    "symbol",
    "start",
    "end",
    "limit",
    "metric",
    "index",
    "provider",
    "known_at",
    "cutoff",
    "accession",
    "quarters",
    "cusip",
    "session",
    "manager",
    "review",
    "tag",
    "form",
    "status",
    "interval_name",
    "kind",
    "issuer_cik",
}
ID = r"[A-Z0-9^][A-Z0-9~._-]{0,30}"


def canonical(value):
    if isinstance(value, Decimal):
        return int(value) if value == value.to_integral_value() else float(value)
    if isinstance(value, (date, datetime)):
        return value.isoformat()
    return value


def parse_date(x):
    if not isinstance(x, str) or not re.fullmatch(r"\d{4}-\d{2}-\d{2}", x):
        raise ValueError("Use YYYY-MM-DD")
    return date.fromisoformat(x)


def stamp(s):
    dt = datetime.fromisoformat(s)
    if dt.tzinfo is None:
        raise ValueError("Timezone required")
    return dt.astimezone(UTC)


def _delta(c, view, cik, start, end, cut):
    if not re.fullmatch(r"\d{10}", cik):
        raise ValueError("Enter the manager CIK")
    reports = view("checks13f")
    holdings = view("holdings13f")
    docs = c.execute(
        f"""select day,accession,form,amendment_type,amendment,agrees,confidential_omitted,
        report_type,filed_at,scale_check from {reports} where cik=? and available_on<=? and day<=? and day>=date '2013-01-01'
        order by day desc, filed_at desc, accession desc""",
        [cik, cut, end],
    ).fetchall()
    periods = {}
    for item in docs:
        periods.setdefault(item[0], []).append(item)
    if len(periods) < 2:
        raise ValueError("Two adjacent reports required")
    a, b = list(periods)[:2]
    if a < start:
        raise ValueError("No eligible quarter end in the selected range")
    if (a - b).days not in range(89, 94) or not all(
        d.strftime("%m-%d") in ("03-31", "06-30", "09-30", "12-31") for d in [a, b]
    ):
        raise ValueError("Non-adjacent or irregular quarters")
    selected = []
    for d in (a, b):
        version = periods[d]
        r = version[0]
        if (
            not r[5]
            or (r[6] or "").upper() not in ("N", "0", "FALSE")
            or r[7] != "13F HOLDINGS REPORT"
            or r[9] in ("check_unit", "ambiguous")
            or (len(version) > 1 and r[8] == version[1][8])
            or (r[2] == "13F-HR/A" or r[4] == "Y" or len(version) > 1)
            and r[3] != "RESTATEMENT"
        ):
            raise ValueError(
                "Review amendment, confidentiality, coverage or reported totals before comparing " + str(d)
            )
        selected.append(r[1])
    return (
        f"""with grouped as (
          select cusip,share_class,accession,max(issuer) as issuer,sum(shares) as qty,sum(usd) as usd
          from {holdings} where cik=? and accession in (?,?) and coalesce(trim(option_side),'')=''
                and share_unit='SH' and length(trim(cusip))=9 group by 1,2,3),
        changes as (select cusip,share_class,max(issuer) as issuer,
            sum(case when accession=? then qty else 0 end) current_shares,
            sum(case when accession=? then qty else 0 end) previous_shares,
            sum(case when accession=? then usd else 0 end) reported_usd from grouped group by 1,2)
        select ? as day,? as prior_period,? as accession,? as prior_accession,*,
          current_shares-previous_shares as share_change,
          case when previous_shares=0 then 'new' when current_shares=0 then 'exit'
               when current_shares>previous_shares then 'increased' else 'reduced' end as change_type
        from changes where current_shares<>previous_shares
        order by abs(share_change) desc,cusip,share_class""",
        [cik, *selected, *selected, selected[0], a, b, *selected],
    )


def run(root, params):
    if not isinstance(params, dict) or set(params) - ALLOWED:
        raise ValueError("Invalid query parameters")
    if isinstance(params.get("table"), str) and params["table"].startswith("fusion_"):
        from .fusion import query_fusion
        return query_fusion(root, params)
    if params.get("known_at") and not isinstance(params["known_at"], str):
        raise ValueError("Invalid knowledge date")
    known = stamp(params["known_at"]) if params.get("known_at") else None
    if known and known > datetime.now(UTC):
        raise ValueError("Future knowledge cutoff")
    manifest = catalog(root, known)
    tables = manifest["tables"]
    name = params.get("table", "us_current")
    if not isinstance(name, str) or (name not in tables and name not in SPECIAL):
        raise ValueError("Requested dataset is not installed")
    for k, v in params.items():
        if k in ("limit", "quarters"):
            if type(v) != int or (k == "quarters" and not 0 <= v <= 4):
                raise ValueError("Invalid integer filter")
        elif k == "review":
            if type(v) != bool:
                raise ValueError("Invalid review flag")
        elif not isinstance(v, str) or len(v) > 180:
            raise ValueError("Invalid query field")
    common = {"table", "symbol", "start", "end", "cutoff", "known_at", "limit"}
    allowed = {
        "insiders": {"form", "accession", "issuer_cik"},
        "manager_lookup": {"manager"},
        "fundamentals": {"metric", "quarters"},
        "universe": {"index"},
        "roster": {"index", "provider"},
        "roster_diff": {"index"},
    }
    if name in SPECIAL and set(params) - common - allowed.get(name, set()):
        raise ValueError("Unsupported query filter")
    if name != "insiders" and "issuer_cik" in params:
        raise ValueError("Unsupported issuer filter")
    symbol = str(params.get("symbol", "")).strip().upper().removeprefix("US.")
    if symbol and not re.fullmatch(ID, symbol):
        raise ValueError("Invalid identifier")
    if re.fullmatch(r"(?:HK\.\d{1,5}|\d{1,5}\.HK)", symbol):
        symbol = symbol.removeprefix("HK.").removesuffix(".HK").lstrip("0").zfill(4) + ".HK"
    if (name == "price_sources" or name.startswith("us_")) and re.fullmatch(r"[A-Z]{1,6}\.[A-Z]", symbol):
        symbol = symbol.replace(".", "-")
    if (name == "manager_changes" or tables.get(name, {}).get("key") == "cik") and symbol.isnumeric():
        symbol = symbol.zfill(10)
    limit = params.get("limit", 100)
    if type(limit) != int or not 1 <= limit <= 10000:
        raise ValueError("Limit must be between 1 and 10000")
    today = datetime.now(UTC).date()
    cutoff = parse_date(params.get("cutoff") or params.get("end") or str(known.date() if known else today))
    end = parse_date(params["end"]) if params.get("end") else cutoff
    start = parse_date(params["start"]) if params.get("start") else date(1900, 1, 1)
    if end < start or cutoff > today or end > cutoff or (known and cutoff > known.date()):
        raise ValueError("Invalid or future research window")
    if name in ("roster", "roster_diff") and params.get("start") and start != end:
        raise ValueError("Select one roster date with end, or use roster_prices for a date range")
    idx = params.get("index", "NDX")
    if idx not in ("SPX", "NDX", "BOTH"):
        raise ValueError("Invalid index")
    relation = {}
    receipts = {}

    def view(k):
        item = tables.get(k)
        if not item or not re.fullmatch("[a-z_][a-z0-9_]*", k):
            raise ValueError("Missing table " + k)
        if known and stamp(item["recorded_at"]) > known:
            raise ValueError("No snapshot received by this cutoff")
        version = item["version"]
        if not re.fullmatch("[a-f0-9]{64}", version):
            raise ValueError("Invalid receipt")
        if version not in receipts:
            raw = (root / "receipts" / (version + ".json")).read_bytes()
            if hashlib.sha256(raw).hexdigest() != version:
                raise ValueError("Damaged receipt")
            receipts[version] = json.loads(raw)
        receipt = receipts[version]
        if manifest["batches"].get(item["group"]) != version or receipt["group"] != item["group"]:
            raise ValueError("Mismatched receipt")
        if item != dict(receipt["tables"][k], version=version):
            raise ValueError("Catalog mismatch")
        if known and stamp(receipt["finished"]) > known:
            raise ValueError("Snapshot was not completed by cutoff")
        relation[k] = {
            k2: item[k2]
            for k2 in ("provider", "basis", "version", "sha256", "recorded_at", "start", "end", "rows")
        }
        return "read_parquet(" + sqlfile(table_path(root, item)) + ")"

    predicates = ["day between ? and ?", "available_on<=?"]
    args = [start, end, cutoff]

    def where(field, value):
        predicates.append(field + "=?")
        args.append(value)

    def filters():
        return " and ".join(predicates)

    def sec_filters():
        if params.get("metric"):
            where("metric", params["metric"])
        if params.get("quarters") is not None:
            if params["quarters"] not in (0, 1, 2, 3, 4):
                raise ValueError("Invalid duration")
            where("quarters", params["quarters"])

    notices = []
    stale = changed_inputs(root, manifest)
    with connect(root) as c:
        if name == "price_sources":
            from .quote_review import sources

            query, args = sources(view, tables, symbol, start, end, cutoff)
            notices.append(
                "Most recent observed price per dataset. Closes, trade prints, quotes and volumes have distinct bases and may be stale."
            )
        elif name == "manager_changes":
            query, args = _delta(c, view, symbol, start, end, cutoff)
            notices.append(
                "Changes in reported shares only. Share splits, reclassifications and manager mandates can affect counts."
            )
        elif name == "roster_diff":
            from .members import ENDS

            if (
                idx == "BOTH"
                or end > min(map(parse_date, ENDS.values()))
                or end < parse_date("2007-02-01" if idx == "NDX" else "1996-01-02")
            ):
                raise ValueError("Outside the common coverage of the two repositories")
            intervals = view("index_intervals")
            query = f"""select ? as day,index_id,symbol,bool_or(provider='th') as in_th,
                         bool_or(provider='auto') as in_auto
                   from {intervals} where index_id=? and ? between day and valid_to"""
            args = [end, idx, end]
            if symbol:
                query += " and symbol=?"
                args.append(symbol)
            query += " group by index_id,symbol having in_th<>in_auto order by symbol"
            notices.append("Only differences between the two reconstructed lists are returned.")
        elif name == "roster":
            provider = params.get("provider", "auto")
            if idx == "BOTH" or provider not in ("th", "auto"):
                raise ValueError("Select a single index and provider")
            from .members import ENDS

            if end > parse_date(ENDS[provider]) or end < parse_date(
                "2007-02-01" if idx == "NDX" else "1996-01-02"
            ):
                raise ValueError("Beyond this roster version")
            intervals = view("index_intervals")
            query = f"""select symbol,index_id,provider,day as included_since,? as day
                      from {intervals} where index_id=? and provider=? and ? between day and valid_to"""
            args = [end, idx, provider, end]
            if symbol:
                query += " and symbol=?"
                args.append(symbol)
            query += " order by symbol"
            notices.append("Reconstructed snapshot, not proof of trading eligibility.")
        elif name == "universe":
            pool = view("us_universe")
            prices = view("us_history")
            clause = {"SPX": "u.sp500", "NDX": "u.ndx100", "BOTH": "(u.sp500 or u.ndx100)"}[idx]
            query = f"""select u.day,u.symbol,u.sp500,u.ndx100,u.has_price,u.source,
                       case when u.has_price then p.aclose end adjusted_close,
                       case when u.has_price then p.volume end volume
                       from {pool} u left join {prices} p using(symbol,day)
                       where {clause} and u.day between ? and ?"""
            args = [start if params.get("start") else end, end]
            if symbol:
                query += " and u.symbol=?"
                args.append(symbol)
            query += " order by u.day desc,u.symbol"
            notices.append(
                "Separate Liang reconstruction. Missing prices stay null, halted or delisted names cannot be assumed tradeable."
            )
        elif name == "issuer_lookup":
            from .ownership import identities

            query, args = identities(view, symbol, start, end, cutoff)
            notices.append("Raw trading symbol grouped by issuer CIK. No attempt to merge issuers.")
        elif name == "manager_lookup":
            from .ownership import managers

            query, args = managers(view, symbol, params.get("manager"), start, end, cutoff)
            notices.append("Manager CIK, not issuer CIK. Counts include amendments returned by the search.")
        elif name == "insiders":
            from .ownership import lookup_issuer

            cik = lookup_issuer(c, view, tables, symbol, start, end, cutoff, params.get("issuer_cik"))
            if cik:
                where("cik", cik)
                if symbol:
                    ticker = symbol.split("~", 1)[0].removesuffix("-OLD").replace(".", "-")
                    predicates.append("replace(replace(symbol,'.','-'),'/','-')=?")
                    args.append(ticker)
                notices.append(
                    "Issuer CIK "
                    + cik
                    + ". With a ticker only matching filed tickers are returned. Use issuer_cik alone for the full company. Verify security class."
                )
            for column in ("accession", "form"):
                if params.get(column):
                    where(column, params[column])
            query = f"""with events as (select * from {view("form4")} where {filters()}
                   order by filing_day desc,accession,entry_id limit {limit + 1}),
               people as (select accession,string_agg(distinct owner_name,', ' order by owner_name) as owners,
                          string_agg(distinct relationship,', ' order by relationship) as roles
                          from {view("form4_owners")} where accession in (select accession from events) group by accession)
               select day,filing_day,symbol,cik,issuer,security,code,direction,derivative,shares,price,after_shares,owners,roles,form,
                      plan_checkbox,accession,entry_id from events left join people using(accession)
               order by filing_day desc,accession,entry_id"""
            notices.append(
                "Includes amendments, awards and derivative transactions. Not aggregated as net purchases."
            )
        elif name == "fundamentals":
            if symbol:
                where("symbol", symbol.replace(".", "-"))
            sec_filters()
            query = f"""select day,symbol,metric,case when status<>'different_value' then amount end as amount,
                      unit,quarters,period_start,duration_days,form,filed_at,available_on,accession,cik,tag,accepted_utc,
                      status,statement_day
                from {view("xbrl_checks")} where {filters()}
                qualify row_number() over(partition by symbol,cik,day,period_start,quarters,unit,metric
                      order by filed_at desc,accepted_utc desc nulls last,accession desc)=1
                order by day desc,symbol,metric,quarters,period_start,unit,cik"""
            notices.append(
                "Latest available filing per exact period. Currency is unchanged. Quarter lengths are grouped by day count. A conflicting paired value stays null, see xbrl_checks."
            )
        elif name == "compare_daily":
            query = f"""select y.day,y.symbol,y.close as yahoo_adjusted,a.aclose as sip_adjusted,
                       (y.close/nullif(a.aclose,0)-1)*10000 as level_gap_bps,y.volume as yahoo_volume,a.volume as sip_volume
                from {view("us_current")} y join {view("us_sip_day")} a using(symbol,day)
                where y.day between ? and ?"""
            args = [start, end]
            if symbol:
                query += " and y.symbol=?"
                args.append(symbol)
            query += " order by y.day desc,y.symbol"
            notices.append(
                "Different adjustment vintages and archive calibration. Level differences are diagnostic only."
            )
        elif name == "hk_prices":
            if not re.fullmatch(r"[0-9]{4,5}\.HK", symbol):
                raise ValueError("Enter a Hong Kong ticker such as 0700.HK")
            base = view("hk_daily")
            label = "Yahoo HK"
            cols = "symbol,day,open,high,low,close,volume"
            bound = "symbol=? and day between ? and ? and available_on<=?"
            fmt = f"select {cols},valid,'{label}' as provider,'archive' as volume_unit from {base} where {bound}"
            args = [symbol, start, end, cutoff]
            w = []
            if "ak_daily" in tables and "ak_compare" in tables:
                ak = view("ak_daily")
                pairs = view("ak_compare")
                state = c.execute(
                    f"""select count(*),countif(abs(gap_bps)>10) from {pairs}
                        where symbol=? and available_on<=?""",
                    [symbol, cutoff],
                ).fetchall()[0]
                has = c.execute(
                    f"select count(*) from {ak} where {bound}", [symbol, start, end, cutoff]
                ).fetchall()[0][0]
                if has:
                    present = c.execute(
                        f"select count(*) from {base} where {bound}", [symbol, start, end, cutoff]
                    ).fetchall()[0][0]
                    if (state[0] >= 3 and state[1] == 0) or (not present and not w):
                        w.append(f"""select {cols},valid,provider,volume_unit from {ak} where {bound}
                         qualify row_number() over(partition by symbol,day order by valid desc,received_at desc,provider desc)=1""")
                        args.extend([symbol, start, end, cutoff])
                    else:
                        notices.append(
                            "No automatic splice. Fewer than three overlaps or a close gap exceeds 10 bp."
                        )
            if "hk_review" in stale:
                notices.append(
                    "Stale review: hk_review. Tencent supplements withheld until the comparison is refreshed."
                )
            elif "hk_review" in tables and "hk_tencent" in tables:
                derived = view("hk_review")
                quotes = view("hk_tencent")
                w.append(f"""select {cols},true as valid,'Tencent Finance' as provider,'vendor' as volume_unit
                 from (select t.* from {quotes} t join {derived} d using(symbol,day) where d.status='supplement')
                 where {bound}""")
                args.extend([symbol, start, end, cutoff])
            for n, x in enumerate(w):
                fmt = f"""with base{n} as ({fmt}),extra{n} as ({x}) select * from base{n}
                     union all select * from extra{n} anti join base{n} using(symbol,day)"""
            query = f"select {cols},provider,volume_unit from ({fmt}) where valid order by day desc"
            notices.append("Archive, then daily public supplements. Never combine raw volume units.")
        elif name == "direct_comparison":
            query = f"""select a.day,a.symbol,y.raw_close as winter_close,a.close as alpaca_close,
                (y.raw_close/nullif(a.close,0)-1)*10000 as gap_bps
                from {view("alpaca_bars")} a join {view("us_current")} y using(symbol,day)
                where a.interval_name='1d' and a.day between ? and ?"""
            args = [start, end]
            if symbol:
                query += " and a.symbol=?"
                args.append(symbol)
            query += " order by a.day desc,a.symbol"
            notices.append("Raw versus split-basis closes. Review corporate actions and market coverage.")
        elif name == "minute_review":
            query = f"""select * from {view("gap_recheck")} where {filters()}"""
            if symbol:
                query += " and symbol=?"
                args.append(symbol)
            query += " order by day desc,symbol"
        else:
            item = tables[name]
            fields = item["fields"]
            if symbol:
                where(item["key"], symbol)
            for field in (
                "provider",
                "accession",
                "metric",
                "cusip",
                "session",
                "tag",
                "form",
                "status",
                "interval_name",
                "kind",
            ):
                if not params.get(field):
                    continue
                if field not in fields or not isinstance(params[field], str) or len(params[field]) > 120:
                    raise ValueError("Unsupported filter " + field)
                where(field, params[field])
            if ("index" in params and "index_id" not in fields) or (
                "review" in params and "valid" not in fields
            ):
                raise ValueError("Invalid table filter")
            if "index_id" in fields and idx != "BOTH":
                where("index_id", idx)
            if params.get("manager"):
                if "manager" not in fields:
                    raise ValueError("Select 13F reports to search managers")
                predicates.append("contains(lower(manager),lower(?))")
                args.append(params["manager"])
            if params.get("quarters") is not None:
                if "quarters" not in fields:
                    raise ValueError("Unsupported duration")
                where("quarters", params["quarters"])
            if name in ("us_sip_1m", "us_sip_30m", "us_sip_5m", "holdings13f") and not (
                symbol or params.get("accession") or params.get("cusip")
            ):
                raise ValueError("Select one symbol, filing or manager for this large table")
            if name == "holdings13f":
                notices.append(
                    "Separate amendments by accession. USD estimates use filing date conventions. Check scale_check first."
                )
            if "valid" in fields and not params.get("review"):
                predicates.append("valid")
            output = "*"
            if name == "us_missing":
                predicates.append("last_member<=?")
                args.append(cutoff)
                notices.append(
                    "Summary through the last observed membership day. Future totals are withheld."
                )
            if name in ("index_intervals", "us_identifiers", "us_segments"):
                last_column = "valid_to" if name == "index_intervals" else "through_day"
                expressions = [f"least({last_column},?) as {last_column}"]
                extra = [cutoff]
                if name == "index_intervals":
                    expressions.append("case when valid_to>? then 'window_end' else ending end as ending")
                    extra.append(cutoff)
                if name == "us_segments":
                    expressions.extend(
                        [
                            "case when query_asof<=? then query_asof end as query_asof",
                            "case when query_asof<=? then asof_original end as asof_original",
                        ]
                    )
                    extra.extend([cutoff, cutoff])
                output = "* replace (" + ",".join(expressions) + ")"
                args[:0] = extra
            ordering = ["day desc"]
            for key in (
                "start_ms",
                "end_ms",
                "timestamp_ms",
                "filed_at",
                "filing_day",
                "accession",
                "entry_id",
                "symbol",
                "cik",
                "tag",
                "metric",
                "provider",
                "sequence",
                "period_start",
                "frame",
                "amount",
                "owner_cik",
                "event_id",
            ):
                if key in fields:
                    ordering.append(
                        key + (" desc" if key.endswith("_ms") or key in ("filed_at", "filing_day") else "")
                    )
            query = f"select {output} from {view(name)} where {filters()} order by " + ",".join(ordering)
        cur = c.execute(query + f" limit {limit + 1}", args)
        cols = [d[0] for d in cur.description]
        values = cur.fetchall()
        records = [dict(zip(cols, map(canonical, r), strict=True)) for r in values[:limit]]
    for group in sorted({tables[k]["group"] for k in relation} & set(stale)):
        notices.append("Stale review: " + group + ". Newer inputs: " + ", ".join(sorted(stale[group])))
    out = dict(
        table=name,
        cutoff=cutoff.isoformat(),
        truncated=len(values) > limit,
        rows=records,
        inputs=relation,
        request=params,
        mode="received_by_cutoff" if known else "retrospective",
        execution_approved=False,
        notices=notices,
        point_in_time_verified=False,
    )
    out["id"] = hashlib.sha256(json_text(out).encode()).hexdigest()
    return out
