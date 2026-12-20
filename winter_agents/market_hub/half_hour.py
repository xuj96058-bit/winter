"""Independent topology checks for regular-session 30-minute bars."""

from .acquire import bars_items
from .store import Store


def check(root, raw, install):
    with Store(root, "half_hour") as s:
        url, path, _, sha = next(
            a for a in bars_items(raw, False) if a[1].name == "close_flags_30m.parquet"
        )
        flags = s.source(path, url, sha, len(sha) == 40)
        s.add(
            "us_30m_checks",
            f"""with obs as (
            select b.symbol,b.day,count(*) n,min(b.start_ms) first_ms,max(b.start_ms) last_ms,
             arg_max(b.close,b.start_ms) last_close,count(distinct b.start_ms) unique_bars,
             bool_and(b.valid and b.start_ms%1800000=0) all_valid
            from {s.ref("us_sip_30m")} b where b.session='rth' group by 1,2)
            select a.*,a.day as available_on,s.expected//30 expected30,
               a.n=expected30 and a.n=a.unique_bars and a.all_valid and a.first_ms=s.start_ms
                  and a.last_ms+1800000=s.stop_ms as complete,
               10000*(last_close/nullif(d.aclose,0)-1) as close_gap_bps,
               f.ticker is not null as upstream_flag
             from obs a join {s.ref("us_sessions")} s on s.day=a.day left join {s.ref("us_sip_day")} d
             on d.day=a.day and d.symbol=a.symbol
             left join read_parquet({flags}) f on a.symbol=f.ticker and a.day=f.date
             order by a.symbol,a.day""",
            provider="Liang · Alpaca SIP",
            basis="30-minute regular session coverage · same-vendor daily reference",
        )
        return s.publish()
