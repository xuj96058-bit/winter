"""Reconcile each source roster on the session date, retaining every unresolved ticker."""

from .store import Store

BASIS = "Historical reconstruction on session dates. No observation is dropped for missing prices or reused tickers."


def observations(intervals, identifiers, calendar, universe, prices):
    # Both membership and security mapping are intervals. Restrict each by date BEFORE matching prices.
    return f"""with observation as (
       select i.provider,i.index_id,i.symbol,c.day
       from {intervals} i join {calendar} c on c.day between i.day and i.valid_to),
      mapping as (
       select o.provider,o.index_id,o.symbol,o.day,count(distinct x.symbol) as candidates,
              case when count(distinct x.symbol)=1 then min(x.symbol) end as issue_id
       from observation o left join {identifiers} x
         on x.index_id=o.index_id and replace(x.index_ticker,'.','-')=replace(o.symbol,'.','-')
             and o.day between x.day and x.through_day
       group by 1,2,3,4),
      linked as (
       select m.*,m.day as available_on,p.source price_source,p.aclose,p.volume,
         case when m.candidates=0 then 'no_mapping'
              when m.candidates>1 then 'ambiguous'
              when not coalesce(case when m.index_id='NDX' then u.ndx100 else u.sp500 end,false)
                   then 'membership_disagreement'
              when not coalesce(u.has_price and p.valid and p.volume>0 and p.aclose>0,false)
                   then 'missing_price'
              else 'matched' end as status
       from mapping m left join {universe} u on m.issue_id=u.symbol and m.day=u.day
              left join {prices} p on m.issue_id=p.symbol and m.day=p.day)
    select provider,index_id,day,available_on,symbol,issue_id,candidates,status,
           case when status='matched' then aclose end as adjusted_close,
           case when status='matched' then volume end as volume,
           case when status='matched' then price_source end as price_source
    from linked"""


def build(root, raw, install):
    with Store(root, "roster_link") as s:
        # Restrict both inputs to the validated NYSE schedule and the dated history of the archive.
        u = s.ref("us_universe")
        sessions = s.ref("us_sessions")
        active = f"(select c.day from {sessions} c where c.day between (select min(day) from {u}) and (select max(day) from {u}))"
        i = s.ref("index_intervals")
        x = s.ref("us_identifiers")
        prices = s.ref("us_history")
        con = s.conn
        expected = con.execute(
            f"select count(*) from {i} i join {active} c on c.day between i.day and i.valid_to"
        ).fetchone()[0]
        s.add(
            "roster_prices",
            observations(i, x, active, u, prices),
            provider="Auto-Index / thuningxu / Liang",
            basis=BASIS,
        )
        if s.pending["roster_prices"]["rows"] != expected:
            raise ValueError("Roster join changed the size of the universe")
        linked = s.ref("roster_prices")
        s.add(
            "roster_coverage",
            f"""select provider,index_id,day,day as available_on,
                  count(*) as members,countif(status='matched')::bigint as priced,
                  countif(status='no_mapping')::bigint as no_mapping,
                  countif(status='ambiguous')::bigint as ambiguous,
                  countif(status='membership_disagreement')::bigint as disagreement,
                  countif(status='missing_price')::bigint as missing_price,
                  countif(status='matched' and contains(issue_id,'~'))::bigint as archived_issue,
                  round(100*countif(status='matched')/count(*),3) as percent_priced
                  from {linked} group by provider,index_id,day order by provider,index_id,day""",
            provider="Winter · constituent coverage",
            key="index_id",
            basis="One source and date per row. The same member may be present in both indexes or sources.",
        )
        # Some historical files back-label old sessions with a later ticker. Show possible
        # crosswalks separately without changing the strict price panel or historical eligibility.
        s.add(
            "roster_aliases",
            f"""with codes as (
                   select replace(index_ticker,'.','-') as code,symbol as id from {x}
                   union select replace(yahoo_ticker,'.','-'),symbol from {x} where yahoo_ticker is not null),
                names as (select code,min(id) as id from codes group by code having count(distinct id)=1),
                proposed as (
                   select a.provider,a.index_id,a.symbol,a.day,n.id as candidate_id,
                          min(b.index_ticker) as historical_ticker
                   from {linked} a join names n on n.code=replace(a.symbol,'.','-')
                   join {x} b on n.id=b.symbol and a.index_id=b.index_id and a.day between b.day and b.through_day
                   where a.status='no_mapping'
                   group by a.provider,a.index_id,a.symbol,a.day,n.id
                   having count(distinct b.index_ticker)=1)
               select a.*,current_date as available_on,p.aclose as candidate_close,'review' as status
               from proposed a join {u} m on m.symbol=a.candidate_id and m.day=a.day and m.has_price and
                   (case when a.index_id='NDX' then m.ndx100 else m.sp500 end)
               join {prices} p on p.symbol=a.candidate_id and p.day=a.day and p.valid
               where not exists (select 1 from {linked} l where l.index_id=a.index_id and l.provider=a.provider
                              and l.day=a.day and l.issue_id=a.candidate_id)
               order by a.provider,a.index_id,a.day,a.symbol""",
            provider="Winter · alias diagnostics",
            require=False,
            basis="Retrospective candidate only. Subsequent ticker names may have been applied to older historical lists.",
        )
        s.audit["expected"] = expected
        s.audit["by_status"] = con.execute(
            f"select provider,index_id,status,count(*) from {linked} group by 1,2,3 order by 1,2,3"
        ).fetchall()
        return s.publish()
