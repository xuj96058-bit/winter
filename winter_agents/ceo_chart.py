"""Portfolio distribution and separate observed / closed NAV series."""
from datetime import date
from html import escape
import math

import streamlit as st
from early_winter.workbench.i18n import tr
from .ceo_components import head, icon, pct, usd


_COLORS = ("#2868dc", "#13ad99", "#8359d3", "#e99b31", "#5197ce", "#db6880", "#4f728b")
_NEUTRAL = "#e6ecf4"


def _number(value):
    return type(value) in (int,float) and math.isfinite(value)


def _series(rows):
    result = {}
    for row in rows or ():
        if not isinstance(row,dict):
            return {}
        day, value = row.get("day"), row.get("nav")
        try:
            if date.fromisoformat(day).isoformat() != day or day in result or not _number(value):
                return {}
        except (TypeError,ValueError):
            return {}
        result[day] = value
    return dict(sorted(result.items()))


def _gradient(amounts, total):
    # Centre each white seam on the boundary. Tiny allocations still remain visible.
    slices = [(i,v) for i,v in enumerate(amounts) if v > 0]
    stops = []
    offset = 0.
    for i,value in slices:
        end = offset + 100 * value / total
        edge = min(.2,(end-offset)/4) if len(slices)>1 else 0.
        if edge:
            stops.append(f"#fff {offset:.5f}% {offset+edge:.5f}%")
        stops.append(f"{_COLORS[i%len(_COLORS)]} {offset+edge:.5f}% {end-edge:.5f}%")
        if edge:
            stops.append(f"#fff {end-edge:.5f}% {end:.5f}%")
        offset = end
    return ",".join(stops)


def _note(text):
    st.html(f"<div class='ceo-note'>{icon('timeline')}{escape(text)}</div>")


def _distribution(a, has_series, recorded=True):
    rows = a.get("accounts") or []
    total = a.get("nav")
    amounts = [r.get("nav") for r in rows]
    usable = (bool(rows) and _number(total) and total > 0
              and all(_number(x) and x >= 0 for x in amounts)
              and math.isclose(math.fsum(amounts),total,abs_tol=1e-6,rel_tol=1e-10))
    colors = _gradient(amounts,total) if usable else f"{_NEUTRAL} 0% 100%"
    legend = []
    for i, row in enumerate(rows):
        amount = amounts[i] if _number(amounts[i]) else None
        name = row.get("name") or row.get("id") or "—"
        if name == "news:forward":
            name = tr("新聞策略","News strategy")
        color = _COLORS[i%len(_COLORS)] if usable else _NEUTRAL
        fraction = pct(amount,total) if usable else "—"
        legend.append(f"<div class='ceo-leg'><i style='background:{color}'></i>"
                      f"<span>{escape(str(name))}</span><b>{escape(usd(amount))}</b>"
                      f"<small>{fraction}</small></div>")
    issues = a.get("issues", [])
    count = str(len(rows)) if "ledger_invalid" not in issues and (rows or "no_accounts" in issues) else "—"
    label = tr("模擬帳戶","Paper account" if count=="1" else "Paper accounts")
    if not rows:
        legend.append(escape(tr("尚無可納入的美元模擬帳戶","No eligible USD paper accounts") if count=="0"
                             else tr("暫時無法核對帳本","Ledger unavailable")))
    st.html(f"<div class='ceo-split'><div class='ceo-ring' style='background:conic-gradient({colors})'>"
            f"<div><b>{count}</b>{label}</div></div><div class='ceo-legend'>{''.join(legend)}</div></div>")
    if not rows and count == "—":
        _note(tr("總淨值待核對，暫不顯示帳戶比重。","Weights are hidden until total NAV can be verified."))
    elif rows and not usable:
        _note(tr("淨值資料不完整或無法計算比重，暫不顯示分布。","Allocation unavailable. Check the account values."))
    elif not rows:
        _note(tr("開立模擬帳戶後可在此查看淨值。","NAV appears here after a paper account is opened.")
              if count=="0" else tr("核對帳本後才會顯示總資產。","Totals are withheld until the ledger is verified."))
    elif not recorded:
        _note(tr("這次未能保存淨值觀測，請核對帳戶和本機儲存狀態。","NAV observation unavailable. Check accounts and local storage."))
    elif not has_series:
        _note(tr("累積兩日首頁觀測或共同日結後顯示淨值走勢。",
                 "NAV trends appear after two observation days or two common closes."))
    else:
        _note(tr("各帳戶按最新可核實的美元淨值計算比重。","Weights use the latest verified USD value of each account."))


def _line(points, observed):
    import plotly.graph_objects as go
    days, navs = list(points), list(points.values())
    label = tr("首頁觀測（香港）","Dashboard observations (HK)") if observed else tr("共同日結（紐約）","Common closes (NY)")
    fig = go.Figure(go.Scatter(x=days,y=navs,mode="lines+markers",name=label,
        line=dict(color=_COLORS[0],width=2.3),
        marker=dict(size=7 if len(days)<=40 else 4,color=_COLORS[0],line=dict(color="#fff",width=1)),
        hovertemplate="%{x|%Y-%m-%d}<br>USD %{y:,.2f}<extra></extra>"))
    ticks = [days[round(i*(len(days)-1)/4)] for i in range(5)] if len(days)>5 else days
    fig.update_layout(template="none",paper_bgcolor="#fff",plot_bgcolor="#fff",showlegend=False,
                      margin=dict(l=6,r=12,t=8,b=6),hovermode="closest",
                      font=dict(size=11,color="#64748b"),hoverlabel=dict(bgcolor="#fff",font_size=13))
    fig.update_xaxes(type="date",tickmode="array",tickvals=ticks,tickformat="%m/%d",fixedrange=True,
                     showgrid=False,showline=True,linecolor="#e5ebf4",automargin=True)
    fig.update_yaxes(tickprefix="$",tickformat=",.2f",nticks=4,gridcolor="#e9eff6",fixedrange=True,
                     zeroline=False,automargin=True)
    st.plotly_chart(fig,theme=None,width="stretch",height=185,key="ceo-nav-"+("hk" if observed else "ny"),
                    config={"displayModeBar":False,"scrollZoom":False},
                    alt=f"{label} · {days[0]} {usd(navs[0])} – {days[-1]} {usd(navs[-1])}")
    _note(tr("香港日期，每天保留最後一次已核實的首頁觀測。","Last verified dashboard observation per Hong Kong day.")
          if observed else tr("紐約交易日，只包括所有帳戶均已核實的收市淨值。",
                              "New York sessions with verified closing values for every account."))


def trend(a, observed):
    """Render inside the dashboard's existing left card. Never mix HK samples and NY closes."""
    a = a or {}
    sources = {"observed":_series(observed),"closed":_series(a.get("curve"))}
    options = [k for k,v in sources.items() if len(v)>=2]
    if not options:
        head(tr("資金分布","Allocation"),tr("帳戶淨值 · USD","Account NAV · USD"))
        _distribution(a,False,bool(sources["observed"]))
        return
    head(tr("資產概覽","Portfolio"),tr("模擬淨值 · USD","Paper NAV · USD"))
    labels = {"observed":tr("首頁觀測","Observations"),"closed":tr("共同日結","Common closes"),
              "allocation":tr("資金分布","Allocation")}
    modes = [*options,"allocation"]
    key = "ceo-chart-source"
    if st.session_state.get(key) not in modes:
        st.session_state.pop(key,None)
    mode = st.segmented_control(tr("資產圖表","Portfolio view"),modes,format_func=labels.get,required=True,
                                default=modes[0],key=key,label_visibility="collapsed")
    if mode == "allocation":
        _distribution(a,True)
    else:
        _line(sources[mode],mode=="observed")
