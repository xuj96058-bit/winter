"""Normalize unambiguous Company Facts without shifting fiscal periods to calendar month ends."""

import pyarrow as pa

from .sec_archive import SCHEMA
from .store import Store

INSTANT = (
    "assets",
    "equity",
    "liabilities",
    "current_assets",
    "current_liabilities",
    "cash",
    "inventory",
    "long_term_debt",
    "shares_outstanding",
)


def durations():
    """Elapsed calendar days, inclusive. Unusual and stub periods stay in the raw facts."""
    return """case when instant and period_start is null then 0
                   when not instant then case
                     when duration_days between 80 and 101 then 1
                     when duration_days between 170 and 196 then 2
                     when duration_days between 255 and 287 then 3
                     when duration_days between 350 and 380 then 4 end end"""


def build(root, raw, install):
    with Store(root, "xbrl") as s:
        c = s.conn
        aliases = [
            dict(metric=k, tag=t, priority=i, instant=k in INSTANT)
            for k, names in SCHEMA.items()
            for i, t in enumerate(names)
        ]
        c.register("metric_aliases", pa.Table.from_pylist(aliases))
        f = s.ref("companyfacts")
        m = s.ref("sec_metrics")
        c.execute(f"""create temp table tagged as
              select symbol,cik,metric,tag,taxonomy,unit,form,accession,period_start,day,
                    (day-period_start)+1 as duration_days,{durations()} as quarters,
                    priority,filed_at,available_on,accepted_utc,amount,fy,fp
              from {f} join metric_aliases using(tag)
              where taxonomy in ('us-gaap','ifrs-full','dei') and
                    regexp_matches(form,'^(10-Q|10-K|20-F|40-F|6-K)(/A)?$') and
                    case when ends_with(metric,'eps') then regexp_matches(unit,'^[A-Z]{{3}}/shares$')
                         when metric in ('diluted_shares','shares_outstanding') then unit='shares'
                         else regexp_matches(unit,'^[A-Z]{{3}}$') end""")
        s.audit["nonstandard_duration"] = c.execute(
            "select count(*) from tagged where quarters is null"
        ).fetchone()[0]
        c.execute("""create temp table unique_values as
             select * exclude(amount),min(amount) as amount,count(distinct amount) as versions
             from tagged where quarters is not null group by all""")
        s.audit["conflicting_values"] = c.execute(
            "select count(*) from unique_values where versions>1"
        ).fetchone()[0]
        # Preserve each accession. Never synthesize a fourth-quarter number or assume a USD conversion.
        s.add(
            "xbrl_metrics",
            """with ranked as (
               select * exclude(versions,priority) from unique_values
               qualify row_number() over(partition by symbol,cik,day,period_start,quarters,accession,unit,metric
                         order by priority,tag,taxonomy)=1 and versions=1)
             select *,case when last_day(day)-day<=day-(date_trunc('month',day)::date-1)
                             then last_day(day) else date_trunc('month',day)::date-1 end as nearest_month_end
             from ranked order by symbol,day,filed_at,metric""",
            provider="SEC Company Facts · exact fiscal dates",
            basis="Original currency. Durations grouped by day count, with exact dates retained. 0 means instant. No inferred fourth quarter.",
        )
        x = s.ref("xbrl_metrics")
        s.add(
            "xbrl_checks",
            f"""with groups as (
                select symbol,cik,accession,nearest_month_end,metric,unit,quarters,count(*) as periods
                from {x} group by all having count(*)>1)
            select a.symbol,a.cik,a.accession,a.day,a.period_start,a.quarters,a.duration_days,
            a.form,a.accepted_utc,a.filed_at,greatest(a.available_on,b.available_on) as available_on,a.metric,a.tag,a.unit,
            a.amount,b.day as statement_day,b.tag as statement_tag,b.amount as statement_amount,
            case when b.day is null then 'no_pair' when g.periods>1 then 'multiple_periods'
                 when a.tag<>b.tag then 'different_tag'
                 when a.amount<>b.amount then 'different_value'
                 when a.day<>b.day then 'month_rounding' else 'matched' end as status
            from {x} a left join groups g using(symbol,cik,accession,nearest_month_end,metric,unit,quarters)
                 left join {m} b on a.symbol=b.symbol and a.cik=b.cik and a.accession=b.accession
                and a.metric=b.metric and a.quarters=b.quarters and a.unit=b.unit and a.nearest_month_end=b.day
            order by a.symbol,a.day,a.filed_at,a.metric""",
            provider="SEC Company Facts / SEC Financial Statements",
            basis="Same filing, metric, unit, duration and nearest month-end. Comparison only. Values are never summed across sources.",
        )
        if s.pending["xbrl_metrics"]["rows"] != s.pending["xbrl_checks"]["rows"]:
            raise ValueError("A company fact matched multiple statements")
        s.add(
            "xbrl_coverage",
            f"""with counts as (select symbol,count(*) as facts,count(distinct metric) as metrics,
                countif(status='matched') exact_matches,countif(status='month_rounding') rounded_dates,
                countif(status='different_value') conflicts,countif(status='different_tag') tag_difference,
                countif(status='multiple_periods') multiple_periods,
                countif(status='no_pair') unpaired,max(day) latest_period,max(filed_at) latest_filing
                from {s.ref("xbrl_checks")} group by symbol)
            select a.symbol,a.cik,a.issuer,a.current_member,current_date as day,current_date as available_on,
                b.* exclude(symbol) from {s.ref("financial_coverage")} a left join counts b using(symbol)
             order by a.symbol""",
            provider="Winter · XBRL coverage",
            basis="Reporting periods are shown as filed. Counts overlap the financial statements. Missing amounts remain unknown.",
        )
        return s.publish()
