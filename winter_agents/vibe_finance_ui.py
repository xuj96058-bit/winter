"""Bilingual research desks backed by isolated Vibe financial calculations."""
from datetime import date, datetime, time, timezone
import math
import pandas as pd
import streamlit as st
from .chat_ui import tr
from . import vibe_finance as finance

ERRORS=(ValueError,RuntimeError,KeyError,TypeError,OSError,OverflowError)


def _table(rows,zh,en):
    st.dataframe(rows,hide_index=True,alt=tr(zh,en))


def _pct(x):
    return "—" if x is None else f"{100*x:,.2f}%"


def _result(key,clicked,job):
    if clicked:
        st.session_state.pop(key,None)
        try:
            with st.spinner(tr("計算中…","Calculating…")):
                st.session_state[key]=job()
        except ERRORS as exc:
            st.warning(tr("請核對資料或來源。","Check the input or data source.")+" "+str(exc))
    return st.session_state.get(key)


def _risk():
    st.write(tr("檢視每日按指定權重配置的組合，在歷史日回報中的損失分布。","Review historical daily losses for a portfolio rebalanced to its target weights each day."))
    mode=st.radio(tr("每日估值來源","Daily series"),["archive","custom"],horizontal=True,key="vfmath_source",
                  format_func=lambda k:tr("Winter 封存 ETF","Winter ETF archive") if k=="archive" else tr("輸入每日價格 CSV","Daily prices CSV"))
    with st.form("vfmath_risk_form"):
        weights_text=st.text_area(tr("代碼及小數權重（純多倉合計為 1，空倉填負值）","Fractional weights (long-only sums to 1, shorts are negative)"),
                                  "symbol,weight\nXLK,0.6\nXLV,0.4",height=88)
        if mode=="archive":
            st.caption(tr("預設示例為 XLK 60%、XLV 40%。可選 XLB、XLC、XLE、XLF、XLI、XLK、XLP、XLRE、XLU、XLV、XLY。收市價及除息日股息來自已封存行情，以股息再投資計算。",
                          "The example holds 60% XLK and 40% XLV. Available ETFs are XLB, XLC, XLE, XLF, XLI, XLK, XLP, XLRE, XLU, XLV and XLY. Returns reinvest ex-date dividends from the archived price history."))
            n=st.number_input(tr("最近多少日回報","Latest daily returns"),30,1997,252)
        else:
            prices=st.text_area(tr("每日價格 CSV，日期後每個代碼一欄","Daily prices CSV, one symbol per column after date"),placeholder="date,XLK,XLV\n2025-01-02,100,75",height=125)
            st.caption(tr("提供至少 30 個按日期排列的共同交易日。自行選用一致的股息、拆股及幣別處理。","Use at least 30 common, consecutive trading sessions in order, with consistent dividend, split and currency treatment."))
        click=st.form_submit_button(tr("計算組合風險","Calculate portfolio risk"))
    def compute():
        weights=finance.weights_from(weights_text)
        if mode=="archive":
            payload,source=finance.archive_risk(weights,n)
        else:
            data=[{k:v if k=="date" else float(v) for k,v in r.items()} for r in finance.csv_rows(prices)]
            payload,source={"closes":data,"weights":weights},"CSV"
        return finance.calculate("risk",payload),source
    out=_result("vfmath_risk_"+mode,click,compute)
    if not out:return
    result,source=out
    t=result["tail_risk"]
    inp=result["inputs"]
    st.caption(f"{inp['first_date'][:10]} – {inp['last_date'][:10]} · {inp['return_observations']} "+tr("個日回報","daily returns")+" · "+str(inp["weights"]))
    _table([{tr("信心水平","Confidence"):p+"%",tr("單日歷史 VaR","One-day historical VaR"):_pct(t["var_"+p]),
             tr("尾部平均損失 ES","Expected shortfall"):_pct(t["expected_shortfall_"+p])} for p in ("95","99")],
           "歷史損失分位數及尾部平均","Historical loss quantiles and tail means")
    st.caption(tr("VaR 是歷史單日損失的分位數。ES 是達到或超過該分位數的日子的平均損失。樣本較少時，99% 尾段可能只有一兩日。",
                  "VaR is the selected historical one-day loss quantile. ES is the average loss at or above it. In shorter samples the 99% tail can contain only one or two days."))
    st.write(tr("年化波動率","Annualized volatility")+" · "+_pct(result["volatility"]["annualized_vol"]))
    st.caption(tr("總曝險","Gross exposure")+" · "+_pct(result["exposure"]["gross"])+"　"+
               tr("淨曝險","Net exposure")+" · "+_pct(result["exposure"]["net"]))
    st.caption(tr("行情來源","Price source")+" · "+source)


def _bond():
    st.caption(tr("固定票息、到期還本，按付息日估值。預設示例為面值 100、年息 5%、半年付息、剩餘 5 年。","Fixed-coupon bullet bond valued on a coupon date. The example has face value 100, a 5% annual coupon, semiannual payments and five years to maturity."))
    with st.form("vfmath_bond_form"):
        face=st.number_input(tr("面值","Face value"),min_value=.01,value=100.,format="%.2f")
        rate=st.number_input(tr("年票息率 %","Annual coupon %"),min_value=0.,value=5.)
        ytm=st.number_input(tr("年到期收益率 %","Annual yield %"),value=4.)
        freq=st.selectbox(tr("每年付息次數","Payments per year"),[1,2,4,12],index=1)
        n=st.number_input(tr("剩餘付息期數","Remaining coupon periods"),1,1200,10)
        market=st.number_input(tr("求隱含收益率的市場價格","Market price for implied yield"),min_value=.01,value=100.)
        go=st.form_submit_button(tr("計算債價及利率敏感度","Price bond and calculate yield sensitivity"))
    r=_result("vfmath_bond_receipt",go,lambda:finance.calculate("bond",dict(face=face,coupon_rate=rate/100,ytm=ytm/100,periods=n,frequency=freq,market_price=market)))
    if r:
        _table([{tr("理論價格","Model price"):round(r["price"],4), tr("報價隱含收益率","Market-implied yield"):_pct(r["implied_ytm"]),
                 tr("麥考利存續期（年）","Macaulay duration (years)"):round(r["macaulay_years"],4),
                 tr("修正存續期","Modified duration"):round(r["modified_years"],4),tr("凸性","Convexity"):round(r["convexity"],4),
                 tr("一基點價值 DV01","Value of one yield basis point"):round(r["dv01"],5),
                 tr("收益率升一百分點時的價格","Price if yield rises 1 percentage point"):round(r["price_if_yield_plus_100bp"],4)}],
                "債券估值與殖利率敏感度","Bond price and yield sensitivity")


def show_risk():
    st.subheader(tr("組合尾部風險與債券估值","Portfolio tail risk and bond valuation"),anchor=False)
    mode=st.segmented_control(tr("金融計算","Calculation"),["risk","bond"],default="risk",required=True,key="vfmath_risk_mode",
                              format_func=lambda k:tr("歷史 VaR 與 ES","Historical VaR and ES") if k=="risk" else tr("債券估值","Bond valuation"))
    (_risk if mode=="risk" else _bond)()


def _chain():
    mode=st.radio(tr("期權鏈來源","Option chain source"),["gateway","manual"],horizontal=True,key="vfmath_chain_mode",
                  format_func=lambda k:tr("公開資料來源","Public provider") if k=="gateway" else tr("匯入 CSV","Import CSV"))
    with st.form("vfmath_chain_form"):
        symbol=st.text_input(tr("美股標的代碼","U.S. underlying"),value="AAPL",max_chars=16)
        if mode=="gateway":
            expiry=st.text_input(tr("到期日（留空選最近可用到期日）","Expiry date (blank for nearest available)"),placeholder="YYYY-MM-DD")
            st.caption(tr("查詢會將代碼及指定到期日送至 Vibe 公開報價來源。","The public data request sends the symbol and requested expiry to Vibe’s quote sources."))
        else:
            source=st.text_input(tr("來源名稱","Source label"),value=tr("教學示例（虛構報價）","Educational example (illustrative quotes)"))
            raw=st.text_area(tr("期權鏈 CSV（quote_time 可留空）","Option chain CSV (quote_time may be blank)"),
                      "symbol,expiry,side,strike,bid,ask,quote_time\nAAPL,2027-01-15,call,350,5.1,5.6,\nAAPL,2027-01-15,call,355,3.1,3.5,\nAAPL,2027-01-15,put,350,4.7,5.0,",height=130)
        go=st.form_submit_button(tr("讀取期權鏈","Load option chain"))
    def fetch():
        if mode=="manual":return finance.manual_chain(raw,symbol,source)
        timestamp=int(datetime.combine(date.fromisoformat(expiry),time(),tzinfo=timezone.utc).timestamp()) if expiry.strip() else None
        return finance.calculate("chain",dict(ticker=symbol,expiration=timestamp))
    result=_result("vfmath_chain_"+mode,go,fetch)
    if not result:return
    if mode=="manual":
        st.caption(result["ticker"]+" · "+result["source"]+" · "+tr("手動匯入","Manual import"))
        _table(result["quotes"],"手動匯入的期權報價","Manually imported option quotes")
    else:
        data,gateway=result["data"],result["gateway"]
        st.write(f"{data['ticker']} · {data['expiration_date']} · {result['source']}")
        st.caption(tr("資料取得時間","Retrieved at")+" · "+str(gateway.get("fetched_at"))+"　"+
                   tr("報價時間","Quote time")+" · "+str(gateway.get("source_timestamp") or tr("來源未提供","Unavailable from source"))+
                   "　"+tr("延遲狀態","Delay status")+" · "+str(gateway.get("quality") or tr("未知","Unknown")))
        for k,side in (("calls","call"),("puts","put")):
            _table([dict(side=side,**{field:v.get(field) for field in ("contract_symbol","strike","bid","ask","mid_price","last_price","implied_volatility","volume","open_interest")}) for v in data[k]],
                   "最近行使價的期權報價","Option quotes nearest the underlying spot")
        st.caption(tr("列出最接近現價的每邊最多 12 個行使價。買賣價中點為計算值。","Shows up to 12 strikes per side nearest to spot. Midpoints are calculated from bid and ask."))
    _prepare_spread(result,mode)


def _prepare_spread(snapshot,mode):
    if mode=="manual":
        quotes=snapshot["quotes"]
        underlying=snapshot["ticker"]
        market_spot=None
        observed=None
    else:
        chain=snapshot["data"]
        underlying=chain["ticker"]
        market_spot=chain.get("underlying_price")
        observed=(snapshot.get("gateway",{}).get("fetched_at") or "")[:10] or None
        quotes=[dict(side=side,expiry=chain["expiration_date"],strike=q["strike"],mid_price=q.get("mid_price"))
                for k,side in (("calls","call"),("puts","put")) for q in chain[k]]
    pairs={}
    for row in quotes:
        if row["mid_price"] is not None and math.isfinite(row["mid_price"]) and row["expiry"]:
            pairs.setdefault((row["expiry"],row["side"]),{})[row["strike"]]=row["mid_price"]
    pairs={k:v for k,v in pairs.items() if len(v)>=2}
    if not pairs:return
    st.subheader(tr("將報價帶入組合比較","Use these quotes in a strategy comparison"),anchor=False)
    stamp,side=st.selectbox(tr("到期日及種類","Expiry and option type"),list(pairs),
                             format_func=lambda k:" · ".join(k),key="vfmath_quote_side")
    strikes=sorted(pairs[stamp,side])
    strike1=st.selectbox(tr("第一腿行使價（買入）","Long leg strike"),strikes,key="vfmath_long_quote")
    strike2=st.selectbox(tr("第二腿行使價（賣出）","Short leg strike"),[s for s in strikes if s!=strike1],key="vfmath_short_quote")
    spot=st.number_input(tr("用於比較的標的價","Underlying spot for comparison"),min_value=.01,
                         value=market_spot if market_spot and market_spot>0 else None,key="vfmath_chain_spot")
    valuation=st.date_input(tr("估值日期（公開查詢預設為取得日）","Valuation date (defaults to retrieval date for public quotes)"),
                            value=date.fromisoformat(observed) if observed else None,key="vfmath_quote_day")
    days=(date.fromisoformat(stamp)-valuation).days if valuation else 0
    st.caption(tr("比較單買第一腿與買一賣一的價差。權利金使用各腿的買賣中點。進入比較表後可調整波動率、乘數及佣金。",
                  "Compare the long leg alone with a long/short spread. The premiums use each leg’s bid/ask midpoint. Review the volatility, multiplier and commission on the next form."))
    if st.button(tr("填入期權比較表","Use quotes in scenario form"),disabled=not spot or days<=0,key="vfmath_import_quotes"):
        mid=pairs[stamp,side]
        entries=[("Long leg",side,strike1,1,mid[strike1]),("Spread",side,strike1,1,mid[strike1]),("Spread",side,strike2,-1,mid[strike2])]
        legs="strategy,option_type,strike,qty,premium\n"+"\n".join(",".join(map(str,line)) for line in entries)
        st.session_state["vfmath_quote_stage"]=dict(legs=legs,spot=float(spot),days=days,
            source=f"{underlying} · {snapshot['source']} · {valuation.isoformat()} · {stamp}")
        st.rerun()


def _scenarios():
    st.caption(tr("歐式合約共用標的、到期日和波動率，假設零股息，未計提早行使及保證金。盈虧已乘合約乘數。",
                  "European contracts share one underlying, expiry and volatility. The model assumes zero dividends and excludes early exercise and margin. P&L includes the contract multiplier."))
    example="strategy,option_type,strike,qty,premium\nLong call,call,100,1,4\nCall spread,call,100,1,4\nCall spread,call,110,-1,1"
    st.session_state.setdefault("vfmath_opt_legs",example)
    st.session_state.setdefault("vfmath_opt_spot",100.)
    st.session_state.setdefault("vfmath_opt_days",60)
    if not st.session_state.get("vfmath_quote_source"):
        st.caption(tr("預設教學示例比較買入認購與認購垂直價差。","The illustrative default compares a long call and a vertical call spread."))
    with st.form("vfmath_options_form"):
        spot=st.number_input(tr("標的研究價格","Underlying spot"),min_value=.01,value=None,key="vfmath_opt_spot")
        days=st.number_input(tr("距到期日數","Days to expiry"),1,36500,value=None,key="vfmath_opt_days")
        iv=st.number_input(tr("年化隱含波動率 %","Annual implied volatility %"),min_value=.01,value=25.)
        rate=st.number_input(tr("無風險年利率 %","Annual risk-free rate %"),value=4.)
        mult=st.number_input(tr("合約乘數","Contract multiplier"),1,10000,100)
        fees=st.number_input(tr("開倉佣金（權利金的 %）","Entry commission (% of premium)"),min_value=0.,max_value=50.,value=0.)
        legs=st.text_area(tr("比較組合 CSV（qty 正數買入，負數賣出）","Compare strategies in CSV (positive qty buys, negative sells)"),
             value=None,height=135,key="vfmath_opt_legs")
        go=st.form_submit_button(tr("比較期權組合","Compare option strategies"))
    def compute():
        strategies={}
        for row in finance.csv_rows(legs):
            name=row["strategy"]
            leg=dict(option_type=row["option_type"],strike=float(row["strike"]),qty=int(row["qty"]))
            if row["premium"].strip():leg["premium"]=float(row["premium"])
            strategies.setdefault(name,[]).append(leg)
        return finance.calculate("options",dict(entry_spot=spot,expiry_days=days,risk_free_rate=rate/100,volatility=iv/100,
                                 multiplier=mult,commission_rate=fees/100,scenario_iv_values=[iv*.008,iv*.01,iv*.012],
                                 strategies=[dict(name=k,legs=v) for k,v in strategies.items()]))
    r=_result("vfmath_options_receipt",go,compute)
    if not r:return
    _table([{tr("策略","Strategy"):s["name"],tr("開倉淨成本","Entry cost"):s["summary"]["entry_cost"],
             tr("到期損益平衡點","Expiry breakevens"):", ".join(map(str,s["summary"]["breakevens"])),
             tr("最大利潤","Maximum profit"):str(s["summary"]["max_profit"]) if not s["summary"]["profit_unbounded"] else tr("無上限","Unbounded"),
             tr("最大虧損（負值）","Maximum loss (signed)"):str(s["summary"]["max_loss"]) if not s["summary"]["loss_unbounded"] else tr("無上限","Unbounded")} for s in r["strategies"]],
           "期權組合的到期損益界限","Expiry payoff limits by strategy")
    curve=r["expiry_curve"]
    frame=pd.DataFrame(curve["pnl"],index=curve["spot"]).rename_axis("Spot")
    st.line_chart(frame,x_label=tr("到期標的價格","Spot at expiry"),y_label=tr("盈虧","P&L"),
                  alt=tr("各策略到期盈虧曲線","Expiry P&L by strategy"))
    grid=r["scenario_grid"]
    v=st.selectbox(tr("到期前估值情境的波動率","Volatility for pre-expiry valuation"),
                   range(len(grid["iv_values"])),format_func=lambda i:_pct(grid["iv_values"][i]),key="vfmath_grid_iv")
    st.line_chart(pd.DataFrame({k:values[v] for k,values in grid["pnl"].items()},index=grid["spot"]).rename_axis("Spot"),
                  x_label=tr("情境標的價格","Scenario spot"),y_label=tr("估值損益","Mark-to-market P&L"),
                  alt=tr("股價及波動率變化下的組合估值","Option strategy P&L at scenario spot and volatility"))
    _table(r["per_leg_marks"],"每單位歐式期權理論價及 Greeks","Per-unit European option value and Greeks")
    st.caption(tr("Greeks 按每個期權單位顯示，theta 為每曆日，vega 和 rho 為波動率或利率變動一個百分點。",
                  "Greeks are per option unit. Theta is per calendar day, and vega and rho are per one percentage point."))


def show_options():
    st.subheader(tr("期權研究","Options research"),anchor=False)
    if staged:=st.session_state.pop("vfmath_quote_stage",None):
        st.session_state.update(vfmath_option_mode="scenarios",vfmath_opt_spot=staged["spot"],
                                vfmath_opt_days=staged["days"],vfmath_opt_legs=staged["legs"],
                                vfmath_quote_source=staged["source"])
        st.session_state.pop("vfmath_options_receipt",None)
    mode=st.segmented_control(tr("期權研究工具","Options tool"),["scenarios","chain"],required=True,default="scenarios",key="vfmath_option_mode",
                          format_func=lambda k:tr("多腿損益與 Greeks","Multi-leg P&L and Greeks") if k=="scenarios" else tr("期權鏈","Option chain"))
    if mode=="scenarios" and st.session_state.get("vfmath_quote_source"):
        st.caption(tr("載入表格時的報價來源","Quote source used to prefill the form")+" · "+st.session_state["vfmath_quote_source"])
    (_scenarios if mode=="scenarios" else _chain)()


def show_performance():
    st.subheader(tr("有存提款的帳戶績效","Portfolio performance with deposits and withdrawals"),anchor=False)
    st.caption(tr("示例從 100 開始，年中投入 50，年底估值 176。以客戶角度輸入現金流，存入為負，提取為正。各日先計投資回報，再處理該日的外部現金流。估值包含當日已入帳的存提款。",
                  "The example opens at 100, receives 50 midyear and closes at 176. Use the investor’s perspective: deposits are negative and withdrawals positive. Each interval earns returns before its ending cash flow, and the valuation includes the posted flow."))
    with st.form("vfmath_perf_form"):
        vals=st.text_area(tr("按日期排列的估值 CSV","Dated valuations CSV"),
                          "date,value\n2024-01-01,100\n2024-07-01,160\n2025-01-01,176",height=122)
        flows=st.text_area(tr("外部現金流 CSV","External flows CSV"),"date,kind,amount\n2024-07-01,contribution,-50",height=88)
        st.caption(tr("存入可填 contribution、capital_call、subscription、transfer_in，支付給投資者可填 withdrawal、distribution、redemption、transfer_out。已包含在估值的股息或費用屬內部項目。","Inflows use contribution, capital_call, subscription or transfer_in. Payments to the investor use withdrawal, distribution, redemption or transfer_out. Dividends and fees reflected in valuations are internal."))
        unit=st.text_input(tr("統一幣別","Reporting currency"),value="USD",max_chars=3)
        go=st.form_submit_button(tr("計算現金流績效","Measure account performance"))
    def compute():
        return finance.calculate("performance",dict(currency=unit.upper(),
          valuations=[dict(date=r["date"],value=float(r["value"])) for r in finance.csv_rows(vals)],
          flows=[dict(date=r["date"],kind=r["kind"],amount=float(r["amount"])) for r in finance.csv_rows(flows)]))
    r=_result("vfmath_perf_receipt",go,compute)
    if r:
        s=r["summary"]
        if not r["exact_flow_marks"]:
            st.warning(tr("部分現金流日期缺少同日估值，TWR 按估值區段期末入帳的假設估計。","Some flows lack same-day valuations. TWR uses an end-of-interval timing approximation for those flows."))
        st.write(f"{s['start_date']} – {s['end_date']}")
        _table([{tr("期間 TWR","Period TWR"):_pct(s["time_weighted_return"]),
                 tr("期間 Modified Dietz","Period Modified Dietz"):_pct(s["modified_dietz_return"]),
                 tr("期間資金加權回報","Period money-weighted return"):_pct(s["money_weighted_return_period"]),
                 tr("年化 XIRR","Annualized XIRR"):_pct(s["money_weighted_return_annualized"])}],
               "剔除存提款時間影響及按資金加權的績效","Performance with and without cash-flow timing effects")
        _table(r["sub_periods"],"估值區段及外部現金流","Valuation periods and external flows")
        for note in r.get("notes",[]):st.caption(note)
