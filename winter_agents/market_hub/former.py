"""Former listings, SEC Form 25 evidence and candidate prices. Never impute exits."""

from .acquire import bars_items, facts_items
from .equities import check_inputs, scan
from .store import Store, sqlfile


def links(root, raw, install):
    with Store(root, "former") as s:
        c = s.conn
        files = check_inputs(s, [i for i in facts_items(raw, False) if i[1].parent.name == "filings"])
        path = check_inputs(s, [i for i in bars_items(raw, False) if i[1].name == "ticker_map.csv"])[0]
        s.add(
            "us_identifiers",
            f"""select ticker as symbol,index_ticker,yahoo_ticker,
              case "index" when 'ndx100' then 'NDX' else 'SPX' end as index_id,
              "from"::date as day,"from"::date available_on,"to"::date through_day,member_days,note
              from read_csv({sqlfile(path)},header=true,sample_size=-1,all_varchar=true)
              order by symbol,day""",
            provider="Liang · frozen crosswalk",
            basis="Reconstructed index names, unique issues and Yahoo aliases · not an exit-price source",
        )
        s.add(
            "sec_delisting",
            f"""select cik,form,accessionNumber as accession,filingDate::date as day,
              acceptanceDateTime as accepted_utc,primaryDocument as primary_document,
              greatest(filingDate::date,try_cast(substr(acceptanceDateTime,1,10) as date))+1 as available_on
              from {scan(files)} where form in ('25','25/A','25-NSE','25-NSE/A')
              and filingDate::date<=current_date order by cik,day""",
            key="cik",
            provider="SEC · Syncster submissions",
            basis="Delisting notices can concern other securities. Filing date is not an effective date or payout.",
        )
        # Restrict the identifier inference to the final segment and a short time window.
        # Require both ticker-specific insider evidence and a nearby issuer Form 25 filing.
        c.execute(f"""create temp table last_trades as
          with final as (
            select * from {s.ref("us_segments")}
              qualify row_number() over (partition by symbol order by through_day desc,segment desc)=1),
          prices as (
            select symbol,min(day) first_price,max(day) last_price,count(*) price_days from {s.ref("us_history")}
              where valid and volume>0 group by 1)
          select p.*,f.vendor_code,f.day as segment_from,f.through_day
             from prices p join final f using(symbol)
             where p.last_price<date '2026-09-30' and f.through_day<date '2026-09-30'""")
        s.add(
            "former_issuers",
            f"""with ids as (
               select t.symbol,o.cik,arg_max(o.issuer,o.filing_day) as issuer,max(o.filing_day) as last_form4,
                   count(distinct o.accession) as filing_count
               from last_trades t join {s.ref("form4")} o on o.symbol=t.vendor_code
                 and o.filing_day between greatest(t.segment_from,t.last_price-730) and t.last_price+30
                 and o.cik is not null group by 1,2),
             matches as (select t.*,i.cik,i.issuer,i.last_form4,i.filing_count,
                   f.day as notice,f.form,f.accession,f.available_on as notice_available,
                   count(distinct i.cik) over(partition by t.symbol) as candidates,
                   count(f.accession) over(partition by t.symbol) as notices
               from last_trades t left join ids i using(symbol)
                 left join {s.ref("sec_delisting")} f on f.cik=i.cik
                   and f.day between t.last_price-30 and t.last_price+60
                   and f.form in ('25','25-NSE'))
             select *,last_price as day,greatest(last_price+1,last_form4+1,notice_available) as available_on,
                case when candidates=0 then 'no_form4'
                     when candidates>1 or notices>1 then 'ambiguous'
                     when notices=0 then 'no_notice'
                     when filing_count<3 or abs(notice-last_price)>10 or through_day<>last_price then 'review'
                     else 'corroborated' end as status
               from matches order by symbol,notice""",
            provider="Liang / SEC Form 4 + Form 25",
            basis="Issuer-level evidence near last market observation · not proof of a specific share-class exit or proceeds",
        )
        s.audit["status"] = c.execute(
            f"select status,count(distinct symbol) from {s.ref('former_issuers')} group by 1"
        ).fetchall()
        return s.publish()


def candidates(root, raw, install):
    with Store(root, "candidates") as s:
        s.add(
            "gap_candidates",
            f"""select g.symbol,g.day,g.available_on,g.reason,
              d.vendor_code,d.raw_close,d.aclose as archive_adjusted,d.volume as archive_volume,
              h.aclose as original_adjusted,b.complete,b.upstream_flag,b.close_gap_bps,
              case when d.raw_close is null then 'no_source'
                   when m.symbol is null then 'no_segment'
                   when not coalesce(b.complete,false) then 'partial'
                   when b.upstream_flag then 'flagged'
                   when coalesce(abs(b.close_gap_bps),10000)>10 then 'price_gap'
                   when not (d.volume>0 and d.aclose>0 and d.raw_close>0) then 'invalid'
                   when h.aclose is not null and abs(d.aclose/h.aclose-1)>0.001 then 'different_basis'
                   else 'single_source' end as status
              from {s.ref("us_price_gaps")} g
                left join {s.ref("us_sip_day")} d using(symbol,day)
                left join {s.ref("us_history")} h using(symbol,day)
                left join {s.ref("us_30m_checks")} b using(symbol,day)
                left join {s.ref("us_segments")} m on m.symbol=g.symbol and m.vendor_code=d.vendor_code
                   and d.day between m.day and m.through_day
              where g.day>=date '2016-01-01' order by g.symbol,g.day""",
            provider="Winter · daily gap review",
            basis="Parallel SIP candidate · same-vendor checks only · never substituted into the original panel",
        )
        return s.publish()
