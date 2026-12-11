"""Historical research only. A sealed, explicitly confirmed draft is the only run input.

Day trades use actual regular-session 5-minute OHLCV bars; daily bars are signals only.
No broker, simulated account, provider credentials or network objects enter this module.
"""
from contextlib import closing
from datetime import date
from decimal import Decimal
from hashlib import sha256
from itertools import groupby
import json
import math
from pathlib import Path
import re
import sqlite3
import zlib
from . import a1, long_factor_research as lf, sector_history_archive as daily_archive, strategy_comparison as fixed, vibe_factors
from .qlib_worker_io import run_worker

VERSION="winter-confirmed-factor-blend-v1"
SYMBOLS=tuple(fixed.SYMBOLS)
START,END="2026-10-19","2026-11-13"
COSTS={k:dict(commission_bps=b,slippage_bps=b) for k,b in (("base",5),("double",10))}
POOL_KINDS=("qqq_holdings","custom")
ENTRY_MINUTE={"session_open":570,"open_plus_5m":575,"open_plus_30m":600}
def _need(test,msg):
    if not test: raise ValueError(msg)
def _raw(obj):
    return json.dumps(obj,ensure_ascii=False,sort_keys=True,allow_nan=False,separators=(",",":")).encode()
def _digest(obj):
    return sha256(_raw(obj)).hexdigest()
def _db():
    return a1.PRIVATE/"confirmed_factor_backtests.sqlite3"
def _read(row):
    _need(row is not None,"找不到歷史研究。 / Historical study not found.")
    key,req,summary,body=row
    try:
        raw=zlib.decompress(body)
        _need("BR-"+sha256(raw).hexdigest()==key,"研究指紋不符。 / Historical study digest mismatch.")
        r=dict(json.loads(raw),id=key)
        _need(r["research_only"] is True and r["version"]==VERSION and _request(r["draft_id"],r["source"],r["confirmation_id"])==req and _summary(r)==json.loads(summary),"研究條件不符。 / Historical record metadata mismatch.")
    except (KeyError,TypeError,zlib.error,UnicodeError) as exc: raise ValueError("研究紀錄損毀。 / Corrupt historical study.") from exc
    return r
def _request(did,source,receipt_id):
    return _digest([VERSION,did,source,receipt_id])
def _summary(r):
    return dict(id=r["id"],draft_id=r["draft_id"],mode=r["spec"]["mode"],period_count=len(r["periods"]),start=r["periods"][0]["start"],end=r["periods"][0]["end"])
def _lookup(col,key):
    assert col in ("id","request")
    if not _db().is_file(): return None
    with closing(sqlite3.connect(_db().as_uri()+"?mode=ro",uri=True)) as c:
        return c.execute("SELECT id,request,summary,evidence FROM results WHERE "+col+"=?",(key,)).fetchone()
def history():
    if not _db().is_file(): return []
    with closing(sqlite3.connect(_db().as_uri()+"?mode=ro",uri=True)) as c:
        return [json.loads(x[0]) for x in c.execute("SELECT summary FROM results ORDER BY rowid DESC")]
def load(key):
    return _read(_lookup("id",key))
def _save(r):
    raw=_raw(r); key="BR-"+sha256(raw).hexdigest(); summary=_summary(dict(r,id=key)); req=_request(r["draft_id"],r["source"],r["confirmation_id"])
    with closing(sqlite3.connect(_db(),timeout=40)) as c,c:
        c.execute("CREATE TABLE IF NOT EXISTS results(id TEXT PRIMARY KEY,request TEXT UNIQUE NOT NULL,summary TEXT NOT NULL,evidence BLOB NOT NULL)")
        c.execute("INSERT OR IGNORE INTO results VALUES(?,?,?,?)",(key,req,json.dumps(summary),zlib.compress(raw,4)))
        check=_read(c.execute("SELECT id,request,summary,evidence FROM results WHERE request=?",(req,)).fetchone())
        _need(check["id"]==key,"相同條件出現不同結果。 / Inconsistent historical rerun.")
    return summary

def _check_spec(s):
    _need(s.get("paper") is False and s.get("live") is False and s.get("currency")=="USD"
          and s.get("scoring")=="directional_cross_sectional_average_rank_then_weighted_sum"
          and s.get("ties")=="ascending_ticker" and s.get("allocation")=="equal_weight_long_only_fractional",
          "草稿計算或研究權限不符。 / Draft calculation terms or research scope differ.")
    _need(s.get("mode") in ("day_trade","rotation") and s.get("signal")=="prior_session_close","只支援已完成的前一交易日訊號。 / Only prior completed session signals are supported.")
    _need(s.get("frequency") in (("daily",) if s["mode"]=="day_trade" else ("daily","weekly","monthly")),"調倉頻率不符。 / Unsupported rebalance frequency.")
    entries=("session_open","open_plus_5m") if s["mode"]=="day_trade" else ("session_open",)
    if s.get("pool_kind") in POOL_KINDS: entries=tuple(ENTRY_MINUTE)
    _need(s.get("entry") in entries and
          s.get("exit") in (("session_close","close_minus_5m") if s["mode"]=="day_trade" else ("next_rebalance",)),"進出場時點不符。 / Unsupported execution times.")
    symbols = s.get("universe")
    if s.get("pool_kind") in POOL_KINDS:
        from . import custom_pool_data
        _need(s["mode"]=="day_trade" and type(symbols) is list and
              custom_pool_data.normalize_symbols(symbols)==symbols and
              re.fullmatch("[0-9a-f]{64}",s.get("sources",{}).get("market","")),
              "個股日內草稿缺少股票池或行情版本。 / Invalid day-trade pool or market identity.")
    else:
        _need("pool_kind" not in s and symbols==list(SYMBOLS),"股票池不符。 / Universe differs.")
    _need(s.get("capital")==100000 and s.get("costs")==COSTS,
          "標的、本金或成本條件不符。 / Research terms differ.")
    _need(type(s.get("top_k")) is int and 1<=s["top_k"]<=len(symbols),"選取數目不符。 / Invalid basket size.")
    fs=s.get("factors",[])
    _need(1<=len(fs)<=5 and len({x["id"] for x in fs})==len(fs),"因子組合重複或為空。 / Invalid factor combination.")
    _need(all(x["direction"] in ("strongest","weakest") and type(x["weight_pct"]) in (int,float) and math.isfinite(x["weight_pct"]) and 0<x["weight_pct"]<=100 for x in fs)
          and math.isclose(math.fsum(x["weight_pct"] for x in fs),100,abs_tol=1e-9,rel_tol=0),
          "因子權重必須合計 100%。 / Weights must sum to 100%.")
    requested=[(p["start"],p["end"]) for p in s.get("periods",[])]
    if s.get("pool_kind") in POOL_KINDS:
        _need(len(requested)==1 and date.fromisoformat(requested[0][0])<=date.fromisoformat(requested[0][1]),
              "股票池缺少回測區間。 / Missing research window.")
        return  # _inputs verifies the exact approved window against its market snapshot.
    _need(requested==([(START,END)] if s["mode"]=="day_trade" else [(a,b) for a,b,_ in fixed.PERIODS]),
          "研究期間與確認內容不符。 / Unsupported research windows.")

def _due(prev,d,freq):
    return freq=="daily" or (freq=="weekly" and date.fromisoformat(prev).isocalendar()[:2]!=date.fromisoformat(d).isocalendar()[:2]) or (freq=="monthly" and prev[:7]!=d[:7])
def _calendar_plan(days,mode,freq,market=None):
    periods=[(START,END,"日內共同樣本 / Common intraday sample")] if mode=="day_trade" else fixed.PERIODS
    sessions=20
    if market is not None:
        periods=[(market["start"],market["end"],"股票池共同日內樣本 / Stock pool common intraday sample")]
        sessions=market["sessions"]
    plans=[]
    for a,b,label in periods:
        if mode=="day_trade":
            actual=[d for d in days if a<=d<=b]
            _need(sessions>0 and len(actual)==sessions and actual[0]==a and actual[-1]==b,"日內樣本不完整。 / Intraday session coverage differs.")
        else: _,actual=fixed._window(days,a,b)
        i=days.index(actual[0]);_need(i>=21,"缺少預熱行情。 / Missing pre-window history.")
        pairs=[(days[i+j-1],d) for j,d in enumerate(actual) if j==0 or _due(days[i+j-1],d,freq)]
        plans.append((a,b,label,actual,pairs))
    return plans

def _scores(fs,bars,days,signals,symbols=SYMBOLS):
    catalog={m["id"]:m for m in vibe_factors.catalog()}; result={}
    for f in fs:
        meta=catalog.get(f["id"])
        _need(meta and meta.get("source_sha256")==f["source_sha256"],"因子版本已變更，請建立新草稿。 / Formula changed; create a new draft.")
        check=lf.eligibility(meta); _need(check["eligible"],check["reason"])
        _need(days.index(signals[0])+1-int("returns" in check["fields"])>=meta["min_warmup_bars"],"預熱期不足。 / Insufficient factor warm-up.")
        panel=lf._panel(bars,days,check["fields"],symbols=symbols)
        table=lf._evaluate(meta["id"],panel,signals)
        _need(table.index.strftime("%Y-%m-%d").tolist()==signals and tuple(table.columns)==tuple(symbols),"因子日期或標的不符。 / Factor calendar mismatch.")
        result[f["id"]]={d:dict(zip(symbols,row,strict=True)) for d,row in zip(signals,table.itertuples(index=False,name=None),strict=True)}
    return result

def _combine(factors,raw,d,k,symbols=SYMBOLS):
    """Cross-sectional percentile in [0,1]; average exact ties before weighting."""
    detail={s:{} for s in symbols};numerator={s:Decimal(0) for s in symbols}
    scale=2*max(1,len(symbols)-1)
    for f in factors:
        vals=raw[f["id"]][d]
        _need(set(vals)==set(symbols) and all(math.isfinite(x) for x in vals.values()),f"{d} {f['id']} 缺少有效分數。 / Missing factor scores.")
        _need(len(symbols)==1 or len(set(vals.values()))>1,f"{d} {f['id']} 全部同分。 / Flat factor cross-section.")
        # Sort from least to most favourable once. Rank each group of exact ties
        # at the mean of the ranks occupied. A singleton has no relative rank.
        ordered=sorted(symbols,key=vals.get,reverse=f["direction"]=="weakest")
        ahead=0
        for x,tied in groupby(ordered,key=vals.get):
            group=list(tied)
            half_ranks=2*ahead+len(group)-1 if len(symbols)>1 else 1
            percentile=half_ranks/scale
            increment=Decimal(half_ranks)*Decimal(str(f["weight_pct"]))
            for s in group:
                numerator[s]+=increment
                detail[s][f["id"]]=dict(raw=vals[s],directed_rank=percentile,contribution=percentile*f["weight_pct"]/100.)
            ahead+=len(group)
    # Compare exact weighted half-rank units: binary rounding must not decide a mathematically tied selection.
    ordered=[dict(symbol=s,score=float(numerator[s]/(100*scale)),components=detail[s])
             for s in sorted(symbols,key=lambda s:(-numerator[s],s))]
    return ordered,[x["symbol"] for x in ordered[:k]]

def _group(fs,raw,bars,days,pairs,k,symbols=SYMBOLS):
    ranks=[];momentum=[]
    index={d:i for i,d in enumerate(days)}
    for signal,trade in pairs:
        score,basket=_combine(fs,raw,signal,k,symbols)
        ranks.append(dict(signal_date=signal,trade_date=trade,ranking=score,selected=basket))
        past=days[index[signal]-20]
        m=sorted(symbols,key=lambda s:(bars[s][past]["close"]/(bars[s][signal]["close"]+1e-12),s))
        momentum.append(dict(signal_date=signal,trade_date=trade,selected=m[:k]))
    return ranks,momentum

def _hm(m):
    return f"{m//60:02d}:{m%60:02d}"
def _minute(v):
    _need(isinstance(v,str) and re.fullmatch(r"\d\d:\d\d",v),"Invalid exchange-local timestamp")
    h,m=map(int,v.split(":"));_need(h<24 and m<60,"Invalid exchange-local time")
    return h*60+m
def _intraday_calendar(bars,source,dates,symbols=SYMBOLS):
    _need(set(bars)==set(symbols) and set(source["session_last"])==set(dates),"5 分鐘行情不齊全。 / Intraday coverage differs.")
    missing={tuple(p) for p in source.get("missing_intraday",[])}
    _need(len(missing)==len(source.get("missing_intraday",[]))==source.get("missing_count",0),
          "五分鐘行情缺口數量不符。 / Missing-bar count differs.")
    for s in symbols:
        _need(set(bars[s])==set(dates),"Intraday session missing for "+s)
    for d in dates:
        end=_minute(source["session_last"][d]);_need(end in (780,960),"Unexpected regular session close")
        expected={_hm(m) for m in range(570,end,5)}
        for s in symbols:
            frame=bars[s][d]
            absent={(s,d,t) for t in expected.difference(frame)}
            _need(frame and set(frame)<=expected and absent<=missing,
                  f"{s} {d} 五分鐘行情不完整。 / Missing regular session bar.")
            missing.difference_update(absent)
            for t,bar in frame.items():
                v=[bar.get(k) for k in ("open","high","low","close")]
                _need(all(type(x) in (int,float) and math.isfinite(x) and x>0 for x in v) and v[1]>=max(v[0],v[3]) and v[2]<=min(v[0],v[3]),f"{s} {d} {t} 無效五分鐘價格。 / Invalid OHLC.")
                _need(type(bar.get("volume")) in (int,float) and math.isfinite(bar["volume"]) and bar["volume"]>=0,f"{s} {d} {t} 無效成交量。 / Invalid historical volume.")
    _need(not missing,"實際行情與缺口清單不符。 / Missing-bar locations differ.")

def _unpriced_intervals(bars,source,entry,exit_):
    """Check all controls' fills first. Exclude unobserved intermediate marks jointly."""
    unpriced=set()
    start=ENTRY_MINUTE[entry]
    for day,end in source["session_last"].items():
        last=_minute(end)-5
        times=[_hm(i) for i in range(start,last+(5 if exit_=="session_close" else 0),5)]
        for s,frames in bars.items():
            frame=frames[day]
            for t in (_hm(start),_hm(last)):
                _need(t in frame and frame[t]["volume"]>0,
                      f"{day} {s} {t} 沒有成交紀錄，不能採用這個時點。 / Missing execution volume.")
            unpriced.update((day,t) for t in times if t not in frame or frame[t]["volume"]==0)
    return unpriced

def _day_book(intra,source,dates,ranks,entry,exit_,bps,all_symbols=False,symbols=SYMBOLS,omit=None,
              *,initial_cash=100000.,slippage_bps=None):
    """Cash only between sessions. Previous holders receive no dividends since none are carried."""
    rate=bps/10000.
    slip=(bps if slippage_bps is None else slippage_bps)/10000.
    initial=cash=peak=peak_eod=initial_cash;worst=worst_eod=0.
    fills=[];nav=[];events=[];marks=[]
    # Omit the same portfolio marks in all six books. No missing observation
    # is filled forward or allowed to serve as a transaction reference.
    if omit is None:
        omit={(day,t) for _,day,t in source.get("missing_intraday",[])}
    for day,r in zip(dates,ranks,strict=True):
        _need(r["signal_date"]<day==r["trade_date"],"Invalid historical signal order")
        selected=list(symbols) if all_symbols else r["selected"]
        _need(len(selected)==len(set(selected)) and len(selected)>0 and set(selected)<=set(symbols),"Invalid basket")
        end=_minute(source["session_last"][day]);bm=ENTRY_MINUTE[entry]
        sm=end-5
        reference_exit="open" if exit_=="close_minus_5m" else "close"
        xt=_hm(sm if reference_exit=="open" else end)
        quantities={};amount=cash/len(selected)
        for symbol in selected:
            for t in (_hm(bm),_hm(sm)):
                _need(t in intra[symbol][day],f"{day} {symbol} {t} 缺少成交行情，停止整份比較。 / Execution bar missing.")
                _need(intra[symbol][day][t]["volume"]>0,
                      f"{day} {symbol} {t} 成交量為零，停止整份比較。 / No observed volume in an execution bar.")
        def mark(stamp,value,phase):
            nonlocal peak,worst
            peak=max(peak,value);dd=100*(1-value/peak);worst=max(worst,dd)
            marks.append(dict(date=day,time=stamp,phase=phase,nav=value,drawdown_pct=dd))
        for symbol in selected:
            ref=intra[symbol][day][_hm(bm)]["open"];price=ref*(1+slip);shares=amount/(price*(1+rate));traded=shares*price
            cash-=traded*(1+rate);quantities[symbol]=shares
            fills.append(dict(date=day,time=_hm(bm),bar_time=_hm(bm),price_field="open",signal_date=r["signal_date"],symbol=symbol,side="buy",shares=shares,reference_price=ref,open=ref,price=price,notional=traded,commission=traded*rate,slippage=shares*(price-ref)))
        _need(abs(cash)<1e-6,"Cash settlement mismatch");cash=0.
        events.append(dict(date=day,signal_date=r["signal_date"],selected=list(selected),opening_holdings=dict(quantities)))
        mark(_hm(bm),math.fsum(q*intra[s][day][_hm(bm)]["open"] for s,q in quantities.items()),"entry")
        # A bar close is known at the END of its five-minute interval.
        for minute in range(bm,sm+(5 if reference_exit=="close" else 0),5):
            t=_hm(minute)
            if (day,t) not in omit:
                mark(_hm(minute+5),math.fsum(q*intra[s][day][t]["close"] for s,q in quantities.items()),"5m_close")
        for symbol,shares in quantities.items():
            ref=intra[symbol][day][_hm(sm)][reference_exit];price=ref*(1-slip);traded=price*shares
            cash+=traded*(1-rate)
            fills.append(dict(date=day,time=xt,bar_time=_hm(sm),price_field=reference_exit,signal_date=r["signal_date"],symbol=symbol,side="sell",shares=shares,reference_price=ref,open=intra[symbol][day][_hm(sm)]["open"],price=price,notional=traded,commission=traded*rate,slippage=shares*(ref-price)))
        mark(xt,cash,"exit")
        peak_eod=max(peak_eod,cash);eod=100*(1-cash/peak_eod);worst_eod=max(worst_eod,eod)
        nav.append(dict(date=day,nav=cash,cash=cash,holdings={},dividend_receivable=0.,drawdown_pct=eod))
    fee=math.fsum(x["commission"] for x in fills);slip=math.fsum(x["slippage"] for x in fills)
    m=dict(ending_nav=cash,return_pct=100*(cash/initial-1),max_drawdown_pct=worst,eod_max_drawdown_pct=worst_eod,
           total_cost=fee+slip,total_commission=fee,total_slippage=slip,trade_count=len(fills),
           total_traded_notional=math.fsum(x["notional"] for x in fills),rebalance_count=len(dates),dividend_income=0.)
    return dict(metrics=m,fills=fills,nav=nav,intraday_nav=marks,rebalances=events,holdings={},dividends=[])

def _inputs(s):
    if s.get("pool_kind") in POOL_KINDS:
        from . import custom_pool_data
        key=s["sources"]["market"]
        daily,intra,manifest=custom_pool_data.load_verified(key)
        period=s["periods"][0]
        _need(manifest["id"]==key and manifest["symbols"]==s["universe"] and
              (manifest["start"],manifest["end"])==(period["start"],period["end"]),
              "股票池或行情版本與草稿不符。 / Confirmed stock pool differs from snapshot.")
        return daily,manifest,intra,manifest,dict(s["sources"])
    bars,source=daily_archive.load_verified()
    sha={"daily":source["sha256"]};intra=intr_meta=None
    if s["mode"]=="day_trade":
        from . import blend_intraday_data
        intra,intr_meta=blend_intraday_data.load_verified()
        sha["intraday"]=intr_meta["sha256"]
    _need(sha==s.get("sources"),"行情版本與確認草稿不同，請核對後確認新草稿。 / Source digest differs from the confirmed draft.")
    return bars,source,intra,intr_meta,sha

def _pool_days(symbols,bars,manifest):
    _need(set(bars)==set(symbols),"日線標的不齊。 / Daily universe mismatch.")
    days=sorted(bars[symbols[0]])
    _need(all(sorted(bars[s])==days for s in symbols) and
          manifest["start"] in days and days.index(manifest["start"])==manifest["warmup_sessions"] and
          days[manifest["warmup_sessions"]:]==sorted(manifest["session_last"]),
          "股票池日線或預熱期間不一致。 / Pool calendar or warm-up mismatch.")
    return days

def run(draft_id):
    from . import factor_idea_drafts as drafts
    drafts._check_library(draft_id)
    draft=drafts.require_confirmed(draft_id)
    _need(draft.get("id")==draft_id,"草稿識別不符。 / Draft identity mismatch.")
    receipt=drafts.confirmation(draft_id)
    _need(receipt and receipt["permission"]=="historical_backtest_only","缺少歷史回測確認。 / Historical confirmation missing.")
    spec=draft["spec"]
    _check_spec(spec)
    bars,meta,intra,intr_meta,source=_inputs(spec)
    symbols=tuple(spec["universe"])
    stock_pool=spec.get("pool_kind") in POOL_KINDS
    days=_pool_days(symbols,bars,meta) if stock_pool else fixed._calendar(bars,meta)
    plans=_calendar_plan(days,spec["mode"],spec["frequency"],meta if stock_pool else None)
    if intra is not None:_intraday_calendar(intra,intr_meta,plans[0][3],symbols)
    omitted=_unpriced_intervals(intra,intr_meta,spec["entry"],spec["exit"]) if stock_pool else set()
    req=_request(draft_id,source,receipt["id"]); cached=_lookup("request",req)
    if cached:return _summary(_read(cached))
    fs=spec["factors"];signals=sorted({sig for *_,pairs in plans for sig,_ in pairs})
    raw=_scores(fs,bars,days,signals,symbols);periods=[]
    for a,b,label,dates,pairs in plans:
        ranking,mom=_group(fs,raw,bars,days,pairs,spec["top_k"],symbols)
        if intra is None:
            idx=days.index(dates[0]);local_days=[days[idx-1],*dates]
            payload=dict(bars={s:{d:bars[s][d] for d in local_days} for s in SYMBOLS},start=dates[0],end=dates[-1],frequency=spec["frequency"],top_k=spec["top_k"],schedules={k:[{t:r[t] for t in ("trade_date","signal_date","selected")} for r in v] for k,v in (("blend",ranking),("momentum",mom))})
            worker=run_worker(Path(__file__).with_name("blend_rotation_worker.py"),payload,isolated=True)
            _need(worker.get("qlib_version")=="0.9.7","Unexpected Qlib calculation version")
            cases=worker["scenarios"]
        else:
            cases={c:dict(**fees,books={k:_day_book(intra,intr_meta,dates,rank,spec["entry"],spec["exit"],fees["commission_bps"],k=="equal",symbols,omitted)
                 for k,rank in (("blend",ranking),("momentum",mom),("equal",mom))}) for c,fees in COSTS.items()}
        periods.append(dict(start=dates[0],end=dates[-1],requested_start=a,requested_end=b,sessions=len(dates),label=label,first_signal=pairs[0][0],rankings=ranking,momentum_rankings=mom,scenarios=cases))
    protocol=dict(capital=100000.,currency="USD",timezone="America/New_York",sizing="fractional, equal capital per selected ETF",normalization="cross-sectional percentile, average exact ties; ticker ascending for final ties",signal="previous completed regular-session close",
        first_allocation="day-trade books start each day in cash" if intra is not None else "initialize on each common SC window's first open, including a mid-month open; then rebalance at the first session open of each specified calendar period",
        execution_basis="observed regular-session five-minute bar open or last bar close as specified, assuming fractional fills with positive bar volume; no auction or tick-level fill data" if intra is not None else "Qlib 0.9.7; opening-price fills, ex-date dividends accrue without reinvestment, no final forced sale",
        risk_marks="5m closes and execution marks; reports also show end-of-day drawdown" if intra is not None else "daily closing NAV",benchmark="matched K 20-session momentum and all eleven ETFs; identical intraday round trips" if intra is not None else "matched K 20-session momentum and equal-weight initial buy-and-hold",intraday_regular_end=intr_meta["session_last"] if intr_meta else {},commission_model="commission on executed notional; adverse slippage on each buy and sale; no tax, borrowing or market impact")
    if stock_pool:
        protocol.update(sizing="fractional, equal capital per selected security",
            normalization="directional percentiles with exact ties averaged, then weighted. Final ties use ticker order. A singleton receives a neutral 0.5.",
            benchmark="matched K 20-session momentum and the entire approved pool equal-weighted. Both use identical intraday round trips.",
            selection_effect_possible=spec["top_k"]<len(symbols),
            risk_marks="Common observed five-minute closes and execution marks. Missing or zero-volume valuation bars are omitted across all strategies. Missing fills stop the entire comparison.",
            omitted_intraday_marks=[[d,_hm(_minute(t)+5)] for d,t in sorted(omitted)],
            missing_intraday=intr_meta.get("missing_intraday",[]))
    # Release potentially large price dictionaries before verification reloads them.
    del bars,intra
    _need(drafts.require_confirmed(draft_id)["spec"]==spec and drafts.confirmation(draft_id)==receipt,"確認內容已改變，未保存研究。 / Draft changed.")
    return _save(dict(version=VERSION,research_only=True,draft_id=draft_id,confirmation_id=receipt["id"],spec=spec,source=source,
                      protocol=protocol,periods=periods))
