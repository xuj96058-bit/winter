"""Read-only supplementary evidence and explicit historical risk-review handoff."""
import sqlite3
import streamlit as st
from .chat_ui import tr

ERRORS = (OSError, ValueError, RuntimeError, KeyError, TypeError, IndexError, sqlite3.Error)
PAGES = {
    "original": ("原有確認回測","Original confirmed run"),
    "six": ("半年補充回測","Six-month supplement"),
    "lab": ("弱訊號與逐段驗證","Signal filter and walk-forward"),
    "proxy": ("歷史成分與另一期驗證","Historical membership and earlier test"),
}


def _pct(n):
    return "—" if n is None else f"{n:+.2f}%"


def _table(rows, name):
    if rows:
        st.dataframe(rows, hide_index=True, alt=tr(*name))


def _compare(c):
    rows = []
    for k, name in (("filtered",("弱訊號留現金","Cash on weak signals")),
                    ("always",("每日照常交易","Trade every session")),
                    ("cash",("全期現金（零利息）","All cash, zero interest"))):
        s=c[k]
        rows.append({tr("規則","Rule"):tr(*name), tr("交易日數","Traded days"):s["traded"],
                     tr("留現金日數","Cash days"):s["skipped"],
                     tr("免成本","Zero costs"):_pct(s.get("zero",{}).get("return_pct")),
                     tr("一般成本回報","Standard-cost return"):_pct(s["base"]["return_pct"]),
                     tr("雙倍成本回報","Double-cost return"):_pct(s["double"]["return_pct"]),
                     tr("一般成本收市最大回撤","Standard-cost closing drawdown"):f"{s['base']['eod_max_drawdown_pct']:.2f}%"})
    _table(rows, ("所選驗證期間的門檻及對照組","Signal filter and controls on the evaluation period"))


def _lab(report, *, earlier=False):
    c=report["comparison"]
    st.subheader(tr("按時間鎖定門檻","Chronologically locked thresholds"),anchor=False)
    if earlier:
        n=report["native"]["sealed_plan"]["request"]["train_bars"]
        st.info(tr(f"按預定交易所日曆分段，前段有 {n} 個可核對交易日用於選擇門檻。其後只在有完整成交價的日子驗證已鎖定的門檻。缺價日未計入，結果只代表可核對日子。這仍是回溯研究。",
                   f"The training boundary follows the predeclared exchange calendar. The first segment has {n} verified sessions for selecting the threshold. Only later sessions with complete execution prices test the frozen threshold. Results cover observed dates only and remain retrospective."))
    else:
        st.warning(tr("這半年已用於策略研究。下表的每一段都先鎖定門檻再計算回報，但整段歷史已經看過，不能視為獨立樣本外證據。",
                      "These six months were already studied. Each fold locks its threshold before replaying the next period. The full history was already seen and cannot establish independent out-of-sample performance."))
    st.caption(tr("沿用前一交易日收市後的三因子排名。最高三隻的平均組合分數達門檻才按原有規則交易，否則當日持有現金。候選門檻為 0、0.80、0.85、0.90，以訓練期一般成本回報選擇，同分取較低門檻。",
                  "Use the prior close’s three-factor ranks. Trade the original basket only when its top-three mean score reaches the threshold. Candidates are 0, 0.80, 0.85 and 0.90. Standard-cost training return selects the threshold and ties resolve to the lower one."))
    _compare(c)
    st.caption(tr("表內回撤只用收市淨值，沒有衡量持倉當日的盤中跌幅。",
                  "Drawdown here uses closing NAV. It does not measure losses within the trading session."))
    _table([{tr("選參期間","Training window"):f"{f['train_start']} – {f['train_end']}",
             tr("鎖定門檻","Frozen threshold"):f"{f['threshold']:.2f}",
             tr("測試期間","Evaluation window"):f"{f['test_start']} – {f['test_end']}",
             tr("實際交易日","Traded days"):f["comparison"]["filtered"]["traded"],
             tr("一般成本回報","Standard-cost return"):_pct(f["comparison"]["filtered"]["base"]["return_pct"])}
            for f in report["folds"]], ("每段選參與測試均按時間分開","Time-ordered training and evaluation windows"))
    with st.expander(tr("查看逐日訊號、交易決定與研究指紋","Inspect daily signals, trade decisions and research digest"),on_change="rerun") as box:
        if box.open:
            _table([{tr("交易日","Date"):r["date"],tr("訊號日","Signal date"):r["signal_date"],
                     tr("前三名","Top three"):", ".join(r["symbols"]),tr("平均分","Mean score"):round(r["mean_score"],5),
                     tr("門檻","Threshold"):r["threshold"],tr("決定","Decision"):
                     tr("交易","Trade") if r["trade"] else tr("留現金","Hold cash")}
                    for r in report["decisions"]], ("測試段的逐日決定","Daily validation decisions"))
            st.text("SHA-256 · "+report["sha256"])
            st.text(tr("Vibe 選參計劃","Vibe selection plan")+" · "+report["native"]["plan_sha256"])


def _supplement(ext):
    p=ext["windows"][0]
    st.subheader(tr("固定成分股的半年回測","Six-month replay with a fixed roster"),anchor=False)
    st.caption(tr("策略的可核對日期","Verified strategy sessions")+f" · {p['start']} – {p['end']} · {p['sessions']}")
    st.warning(tr("6 月 17 日兩隻股票缺少離場價，該日沒有列入已核對收益。12 月 1 日的成分名單晚於大部分交易日，包含事後資訊。",
                  "Two stocks lack June 17 exit prices. That day is excluded from observed returns. The December 1 roster postdates most simulated trades and introduces hindsight."))
    conditions=ext["bounds"]["blend"]
    _table([{tr("成本","Cost"):tr(*label),
             tr("可核對期間回報","Verified-period return"):_pct(p["scenarios"][k]["books"]["blend"]["metrics"]["return_pct"]),
             tr("盤中最大回撤","Intraday max drawdown"):f"{p['scenarios'][k]['books']['blend']['metrics']['max_drawdown_pct']:.2f}%",
             tr("127 日條件估算","Conditional 127-day estimate"):" – ".join(_pct(v) for v in conditions[k])}
            for k,label in (("base",("一般","Standard")),("double",("雙倍","Double")))],
           ("可核對成交與全期條件估算","Verified fills and conditional full-window estimates"))
    st.caption(tr("完整期間的範圍假設缺價交易均能於當日最後半小時高低價之間賣出。估算沒有加入成交紀錄。",
                  "The full-window range assumes both missing exits could execute within the last half hour’s high and low. Estimates are excluded from the trade ledger."))
    windows=ext.get("control_windows",[])
    _table([{tr("共同時段","Common window"):f"{w['start']} – {w['end']}", tr("共同日數","Common days"):w["sessions"],
             **{tr(*name):_pct(w["scenarios"]["base"]["books"][k]["metrics"]["return_pct"])
                for k,name in (("blend",("三因子","Blend")),("momentum",("純動能","Momentum")),("equal",("等權","Equal weight")))}}
            for w in windows], ("三組都有資料的同期比較","Matched controls on dates with verified trades"))
    st.text(tr("補充研究編號","Supplement ID")+" · "+ext["id"])


def _proxy(data):
    c,s=data["coverage"],data["summary"]
    st.subheader(tr("按當時資料重建股票池","Reconstructed historical universe"),anchor=False)
    st.write(f"{c['start']} – {c['end']}")
    st.warning(tr("以已公布成分或指數變動重建股票池。指數成分代理可能與基金真正的每日持股不同。無法核對的日期保留為缺失，不假設為零回報。",
                  "The universe uses disclosed holdings or index changes. Index constituents can differ from the fund’s actual holdings. Unverified dates remain missing and are never assigned zero returns."))
    st.write(tr("名單重建方法","Universe reconstruction method")+" · "+str(data["universe_kind"]))
    verified,expected=c["verified"],c["expected"]
    st.caption(tr(f"可核對 {verified}／{expected} 個交易日。",f"{verified} of {expected} sessions verified.")+" "+
               tr("有確切基金成分的日數","Days with exact fund membership")+" · "+str(data["exact_fund_days"]))
    _table([{tr("一般成本回報","Standard-cost return"):_pct(s["base_pct"]),
             tr("雙倍成本回報","Double-cost return"):_pct(s["double_pct"]),
             tr("一般成本收市最大回撤","Standard-cost closing drawdown"):"—" if s["eod_dd_pct"] is None else f"{s['eod_dd_pct']:.2f}%"}],
           ("重建成分股的可核對期間回報","Verified-period return using reconstructed membership"))
    if (matched:=s.get("matched")):
        st.caption(tr("兩種名單都有完整成交的日數","Sessions verified under both rosters")+f" · {matched['n']}　"+
                   tr("固定名單","Fixed roster")+" "+_pct(matched["fixed_base_pct"])+"　"+
                   tr("當期指數代理","Historical index proxy")+" "+_pct(matched["proxy_base_pct"])+
                   tr("（一般成本）"," (standard costs)"))
    ranges=data.get("conditional_ranges",{})
    if ranges:
        _table([{tr("情境","Scenario"):tr(*label),tr("完整期間條件估算","Conditional full-window estimate"):
                 " – ".join(_pct(v) for v in ranges[key])}
                for key,label in (("base_pct",("一般成本","Standard costs")),("double_pct",("雙倍成本","Double costs")))
                if ranges.get(key)], ("包含缺價日的條件範圍","Conditional ranges including unverified sessions"))
        st.caption(tr("以上為附條件的估算範圍，與上方只用已核對成交計算的回報分開。",
                      "These ranges depend on missing-price assumptions and are separate from the observed returns above."))
    for note in data.get("notes",[]): st.caption(str(note))
    if data.get("proxy_risk"): _proxy_risk(data["proxy_risk"])
    if data.get("earlier"):
        _lab(data["earlier"],earlier=True)
        e=data.get("early_coverage",{})
        if e:
            st.write(tr("完整歷史驗證段","Full historical validation window")+f" · {e['test_start']} – {e['test_end']}")
            st.caption(tr("完整交易日數","Scheduled sessions")+f" · {e['test_exchange']}　"+
                       tr("進出價格齊全日數","Sessions with complete fills")+f" · {e['test_verified']}")
            if "held_signal_days" in e:
                n=e["held_signal_days"]
                st.info(tr(f"在完整驗證段，只有 {n} 日的訊號達到鎖定門檻。",f"Across the full validation window, signals reached the frozen threshold on {n} sessions."))
            _table([{tr("規則","Rule"):tr(*label),tr("完整驗證段的一般成本條件範圍","Conditional standard-cost range for the full validation window"):
                     " – ".join(_pct(v) for v in e[k])} for k,label in (
                         ("conditional_filtered",("弱訊號留現金","Cash on weak signals")),
                         ("conditional_always",("每日交易","Trade every session"))) if e.get(k) is not None],
                   ("缺價情境下的全期條件估算","Conditional full-period estimates with missing prices"))
    with st.expander(tr("核對每日股票池研究紀錄及來源","Check daily research records and sources"),on_change="rerun") as detail:
        if detail.open:
            _table([{tr("日期","Date"):d["date"],tr("前三名","Top three"):", ".join(d.get("symbols") or []),
                     tr("狀態","Status"):d.get("status"),tr("一般成本日回報","Standard-cost daily return"):
                         _pct(100*d["base"]) if d.get("base") is not None else "—"} for d in data["days"]],
                   ("成分重建逐日研究及資料缺口","Daily membership research and data gaps"))
            for src in data["sources"]:
                st.write(src["label"])
                st.text(src["url"])


    if data.get("days") and data.get("proxy_risk",{}).get("evidence_sha256"):
        from . import qqq_replay_ui
        qqq_replay_ui.show(data)


def choose(result):
    """Render supplemental evidence before the original study. No writes on view."""
    try:
        from . import qqq_lab_store
        if result["id"] != qqq_lab_store.RESULT:
            return "original"
        pick=st.segmented_control(tr("研究證據版本","Research evidence"),list(PAGES),required=True,
             default="original",format_func=lambda x:tr(*PAGES[x]),key="qqq_study_"+result["id"])
        if pick == "original": return pick
        if pick == "six":
            from . import qqq_study
            data=qqq_study.load_for(result)
            if data is not None: _supplement(data)
        elif pick == "lab":
            data=qqq_lab_store.load_for(result)
            if data is not None: _lab(data)
        else:
            from . import qqq_proxy
            data=qqq_proxy.load_for(result)
            if data is not None: _proxy(data)
        if data is None:
            st.info(tr("這個版本未有相符的補充研究。","No matching supplement is available for this version."))
        return pick
    except (ImportError,*ERRORS) as exc:
        st.warning(tr("這份補充證據無法載入。原有回測仍可查閱。","The supplement is unavailable. The original study remains accessible."))
        st.caption(str(exc))
        return "unavailable"


def _status(status):
    return tr(*{"exceeded":("超過限額","Limit exceeded"),"incomplete":("資料不完整","Incomplete evidence"),
                "within_limit":("在研究限額內","Within research limit")}[status])


def _proxy_risk(r):
    st.subheader(tr("歷史成分重建的獨立風控紀錄","Separate risk record for reconstructed membership"),anchor=False)
    message=tr("最深已觀察收市回撤","Worst observed closing drawdown")+f" · {r['worst_observed_close_dd_pct']:.2f}%　"+tr("限額","Limit")+f" · {r['limit_pct']:g}%"
    st.warning(message,title=_status(r["status"]))
    st.caption(tr("此紀錄只涵蓋重建成分情境和可核對的收市估值，無法涵蓋未觀察到的盤中風險。不影響原有策略的審批，不授權模擬或實盤交易。",
                  "This record covers only the reconstructed universe and verified closing valuations. Unobserved intraday risk is excluded. Existing strategy approvals are unchanged and no trading permission is granted."))
    st.text(r["id"])
    st.text("SHA-256 · "+r["evidence_sha256"])


def _proxy_risk_history():
    with st.expander(tr("檢視歷史成分重建的獨立風控紀錄","Inspect separate historical-universe risk record"),on_change="rerun") as box:
        if not box.open: return
        from . import qqq_proxy, qqq_lab_store, blend_backtest
        data=qqq_proxy.load_for(blend_backtest.load(qqq_lab_store.RESULT))
        if data and data.get("proxy_risk"):
            _proxy_risk(data["proxy_risk"])
        else:
            st.info(tr("未有此情境的風控證據。","No risk evidence is available for this scenario."))


def review_view(r):
    st.write(_status(r["status"]))
    st.caption(tr("歷史研究限額","Historical drawdown limit")+f" · {r['limit_pct']:g}%")
    _table([{tr("證據","Evidence"):tr("原有回測","Original run") if row["source"]=="blend" else tr("半年補充回測","Six-month supplement"),
             tr("期間","Period"):f"{row['start']} – {row['end']}",tr("日數","Sessions"):row["sessions"],
             tr("成本","Costs"):tr("一般","Standard") if row["case"]=="base" else tr("雙倍","Double"),
             tr("扣費回報","Net return"):_pct(row["return_pct"]),
             tr("最大回撤","Maximum drawdown"):f"{row['drawdown_pct']:.2f}%",
             tr("資料缺口或固定名單","Gaps or fixed roster"):tr("有","Yes") if row["incomplete"] else tr("無標記","None flagged")}
            for row in r["rows"]],("歷史風控複核的逐期間證據","Per-window historical risk evidence"))
    st.caption(tr("保存的研究複核不授權交易。弱訊號與重建成分的研究單獨保存，沒有計入這份風控紀錄。",
                  "A historical review grants no trading permission. The signal filter and reconstructed roster remain separate research and are excluded from this review."))
    st.text(r["id"])


def review_action(result):
    if st.button(tr("送風控並保存歷史複核","Submit for historical risk review"),key="blend_risk_submit_"+result["id"],
                 icon=":material/policy:"):
        try:
            from . import blend_risk_review
            with st.spinner(tr("核對策略版本、成本及回撤…","Checking strategy identity, costs and drawdown…")):
                review=blend_risk_review.review(result["id"])
            st.success(tr("研究複核已保存，可在風控部查閱。","Historical review saved in Risk control."))
            review_view(review)
        except (ImportError,*ERRORS) as exc:
            st.error(tr("無法核實證據，未完成複核。","The evidence could not be verified. The review did not complete."))
            st.caption(str(exc))


def show_risk_history():
    st.subheader(tr("中文因子策略的歷史複核","Historical risk reviews for factor blends"),anchor=False)
    try:
        from . import blend_risk_review as risk
        history=risk.history()
        try:
            _proxy_risk_history()
        except (ImportError,*ERRORS) as exc:
            st.warning(tr("無法載入成分重建情境的證據。","Historical-universe evidence is unavailable."))
            st.caption(str(exc))
        if not history:
            st.info(tr("尚未有中文因子策略的歷史複核。在已保存的策略回測可提交研究證據。","No historical factor-blend reviews. Submit evidence from a saved strategy backtest."))
            return
        choices={r["id"]:f"{r['created_at']} · {r['result_id'][-8:]} · {_status(r['status'])}" for r in history}
        key=st.selectbox(tr("選擇中文因子策略複核紀錄","Factor-blend review version"),list(choices),format_func=choices.get,key="blend_risk_history_id")
        review_view(risk.load(key))
    except (ImportError,*ERRORS) as exc:
        st.error(tr("無法載入中文策略複核。","Factor-blend reviews are unavailable."))
        st.caption(str(exc))
