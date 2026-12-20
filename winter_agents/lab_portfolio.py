"""Multi-asset research simulator. All decisions use completed bars only."""
from __future__ import annotations

import math
import re
from collections import deque
from datetime import datetime
from statistics import fmean, pstdev

from .lab_instruments import (SYMBOL, common, day, extract, normalized, number,
                              parse_common, report, require, scrub, set_once)

KINDS = {
    "fixed": {"weights", "frequency"},
    "momentum": {"lookback", "long_k", "short_k", "frequency"},
    "pairs": {"lookback", "entry_z", "exit_z", "frequency"},
    "targets": {"targets"},
}
RISK = {"gross_pct", "max_position_pct", "borrow_bps", "funding_bps", "initial_margin_pct",
        "maintenance_margin_pct", "market_neutral", "membership_csv"}
PAIR = r"配對(?:交易|套利)?|股票對沖|\bpairs?(?: trading)?\b"
MOM = r"(?:截面|橫截面|横截面|多空|中性|跨股)?動能(?:輪動|排序)?|\b(?:cross[- ]sectional )?momentum\b"
LONG = r"做多|買入|多頭|多倉|看多|long"
SHORT = r"做空|沽空|空頭|空倉|看空|short"
TICKER = rf"(?:HK\.\d{{1,5}}|\d{{1,5}}\.HK|US\.[A-Z]{{1,6}}(?:[.-][A-Z])?|{SYMBOL})"
WEIGHT = rf"(?<![A-Za-z0-9.])({TICKER})\s*([+-]?\d+(?:\.\d+)?)\s*%"


def parse(text: str) -> dict | None:
    """Small explicit grammar. Reject unknown clauses rather than silently approximating."""
    from .lab_data_sources import symbol
    t = normalized(text)
    pair = re.search(PAIR, t, re.I)
    mom = re.search(MOM, t, re.I)
    fixed = re.search(r"固定權重|\bfixed weights?\b", t, re.I)
    if not (pair or mom or fixed or re.search(rf"(?:{LONG}|{SHORT})\s*{WEIGHT}", t, re.I)
            or len(re.findall(WEIGHT, t)) >= 2):
        return None
    require(sum(map(bool, (pair, mom, fixed))) <= 1, "請分開測試多種組合策略。")
    kind = "pairs" if pair else "momentum" if mom else "fixed"
    spec = {"kind": kind}
    t = parse_common(t, spec)
    t = extract(t,spec,"gross_pct",r"(\d+(?:\.\d+)?)\s*倍槓桿",lambda n:float(n)*100)
    for key, label in (("gross_pct", r"總曝險|總倉位|总曝險|总倉位|gross(?: exposure)?"),
                       ("max_position_pct", r"單股上限|單一倉位上限|單股倉位|position cap"),
                       ("initial_margin_pct", r"初始保證金|initial margin"),
                       ("maintenance_margin_pct", r"維持保證金|maintenance margin")):
        t = extract(t, spec, key, rf"(?:{label})\s*[:=]?\s*(\d+(?:\.\d+)?)\s*%")
    for key, label in (("borrow_bps",r"借券(?:費率|利率|成本)?|融券利率|borrow(?: rate)?"),
                       ("funding_bps", r"融資(?:利率|成本)|funding(?: rate)?")):
        t = extract(t,spec,key,rf"(?:{label})\s*[:=]?\s*(\d+(?:\.\d+)?)\s*%",lambda x: float(x)*100)
        t = extract(t,spec,key,rf"(?:{label})\s*[:=]?\s*(\d+(?:\.\d+)?)\s*(?:bps?|基點)")
    for pattern, freq in ((r"每(?:根|個)?(?:K線|bar)|every bar","bar"),
                          (r"每日|每天|\bdaily\b","daily"),(r"每週|每周|\bweekly\b","weekly"),
                          (r"每月|\bmonthly\b","monthly"),(r"持有不動|買入持有|buy and hold", "once")):
        if re.search(pattern, t, re.I):
            set_once(spec, "frequency", freq)
            t = re.sub(pattern, " ", t, flags=re.I)
    neutral = r"(?:市場|市场)?中性|market[- ]neutral"
    if re.search(neutral, t, re.I):
        t = re.sub(neutral, " ", t, flags=re.I)
        spec["market_neutral"] = True
    if kind == "fixed":
        weights = {}
        def weight(m):
            direction, name, n = m[1], symbol(m[2]), m[3]
            require(name not in weights, "同一股票出現多次，請合併權重。")
            if direction:
                require(n[0] not in "+-", "請使用方向或正負號指定權重。")
            weights[name] = (-1 if direction and re.fullmatch(SHORT, direction, re.I) else 1)*float(n)
            return " "
        t = re.sub(rf"({LONG}|{SHORT})?\s*{WEIGHT}", weight, t, flags=re.I)
        spec.update(weights=weights, symbols=list(weights))
        t = re.sub("固定權重|fixed weights?", " ", t, flags=re.I)
    else:
        if kind == "momentum":
            ls = re.search("多空|long[/ -]short",t,re.I)
            t = re.sub("多空|long[/ -]short"," ",t,flags=re.I)
            for key, pattern in (("long_k",LONG+"|前|最強"), ("short_k",SHORT+"|後|最弱")):
                t = extract(t,spec,key,rf"(?:{pattern})\s*(?:前|後)?\s*(\d+)\s*(?:隻|只|支|名|檔|個)?",int)
            spec.setdefault("short_k", int(bool(ls or spec.get("market_neutral"))))
        else:
            for key, pattern in (("entry_z","進場|入場|開倉|entry"),("exit_z","出場|離場|平倉|exit")):
                t = extract(t,spec,key,rf"(?:{pattern})\s*(?:z[- ]?(?:score)?)?\s*[:=]?\s*(\d+(?:\.\d+)?)")
        t = extract(t,spec,"lookback",r"(?:過去|回看|回顧|窗口|週期|lookback)?\s*(\d+)\s*(?:天|日|期|根|[- ]?days?\b|bars?\b)",int)
        t = re.sub(PAIR if pair else MOM," ",t,flags=re.I)
    t = scrub(t,r"重平衡|再平衡|調倉|調整|個股|股票|投資|輪動|持倉|\b(?:rebalance|rebalancing|stocks?|symbols?)\b")
    if kind != "fixed":
        names = t.upper().split()
        require(all(re.fullmatch(TICKER,s) and s not in {"IF","WHEN","STOP","LOSS","TAKE","PROFIT","OR","ON","IN","NOT","ONLY"}
                    for s in names), "無法確認全部組合條件，請提供明確的股票代號、權重或回看期。")
        spec["symbols"] = [symbol(s) for s in names]
    else:
        require(not t, f"未支援的組合條件 {t[:80]}")
    _configure(spec)
    return spec


def _weights(raw, s):
    require(isinstance(raw,dict) and set(raw) <= set(s["symbols"]), "權重包含未知代號。")
    w = {k:number(v,k,-s["max_position_pct"],s["max_position_pct"]) for k,v in raw.items()}
    require(sum(abs(v) for v in w.values()) <= s["gross_pct"] + 1e-8, "目標總曝險超過限制，請指定 gross_pct。")
    require(not s["market_neutral"] or abs(sum(w.values())) < 1e-8, "市場中性要求正負權重相抵。")
    return w


def _configure(spec):
    kind = spec.get("kind")
    require(kind in KINDS, "未知組合模型。")
    s = common(spec, RISK | KINDS[kind])
    for k,default,lo,hi in (("borrow_bps",300,0,100000),("funding_bps",500,0,100000),
                            ("gross_pct",100,0.01,1000),("max_position_pct",s.get("gross_pct",100),0.01,1000),
                            ("initial_margin_pct",50,1,100),("maintenance_margin_pct",30,1,100)):
        s[k] = number(spec.get(k,default),k,lo,hi)
    require(s["initial_margin_pct"] >= s["maintenance_margin_pct"], "維持保證金比率不得超過初始比率。")
    require(s["gross_pct"] * s["initial_margin_pct"] <= 10000 + 1e-8, "總曝險上限超過初始保證金容許的槓桿。")
    s.setdefault("market_neutral",kind=="pairs")
    require(isinstance(s["market_neutral"],bool), "market_neutral 須為布林值。")
    if kind != "targets":
        s.setdefault("frequency", "once" if kind=="fixed" else "bar")
        require(s["frequency"] in ("once","bar","daily","weekly","monthly"), "不支援的再平衡頻率。")
        require(kind=="fixed" or s["frequency"]!="once", "動態訊號須指定重複的調倉頻率。")
    if kind in ("momentum","pairs"):
        s["lookback"] = number(s.get("lookback",20),"lookback",1 if kind=="momentum" else 2,20000,integer=True)
    if kind=="fixed":
        s["weights"] = _weights(s.get("weights"),s)
        require(any(s["weights"].values()),"請指定固定權重。")
    elif kind=="targets":
        targets = s.get("targets")
        require(isinstance(targets,dict) and bool(targets), "請提供收線後產生的目標權重。")
        for key, w in targets.items():
            require(isinstance(key,str), "訊號日期須為字串。")
            _weights(w,s)
    elif kind=="momentum":
        n = len(s["symbols"])
        s["long_k"] = number(s.get("long_k",1),"long_k",1,n,integer=True)
        s["short_k"] = number(s.get("short_k",int(s["market_neutral"])),"short_k",0,n,integer=True)
        require(s["long_k"]+s["short_k"] <= n, "多空選股數超出股票池。")
        require(not s["market_neutral"] or s["short_k"],"中性動能必須同時選擇多空。")
    else:
        require(len(s["symbols"])==2, "配對模型只接受兩個代號。")
        s["entry_z"] = number(s.get("entry_z",2),"entry_z",0.01,50)
        s["exit_z"] = number(s.get("exit_z",0.5),"exit_z",0,s["entry_z"])
        require(s["exit_z"] < s["entry_z"],"出場門檻須低於進場門檻。")
    return s


def _clock(value):
    require(isinstance(value,str), "行情時間必須為 ISO 格式。")
    if len(value)==10:
        return day(value)
    try:
        dt = datetime.fromisoformat(value)
    except ValueError:
        raise ValueError(f"時間戳無效 {value[:50]}") from None
    require("T" in value and dt.tzinfo, "分時資料須含時區。")
    return dt


def _verify(s,bars):
    names = s["symbols"]
    require(isinstance(bars,dict) and all(isinstance(bars.get(k),list) and bars[k] for k in names),
            "股票池行情缺失。")
    ref = bars[names[0]]
    require(all(isinstance(r,dict) for k in names for r in bars[k]), "行情列必須為字典。")
    times = [_clock(r.get("date")) for r in ref]
    require(all(type(t)==type(times[0]) for t in times)
            and all(a<b for a,b in zip(times,times[1:])), "行情必須同頻、無重複且按時間遞增。")
    intraday = isinstance(times[0],datetime)
    for k in names:
        rows = bars[k]
        require(len(rows)==len(times),f"{k} 行情不完整，請提供共同交易日曆。")
        for i,r in enumerate(rows):
            require(r.get("date")==ref[i]["date"] and r.get("warmup",False)==ref[i].get("warmup",False),
                    f"{k} 日期、時區或預熱期未對齊。")
            for field in ("eligible","borrowable","warmup"):
                require(type(r.get(field,True)) is bool, f"{k} 的 {field} 必須為布林值。")
            for field in ("open","close"):
                number(r.get(field),field,1e-10,1e12)
            number(r.get("volume",1),"volume",1e-12)
            number(r.get("split",1),"split",1e-8,1e8)
            number(r.get("dividend",0),"dividend",0)
            number(r.get("borrow_bps",0),"borrow_bps",0,100000)
            if "available_at" in r or intraday:
                end = _clock(r.get("available_at"))
                if intraday:
                    require(isinstance(end,datetime) and end > times[i]
                            and (i+1 == len(times) or end <= times[i+1]), f"{k} 收線時間不符或訊號尚未公布。")
                else:
                    known = end.date() if isinstance(end,datetime) else end
                    require(known>=times[i] and (i+1==len(times) or known<times[i+1]),
                            f"{k} 收線時間不符或訊號尚未公布。")
    if s["kind"]=="targets":
        require(set(s["targets"]) <= {r["date"] for r in ref}, "有訊號無法對應行情時間。")
    return ref


def _period(t, frequency):
    d = day(t[:10])
    if frequency=="weekly":
        return d.isocalendar()[:2]
    if frequency=="monthly":
        return t[:7]
    return {"daily":t[:10],"bar":t,"once":0}[frequency]


class _Signals:
    def __init__(self,s):
        self.s = s
        self.prices = {k:deque(maxlen=s.get("lookback",1)+1) for k in s["symbols"]}
        self.side = 0
        self.period = None
        self.last = {}

    def observe(self,rows):
        # Incremental total return index using only effective corporate actions.
        for k,r in rows.items():
            values = self.prices[k]
            value = (values[-1]*r.get("split",1)*(r["close"]+r.get("dividend",0))/self.last[k]
                     if values else r["close"])
            values.append(number(value,"調整後價格",1e-20,1e40))
            self.last[k] = r["close"]

    def signal(self,stamp,previous,rows):
        s = self.s
        if s["kind"]=="targets":
            return s["targets"].get(previous)
        period = _period(stamp,s["frequency"])
        if self.period==period:
            return None
        if s["kind"]=="fixed":
            self.period = period
            return s["weights"]
        eligible = [k for k,r in rows.items() if r.get("eligible",True)]
        n = s["lookback"]
        gross = s["gross_pct"]
        cap = s["max_position_pct"]
        if s["kind"]=="momentum":
            a,b = s["long_k"],s["short_k"]
            if len(next(iter(self.prices.values()))) < n+1:
                return None
            self.period = period
            if len(eligible)<a+b:
                return {}
            scores = {k:self.prices[k][-1]/self.prices[k][0]-1 for k in eligible}
            rank = sorted(eligible,key=lambda k:(-scores[k],k))
            if b and scores[rank[a-1]] <= scores[rank[-b]]:
                return {}
            leg = min(gross/2,a*cap,b*cap) if b else min(gross,a*cap)
            return {**{k:leg/a for k in rank[:a]}, **{k:-leg/b for k in rank[len(rank)-b:]}}
        left,right = s["symbols"]
        if len(self.prices[left])<n:
            return None
        self.period = period
        series = [math.log(a/b) for a,b in zip(self.prices[left],self.prices[right])][-n:]
        std = pstdev(series)
        z = (series[-1]-fmean(series))/std if std>1e-12 else 0
        if len(eligible)<2 or (self.side and -self.side*z <= s["exit_z"]):
            self.side = 0
        elif abs(z) >= s["entry_z"]:
            self.side = -1 if z>0 else 1
        size = self.side*min(gross/2,cap)
        return {left:size,right:-size}


class _Ledger:
    def __init__(self,s):
        self.s = s
        self.cash = self.peak = s["initial_cash"]
        self.qty = {k:0.0 for k in s["symbols"]}
        self.borrow = self.interest = self.dividends = 0.0
        self.fills, self.events, self.nav = [], [], []
        self.halt = None

    def mark(self,rows,field):
        values = [q*rows[k][field] for k,q in self.qty.items()]
        gross = sum(abs(v) for v in values)
        net = sum(values)
        equity = self.cash+net
        drawdown = max(0,100*(1-equity/self.peak))
        return dict(nav=equity,gross=gross,net=net,
                    gross_pct=100*gross/equity if equity>0 else None,
                    net_pct=100*net/equity if equity>0 else None,
                    drawdown_pct=drawdown,
                    maintenance_required=gross*self.s["maintenance_margin_pct"]/100)

    def risk(self,t,m,when):
        if not self.halt and (m["nav"]<=0 or m["nav"] < m["maintenance_required"]-1e-8 or
                              m["drawdown_pct"] >= self.s["max_drawdown_pct"]-1e-10):
            self.halt = "margin_call" if m["nav"]<=0 or m["nav"] < m["maintenance_required"]-1e-8 else "drawdown"
            self.events.append(dict(date=t,reason=self.halt,observed_at=when,**m))

    def carry(self,rows,days):
        if days<=0:
            return
        short = borrow = 0.0
        for k,q in self.qty.items():
            if q<0:
                value = -q*rows[k]["close"]
                short += value
                borrow += value*rows[k].get("borrow_bps",self.s["borrow_bps"])*days/3650000
        # Short collateral is reserved, never reused to offset a financed long.
        funding = max(0,short-self.cash)*self.s["funding_bps"]*days/3650000
        self.cash -= borrow+funding
        self.interest += funding
        self.borrow += borrow

    def actions(self,t,rows):
        for k,r in rows.items():
            if not self.qty[k]:
                continue
            self.qty[k] *= r.get("split",1)
            payment = self.qty[k]*r.get("dividend",0)
            self.dividends += payment
            self.cash += payment
            if payment or r.get("split",1)!=1:
                self.events.append(dict(date=t,symbol=k,reason="corporate_action",
                                        split=r.get("split",1),dividend_cash=payment))

    def trade(self,t,rows,weights,signal,reason):
        opened = self.mark(rows,"open")
        pos = self.qty
        s = self.s
        blocked = [k for k in pos if (not rows[k].get("eligible",True) or
                   (not rows[k].get("borrowable",True) and (weights.get(k,0) if weights is not None else pos[k])<0))
                   and (pos[k] or (weights and weights.get(k)))]
        neutral = (s["market_neutral"] or s["kind"]=="pairs" or s.get("short_k",0)>0)
        if blocked:
            self.events.append(dict(date=t,reason="ineligible_or_recalled",symbols=blocked))
            if neutral:
                weights = {}
                reason = "neutral_unwind"
            elif weights is None:
                reason = "recall"
        if weights is None and not blocked:
            return
        slip = s["slippage_bps"]/1e4
        fee = s["commission_bps"]/1e4
        tolerance = max(1e-9,abs(opened["nav"])*1e-10)
        def orders(equity):
            for k,old in pos.items():
                price = rows[k]["open"]
                target = old if weights is None else weights.get(k,0)*equity/100/price
                if k in blocked:
                    target = 0
                delta = target-old
                # Suppress solver dust without suppressing exits or risk liquidations.
                if delta==0 or (target and abs(delta)*price <= tolerance):
                    continue
                execution = price*(1+math.copysign(slip,delta))
                cost = abs(delta)*execution*fee
                slippage = abs(delta)*price*slip
                yield k,target,delta,execution,cost,slippage
        equity = max(0,opened["nav"])
        if weights and (slip or fee):
            if not any(orders(equity)):
                return
            # The initial margin and weight caps apply to equity after execution costs.
            lo,hi = 0.,equity
            for _ in range(44):
                test = (lo+hi)/2
                cost = sum(f+l for *_,f,l in orders(test))
                if test+cost <= equity:
                    lo = test
                else:
                    hi = test
            equity = lo
        for k,target,delta,execution,cost,slippage in orders(equity):
            self.cash -= delta*execution+cost
            pos[k] = target
            self.fills.append(dict(date=t,symbol=k,signal_date=signal,side="buy" if delta>0 else "sell",
                                   quantity=abs(delta),price=execution,price_field="open",signed_quantity=delta,
                                   position_after=target,commission=cost,slippage_cost=slippage,reason=reason))
        if weights:
            m = self.mark(rows,"open")
            require(m["nav"] >= m["gross"]*s["initial_margin_pct"]/100-1e-6,
                    "扣除交易成本後，開倉保證金不足。")

    def record(self,t,rows):
        m = self.mark(rows,"close")
        self.risk(t,m,"close")
        self.peak = max(self.peak,m["nav"])
        self.nav.append(dict(date=t,cash=self.cash,halted=bool(self.halt),**m))


def run(spec: dict,bars: dict) -> dict:
    """Replay supplied aligned bars. Exact signed targets are keyed by signal-bar timestamps."""
    s = _configure(spec)
    ref = _verify(s,bars)
    ledger = _Ledger(s)
    model = _Signals(s)
    warnings = ["以開盤價加不利滑價成交，可持有碎股，未估市場衝擊、成交量限制或稅項。",
                "成本為明示或預設假設，股息、拆股及借券限制取決於輸入。期末以收盤市值結算淨值，未強制平倉。"]
    if not any(not r.get("eligible",True) for k in s["symbols"] for r in bars[k]):
        warnings.append("固定股票池若由現存公司組成，績效可能受存活者偏差影響。")
    if s["kind"]=="targets":
        warnings.append("自訂權重由外部提供，請另外檢查訊號在當時是否可得。")
    if s.get("short_k",0) or s["kind"]=="pairs" or s["market_neutral"]:
        warnings.append("中性以調倉時的多空名義金額相抵，未對沖市場 Beta，持倉期間權重會漂移。")
    previous_rows = None
    stamp = None
    carried_to = None
    for i,base in enumerate(ref):
        t = base["date"]
        if base.get("available_at",t)[:10] > s.get("end_date","9999-12-31"):
            break
        rows = {k:bars[k][i] for k in s["symbols"]}
        active = not base.get("warmup",False) and t[:10]>=s.get("start_date","0001-01-01")
        if active:
            begin = day(t[:10])
            close = day(base.get("available_at",t)[:10])
            if carried_to:
                ledger.carry(previous_rows,(begin-carried_to).days)
            ledger.actions(t,rows)
            ledger.risk(t,ledger.mark(rows,"open"),"open")
            if ledger.halt:
                ledger.trade(t,rows,{},None,ledger.halt)
            else:
                weights = model.signal(t,stamp,rows)
                ledger.trade(t,rows,weights,stamp if s["kind"]!="fixed" else None,"rebalance")
                ledger.risk(t,ledger.mark(rows,"open"),"post_fill")
                if ledger.halt:
                    ledger.trade(t,rows,{},None,ledger.halt)
            if close>begin:
                ledger.carry(rows,(close-begin).days)
            ledger.record(t,rows)
            carried_to = close
        else:
            require(not ledger.nav, "預熱資料只能位於回測期間之前。")
        if s["kind"] in ("pairs","momentum"):
            model.observe(rows)
        stamp,previous_rows = t,rows
    require(ledger.nav,"沒有回測期間內的有效行情。")
    if not ledger.fills:
        warnings.append("沒有成交。請檢查預熱資料、訊號及可交易範圍。")
    if ledger.halt:
        msg = "維持保證金不足" if ledger.halt=="margin_call" else "觸發最大回撤"
        warnings.append(msg+("，已停止交易並在可用開盤價平倉。" if not any(ledger.qty.values())
                              else "，期末尚待下一次開盤平倉。"))
    protocol = dict(signal="prior completed close or precommitted fixed weights", execution="next open",
                    risk="opening gap then close, close breach exits next open, permanent halt",
                    carry="calendar ACT/365, reserved short collateral, ex-date cash dividend",
                    sizing="fractional shares, post-cost equity, target exposure at rebalance",
                    membership="eligibility known at open",price_marks="close",final_exit=False)
    title = {"fixed":"固定權重","momentum":"截面動能","pairs":"配對交易","targets":"自訂權重"}[s["kind"]]
    return report(s,ledger.nav,ledger.fills,warnings,protocol,f"{title}歷史回測",
                  statistics=dict(borrow_cost=ledger.borrow,funding_cost=ledger.interest,
                                  dividend_cash=ledger.dividends,halt_reason=ledger.halt,
                                  peak_gross_pct=max((p["gross_pct"] or 0 for p in ledger.nav),default=0)),
                  events=ledger.events,positions=ledger.qty)
