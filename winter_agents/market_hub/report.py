"""Aggregate health indicators for local operators. Never returns customer or credential data."""

from .store import catalog, changed_inputs, connect, sqlfile, table_path


def profile(root):
    db = catalog(root)
    t = db["tables"]
    result = {
        "tables": len(t),
        "bytes": sum(x["bytes"] for x in t.values()),
        "outdated": changed_inputs(root, db),
        "groups": len(db["batches"]),
        "updated_at": db.get("updated_at"),
        "execution_approved": False,
    }

    def ref(name):
        return "read_parquet(" + sqlfile(table_path(root, t[name])) + ")"

    with connect(root) as c:

        def summary(section, tab, columns, suffix=""):
            if tab in t:
                cur = c.execute("select " + columns + " from " + ref(tab) + " " + suffix)
                labels = [d[0] for d in cur.description]
                result[section] = [dict(zip(labels, row, strict=True)) for row in cur.fetchall()]

        summary(
            "daily",
            "us_history",
            "source,count(distinct symbol) as ids,count(*) as bars,min(day) as first_day,max(day) as last_day",
            "group by 1 order by 1",
        )
        summary(
            "sina_us",
            "us_sina_coverage",
            """count(*) as ids,count(last_sina) as received,
              sum(bars)::bigint as bars,max(last_sina) as last_day,max(last_winter) as winter_day,
              countif(last_sina=(select max(last_sina) from """
            + (ref("us_sina_coverage") if "us_sina_coverage" in t else "sina")
            + """)) as latest,
              countif(status='matched') as recent_match,countif(status='review') as review,
              sum(overlap_days)::bigint as pairs,sum(flags)::bigint as flagged""",
        )
        summary(
            "members",
            "us_universe",
            """count(*) as stock_days,countif(has_price) as priced,
            countif(not has_price) as missing,countif(has_price and source='alpaca') as archived_sip,
            count(distinct symbol) as ids""",
            "where day>=date '2016-01-01'",
        )
        summary("gaps", "gap_candidates", "status,count(*) as n", "group by 1 order by 1")
        summary(
            "minute",
            "intraday_coverage",
            "status,count(*) as n,countif(ndx100) as ndx_days",
            "group by 1 order by 1",
        )
        summary(
            "sessions",
            "us_intraday_checks",
            """count(*) as n,count(distinct symbol) as ids,countif(complete) as complete,
                countif(complete and not upstream_flag and abs(close_gap_bps)<=10) as close_check""",
        )
        summary(
            "independent",
            "us_pair_checks",
            """count(*) as sessions,count(distinct symbol) as ids,
                countif(status='matched') as passed,count(distinct symbol) filter(where status='matched') as passed_ids,
                sum(observed)::bigint as observed,sum(paired)::bigint as paired,sum(matched)::bigint as matched,
                sum(close_flags)::bigint as close_flags,sum(return_flags)::bigint as return_flags""",
        )
        summary(
            "repair",
            "gap_recheck",
            """count(*) as n,countif(complete) as complete,
                countif(complete and not upstream_flag and abs(close_gap_bps)<=10) as close_check""",
        )
        summary(
            "ndx",
            "ndx_compare",
            """provider,count(*) as n,countif(covered) covered,
             countif(agree) as agree,countif(covered and not agree) as disagree""",
            "group by 1 order by 1",
        )
        summary(
            "idx",
            "index_crosscheck",
            "symbol,count(*) as events,countif(agree) as agree,countif(not agree) as disagree",
            "group by 1 order by 1",
        )
        summary(
            "constituent_prices",
            "roster_coverage",
            """provider,index_id,count(*) as sessions,
                 min(day) as first_day,max(day) as last_day,sum(members)::bigint as observations,
                 sum(priced)::bigint as priced,sum(no_mapping)::bigint as no_mapping,
                 sum(ambiguous)::bigint as ambiguous,sum(disagreement)::bigint as disagreement,
                 sum(missing_price)::bigint as missing_price,sum(archived_issue)::bigint as archived_issue,
                 countif(priced=members) as fully_covered""",
            "group by 1,2 order by 1,2",
        )
        summary("former", "former_issuers", "status,count(distinct symbol) as ids", "group by 1 order by 1")
        summary(
            "financials",
            "financial_coverage",
            """current_member,count(*) as ids,countif(company_facts>0) as with_facts,
                countif(metrics>0) as with_metrics,countif(statement_facts>0) as with_statements,
                min(first_filing) as first_filing,max(last_filing) as last_filing""",
            "group by 1 order by 1 desc",
        )
        summary(
            "xbrl",
            "xbrl_coverage",
            """current_member,count(*) as ids,count(metrics) as with_metrics,
                sum(facts)::bigint as metrics,sum(exact_matches)::bigint as exact_pairs,
                sum(rounded_dates)::bigint as rounded_dates,sum(conflicts)::bigint as conflicts,
                sum(tag_difference)::bigint as different_tags,sum(multiple_periods)::bigint as multiple_periods,
                sum(unpaired)::bigint as no_pair,max(latest_filing) latest_filing""",
            "group by 1 order by 1 desc",
        )
        summary(
            "managers",
            "checks13f",
            """count(*) as filings,count(distinct cik) as managers,countif(agrees) as matched,
            countif(scale_check='check_unit') as check_unit,countif(scale_check='ambiguous') as ambiguous,
            min(filed_at) as first_filing,max(filed_at) as last_filing""",
        )
        summary(
            "insiders",
            "form4",
            "count(*) as events,min(filing_day) as first_filing,max(filing_day) as last_filing",
        )
        summary(
            "akshare",
            "ak_coverage",
            """market,count(*) as ids,sum(bars)::bigint as bars,min(day) as earliest_last,
            max(day) as latest,sum(overlap_days)::bigint as overlaps,sum(flagged)::bigint as flagged""",
            "group by 1 order by 1",
        )
        # Compare the latest observed market day. Either provider can be ahead.
        for first, second, key in (
            ("hk_tencent", "ak_daily", "hk_latest"),
            ("us_sina", "us_current", "us_latest"),
        ):
            if first not in t or second not in t:
                continue
            other = (
                f"""select symbol,day,close as other_close from {ref(second)} where valid and volume>0
                qualify row_number() over(partition by symbol,day order by received_at desc,provider desc)=1"""
                if key == "hk_latest"
                else f"select symbol,day,raw_close as other_close from {ref(second)} where volume>0 and raw_close>0"
            )
            cursor = c.execute(f"""with lhs as (select symbol,day,close from {ref(first)} where volume>0 and close>0),
              rhs as ({other}), final_date as (
                  select greatest((select max(day) from lhs),(select max(day) from rhs)) last_day),
              joined as (
                 select symbol,day,close,other_close,round(10000*(close/nullif(other_close,0)-1),4) gap
                 from (select * from lhs where day=(select last_day from final_date))
                 full join (select * from rhs where day=(select last_day from final_date)) using(symbol,day))
              select max(day) last_day,count(*) observations,count(gap) paired,
                 count(*) filter(where abs(gap)<=10) close_match,count(*) filter(where abs(gap)>10) as review,
                 countif(gap is null) single_source,countif(other_close is null) as first_only,
                 countif(close is null) as second_only from joined""")
            result[key] = [dict(zip((d[0] for d in cursor.description), cursor.fetchone(), strict=True))]
        summary(
            "hongkong",
            "hk_coverage",
            """count(*) as ids,max(day) as last_day,countif(event='suspension') as suspension_notices,
            countif(discrepancies>0) as company_differences,sum(supplements)::bigint as new_observations,
            countif(day=(select max(day) from """
            + (ref("hk_coverage") if "hk_coverage" in t else "hk")
            + """)) as last_count""",
        )
    return result
