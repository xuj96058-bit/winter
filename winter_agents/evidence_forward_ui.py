"""Daily diagnostic portfolios. All mutations require explicit user action."""
from pathlib import Path
import pandas as pd

from . import evidence_forward as desk
from . import evidence_forward_tca as tca
from . import evidence_targets as automatic


NAMES = dict(strategy="內建規則", native="原生", half="原生目標 × 50%", v04="v0.4",
             news="量化＋新聞", full="完整流程", QQQ="QQQ", SPY="SPY")
AUTO_NAMES = dict(NAMES,native="原生 NDXBots",half="固定半倉",news="公告與 ATR 風控",full="本機五部門")
CASES = dict(base="基準成本", double="雙倍摩擦成本", thin="流動性僅 25%", delay="延遲一日",
             **{"10x":"本金 × 10","100x":"本金 × 100"})
LABELS = dict(commission_bps="單邊佣金 bp", sell_tax_bps="賣出稅費 bp",spread_bps="預設全價差 bp",
              slippage_bps="額外滑價 bp",impact_k="平方根衝擊係數",participation="前 20 日均量上限比率",
              opening_participation="開盤成交量上限比率",borrow_penalty_bps="借券缺價時年費 bp")


def _create(st, root):
    with st.expander("登記新觀察期"):
        choices={"linked":automatic.LABEL,**desk.KINDS}
        kind=st.selectbox("鎖定研究規則",list(choices),format_func=choices.get,key="evf_kind")
        if kind=="linked":
            st.caption("直接計算每日目標。原生控制組用當日 Nasdaq-100 與 S&P 500 股票池。"
                       "半倉與 v0.4 各按自己的帳本調倉，v0.4 沿用末次凍結的 h006。"
                       "新聞組按公告事件與 ATR 風險規則計算，五部門組使用本機 Qwen 與獨立模擬持倉。")
            st.caption("須有近期公開新聞、完整行情及成分、融資資料。"
                       "無雲端付費、券商連線或真實下單。")
        symbols=[]
        if kind=="external":
            symbols=st.text_area("外部股票池，逗號或空格分隔",key="evf_symbols").upper().replace(","," ").split()
            st.caption("自動加入 QQQ、SPY。原生、v0.4、量化＋新聞和完整流程由每日目標檔提供，半倉按原生權重計算。")
        with st.form("evf_register"):
            auto=kind=="linked" and st.checkbox("同步啟用每日自動採集（公開行情、本機 Qwen）",value=True,key="evf_linked_enable")
            a,b=st.columns(2)
            capital=a.number_input("每組獨立本金 USD",100.,1e9,20000.,step=1000.)
            sessions=b.selectbox("交易日數",[63,126,252])
            st.caption("先行鎖定成本假設。1 bp 等於 0.01%。流動性上限填小數。")
            rates={k:(a if i%2==0 else b).number_input(LABELS[k],value=float(v),format="%.4f",key="evf_"+k)
                   for i,(k,v) in enumerate(desk.costs.DEFAULT.items())}
            st.caption("下一個紐約交易日收盤起觀察。相同規則不可重疊登記，僅供診斷，不改變研究裁決。")
            if st.form_submit_button("鎖定並登記"):
                if kind=="linked":
                    key=automatic.register(root,capital=capital,sessions=sessions,rates=rates)
                    if auto:
                        from .evidence_ops import enable
                        try:
                            enable(root,["targets","public_news"])
                            st.success("已啟用每日目標與公開新聞採集。")
                        except Exception:
                            st.warning("登記已完成，自動採集尚未啟用。請在背景工作核對設定。")
                else:
                    key=desk.register(root,kind,symbols=symbols,capital=capital,sessions=sessions,rates=rates)
                st.success("已建立觀察紀錄 "+key[:12])


def _receive(st,root,item):
    day,key=item["next_day"],item["id"]
    if not day:
        st.success("已完成全部結算。結果保留作研究，不會自動升級為可執行策略。")
        return
    if not item["frozen_version_matches"]:
        st.error("凍結程式或相依版本有變更，已停止接收。")
        return
    if item["overdue"]:
        st.warning(f"逾時 {item['overdue']} 日。補錄行情可對帳，已錯過的決策永久列為漏跑。")
    st.markdown(f"**下一份收盤行情　{day}**")
    st.caption("紐約時間 17:00 起接收，下一交易日 09:00 前鎖定。最後一天只結算。")
    if item["deadline"]:
        st.caption("本次鎖定截止 UTC　"+item["deadline"])
    if item["plan"]["kind"]=="linked":
        st.caption("按登記設定讀取實際市場與新聞證據。若有組別缺資料，在下一交易日紐約 08:25 起只封存可完成的組別。"
                   "閉市後按次日開盤和成本假設模擬，零持倉與沒有決策會分開記錄。")
        if item["status"]!="waiting" and st.button("現在採集公開行情並計算各組目標",key="evf_linked_run"):
            with st.spinner("核對股池、交易日及本機處理結果"):
                result=automatic.collect_ready(root,refresh=True)
            if result["processed"]:
                st.rerun()
            elif result["reasons"]:
                st.warning("未完成，等待重試　"+"、".join(result["reasons"]))
        return
    with st.expander("行情格式、離線匯入位置與成本假設"):
        st.write("第一批包含預熱及首日資料。以當時未復權美元開收價、成交股數、拆股新舊股數比及每新股現金股息填表。停牌填 halted=1 及估值價。source 填英數來源簡稱，captured_utc 填收盤後 UTC 時間。")
        st.write("spread_bps 為開盤全價差。缺值用鎖定參數。open_volume 可填開盤成交量，缺值只用前 20 日均量上限。locate 為新增可借股數，borrow_bps 為年化費率，缺任一項不增空倉。")
        st.write("市場衝擊率按係數 × 前 20 日波動率 × √（成交股數／平均日量）估算。未成交餘額取消。所有成交為分數股模擬，現金利息為零，期末以收市價估值。")
        if item["plan"]["kind"]=="external":
            st.write("只在當日填 native、v04、news、full 目標權重。0 表示平倉，全欄空白表示缺席，總絕對權重不得超過 1。外部目標的形成時間與原始邏輯未核實。")
        st.code(str(desk.location(root)/"inbox"/key/(day+".csv")))
    st.download_button("下載待填 CSV",desk.template(root,key),day+".csv","text/csv",key="evf_tpl_"+key,on_click="ignore")
    raw=st.file_uploader("提交當日行情",type=["csv"],key="evf_upload_"+key+day)
    if raw and st.button("鎖定本日紀錄並對帳",key="evf_upload_go"):
        desk.submit(root,key,raw.getvalue())
        st.rerun()
    if item["plan"]["kind"]!="external" and item["status"] in ("ready","late","final_mark"):
        st.caption("可選用 Yahoo 公開日線。此單一來源缺開盤價差、開盤容量及借券資料，相關成本採估算。")
        if st.button("取得公開日線並鎖定本日紀錄",key="evf_download_go"):
            from . import evidence_quotes
            try:
                raw=evidence_quotes.fill(desk.template(root,key))
            except Exception:
                st.error("公開行情未齊或暫不可用，本次未寫入。")
                return
            desk.submit(root,key,raw)
            st.rerun()


def _results(st,out):
    metrics=out["metrics"]
    labels=AUTO_NAMES if out["plan"]["kind"]=="linked" else NAMES
    if not metrics:
        st.info("鎖定首日訊號後，待下一交易日行情到齊即可計算首筆損益。")
        return
    st.markdown("**獨立模擬組合淨值 · USD**")
    st.line_chart(pd.DataFrame(out["curve"]).set_index("day").rename(columns=labels))
    case=st.selectbox("成交情境",list(CASES),format_func=CASES.get,key="evf_case")
    st.dataframe([{"組別":labels[g],"淨回報 %":m["return_pct"],"對 QQQ 差距 pp":m["excess_pp"],
                   "最大回撤 %":m["max_drawdown_pct"],"Sharpe":m["sharpe"],"平均總曝險 %":m["gross_exposure_pct"],
                   "成本 USD":sum(m["costs"].values()),"成交率 %":m["fill_pct"],"漏跑":m["missing_decisions"],
                   "成交日":m["traded_days"],"使用替代值筆數":m["proxy_fills"],"缺券限制筆數":m["blocked_locates"]}
                  for g,scenarios in metrics.items() for m in [scenarios[case]]],hide_index=True)
    st.caption("淨值圖使用基準成本。表內每個情境都與相同條件的 QQQ 比較。樣本不足 20 日不列 Sharpe，漏跑期不得作能力證明。")
    if out["contrasts"]:
        st.markdown("**相鄰對照組差異 · 基準成本**")
        st.dataframe([{"對照":labels[x["reference"]]+" → "+labels[g],
                       "目標齊備":x["complete"],"淨回報差 pp":x["net_change_pp"],
                       "最大回撤差 pp":x["drawdown_change_pp"],"成本差 USD":x["cost_change_usd"]}
                      for g,x in out["contrasts"].items()],hide_index=True)
        st.caption("任一組缺少目標即略過差異。組間差距只作描述，不能單獨證明某部門帶來增益。")
    group=st.selectbox("檢視歸因",list(metrics),format_func=labels.get,key="evf_attr")
    m=metrics[group][case]
    st.dataframe([{"佣金":m["costs"]["commission"],"稅費":m["costs"]["tax"],"半價差":m["costs"]["half_spread"],
                   "滑價":m["costs"]["slippage"],"市場衝擊":m["costs"]["impact"],"借券":m["costs"]["borrow"],
                   "未成交機會成本":m["opportunity"]}],hide_index=True)
    st.caption("單位 USD。未成交機會成本按開盤至收盤的有向價差估算，未重複扣入淨值。")
    if m["net_pnl_by_symbol"]:
        st.dataframe([{"標的":s,"淨損益 USD":v} for s,v in m["net_pnl_by_symbol"].items()],hide_index=True)
    with st.expander("月度與市場方向"):
        st.dataframe([{"月份":p,"日數":v["sessions"],"淨回報 %":v["net_pct"],"超額 pp":v["excess_pp"]}
                      for p,v in m["by_month"].items()],hide_index=True)
        names={"up":"上升","down":"下跌","flat":"持平"}
        st.dataframe([{"QQQ":names[p],"日數":v["sessions"],"日均 %":v["mean_daily_pct"],
                       "日均超額 pp":v["mean_daily_excess_pp"]} for p,v in m["by_qqq_direction"].items()],
                     hide_index=True)
        st.caption("按事後觀察到的基準淨回報分類。首尾月可能只涵蓋部分交易日。")
    if m["interval_95_pp"]:
        lo,hi=m["interval_95_pp"]
        st.write(f"相對 QQQ 的累積回報差 95% 描述區間　{lo:+.2f} 至 {hi:+.2f} 個百分點")
        st.caption("以配對 5 日循環區塊重抽樣 2,000 次。此區間未校正多次策略選擇。")
    with st.expander("全部績效、集中度與對帳誤差"):
        st.json(m)
    with st.expander("外部成交成本核對 · 基準情境"):
        st.write("只填同日同方向的合計股數、成交均價、佣金和稅費。沒有外部紀錄的列留空。不要放入帳號、訂單號或金鑰。")
        st.caption("以同一報告股數重算模型，對照開盤價與成交均價的有向價差加稅費。未計入借券，不把價格漂移單獨歸因於市場衝擊。")
        st.download_button("下載成交核對範本",tca.template(out,group),group+"-fills.csv","text/csv",
                           on_click="ignore",key="evf_tca_tpl")
        uploaded=st.file_uploader("回傳匿名成交資料",type=["csv"],key="evf_tca_"+out["id"]+group)
        if uploaded is not None:
            result=tca.reconcile(out,group,uploaded.getvalue())
            summary=result["summary"]
            st.write(f"可比 {result['matched']} / {result['requests']} 項，名義金額加權成本偏差 {summary['bias_bps']:+.2f} bp，平均絕對誤差 {summary['mae_bps']:.2f} bp。")
            st.caption("來源未經核實。累積至少 30 個有紀錄的交易日後，用前 2/3 估算偏差，最後 1/3 比較修正誤差。結果僅供診斷，不改寫已鎖定成本。")
            st.json(result["calibration"] or {"status":"等待更多觀察"})
            st.download_button("匯出唯讀成本核對",desk.committee.encode(result),group+"-tca.json","application/json",
                               on_click="ignore",key="evf_tca_download")


def render(st,root:Path):
    st.subheader("每日前瞻觀察")
    st.caption("只記錄研究組合。先封存收盤訊號，次日獨立模擬開盤成交，並以持倉及現金對帳。")
    try:
        _create(st,root)
        items=desk.plans(root)
        if not items:
            st.info("尚未登記。此處不會讀取交易帳戶或自動下單。")
            return
        choices={"linked":automatic.LABEL,**desk.KINDS}
        options={x["id"]:choices[x["plan"]["kind"]]+" · "+x["plan"]["days"][0]+" · "+x["id"][:8] for x in items}
        key=st.selectbox("觀察紀錄",list(options),format_func=options.get,key="evf_id")
        out=automatic.report(root,key,include_events=True)
        plan=out["plan"]
        linked=plan["kind"]=="linked"
        if linked:
            st.caption("此組與原先的手動對照分開封存。v0.4 的影子組合由本次原生組累積，未滿 63 日不能提高至滿倉。"
                       "沒有借券證據時不模擬新增空倉，要求槓桿的目標保留原值並標為不可執行。")
            if out["events"]:
                latest=out["events"][-1]
                st.dataframe([{"組別":AUTO_NAMES[g],"決策":latest["reasons"].get(g,"結算"),
                               "目標權重":str(latest["targets"].get(g) or {}) if latest["targets"].get(g) is not None else "—"}
                              for g in plan["groups"]],hide_index=True)
                with st.expander("最近一次的成分、模型、證據與未完成原因"):
                    st.json(latest["sources"],expanded=False)
        st.write(f"已結算 {out['settled']} / {plan['sessions']} 日　·　漏跑 {out['missed']} 日　·　末日 {plan['days'][-1]}")
        _receive(st,root,out)
        _results(st,out)
        with st.expander("凍結設定、鎖定時間及決策紀錄"):
            st.json(plan,expanded=False)
            st.json(out["journal"],expanded=False)
            st.caption("雜湊用來檢查本機紀錄一致性。無法證明供應商、電腦時鐘或整個資料庫未被替換。")
            st.code(out["head"])
            if out["journal"] and st.button("逐日重播訊號及六個成交情境",key="evf_verify"):
                checked=(automatic if linked else desk).verify(root,key,expected_head=out["head"])
                st.success(f"已重現 {checked['events']} 筆收盤紀錄和 {checked['books']} 組每日帳本。")
                if linked:
                    st.caption("重播使用當時凍結的量化訊號與本機模型決策，未重新呼叫 Qwen。")
        if st.checkbox("準備匯出逐日證據、基本情境逐筆成交及歸因",key="evf_export"):
            import gzip
            st.download_button("下載壓縮研究紀錄",gzip.compress(desk.committee.encode(out),compresslevel=3),
                               "observation-"+key[:12]+".json.gz","application/gzip",key="evf_json",on_click="ignore")
    except desk.ERRORS as exc:
        st.error(str(exc) if isinstance(exc,ValueError) else "觀察日誌或輸入異常，請核對資料及版本。")
