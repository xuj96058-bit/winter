"""Offline desk for the sector sensitivity models and the supplemental ledger."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sqlite3

from early_winter.analyst_sector import MODELS, CASES, LABELS, scenarios
from . import evidence_analyst as book

_NAMES = {"bear":"悲觀","base":"基準","bull":"樂觀"}
_LABEL = {"origin":"組別","analyst":"負責人／規則","version":"版本","sector":"行業","frequency":"期間","metric":"指標","unit":"單位",
          "locked":"已登記","pending":"未到期","awaiting_release":"待核對","resolved":"已核對",
          "issuer_periods":"公司期數","periods":"不同期末","sample":"樣本","baseline_brier":"基準 Brier",
          "baseline_mae":"基準 MAE","brier_improvement":"Brier 改善","mae_improvement":"MAE 改善",
          "baseline_wape_pct":"基準 WAPE %","mae":"MAE","wape_pct":"WAPE %","brier":"Brier",
          "days":"交易日","directional_pct":"有方向 %","nonoverlap_windows":"不重疊窗口",
          "neutral":"中性","due":"待補價","total":"總數","scored":"方向已評分","hit_rate_pct":"命中率 %",
          "mean_signed_excess_pp":"方向調整超額（百分點）"}


def _view(row):
    choices = {"origin":book.ORIGINS,"sector":{k:v[0] for k,v in MODELS.items()}|{"other":"未分類"},"frequency":book.FREQUENCIES,
               "metric":book.METRICS,"sample":{"limited":"有限","descriptive":"可描述"}}
    return {_LABEL[k]:choices.get(k,{}).get(v,v) for k,v in row.items() if k in _LABEL}


def _research(st,root,sector):
    defaults = {"semis":"NVDA","saas":"MSFT","bank":"JPM","reit":"PLD","insurance":"PGR",
                "retail":"COST","energy":"XOM","pharma":"PFE"}
    with st.expander("對照本機 Investat 研究"):
        st.caption("只讀本機資料。機構觀點供檢查假設，與公司申報及行情分開。原文、節錄與標題均不會傳給模型。")
        ticker = st.text_input("美股代碼",value=defaults[sector],key="ea-research-"+sector)
        stamp = st.text_input("資料截點（含時區，留空為現在）",key="ea-asof-"+sector,
                              placeholder="2026-12-13T18:00:00+08:00")
        try:
            rows = book.local_research(root,ticker,stamp.strip() or None)
            from . import evidence_data,evidence_market
            symbol=ticker.strip().upper().removeprefix("US.")
            facts=evidence_data.fundamentals(root,"US."+symbol,stamp.strip() or None)
            forecasts=[r for r in evidence_market.history(root,symbol,as_of=stamp.strip() or None)
                       if r["metric"] in ("forecast_year","forecast_quarter")]
        except (ValueError,OSError,sqlite3.Error,OverflowError):
            st.warning("未能核對資料，請檢查美股代碼、截止時間、時區及本機證據帳本。")
            return
        if facts:
            st.markdown("**同一截點可見的財報**")
            st.dataframe([{"起始":f.get("period_start"),"期末":f["period_end"],"項目":f["metric"],"數值":f["value"],
                           "單位":f["unit"],"來源":f["source"],"收到 UTC":f["received_at"][:19],"文件":f["url"]}
                          for f in facts if f["kind"]=="financial"],hide_index=True)
        if forecasts:
            st.markdown("**同一截點可見的 Nasdaq EPS 快照**")
            st.dataframe([{"財期":f["period"],"頻率":"年" if f["metric"]=="forecast_year" else "季",
                           "均值":f["eps_usd"],"最低":f["low"],"最高":f["high"],"估計數":f["analysts"],
                           "收到 UTC":f["received_at"][:19]} for f in forecasts],hide_index=True)
            st.caption("Nasdaq 度量以來源為準。核對 GAAP、攤薄及財期後才可比較，這裡不自動代入。")
        if not rows:
            st.info("該截點尚無已發佈並已收到的相關 Investat 研究。")
            return
        zone = timezone(timedelta(hours=8))
        def hk(value):
            return datetime.fromisoformat(value).astimezone(zone).strftime("%Y-%m-%d %H:%M")
        levels = {"title":"僅標題","summary":"摘要","excerpt":"節錄","full":"正文"}
        st.caption(f"可見 {len(rows)} 個版本，顯示最近 20 個。同一報告可能有多個版本。")
        visible = rows[:20]
        st.dataframe([{"發佈（香港）":hk(r["published_at"]),"收到（香港）":hk(r["received_at"]),
                       "距截點（日）":r["age_days"],"來源":r["source"],"證券":r["security_id"],
                       "範圍":levels[r["level"]],"標題":r["title"],"證據編號":r["event_id"]} for r in visible],
                     hide_index=True)
        lookup = {r["sha256"]:r for r in visible}
        choice = st.selectbox("查閱本機證據版本",list(lookup),
                              format_func=lambda k:lookup[k]["event_id"]+" · "+k[:12],key="ea-article-"+sector)
        selected = lookup[choice]
        st.text(selected["title"])
        if selected["text"]:
            st.text(selected["text"])
        else:
            st.caption("僅得標題，無法據此核實數字。")
        st.text("SHA-256  "+choice)


def _valuation(st,sector,anchor,drivers):
    from early_winter.analyst_sector_projection import METHODS, project, sensitivity
    method,basis,burden,multiple = METHODS[sector]
    st.markdown("**多年盈利與股權估值**")
    st.caption(f"{basis}。逐年推算並折現股息，以及期末 {method} 所得股權價值。基期與股數須採相同量級。")
    a,b,c = st.columns(3)
    period=a.date_input("基期財年末",value=datetime.now(timezone.utc).date().replace(
        year=datetime.now(timezone.utc).year-1,month=12,day=31),key="ea-basis-"+sector).isoformat()
    shares=b.number_input("攤薄加權平均股數",min_value=.0001,value=10.,key="ea-shares-"+sector)
    years=c.number_input("預測年數",min_value=2,max_value=10,value=3,key="ea-length-"+sector)
    policy=dict(years=years,
                cost_of_equity=a.number_input("股權成本 %",.01,100.,10.,key="ea-equity-"+sector)/100,
                exit_multiple=b.number_input("期末 "+method+" 倍數",.01,200.,multiple,key="ea-multiple-"+sector))
    if sector!="bank":
        policy.update(expense_rate=c.number_input("額外支出率 %",0.,100.,round(100*burden,4),key="ea-burden-"+sector)/100,
                      tax=a.number_input("正盈利稅率 %",0.,100.,21.,key="ea-tax-"+sector)/100,
                      payout=b.number_input("派息率 %",0.,100.,75. if sector=="reit" else 25.,key="ea-payout-"+sector)/100)
        st.caption("額外支出按營收計，保險按已賺保費計。REIT 的支出率為折舊率，派息以正 AFFO 為基礎，其餘按正淨利。")
    try:
        answer=project(sector,anchor,shares,drivers,period,policy)
    except (ValueError,TypeError,ArithmeticError):
        st.warning("多年模型參數無效。")
        return None,None
    st.dataframe([{"情境":_NAMES[k],"股息現值／股":r["pv_dividends"],"期末現值／股":r["pv_exit"],
                   "基期估算價值／股":r["per_share"],"判讀":"有條件" if r["per_share"] is not None else "盈利或資本不足"}
                  for k,r in answer["cases"].items()],hide_index=True)
    st.dataframe([{"情境":_NAMES[k],"財年末":row["period"],"營收":row.get("revenue"),"總資產":row.get("assets"),
                   "已賺保費":row.get("earned_premium"),"淨利":row["net_income"],"EPS":row["eps"],
                   "每股股息":row["dps"],"期末估值基礎":row["exit_basis"]}
                  for k,r in answer["cases"].items() for row in r["years"]],hide_index=True)
    st.caption("基期末起算。假設股數固定、未來增長率及費用率維持不變，藥品上市與到期衝擊只計一次。未驗證市場倍數及未來可融資性。例子不會自動登記。")
    grid=sensitivity(answer)
    with st.expander("基準情境的估值敏感度"):
        st.caption("固定營運預測，股權成本上下調整 1 個百分點，期末倍數上下調整 20%。只顯示參數允許的範圍。")
        st.dataframe([{"股權成本 %":round(v["cost_of_equity"]*100,3),method:round(v["exit_multiple"],4),
                       "每股價值":v["per_share"],"期末價值現值佔比 %":round(v["terminal_share"]*100,2) if v["terminal_share"] is not None else None,
                       "原假設":v["central"]} for v in grid],hide_index=True)
    st.download_button("匯出逐年假設與估值",json.dumps(dict(sector=sector,period=period,anchor=anchor,drivers=drivers,
                    projection=answer,sensitivity=grid),ensure_ascii=False,indent=2),f"Winter-{sector}-valuation.json","application/json",
                       key="ea-save-scenario",on_click="ignore")
    return period,policy


def _model(st,root):
    sector = st.selectbox("行業", list(MODELS),format_func=lambda k:MODELS[k][0],key="ea-model")
    _, caveat, defaults = MODELS[sector]
    st.caption(caveat)
    _research(st,root,sector)
    anchor = st.number_input("基期總資產" if sector=="bank" else "基期年度營收",
                             value=100.0,min_value=0.01,key="ea-amount-"+sector)
    st.caption("下表為可編輯示例。比率請填小數，0.1 代表 10%。結果沿用基期金額單位。情境由輸入決定，未經財報核對。")
    inputs = [{"假設":LABELS[k],**{_NAMES[c]:float(v[i]) for i,c in enumerate(CASES)}} for k,v in defaults.items()]
    edited = st.data_editor(inputs,disabled=["假設"],hide_index=True,key="ea-edit-"+sector)
    try:
        drivers = {k:[row[_NAMES[c]] for c in CASES] for k,row in zip(defaults,edited,strict=True)}
        values = scenarios(sector,anchor,drivers)
    except (ValueError,TypeError,ArithmeticError):
        st.warning("必要假設缺失、比例超出範圍或不一致，已暫停計算。")
        return
    st.dataframe([{"指標":LABELS[k],**{_NAMES[c]:v[k] for c,v in values.items()}}
                  for k in values["base"]],hide_index=True)
    period,policy=_valuation(st,sector,anchor,drivers)
    if policy is None:
        return
    with st.expander("在市場研究部使用相同模型"):
        st.write("請 A1 取得公司資料和包含攤薄股數的年度損益表，銀行另取年度資產負債表。以實際證據編號與公司代碼替換示例。")
        st.code("請使用 calculate_finance，kind=sector，依據以下假設列出三種情境及限制。\n"+
                json.dumps({"sector":sector,"symbol":"AAA","profile":"E1","period":period,
                            "income":"E2","currency":"USD","drivers":drivers,"projection":policy,
                            **({"balance":"E3"} if sector=="bank" else {})},
                           ensure_ascii=False,indent=2),language=None)


def _automatic(st,root):
    from .evidence_analyst_auto import REASONS
    report=book.report(root)
    st.markdown("**深度研判完成後的自動登記**")
    st.caption("市場研究部只在新研判完成時核對當次引用的美元財報。未來財年或明年同季按財期周年日鎖定，財年調整須另行核對。沒有可比基期、缺證或已過期便不登記。")
    st.write("明確預測由 A1 或研究員透過 forecast 申報。三表和行業模型的首年基準情境分開記錄。機械趨勢以本期數值加去年同期至今變動的一半計算，不計入分析師成績。")
    st.code("請研究 MSFT，取得公司資料與最新年度損益表。請分析師用 calculate_finance 的 kind=forecast 申報有資料支持的下一財年營收、攤薄 EPS、毛利率，並在最終研報引用原始證據。",language=None)
    if report["withheld"]:
        st.warning("部分研判授權或版本有變，相關紀錄已隱藏。")
    if not report["reviews"]:
        st.info("尚無合資格的新研判紀錄。歷史報告不會補登。")
        return
    st.dataframe([{"登記時間（UTC）":r["at"],"研究編號":r["native_run_id"][-10:],
                   "明確預測":r["origins"].get("explicit",0),"情境":r["origins"].get("scenario",0),
                   "機械":r["origins"].get("mechanical",0),
                   "未登記原因":"、".join(REASONS.get(k,k)+" × "+str(n) for k,n in r["reasons"].items()) or "—"}
                  for r in reversed(report["reviews"][-100:])],hide_index=True)
    rows=[r for r in report["records"] if r["origin"]!="manual"]
    if rows:
        st.dataframe([{"組別":book.ORIGINS[r["origin"]],"負責人":r["analyst"],"標的":r["ticker"],
                       "基期":r["base_period"],"目標":r["period_end"],"指標":book.METRICS[r["metric"]],
                       "預測":r["prediction"],"基準":r["baseline"],"實際":r.get("actual"),"狀態":r["status"],
                       "證據":r["evidence"],"計算":r["calculation_id"]} for r in reversed(rows)],hide_index=True)


def _register(st,root):
    st.caption("此處為人工登記，與原生分析師方向紀錄分開。請只填公開來源及可複核的預測，勿輸入密鑰。")
    metric = st.selectbox("預測類型",list(book.METRICS),format_func=book.METRICS.get,key="ea-metric")
    event = metric=="event"
    with st.form("ea-lock-"+metric):
        left,right = st.columns(2)
        name = left.text_input("分析師代號")
        version = right.text_input("研究版本",value="v1")
        ticker = left.text_input("股票代碼")
        sid = right.text_input("資料庫證券 ID（選填，用於對照 SEC）")
        sector = left.selectbox("行業",list(MODELS),format_func=lambda k:MODELS[k][0])
        end = right.date_input("觀察期末（UTC）",value=datetime.now(timezone.utc).date()+timedelta(days=90))
        if event:
            condition = st.text_input("可核對的事件定義及判定條件（至少 8 字）")
            frequency,currency = "event",""
        else:
            condition = ""
            frequency = left.selectbox("財報期間",["quarter","year"],format_func=book.FREQUENCIES.get)
            currency = right.text_input("報表幣別",value="USD") if metric!="gross_margin_pct" else ""
        if metric=="gross_margin_pct":
            st.caption("毛利率 35% 請填 35。")
        elif not event:
            st.caption("營收按完整幣值填寫，每股盈利按每股金額填寫。")
        pred = left.number_input("預測機率（0 至 1）" if event else "預測值",value=None,format="%.6f")
        benchmark = right.number_input("基準機率（0 至 1）" if event else "去年同期實際值",value=None,format="%.6f")
        source = st.text_input("預測與基準的公開證據編號或出處")
        if st.form_submit_button("鎖定預測及基準"):
            book.register(root,analyst=name,version=version,ticker=ticker.upper(),
                          security_id=sid,sector=sector,metric=metric,frequency=frequency,
                          period_end=end.isoformat(),prediction=pred,baseline=benchmark,
                          evidence=source,condition=condition,currency=currency.upper())
            st.success("已按目前時間鎖定，原始預測不可覆寫。")


def _settle(st,root,report):
    due = {r["id"]:r for r in report["records"] if r["status"]=="awaiting_release"}
    pending = [r["period_end"] for r in report["records"] if r["status"]=="pending"]
    if pending:
        st.caption(f"{len(pending)} 筆觀察期尚未結束。最近一期截至 {min(pending)}（UTC），期末後才可結算。")
    if not due:
        st.info("暫無已到期並待核對的紀錄。")
        return
    key = st.selectbox("選取到期預測",list(due),format_func=lambda k:" · ".join(
        [due[k]["analyst"],due[k]["ticker"],due[k]["period_end"],book.METRICS[due[k]["metric"]],k[:8]]),key="ea-due")
    row = due[key]
    st.json(row,expanded=True)
    source = book.sec_match(root,row)
    if row["metric"]!="event" and not source:
        st.warning("尚無可配對的本機 SEC 申報。請補齊證券 ID、當期起訖日、同幣別與相同口徑的資料，或依公開原始文件人工核對。")
    if source:
        st.caption("本機最早可見的同期間 SEC 紀錄，請核對證券 ID、單位、申報及修訂狀況。")
        st.json(source)
        if st.button("以此 SEC 紀錄核對",key="ea-sec-"+key):
            book.resolve_sec(root,key,source["sha256"])
            st.rerun()
    with st.form("ea-actual-"+key):
        actual = st.number_input("事件結果（發生填 1，否則填 0）" if row["metric"]=="event"
                                 else "實際值 · "+row["unit"],value=None,format="%.6f")
        published = st.text_input("期末後首次可核實的公開時間",placeholder="2027-03-05T13:30:00Z")
        ref = st.text_input("公開結果出處或證據編號")
        if st.form_submit_button("按人工輸入結算，保留原始預測"):
            book.resolve(root,forecast_id=key,actual=actual,published_at=published,evidence=ref)
            st.rerun()


def render(st,root: Path):
    st.subheader("行業模型與分析師往績")
    mode = st.segmented_control("研究項目",["情境試算","自動登記","登記預測","到期核對","分析師矩陣"],
                                default="情境試算",required=True,key="ea-view")
    try:
        if mode=="情境試算":
            _model(st,root)
            return
        if mode=="登記預測":
            _register(st,root)
            return
        if mode=="自動登記":
            _automatic(st,root)
            return
        report = book.report(root)
        if mode=="到期核對":
            _settle(st,root,report)
            return
        st.markdown("**基本面及事件預測，按登記來源分組**")
        st.caption("MAE 與 WAPE 比較去年同期，Brier 比較事先登記的基準機率。誤差愈小愈好，改善值為基準誤差減預測誤差。實際值絕對值合計為零時不列 WAPE。")
        if report["matrix"]:
            st.dataframe([_view(r) for r in report["matrix"]],hide_index=True)
            st.caption("不足 20 筆到期結果或不足 5 個不同期末標為有限。相近報告可能相關，請勿據此排名。")
            with st.expander("逐筆查閱與匯出"):
                st.json(report["records"],expanded=False)
                st.download_button("匯出紀錄與雜湊",json.dumps(report,ensure_ascii=False,indent=2),
                                   "fundamental-forecasts.json","application/json",key="ea-export")
        else:
            st.info("尚無財務或事件預測。可由新研判自動登記或手動鎖定。")
        st.markdown("**市場研究部自動登記的前瞻方向判斷**")
        st.caption("僅讀取原有往績，剔除歷史匯入、重複及替代紀錄。至少 20 筆已評分且跨 5 個入場日才展示命中率。不重疊窗口按到期先後計數，並不保證獨立。")
        rows = book.direction_matrix(root)
        if rows:
            st.dataframe([_view(r) for r in rows],hide_index=True)
        else:
            st.info("尚無可展示的前瞻方向紀錄。請在市場研究部的分析師往績頁核對到期行情。")
    except (ValueError,OSError,sqlite3.Error,OverflowError,KeyError,TypeError) as exc:
        code = str(exc) if isinstance(exc,ValueError) and str(exc).isidentifier() else type(exc).__name__
        st.error("無法完成。請核對資料、日期及來源，已到期或重複的預測不可補登。詳情為 "+code)
