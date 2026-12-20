"""Winter's first screen. Read local ledgers, never start work from a refresh."""
from datetime import datetime, timezone
from html import escape
from pathlib import Path

import streamlit as st

from early_winter.workbench.i18n import tr
from early_winter.workbench.navigation import DEPARTMENT_TITLES
from . import ceo_accounts, ceo_history, ceo_operations, ceo_research, ceo_chart, ceo_detail
from .ceo_components import HK, head, icon, jump, n, pct, tone, usd

DEPTS = (
    ("news", "新聞收集部", "newspaper"),
    ("research", "市場研究部", "query_stats"),
    ("strategy", "策略開發部", "science"),
    ("risk", "風控部", "shield"),
    ("execution", "模擬執行部", "candlestick_chart"),
)
ACCOUNT_ALERTS = {
    "ledger_invalid": ("error", "帳本未通過核對，已隱藏合計", "Ledger mismatch. Totals are withheld."),
    "risk_halt": ("error", "模擬帳戶已被風控暫停", "Risk controls halted a paper account."),
    "stale_price": ("warning", "持倉價格已過期，暫停估值", "Stale prices. Valuation withheld."),
    "missing_price": ("warning", "持倉缺少可核實的價格", "Missing verified position prices."),
    "monitor_error": ("warning", "模擬行情更新失敗", "A paper market data check failed."),
    "supervision_off": ("warning", "有模擬帳戶未啟用風控監管", "Risk supervision is off for a paper account."),
    "entry_paused": ("info", "有模擬帳戶已暫停開倉", "New positions are paused for a paper account."),
    "history_invalid": ("warning", "部分日結紀錄未通過核對", "Some closing records failed validation."),
    "unsupported_currency": ("info", "非美元帳戶未納入合計", "Non-USD accounts are excluded."),
}


def _metrics(a, budget):
    def tile(title, symbol, amount, detail, style=""):
        return (f'<div class="ceo-kpi {style}"><div>{title}{icon(symbol)}</div>'
                f'<strong>{escape(amount)}</strong><small>{escape(detail)}</small></div>')

    pnl, exposure, capital, nav = (a.get(k) for k in ("pnl","exposure","capital","nav"))
    spent, limit = budget.get("spent"), budget.get("limit")
    remaining = usd(budget.get("available"), precise=True)
    cost_note = tr(f"可用 {remaining}  /  {usd(limit)}", f"Free {remaining}  /  {usd(limit)}")
    tiles = [
        tile(tr("交易員模擬總資產", "Trader paper assets"), "account_balance_wallet", usd(nav),
             tr("期初本金 ", "Opening capital ") + usd(capital), "hero"),
        tile(tr("累計損益", "Total P&L"), "monitoring", usd(pnl, signed=True),
             tr("累計回報 ", "Since inception ") + pct(pnl, capital, True), tone(pnl)),
        tile(tr("總持倉敞口", "Gross exposure"), "donut_large", pct(exposure, nav),
             tr("持倉市值合計 ", "Gross positions ") + usd(exposure)),
        tile(tr("今日 API 支出", "API spend today"), "toll", usd(spent,precise=True), cost_note),
    ]
    st.html('<div class="ceo-kpis">' + "".join(tiles) + '</div>')


def _attention(a, r, o):
    alerts = []
    def add(code, level, target, zh, en):
        alerts.append(dict(code=code,level=level,target=target,label=tr(zh,en)))

    for code in a.get("issues", []):
        if code in ACCOUNT_ALERTS:
            level, zh, en = ACCOUNT_ALERTS[code]
            add(code,level,"execution",zh,en)
    for code in a.get("experiments", {}).get("issues", []):
        if code in ACCOUNT_ALERTS:
            level, zh, en = ACCOUNT_ALERTS[code]
            add("experiment-"+code, level, "ledger", "策略實驗 · "+zh, "Strategy experiments · "+en)
    for source, target, zh, en in (("pending_vibe","reviews","待審模擬提案","paper proposals to review"),
                                   ("pending_strategy","strategy_review","待審策略版本","strategy versions to review")):
        if amount := r.get(source):
            add(source,"warning",target,f"{zh} · {amount}",f"{amount} {en}")
    for name, department, _ in DEPTS:
        group = r.get("departments",{}).get(name,{})
        if amount := (group.get("stalled") or 0) + (group.get("failed") or 0):
            en = DEPARTMENT_TITLES[department][1]
            add("failed-"+name, "error", name, f"{department}有 {amount} 項任務失敗或逾時",f"{en} · {amount} failed or stalled")
    codes = {x["code"] for x in o.get("alerts",[])}
    if {"supervisor_unknown","workers_unknown"} <= codes:
        add("unconfirmed","warning","automation","監察器及背景工作尚無可核實的回報","Supervisor and worker reports are unavailable")
        codes -= {"supervisor_unknown","workers_unknown"}
    for row in o.get("alerts",[]):
        if row["code"] in codes:
            target = "cloud" if row["code"]=="macro_waiting_cloud" else row["target"]
            add(row["code"],row["level"],target,row["zh"],row["en"])
    if r.get("issues"):
        add("research_partial","info","results","部分研究資料未能讀取，統計可能不完整","Some research sources are unavailable. Counts may be partial.")
    return sorted(alerts,key=lambda x: {"error":0,"warning":1,"info":2}[x["level"]])


def _inbox(alerts):
    head(tr("需要關注","Needs attention"), tr(f"{len(alerts)} 項", f"{len(alerts)} items"))
    def show(items):
        for alert in items:
            symbol = {"warning":"warning","error":"error","info":"info"}[alert["level"]]
            jump(alert["target"],"alert-"+alert["level"]+"-"+alert["code"],alert["label"],type="tertiary",
                 icon=f":material/{symbol}:",width="stretch")
    if not alerts:
        st.html(f'<div class="ceo-clear">{icon("check_circle")}{tr("已讀取的紀錄沒有待處理提示。","No alerts from the available records.")}</div>')
    show(alerts[:3])
    if len(alerts)>3:
        with st.expander(tr(f"另外 {len(alerts)-3} 項",f"{len(alerts)-3} more")):
            show(alerts[3:])


def _departments(a, r):
    count = n(len(a.get("accounts", []))) if "ledger_invalid" not in a.get("issues", []) else "—"
    done = n(r.get("departments",{}).get("research",{}).get("done"))
    metrics = {
        "news": tr(f"今日處理 {n(r.get('news_processed'))} 篇", f"{n(r.get('news_processed'))} processed today"),
        "research": tr(f"今日完成 {done} 項", f"{done} jobs done today"),
        "strategy": tr(f"{n(r.get('strategy_available'))} 個在庫版本", f"{n(r.get('strategy_available'))} in library"),
        "risk": tr(f"{n(r.get('pending_reviews'))} 項待審",f"{n(r.get('pending_reviews'))} pending"),
        "execution": tr(f"{count} 個交易員帳戶",f"{count} trader accounts"),
    }
    results = n(r.get("today_count"))
    pending = n(r.get("pending_reviews"))
    head(tr("五部門動態","Departments"),tr(f"今日已核實成果 {results} · 風控待審 {pending}",
                                      f"Verified today {results} · Pending reviews {pending}"))
    with st.container(horizontal=True, key="ceo-depts",gap="small"):
        for key, department, symbol in DEPTS:
            group = r.get("departments",{}).get(key,{})
            current = tr(f"處理中 {n(group.get('active'))} · 排隊 {n(group.get('queued'))}",
                         f"{n(group.get('active'))} active · {n(group.get('queued'))} queued")
            label = tr(*DEPARTMENT_TITLES[department])
            if key == "strategy":
                label = tr(department, "Strategy")
            jump(key,"dept-"+key,f"**{label}**  \n{metrics[key]}  \n{current}",
                 icon=f":material/{symbol}:",width="stretch")


def _scope(r):
    with st.expander(tr("統計範圍與資料狀態","Data coverage and status")):
        st.caption(tr("每位交易員只計一個實時美元模擬帳戶。獨立帳本、歷史回測和外部券商均不納入。總敞口為多空持倉市值絕對值之和除以淨值。"
                      "累計回報按現有帳戶期初本金計算。首頁開啟時，每個香港日只保留同一組帳戶最後一次核實的合計淨值，缺日不補值。",
                      "One real-time USD paper account per trader. Separate ledgers, backtests and broker accounts are excluded. Gross exposure is absolute position value divided by NAV. Returns use opening capital. The open dashboard retains the last verified NAV per portfolio per HK day. Missing days are not filled."))
        st.caption(tr("部門的處理中及排隊數量來自助手任務，按主要部門計一次。新聞按今日處理版本統計。今日成果含研究、回測及獨立簡報，按香港日統計，最多列出最新 12 份。API 支出來自 Winter 今日預算帳，並非供應商帳單。",
                      "Active and queued assistant jobs are counted once by primary department. News counts processed versions today. Research includes jobs, backtests and briefs by HK day, with up to 12 recent items. API spend uses Winter’s daily ledger and may differ from vendor invoices."))
        st.caption(tr("待處理新聞 ","Pending news ")+n(r.get("news_pending"))
                   +"　·　"+tr("歷史策略版本 ","All strategy versions ")+n(r.get("strategy_versions")))
        if r.get("issues"):
            names = {"jobs":tr("助手任務","Assistant tasks"), "daily":tr("簡報","Briefs"),
                     "weekly":tr("週報","Weekly reports"), "macro":tr("宏觀研究","Macro research"),
                     "daily_news":tr("新聞處理","News processing"), "library":tr("策略庫","Library"),
                     "strategy":tr("策略版本","Strategies"), "vibe_reviews":tr("提案","Proposals")}
            sources = [names.get(code.rsplit("_",1)[0],tr("研究資料","Research")) for code in r["issues"]]
            st.text(tr("未能確認的研究來源  ","Research sources to check  ")+" · ".join(sources))


def _read(reader, now, fallback):
    try:
        return reader(now)
    except Exception:
        # Partial availability matters here. Never echo raw database or exception text.
        return fallback


@st.fragment(run_every="30s")
def _refresh(header_day):
    now = datetime.now(timezone.utc)
    if header_day != now.astimezone(HK).strftime("%Y.%m.%d"):
        st.rerun()
    a = _read(ceo_accounts.snapshot, now, {"issues":["ledger_invalid"]})
    r = _read(ceo_research.snapshot, now, {"issues":["research_unavailable"]})
    o = _read(ceo_operations.snapshot, now, {"alerts":[dict(code="ops",level="warning",target="automation",
        zh="未能確認運行狀態及預算",en="Operations and budget data are unavailable")]})
    observations = ceo_history.observe(a,now)
    with st.container(key="ceo-home",gap="small"):
        with st.container(horizontal=True,vertical_alignment="center",gap="xsmall",key="ceo-toolbar"):
            st.html(f'<div class="ceo-bar"><span>{icon("shield")}{tr("本機模擬","Paper only")}</span>'
                    f'<b>USD</b><i></i>{now.astimezone(HK):%H:%M:%S} HKT · {tr("每 30 秒更新","30s refresh")}</div>')
            st.button(tr("刷新","Refresh"),key="ceo-refresh",icon=":material/refresh:",type="tertiary")
        _metrics(a,o.get("budget",{}))
        left,right = st.columns([1.14,1],gap="medium")
        with left, st.container(key="ceo-portfolio",gap="small"):
            ceo_chart.trend(a,observations)
        with right, st.container(key="ceo-inbox",gap="xsmall"):
            _inbox(_attention(a,r,o))
        _departments(a,r)
        from .strategy_rsi.dashboard import render as render_strategy_research
        render_strategy_research()
        left,right = st.columns([1.14,1],gap="medium")
        with left, st.container(key="ceo-traders",gap="small"):
            ceo_detail.traders(a)
            ceo_detail.experiments(a.get("experiments") or {})
        with right, st.container(key="ceo-feed",gap="small"):
            ceo_detail.feed(r)
        with st.container(key="ceo-ops",gap="small"):
            ceo_detail.operations(o,r)
            _scope(r)


def show_dashboard(header_day):
    st.html(Path(__file__).with_suffix(".css"))
    _refresh(header_day)
