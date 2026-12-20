"""Independent RTH checks on the exact same five-minute interval.
SIP is adjusted. Convert for diagnostics using the session's raw/adjusted close ratio only.
This is an ex-post integrity check, never a live eligibility or trade signal.
"""

from .store import Store


def pairing(futu, sip, daily, sessions):
    # Numeric thresholds refer to bps. Never replace a missing quote, price or size.
    return f"""with observed as (
               select f.symbol,f.day,f.available_on,f.end_ms,f.open as futu_open,f.close as futu_close,
                      f.volume as futu_volume,b.open as adj_open,b.close as adj_close,b.volume as sip_volume,
                      d.raw_close/nullif(d.aclose,0) as scale,
                      (f.end_ms>c.start_ms and f.end_ms<=c.stop_ms and
                       (f.end_ms-c.start_ms)%300000=0) in_session
               from {futu} f left join {sip} b using(symbol,day,end_ms)
                   left join {daily} d using(symbol,day)
                   left join {sessions} c using(day)),
             comparison as (
               select *,adj_open*scale sip_open_estimate,adj_close*scale sip_close_estimate,
                        (adj_close/nullif(adj_open,0)/nullif(futu_close/nullif(futu_open,0),0)-1)*10000 as bar_return_gap_bps,
                        (adj_open*scale/nullif(futu_open,0)-1)*10000 as open_gap_bps,
                        (adj_close*scale/nullif(futu_close,0)-1)*10000 as close_gap_bps
               from observed)
            select *,case when not coalesce(in_session,false) then 'outside_session'
                      when adj_open is null or adj_close is null then 'no_sip_bar'
                      when not coalesce(isfinite(scale) and scale>0,false) then 'no_scale'
                      when not coalesce(futu_open>0 and futu_close>0 and futu_volume>0 and adj_open>0
                                    and adj_close>0 and sip_volume>0,false) then 'invalid'
                      when not coalesce(abs(bar_return_gap_bps)<=10,false) then 'return_gap'
                      when not coalesce(abs(open_gap_bps)<=10 and abs(close_gap_bps)<=10,false) then 'level_gap'
                      else 'matched' end as status
              from comparison order by symbol,day,end_ms"""


def build(root, raw, install):
    with Store(root, "bar_review") as s:
        bar = s.ref("us_futu_5m")
        sip = s.ref("us_sip_5m")
        daily = s.ref("us_sip_day")
        cal = s.ref("us_sessions")
        validation = s.ref("us_intraday_checks")
        s.add(
            "us_bar_pairs",
            pairing(bar, sip, daily, cal),
            provider="Futu / archived SIP",
            basis="Matched on symbol, date and UTC close. Within-bar change and OHLC price basis tested separately. End-of-day diagnostics only.",
        )
        pairs = s.ref("us_bar_pairs")
        n = s.conn.execute(f"select count(distinct (symbol,day,end_ms)) from {bar}").fetchone()[0]
        if n != s.pending["us_bar_pairs"]["rows"]:
            raise ValueError("Inconsistent matching of bar identities")
        s.add(
            "us_pair_checks",
            f"""with bars as (
                 select symbol,day,count(*) as observed,count(adj_close) as paired,
                        countif(status='matched') as matched,countif(status='no_sip_bar') as unmatched,
                        countif(abs(bar_return_gap_bps)>10) as return_flags,
                        countif(abs(close_gap_bps)>10) as close_flags,
                        max(abs(bar_return_gap_bps)) as max_return_bps,max(abs(close_gap_bps)) as max_close_bps
                   from {pairs} group by symbol,day)
                 select b.*,day as available_on,v.expected//5 as expected5,a.complete as sip_complete,
                      a.close_gap_bps as sip_day_gap_bps,a.upstream_flag,
                      case when not coalesce(a.complete,false) then 'sip_incomplete'
                           when b.observed<>v.expected//5 then 'futu_incomplete'
                           when b.matched<>b.observed then 'bar_mismatch'
                           when coalesce(a.upstream_flag,true) or not coalesce(abs(a.close_gap_bps)<=10,false)
                               then 'session_flag'
                           else 'matched' end as status
                 from bars b left join (select day,expected from {cal}) v using(day)
                   left join {validation} a using(symbol,day)
                 order by b.symbol,b.day""",
            provider="Winter · Futu and SIP",
            basis="Full regular session. SIP daily close, all paired open/close prices and within-bar changes within 10 bp. Retrospective validation only.",
        )
        s.audit["threshold_bps"] = 10
        s.audit["outcomes"] = s.conn.execute(
            f"select status,count(*) from {s.ref('us_pair_checks')} group by 1"
        ).fetchall()
        return s.publish()
