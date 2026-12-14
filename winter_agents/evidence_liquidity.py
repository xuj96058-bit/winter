"""Rule 605 execution quality diagnostics. Never supply order instructions or retroactive prices."""
from collections import defaultdict
from datetime import datetime,UTC
from math import isfinite
from . import evidence_market as m
from .evidence_forward_cost import DEFAULT


def _eligible(root,symbol,as_of):
    """Use only the latest version of each monthly report visible at the cut-off."""
    cutoff=min(m._iso(as_of or datetime.now(UTC)),m._iso(datetime.now(UTC)))
    if not m.location(root).exists():return []
    with m._db(root) as db:
        ids={r[0] for r in db.execute("""SELECT max(id) FROM batch WHERE feed IN ('nyse','605')
             AND received<=? GROUP BY feed,scope""",(cutoff,))}
    return [v for v in m.history(root,symbol,as_of=cutoff,research_archive=True) if v["batch_id"] in ids]


def profile(root,symbol,*,as_of=None):
    buckets=defaultdict(list)
    months=defaultdict(list)
    for row in _eligible(root,symbol,as_of):
        venue,*classes=row["metric"].split("_")
        month=row["period"]
        months[(venue,month)].append(row)
        if venue=="NYSE":
            lot,size,code=classes
            kind={"MXXNN":"market","LYNNN":"marketable_limit"}[code]
            buckets[(month,kind,lot,int(size))].append(row)
    def summarize(records):
        qty=sum(r["executed_shares"] for r in records)
        if not isfinite(qty) or qty<=0:raise ValueError("invalid share count")
        def average(field):
            return sum(r[field]*r["executed_shares"] for r in records)/qty
        bps=average("effective_bps") if "effective_bps" in records[0] else None
        return dict(executed_shares=qty,covered_orders=sum(r["covered_orders"] for r in records),
                 effective_usd=average("effective_usd"),realized_5m_usd=average("realized_usd"),
                 effective_bps=bps,half_spread_per_10000_usd=bps/2 if bps is not None else None,
                 difference_from_default_bps=bps-DEFAULT["spread_bps"] if bps is not None else None,
                 latest_receipt=max(r["received_at"] for r in records),
                 source_sha256=records[0]["source_sha256"])
    return dict(months=[dict(venue=v,month=t,**summarize(r)) for (v,t),r in sorted(months.items(),reverse=True)],
          buckets=[dict(month=t,kind=k,lot=l,notional_bucket=b,**summarize(r)) for (t,k,l,b),r in sorted(buckets.items())],
          default_bps=DEFAULT["spread_bps"],executable=False)


def show(st,root,sym,venue):
    with st.expander("按月份、規模和訂單類型核對價差"):
        p=profile(root,sym)
        rows=[r for r in p["months"] if r["venue"]==venue]
        if not rows:
            st.caption("該交易所尚無這個代號的合資格月報。")
            return
        st.caption(f"前瞻模擬的預設完整價差為 {p['default_bps']:g} bp。此處保留原有假設，只用月報比較。BZX 舊格式缺少同口徑的基點數值。")
        st.dataframe([{"月份":r["month"],"涵蓋訂單數":r["covered_orders"],"執行股數":r["executed_shares"],
             "每股有效價差 USD":r["effective_usd"],"每股實現價差 USD（5 分鐘）":r["realized_5m_usd"],
             "有效價差 bp":r["effective_bps"],"較預設值差異 bp":r["difference_from_default_bps"]}
             for r in rows],hide_index=True,alt="月度執行品質")
        if venue!="NYSE":return
        month=st.selectbox("NYSE 月份",[r["month"] for r in rows],key="ev-liquidity-month")
        st.dataframe([{"類別":"市價" if r["kind"]=="market" else "可成交限價","交易單位":r["lot"],
             "名義金額組別 USD":r["notional_bucket"],"涵蓋訂單數":r["covered_orders"],
             "執行股數":r["executed_shares"],"有效價差 bp":r["effective_bps"],
             "每萬元單邊半價差 USD":r["half_spread_per_10000_usd"]} for r in p["buckets"] if r["month"]==month],
             hide_index=True,alt="按名義金額和訂單類型劃分的有效價差")
        st.caption("各組價格、時點和規模構成均不同，無法把組別差異完全歸因於市場衝擊。月報以涵蓋訂單計算，未含本人的委託及成交回報。")
