"""Distinguish absent sessions from short days and partial sessions."""

from .store import Store


def quality(root, raw, install):
    with Store(root, "review") as s:
        day = s.ref("us_universe")
        checks = s.ref("us_intraday_checks")
        s.add(
            "intraday_coverage",
            f"""with sampled as (
                select distinct symbol from {checks})
            select u.day,u.available_on,u.symbol,u.sp500,u.ndx100,u.has_price,
                c.expected//5 as expected5,coalesce(b.n,0) as actual5,
                b.close_gap_bps,b.upstream_flag,coalesce(b.complete,false) as complete,
                case when z.symbol is null then 'outside_sample'
                     when b.symbol is null then 'no_complete_bars'
                     when not b.complete then 'partial'
                     when b.upstream_flag then 'vendor_flag'
                     when b.close_gap_bps is null then 'no_reference'
                     when abs(b.close_gap_bps)>10 then 'price_gap'
                     else 'complete' end as status
            from {day} u join (select day,expected from {s.ref("us_sessions")}) c using(day)
                left join {checks} b using(symbol,day)
                left join sampled z using(symbol)
            order by u.symbol,u.day""",
            provider="Liang · SIP · Winter",
            basis="Member-days incl. missing sessions · regular hours only · same-source 10 bp check",
        )
        s.add(
            "us_price_gaps",
            f"""select u.*,case when p.symbol is null then 'absent'
                  when p.volume=0 then 'no_volume' else 'invalid' end as reason
              from {day} u left join {s.ref("us_history")} p using(symbol,day) where not u.has_price
              order by u.symbol,u.day""",
            provider="Liang · historical membership",
            basis="No assumption of trading, recovery or zero delisting return",
        )
        s.add(
            "daily_crosscheck",
            f"""select y.day,y.symbol,y.available_on,y.close as yahoo_adjusted,
                a.aclose as sip_adjusted,10000*(y.close/nullif(a.aclose,0)-1) as level_gap_bps,
                y.volume as yahoo_volume,a.volume as sip_volume
            from {s.ref("us_current")} y join {s.ref("us_sip_day")} a using(symbol,day)
            order by y.symbol,y.day""",
            provider="Yahoo · Winter / Alpaca SIP · Liang",
            basis="Different adjustment vintages · related calibration · diagnostic only",
        )
        s.audit["status"] = s.conn.execute(f"""select status,count(*) from {s.ref("intraday_coverage")}
                   group by 1 order by 1""").fetchall()
        s.audit["versions"] = {k: v for k, v in s.initial.items() if k in ("history", "winter", "intraday")}
        return s.publish()
