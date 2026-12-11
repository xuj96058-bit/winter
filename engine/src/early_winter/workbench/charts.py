"""Presentation calculations, independent of the frozen research scorer."""
from __future__ import annotations

import pandas as pd
import plotly.graph_objects as go
from calendar import month_abbr

from .i18n import tr

COLORS = ["#2563EB", "#D97706", "#0F766E", "#7C3AED", "#DB2777", "#64748B"]


def window_curve(curve: pd.DataFrame, start=None, end=None) -> pd.DataFrame:
    """Rebase to the mark immediately before the selected window when available.

    No additional trades are simulated. If the first available row is selected,
    it is the starting mark and its unknown preceding return is not invented.
    """
    if curve.empty or not {"date", "equity"}.issubset(curve.columns):
        return pd.DataFrame()
    frame = curve.copy()
    frame["date"] = pd.to_datetime(frame["date"], errors="coerce")
    frame["equity"] = pd.to_numeric(frame["equity"], errors="coerce")
    frame = frame.dropna(subset=["date", "equity"]).sort_values("date")
    if frame.empty or frame["date"].duplicated().any() or (frame["equity"] <= 0).any():
        raise ValueError("資金曲線需要唯一日期及正數淨值。")
    start = pd.Timestamp(start) if start else frame["date"].iloc[0]
    end = pd.Timestamp(end) if end else frame["date"].iloc[-1]
    visible = frame.loc[frame["date"].between(start, end)].copy()
    if visible.empty:
        return visible
    previous = frame.loc[frame["date"] < visible["date"].iloc[0]]
    base = float(previous["equity"].iloc[-1] if len(previous) else visible["equity"].iloc[0])
    visible["normalized"] = visible["equity"] / base * 100
    peaks = visible["equity"].cummax().clip(lower=base)
    visible["drawdown"] = (visible["equity"] / peaks - 1) * 100
    visible["daily_return"] = visible["equity"].pct_change()
    visible.loc[visible.index[0], "daily_return"] = visible["equity"].iloc[0] / base - 1
    visible.attrs["base_equity"] = base
    visible.attrs["base_date"] = str((previous if len(previous) else visible)["date"].iloc[-1 if len(previous) else 0].date())
    visible.attrs["has_prior_mark"] = bool(len(previous))
    return visible


def style_figure(fig: go.Figure, height=340, y_title=None) -> go.Figure:
    fig.update_layout(
        height=height, margin=dict(l=54, r=16, t=22, b=35),
        paper_bgcolor="rgba(0,0,0,0)", plot_bgcolor="rgba(0,0,0,0)",
        font=dict(family="Segoe UI, Microsoft JhengHei, sans-serif", size=12, color="#64748B"),
        hovermode="x unified", hoverlabel=dict(bgcolor="white", font_size=12),
        legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0, title=None),
        xaxis=dict(showgrid=False, zeroline=False, title=None, automargin=True),
        yaxis=dict(gridcolor="#E2E8F0", zeroline=False, title=y_title, automargin=True),
    )
    return fig


def comparison_figure(curves: dict[str, pd.DataFrame], field="normalized", height=350) -> go.Figure:
    fig = go.Figure()
    for i, (name, frame) in enumerate(curves.items()):
        if frame.empty or field not in frame:
            continue
        fig.add_trace(go.Scatter(
            x=frame["date"], y=frame[field], name=name, mode="lines",
            line=dict(color=COLORS[i % len(COLORS)], width=2.8 if i == 0 else 1.8),
            fill="tozeroy" if field == "drawdown" and len(curves) == 1 else None,
            hovertemplate="%{y:.2f}" + ("%" if field == "drawdown" else "") + "<extra>%{fullData.name}</extra>",
        ))
    return style_figure(fig, height, tr("回撤 %", "Drawdown %") if field == "drawdown" else tr("淨值指數", "NAV index"))


def monthly_returns(frame: pd.DataFrame) -> pd.DataFrame:
    if frame.empty:
        return pd.DataFrame()
    data = frame.set_index("date")["daily_return"]
    monthly = (1 + data).resample("ME").prod(min_count=1) - 1
    result = pd.DataFrame({"year": monthly.index.year, "month": monthly.index.month, "return": monthly.values * 100})
    return result.pivot(index="year", columns="month", values="return").reindex(columns=range(1, 13))


def monthly_figure(frame: pd.DataFrame) -> go.Figure:
    table = monthly_returns(frame)
    fig = go.Figure(go.Heatmap(
        z=table.values, x=[tr(f"{m}月", month_abbr[m]) for m in table.columns], y=table.index.astype(str),
        text=table.map(lambda v: f"{v:+.1f}%" if pd.notna(v) else "").values,
        texttemplate="%{text}", textfont=dict(size=12, color="#1E293B"),
        colorscale=[[0, "#E9B66F"], [.5, "#F8FAFD"], [1, "#65AA8C"]],
        zmid=0, showscale=False, xgap=5, ygap=5,
        hovertemplate=tr("%{y}年 %{x}：%{z:.2f}%<extra></extra>", "%{x} %{y}: %{z:.2f}%<extra></extra>"), hoverongaps=False,
    ))
    style_figure(fig, max(145, 55 * len(table) + 60))
    fig.update_layout(hovermode="closest", yaxis=dict(type="category", autorange="reversed", showgrid=False))
    return fig


def exposure_figure(frame: pd.DataFrame) -> go.Figure:
    fig = go.Figure()
    if "gross_exp" in frame:
        fig.add_trace(go.Scatter(x=frame.date, y=pd.to_numeric(frame.gross_exp) * 100,
            name=tr("實際總曝險", "Gross exposure"), line=dict(color=COLORS[0], width=2), fill="tozeroy"))
    if "agent_multiplier" in frame:
        fig.add_trace(go.Scatter(x=frame.date, y=pd.to_numeric(frame.agent_multiplier) * 100,
            name=tr("原策略倍率", "Strategy multiplier"), line=dict(color=COLORS[1], width=1.6, shape="hv")))
    return style_figure(fig, 220, "%")
