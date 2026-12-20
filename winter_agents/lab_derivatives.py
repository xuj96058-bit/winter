"""Historical bid/ask replay of one cash-settled underlying and its dated contracts."""
from __future__ import annotations

import csv
from io import StringIO
import math
import re

from .lab_instruments import (SYMBOL, common, day, digest, extract, normalized, number,
                              parse_common, report, require, scrub, set_once)

BASE = {"date","symbol","contract","expiry","multiplier","bid","ask"}
OPTIONS = {"right","strike","spot"}
DIRECTION = r"做多|多頭|買入|買進|買|long|buy|做空|空頭|賣出|沽出|賣|short|sell"
RIGHT = r"看漲|看跌|認購|認沽|call|put"
FUT = r"期貨|\bfutures?\b"
OPT = r"期權|選擇權|\boptions?\b"


def _side(value):
    require(isinstance(value,str) and re.fullmatch(DIRECTION,value,re.I),"方向須為 long 或 short。")
    return "short" if value.lower() in ("做空","空頭","賣出","沽出","賣","sell","short") else "long"


def _right(value):
    require(isinstance(value,str) and re.fullmatch(r"(?:[cp]|"+RIGHT+")",value,re.I),"請指定 CALL 或 PUT。")
    return "call" if value.lower() in ("c","call","看漲","認購") else "put"


def parse(text: str) -> dict | None:
    t = normalized(text).translate(str.maketrans("转认购执欧结", "轉認購執歐結"))
    opt,fut = re.search(OPT,t,re.I),re.search(FUT,t,re.I)
    if not (opt or fut):
        return None
    require(not (opt and fut), "僅支援分開回測期貨與期權。")
    s = {"kind":"options" if opt else "futures"}
    t = parse_common(t,s)
    t = re.sub(OPT if opt else FUT," ",t,flags=re.I)
    t = extract(t,s,"expiry",r"(?:到期日?|expiry)\s*[:=]?\s*(\d{4}-\d\d-\d\d)",str)
    t = extract(t,s,"roll_days",r"(?:提前|到期前|roll(?: over)?(?: at)?)\s*(\d+)\s*(?:天|日|days?)\s*(?:轉倉|移倉|換月|before expiry)?",int)
    if re.search("不轉倉|不換月|no roll",t,re.I):
        set_once(s,"roll_days",None)
        t = re.sub("不轉倉|不換月|no roll"," ",t,flags=re.I)
    def contract_fee(m):
        set_once(s,"fee_per_contract",float(m[1]))
        if m[2]:
            set_once(s,"currency","HKD" if m[2].lower() in ("hkd","港元","港幣") else "USD")
        return " "
    t = re.sub(r"(?:每[張口](?:佣金|手續費)|fee per contract)\s*[:=]?\s*[$]?(\d+(?:\.\d+)?)"
               r"\s*(美元|美金|USD|港元|港幣|HKD)?",contract_fee,t,flags=re.I)
    t = extract(t,s,"initial_margin_pct",r"(?:初始保證金|initial margin)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*%")
    t = extract(t,s,"maintenance_margin_pct",r"(?:維持保證金|maintenance margin)\s*[:=]?\s*(\d+(?:\.\d+)?)\s*%")
    if re.search("期末平倉|close at end",t,re.I):
        s["liquidate_at_end"] = True
        t = re.sub("期末平倉|close at end"," ",t,flags=re.I)
    t = extract(t,s,"quantity",r"(\d+)\s*(?:張|口|手|contracts?)",int)
    t = extract(t,s,"quantity",r"(?:數量|quantity)\s*[:=]?\s*(\d+)",int)
    t = extract(t,s,"side",rf"({DIRECTION})",_side)
    if opt:
        t = extract(t,s,"right",rf"({RIGHT})",_right)
        t = extract(t,s,"strike",r"(?:行權價|履約價|執行價|strike)\s*[:=]?\s*(\d+(?:\.\d+)?)")
        t = extract(t,s,"min_dte",r"(?:至少|min(?:imum)? dte)\s*(\d+)\s*(?:天|日|days?)?",int)
        require("right" in s,"請指定 CALL 或 PUT。")
        require("strike" not in s or not re.search(r"平值|\batm\b",t,re.I),"請只指定一種行權價選擇。")
        t = re.sub(r"平值|\batm\b", " ", t, flags=re.I)
    t = scrub(t,r"歐式|現金結算|合約|日線|到期持有|持有到期|\b(?:european|cash.settled|daily|chain)\b")
    require(re.fullmatch(SYMBOL,t.upper()),"請只指定一個標的，過濾不支援的條件並附歷史 CSV。")
    s["symbols"] = [t.upper()]
    _configure(s)
    return s


def _fields(keys):
    require(BASE<=keys,"歷史報價缺欄，必須有 date,symbol,contract,expiry,multiplier,bid,ask。")
    if keys in (BASE|OPTIONS,BASE|OPTIONS|{"iv"}):
        return "options"
    require(keys==BASE|{"settle"},"期權另需 right,strike,spot，可選 iv。期貨另需 settle。請移除其他欄位。")
    return "futures"


def _row(raw,kind):
    require(isinstance(raw,dict) and _fields(set(raw))==kind,"請勿混用期貨及期權報價。")
    r = dict(raw)
    require(day(r["date"])<=day(r["expiry"]),"出現過期報價。")
    require(isinstance(r["symbol"],str) and re.fullmatch(SYMBOL,r["symbol"]),"無效報價標的。")
    require(isinstance(r["contract"],str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_.:/-]{0,79}",r["contract"]),
            "無效合約代號。")
    fields = {"bid","ask","multiplier"} | ({"strike","spot","iv"} if kind=="options" else {"settle"})
    if kind=="options":
        r["right"] = _right(r["right"])
        if r.get("iv") in ("",None):
            r.pop("iv",None)
    for k in fields & set(r):
        v = r[k]
        if isinstance(v,str):
            try:
                v = float(v)
            except ValueError:
                raise ValueError(f"{k} 缺失或並非數值。") from None
        lo = 0 if kind=="options" and (k=="bid" or k=="ask" and r["date"]==r["expiry"]) else 1e-10
        r[k] = number(v,k,lo,10 if k=="iv" else 1e10)
    require(r["bid"]<=r["ask"],"買賣報價倒掛。")
    return r


def read_csv(data: bytes) -> dict:
    """Parse an explicit schema only. No paths, URLs, downloads or spreadsheet evaluation."""
    require(isinstance(data,bytes) and 0<len(data)<=64*1024*1024,"CSV 須為 64 MiB 以下檔案。")
    try:
        reader = csv.DictReader(StringIO(data.decode("utf-8-sig"),newline=""),strict=True)
        fields = reader.fieldnames or []
        require(len(fields)==len(set(fields)),"CSV 欄名重複。")
        kind = _fields(set(fields))
        result = {}
        seen = set()
        for i,raw in enumerate(reader,2):
            require(i<=400001,"報價不得多於 400,000 筆。")
            require(None not in raw and all(isinstance(v,str) for v in raw.values()),f"第 {i} 行欄位數不符。")
            try:
                r = _row({k:v.strip() for k,v in raw.items()},kind)
            except ValueError as e:
                raise ValueError(f"第 {i} 行 {e}") from None
            key = (r["symbol"],r["date"],r["contract"])
            require(key not in seen,f"第 {i} 行報價重複。")
            seen.add(key)
            result.setdefault(r["symbol"],[]).append(r)
        require(result,"CSV 沒有行情。")
        return result
    except (UnicodeError,csv.Error):
        raise ValueError("請提供合法 UTF-8 CSV。") from None


def _configure(spec):
    kind = spec.get("kind")
    opt = kind=="options"
    require(opt or kind=="futures","只接受 options 或 futures。")
    extra = {"quantity","side","expiry","fee_per_contract","settlement_fee","roll_days",
             "initial_margin_pct","maintenance_margin_pct","liquidate_at_end","min_dte","contract"}
    if opt:
        extra.update(("right","strike","risk_free_pct","dividend_yield_pct","legs"))
    else:
        extra.update(("initial_margin","maintenance_margin"))
    s = common(dict({"commission_bps":0,"slippage_bps":0},**spec),extra)
    require(len(s["symbols"])==1,"一次只能指定一個標的。")
    require(all(s.get(k,"1d") in ("1d","day","daily") for k in ("interval","timeframe")),
            "衍生品僅支援每日歷史報價。")
    if "expiry" in s:
        day(s["expiry"])
    if "contract" in s:
        require(isinstance(s["contract"],str) and bool(s["contract"]),"請指定有效合約。")
    s.setdefault("liquidate_at_end",False)
    require(isinstance(s["liquidate_at_end"],bool),"liquidate_at_end 必須為布林值。")
    fixed = "expiry" in s or "contract" in s
    s.setdefault("roll_days",None if opt or fixed else 5)
    if s["roll_days"] is not None:
        require(not fixed,"指定單一到期日或合約後不能自動換月。")
        s["roll_days"] = number(s["roll_days"],"roll_days",0,3650,integer=True)
    s["min_dte"] = number(s.get("min_dte",1),"min_dte",1,3650,integer=True)
    for k,default,lo,hi in (("fee_per_contract",0,0,100000),("settlement_fee",0,0,100000),
                            ("initial_margin_pct",100 if opt else 10,0.01,1000),
                            ("maintenance_margin_pct",75 if opt else 8,0.01,1000)):
        s[k] = number(s.get(k,default),k,lo,hi)
    require(s["maintenance_margin_pct"]<=s["initial_margin_pct"],"維持保證金不得高於初始保證金。")
    if not opt and ("initial_margin" in s or "maintenance_margin" in s):
        require("initial_margin_pct" not in spec and "maintenance_margin_pct" not in spec,
                "請只指定一種保證金單位。")
        s["initial_margin"] = number(s.get("initial_margin"),"初始保證金",0.01)
        s["maintenance_margin"] = number(s.get("maintenance_margin"),"維持保證金",0.01,s["initial_margin"])
    if opt:
        for k in ("risk_free_pct","dividend_yield_pct"):
            s[k] = number(s.get(k,0),k,-20,100)
    if "legs" in s:
        require(not set(s)&{"side","right","strike","quantity","contract"},"多腳策略請逐腳指定條件。")
        legs = s["legs"]
        require(isinstance(legs,list) and 1<=len(legs)<=8,"請指定 1 至 8 條期權腿。")
    else:
        legs = [{k:s[k] for k in ("side","quantity","strike","right") if k in s}]
    recipe = []
    for raw in legs:
        require(isinstance(raw,dict) and set(raw) <= {"side","quantity","strike","right"},"期權腿有不支援欄位。")
        leg = dict(side=_side(raw.get("side","long")),quantity=number(raw.get("quantity",1),"張數",1,100000,integer=True))
        if opt:
            leg["right"] = _right(raw.get("right"))
            if "strike" in raw:
                leg["strike"] = number(raw["strike"],"行權價",1e-10,1e10)
        recipe.append(leg)
    if "legs" in s:
        s["legs"] = recipe
    else:
        s.update(recipe[0])
    return s,recipe


def _chain(s,bars):
    symbol = s["symbols"][0]
    require(isinstance(bars,dict) and isinstance(bars.get(symbol),list) and 1<=len(bars[symbol])<=400000,
            f"找不到 {symbol} 的歷史合約報價。")
    terms,spots,chain = {},{},{}
    for raw in bars[symbol]:
        row = _row(raw,s["kind"])
        t,key = row["date"],row["contract"]
        require(row["symbol"]==symbol,"報價標的與所選資產不符。")
        signature = (row["expiry"],row["multiplier"],row.get("right"),row.get("strike"))
        require(terms.setdefault(key,signature)==signature,f"{key} 的合約條件在回測期間變動。")
        require(spots.setdefault(t,row.get("spot"))==row.get("spot"),f"{t} 的期權鏈缺乏統一標的價格。")
        if s.get("start_date","0001-01-01")<=t<=s.get("end_date","9999-12-31"):
            snapshot = chain.setdefault(t,{})
            require(key not in snapshot,f"{t} 的 {key} 報價重複。")
            snapshot[key] = row
    require(chain, "指定期間沒有歷史合約報價。")
    return chain


def _select(s,recipe,t,quotes,after=""):
    groups = {}
    minimum = max((s["roll_days"] or 0)+1,s["min_dte"])
    for r in quotes.values():
        expiry = r["expiry"]
        if (expiry>after and (day(expiry)-day(t)).days>=minimum and s.get("expiry",expiry)==expiry
                and s.get("contract",r["contract"])==r["contract"]):
            groups.setdefault(expiry,[]).append(r)
    for expiry in sorted(groups):
        chosen = {}
        for leg in recipe:
            ready = [r for r in groups[expiry] if r.get("right")==leg.get("right")
                     and ("strike" not in leg or leg["strike"]==r.get("strike"))]
            if not ready:
                break
            if s["kind"]=="options":
                ready.sort(key=lambda r:(abs(r["strike"]-r["spot"]),r["strike"],r["contract"]))
            else:
                require(len(ready)==1,"同到期日有多個期貨合約，請指定 contract。")
            key = ready[0]["contract"]
            require(key not in chosen,"多腳策略不可重複使用同一合約。")
            chosen[key] = leg["quantity"]*(1 if leg["side"]=="long" else -1)
        else:
            return chosen
    raise ValueError(f"{t} 無符合條件的完整到期月份及報價，請補齊歷史鏈或調整條件。")


def _mid(r):
    return (r["bid"]+r["ask"])/2


def _greeks(row,s):
    """European diagnostics, UNIT sensitivities. Quotes, never model prices, drive P&L."""
    years = (day(row["expiry"])-day(row["date"])).days/365
    require(years>0,"到期日不計算 Greeks。")
    spot,k = row["spot"],row["strike"]
    rf,q = s["risk_free_pct"]/100,s["dividend_yield_pct"]/100
    sd,kd = math.exp(-q*years),math.exp(-rf*years)
    side = 1 if row["right"]=="call" else -1
    root = math.sqrt(years)
    def cdf(z):
        return .5*math.erfc(-z/math.sqrt(2))
    def d(sign,sigma):
        return (math.log(spot/k)+(rf-q+sign*sigma*sigma/2)*years)/(sigma*root)
    def model(sigma):
        return side*(spot*sd*cdf(side*d(1,sigma))-k*kd*cdf(side*d(-1,sigma)))
    sigma = row.get("iv")
    if sigma is None:
        lo,hi = 1e-6,10.
        target = _mid(row)
        if not model(lo)<target<model(hi):
            return None
        for _ in range(52):
            sigma = (lo+hi)/2
            if model(sigma)<target:
                lo = sigma
            else:
                hi = sigma
    d1,d2 = d(1,sigma),d(-1,sigma)
    density = math.exp(-d1*d1/2)/math.sqrt(2*math.pi)
    delta = side*sd*cdf(side*d1)
    rho = side*k*years*kd*cdf(side*d2)
    theta = -sd*spot*density*sigma/(2*root)-rf*rho/years+q*spot*delta
    return dict(iv=sigma,iv_source="quoted" if "iv" in row else "implied_mid",delta=delta,
                gamma=sd*density/(spot*sigma*root),theta_per_day=theta/365,
                vega_per_pct=sd*spot*density*root/100,rho_per_pct=rho/100)


class _Account:
    def __init__(self,s):
        self.s = s
        self.options = s["kind"]=="options"
        self.cash = self.peak = s["initial_cash"]
        self.pos,self.basis = {},{}
        self.nav,self.fills,self.events,self.sensitivities = [],[],[],[]
        self.variation = self.spread = 0.
        self.halt = None
        self.no_iv = False
        self.rolls = 0

    def _variation(self,key,price,r):
        value = self.pos[key]*r["multiplier"]*(price-self.basis[key])
        self.basis[key] = price
        self.variation += value
        self.cash += value
        return value

    def execute(self,r,quantity,reason,settle=False):
        s = self.s
        key = r["contract"]
        units = quantity*r["multiplier"]
        if settle:
            if self.options:
                price = max(0,(r["spot"]-r["strike"])*(1 if r["right"]=="call" else -1))
                reason = ("exercise" if quantity<0 else "assignment") if price else "expired_otm"
            else:
                price = r["settle"]
            fee = abs(quantity)*s["settlement_fee"]
            slippage = spread = 0.
            field = "intrinsic" if self.options else "settle"
        else:
            field = "ask" if quantity>0 else "bid"
            require(r[field]>0,f"{r['date']} {key} 缺少可成交的 {field}。")
            price = r[field]*(1+math.copysign(s["slippage_bps"]/1e4,quantity))
            slippage = abs(units)*abs(price-r[field])
            spread = abs(units)*abs(r[field]-_mid(r))
            fee = abs(quantity)*s["fee_per_contract"]+abs(units)*price*s["commission_bps"]/1e4
        delta = 0.
        if self.options:
            delta = -units*price
            self.cash += delta
        elif key in self.pos:
            delta = self._variation(key,price,r)
        else:
            self.basis[key] = price
        self.cash -= fee
        self.spread += spread
        if key in self.pos:
            require(self.pos.pop(key)==-quantity,"合約平倉數量不一致。")
            self.basis.pop(key,None)
        else:
            self.pos[key] = quantity
        self.fills.append(dict(date=r["date"],symbol=r["symbol"],contract=key,expiry=r["expiry"],
                               multiplier=r["multiplier"],side="buy" if quantity>0 else "sell",quantity=abs(quantity),
                               signed_quantity=quantity,reason=reason,price_field=field,price=price,commission=fee,
                               slippage_cost=slippage,spread_cost=spread,cash_change=delta-fee,
                               position_after=self.pos.get(key,0)))

    def close(self,quotes,reason,settle=False):
        for key,quantity in list(self.pos.items()):
            self.execute(quotes[key],-quantity,reason,settle)

    def open(self,quotes,positions,reason):
        for key,quantity in positions.items():
            self.execute(quotes[key],quantity,reason)
        m = self.mark(quotes)
        require(self.cash>=0 and m["nav"]>=m["initial_required"] and self.cash>=m["initial_required"],
                "現金或初始保證金不足，請調整資本或合約數量。")

    def mark(self,quotes):
        s = self.s
        equity = self.cash
        initial = maintenance = gross = net = 0.
        for key,qty in self.pos.items():
            r = quotes[key]
            price = r["spot"] if self.options else r["settle"]
            units = qty*r["multiplier"]
            notional = abs(units*price)
            gross += notional
            net += units*price*(1 if r.get("right")!="put" else -1)
            equity += units*(_mid(r) if self.options else price-self.basis[key])
            if self.options and qty>0:
                continue
            if "initial_margin" in s:
                initial += abs(qty)*s["initial_margin"]
                maintenance += abs(qty)*s["maintenance_margin"]
            else:
                initial += notional*s["initial_margin_pct"]/100
                maintenance += notional*s["maintenance_margin_pct"]/100
        return dict(nav=equity,gross=gross,net=net,initial_required=initial,maintenance_required=maintenance,
                    gross_pct=100*gross/equity if equity>0 else None,
                    drawdown_pct=max(0,100*(1-equity/self.peak)))

    def risk(self,t,quotes):
        m = self.mark(quotes)
        if self.halt:
            return
        if m["nav"]<=0 or m["nav"]<m["maintenance_required"]:
            self.halt = "margin_call"
        elif m["drawdown_pct"]>=self.s["max_drawdown_pct"]-1e-10:
            self.halt = "drawdown"
        if self.halt:
            self.events.append(dict(date=t,reason=self.halt,**m))
            self.close(quotes,self.halt)

    def record(self,t,quotes):
        greeks = {}
        if self.options:
            for key,qty in self.pos.items():
                r = quotes[key]
                g = _greeks(r,self.s)
                self.sensitivities.append(dict(date=t,contract=key,quantity=qty,multiplier=r["multiplier"],unit=g))
                if g is None:
                    self.no_iv = True
                    greeks = None
                elif greeks is not None:
                    for k,value in g.items():
                        if k not in ("iv","iv_source"):
                            greeks[k] = greeks.get(k,0.)+qty*r["multiplier"]*value
        else:
            for key in self.pos:
                variation = self._variation(key,quotes[key]["settle"],quotes[key])
                self.events.append(dict(date=t,reason="variation_margin",contract=key,
                                        cash_change=variation,settle=quotes[key]["settle"]))
        m = self.mark(quotes)
        self.peak = max(self.peak,m["nav"])
        self.nav.append(dict(date=t,cash=self.cash,halted=bool(self.halt),positions=dict(self.pos),
                             greeks=greeks if self.options else None,**m))


def run(spec: dict,bars: dict) -> dict:
    """One precommitted chain rule, a single currency and daily simultaneous quote snapshots."""
    s,recipe = _configure(spec)
    chain = _chain(s,bars)
    dates = sorted(chain)
    account = _Account(s)
    roll = s["roll_days"]
    warnings = ["按每日同步報價快照模擬，買入付 ask、賣出收 bid。僅核對已提供交易日，請檢查完整交易日曆及時間一致性。",
                "保證金、費用與流動性採指定或預設假設，未計現金利息、稅項、市場衝擊或跨腿保證金抵銷。"]
    if s["symbols"][0] in ("SYNOPT","SYNFUT"):
        warnings.insert(0,"**合成示範資料，僅用於驗證計算。**")
    if account.options:
        warnings.append("僅適用歐式現金結算。到期 spot 必須為官方結算值，按內在價值行權或指派。Greeks 僅供敏感度分析。")
    else:
        warnings.append("適用正報價現金結算期貨。按 settle 逐日盯市，換月分別計算舊約與新約成交，不連接不同到期價差。")
    for i,t in enumerate(dates):
        quotes = chain[t]
        if i==0:
            account.open(quotes,_select(s,recipe,t,quotes),"open")
        elif account.pos:
            missing = set(account.pos)-set(quotes)
            require(not missing,f"{t} 缺少持倉合約 {', '.join(sorted(missing))}，禁止補值或跳過到期。")
            expiry = quotes[next(iter(account.pos))]["expiry"]
            dte = (day(expiry)-day(t)).days
            if dte==0:
                account.close(quotes,"settlement",True)
            account.risk(t,quotes)
            if (not account.halt and roll is not None and dte<=roll and
                    not (i==len(dates)-1 and s["liquidate_at_end"])):
                next_pos = _select(s,recipe,t,quotes,expiry)
                account.close(quotes,"roll_exit")
                account.risk(t,quotes)
                if not account.halt:
                    account.open(quotes,next_pos,"roll_entry")
                    account.rolls += 1
        account.risk(t,quotes)
        if i==len(dates)-1 and s["liquidate_at_end"]:
            account.close(quotes,"final_exit")
        account.record(t,quotes)
    if account.pos:
        warnings.append("期末仍有持倉，期權以中間價、期貨以結算價估值，未扣未來平倉成本。")
    if account.halt:
        warnings.append("觸發保證金或回撤限制，已平倉並停止後續交易。")
    if account.no_iv:
        warnings.append("部分期權沒有 IV 且無法從中間價反推，該日組合 Greeks 留空。")
    protocol = dict(rule="nearest eligible expiry, ATM or exact strike, same snapshot bid/ask",
                    exercise="European cash only",margin="per-leg conservative gross, no offsets",
                    iv="decimal or implied from midpoint",model="Black-Scholes-Merton ACT/365",
                    variation="daily settle, close against previous settlement",
                    valuation="daily simultaneous mark, no intraday path",
                    csv_digest=digest(chain))
    title = "歷史期權鏈回測" if account.options else "歷史期貨換月回測"
    return report(s,account.nav,account.fills,warnings,protocol,title,
                  statistics=dict(variation_margin=account.variation,spread_cost=account.spread,
                                  roll_count=account.rolls,halt_reason=account.halt),
                  events=account.events,greeks=account.sensitivities,positions=account.pos)
