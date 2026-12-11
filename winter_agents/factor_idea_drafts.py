"""Local Chinese research drafts. Stock proposals may fetch public quotes; approval stays offline."""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
from decimal import Decimal
from functools import lru_cache
from hashlib import sha256
import json
import re
import sqlite3
import unicodedata

from . import a1, sector_history_archive as daily, strategy_comparison as sc, vibe_factors

VERSION = "winter-factor-idea-v1"
ID_PATTERN = r"FD-[0-9a-f]{64}"
DAY_WINDOW = ("2026-10-19","2026-11-13","日內共同分時行情 / Intraday common window")
FEES = {"base":{"commission_bps":5.0,"slippage_bps":5.0},"double":{"commission_bps":10.0,"slippage_bps":10.0}}
# Concepts map to installed, verifiable formulas; the entire catalog is searchable by ID.
CONCEPTS = (
 ("qlib158_std20","weakest","20 日收市價相對波動","優先選收市價相對波動較低的板塊。",r"(?:20\s*[日天]\s*)?(?:低波动(?:率)?|低波幅|低波|稳健|低风险|防守型?|低波动性)|low[ -]?vol(?:atility)?"),
 ("qlib158_std20","strongest","20 日收市價相對波動","優先選收市價相對波動較高的板塊。",r"(?:20\s*[日天]\s*)?(?:高波动(?:率)?|高波幅)|high[ -]?vol(?:atility)?"),
 ("qlib158_roc20","weakest","20 日價格動能","20 日前收市價除以訊號日收市價；比率愈低，升幅愈大。",r"(?:20\s*[日天]\s*)?(?:动能|动量|趋势跟随|强势板块|强势|追强)|momentum"),
 ("academic_high52w","strongest","接近 52 週高位","比較收市價與過去 252 個交易日的最高收市價。",r"(?:接近|靠近)?(?:52|五十二)\s*周(?:高位|高点|新高)|52[ -]?week[ -]?high"),
 ("academic_strev","strongest","21 日短期反轉","優先選最近 21 個交易日表現較弱的板塊。",r"(?:21\s*[日天]\s*)?(?:短期反转|均值回归|反转|反弹)|reversal|mean[ -]?reversion"),
 ("alpha101_101","strongest","前一交易日 K 線強度","用前一交易日收市與開市之差相對高低價差衡量買盤強度。",r"(?:前一日|前一交易日|昨日|昨天)?(?:k\s*线强度|阳线强度|收盘强度|收市强度|日内强度|蜡烛强度)|candle strength"),
 ("qlib158_vma20","weakest","20 日相對成交量","20 日平均成交量除以訊號日成交量，比率愈低代表相對放量。",r"(?:前一交易日|前一日|上一交易日|昨日|昨天)?(?:20\s*[天日])?\s*(?:相对放量|相对成交量|放量|量能扩大|成交量放大|量能)|relative volume"),
)
# Explicit supported lookbacks bind to their own installed modules.
CONCEPTS=tuple(
    (f"qlib158_{family}{n}",direction,f"{n} 日{label}",reason.format(n=n),
     r"(?<![0-9])"+str(n)+r"\s*(?:个)?(?:交易)?[日天]\s*"+pattern)
    for n in (5,10,30,60)
    for family,direction,label,reason,pattern in (
        ("roc","weakest","價格動能","用 {n} 日前收市價除以訊號日收市價，比率愈低升幅愈高。",r"(?:价格)?(?:动能|动量)"),
        ("std","weakest","收市價相對波動","優先選 {n} 日收市價相對波動較低的板塊。",r"(?:低波动(?:率)?|低波幅)"),
    ))+CONCEPTS
_CAT_ID = r"(?<![a-z0-9_])(?:alpha101|gtja191|qlib158|academic|fund|fundamental|user)_[a-z0-9_]+"
_NUM = r"(?:\d+(?:\.\d+)?|[零〇一二两三四五六七八九十百]+)"
def _number(t):
    if re.fullmatch(r"\d+(?:\.\d+)?",t): return Decimal(t)
    chars="零一二三四五六七八九"
    t=t.replace("两","二").replace("〇","零")
    if t=="一百" or t=="百": return Decimal(100)
    if "百" in t: raise ValueError("數字不在支援範圍。")
    if "十" in t:
        left,right=t.split("十",1)
        return Decimal((chars.index(left) if left else 1)*10+(chars.index(right) if right else 0))
    return Decimal("".join(str(chars.index(c)) for c in t))

@lru_cache(maxsize=1)
def _converter():
    from opencc import OpenCC
    return OpenCC("t2s")

def _raw(obj):
    return json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False).encode()

def _hash(obj):
    return sha256(_raw(obj)).hexdigest()

def _source_contract(day):
    out={"daily":daily.MANIFEST_SHA256}
    if day:
        try:
            from . import blend_intraday_data as intraday
            value=intraday.MANIFEST_SHA256
        except (ImportError, AttributeError):
            value=None
        out["intraday"]=value
    return out

ENTRY_CLOCKS={"session_open":"09:30","open_plus_5m":"09:35","open_plus_30m":"10:00"}

def _terms(idea, *, market=None, roster=None, archived=False):
    text=_converter().convert(unicodedata.normalize("NFKC",idea)).casefold()
    stock=market is not None
    universe=market["symbols"] if stock else list(sc.SYMBOLS)
    qs=[]; notes=[]
    def q(x):
        if x not in qs: qs.append(x)
    text=re.sub(r"(?:暂时|先|请)?(?:不要|不需(?:要)?|不用|别)(?:启动|开启|进行|开始|做)?(?:模拟交易|实盘交易|实盘|下单)", " ",text)
    text=re.sub(r"(?:不|毋须|无需)(?:启用|启动)(?:模拟交易|实盘交易|实盘|下单)", " ",text)
    text=re.sub(r"百分之("+_NUM+r")",lambda m:str(_number(m[1]))+"%",text)
    text=re.sub(r"("+_NUM+r")\s*成",lambda m:str(_number(m[1])*10)+"%",text)
    text=re.sub(r"百分比","%",text)
    entry="open_plus_30m" if stock else "open_plus_5m"; exit_="close_minus_5m"
    if stock:
        if roster:
            text=re.sub(r"(?:(?:从|在|用)\s*)?qqq\s*(?:的\s*)?(?:成分股|成份股|持股|持仓股)(?:中|里)?"," ",text)
        if (re.search(r"(?:行业|板块)\s*etf|(?:全市场|美股市场)|隔夜持仓",text) or
                ("etf" in text and any(r.get("type")=="EQUITY" for r in market["files"].values()))):
            q("選擇的股票池或交易模式與描述不符，請核對名單及日內平倉規則。")
        text=re.sub(r"(?:(?:从|在)?(?:我指定的|自订|自定义)?(?:美股)?股票池(?:中|里)?|个股)"," ",text)
    text=re.sub(r"(?:不(?:要|准|会)?(?:做空|沽空|加杠杆|使用杠杆|用杠杆|融资)|只做多|只(?:用|使用)(?:前一交易日|前一日|昨日|昨天)(?:已知|已收市|已收盘)?(?:资料|数据|行情))"," ",text)
    text=re.sub(r"高(?:动能|动量)",lambda m:m[0][1:],text)
    day_pat=r"(?:day\s*[- ]?\s*trad(?:e|es|ing)|日内(?:交易|策略)?|即日(?:交易|买卖)?|当日买卖|当冲|不(?:要)?(?:留仓)?过夜|不(?:要)?隔夜|日间交易|即日鲜)"
    day=stock or bool(re.search(day_pat,text) or re.search(r"(?:每天|每日|当日|当天)\s*(?:收市|收盘)前\s*(?:清仓|平仓|卖出)", text))
    if re.search(r"(?:不做|不要|禁止|非)\s*"+day_pat,text):
        q("請確認是日內平倉還是跨日輪動；草稿不可同時採用兩種模式。")
    frequencies=[]
    # N-day/week/month cadences are not the daily/weekly/monthly rebalance engine.
    for span in re.finditer(r"每\s*(?:隔\s*)?("+_NUM+r")\s*(?:个\s*)?(?:交易)?(?:日|天|周|星期|礼拜|月)",text):
        if _number(span[1])!=1:q("暫不支援每隔多個交易日、週或月調倉。請選每日、每週或每月。")
    if re.search(r"(?:每隔|隔日|隔天|隔周|隔月|双周|双星期|双月|两周一次|两日一次|两天一次|两月一次|biweekly|fortnightly)",text):
        q("這個間隔可能與每日、每週或每月不同，請明確指定目前支援的單一調倉頻率。")
    for freq,pat in (("daily",r"每(?:一|1)?(?:个)?(?:交易)?[日天]|逐日|daily"),("weekly",r"(?:每|按)(?:一|1)?(?:个)?(?:周|星期)|每礼拜|weekly"),("monthly",r"(?:每|按)(?:一|1)?(?:个)?月|monthly")):
        if re.search(pat,text): frequencies.append(freq);text=re.sub(pat," ",text)
    if len(frequencies)>1 and not (day and frequencies==["daily"]):
        q("找到多個調倉頻率。請指定每日、每週或每月其中一種。")
    freq=frequencies[0] if frequencies else ("daily" if day else "weekly")
    if day and freq!="daily": q("目前日內策略每天選股及平倉。請刪除週／月調倉條件，或改用跨日輪動。")
    text=re.sub(day_pat," ",text)
    if not frequencies: notes.append("日內草稿預設每日重新排名。" if day else "未指定調倉頻率，暫擬為每週。")
    count=[]
    # Individual factor directions may legitimately be ascending. Portfolio selection
    # always takes the highest composite scores. Do not reinterpret "bottom K" as top K.
    if re.search(r"(?:倒数|垫底|末尾|最末|bottom\s*[- ]?|(?:最低|最弱)(?:分)?(?:的)?\s*)(?:(?:前|首)\s*)?"+_NUM,text) or re.search(r"(?:选(?:择|取|出)?|买(?:入)?|持有)\s*(?:(?:综合|组合|加权)?(?:得分|分数|总分|排名))?\s*(?:最低|最弱|倒数)",text):
        q("目前只可選綜合分數最高的組合。若要偏好低分因子，請寫明該因子的排名方向，並選綜合分數最高的幾隻。")
    def setn(m):
        n=_number(m.group("n"))
        if n!=int(n) or not 1<=n<=len(universe):
            q(f"每次選取數量須是 1 至 {len(universe)} 的整數。" if stock else "每次選取數量須是 1 至 11 隻 ETF 的整數。")
        count.append(int(n));return " "
    text=re.sub(r"(?:top\s*[- ]?|(?:选(?:取|择|出)?|买(?:入)?|持有|持仓|取|保留|配置)\s*(?:(?:最高|最强|排(?:名)?|前|首|头|最前)\s*)*)\s*(?P<n>"+_NUM+r")\s*(?:只|个|支|档|名|隻)?(?:\s*etfs?)?",setn,text)
    text=re.sub(r"(?:排(?:名)?)?(?:前|首|头)\s*(?P<n>"+_NUM+r")(?![\d零〇一二两三四五六七八九十百]|\s*(?:分钟|秒|天|日|周|月|交易日))\s*(?:只|个|支|档|名|隻)?(?:\s*etfs?)?",setn,text)
    if len(set(count))>1:q("選取數量有衝突。請只保留一個數量。")
    n=count[0] if count else min(3,len(universe))
    if not count: notes.append(f"未指定持倉數量，暫擬每天選 {n} 隻，各佔相同比重。" if stock else "未指定持倉數量，暫擬為三隻 ETF，各佔相同比重。")
    timings={"entry":set(),"exit":set()}
    def timing(side,kind):
        timings[side].add(kind);return " "
    if day and re.search(r"(?:收市|收盘)前\s*(?:清仓|平仓|卖出|离场)",text):
        text=re.sub(r"(?:收市|收盘)前\s*(?:清仓|平仓|卖出|离场)"," ",text)
        notes.append("你指定收市前離場，草稿暫定為交易所收市前五分鐘。")
    for side,verb,exact,offset in (("entry",r"(?:买入|买|进场|入场|开仓|建仓|入市)","session_open","open_plus_5m"),
                              ("exit",r"(?:卖出|卖|出场|离场|平仓|清仓|出市)","session_close","close_minus_5m")):
        boundary=r"(?:开市|开盘)" if side=="entry" else r"(?:收市|收盘|闭市)"
        near=boundary+(r"(?:后|之后)\s*(?:五|5)\s*分钟" if side=="entry" else r"(?:前|之前)\s*(?:五|5)\s*分钟")
        for kind,pat in ((offset,near),(exact,boundary)):
            text=re.sub(r"(?:"+pat+r"(?:时|价|的时候)?\s*"+verb+r"|"+verb+r"\s*(?:于|在)?\s*"+pat+r"(?:时|价)?)",lambda m:timing(side,kind),text)
        clocks=(("09:30|9:30",exact),("09:35|9:35",offset)) if side=="entry" else (("16:00",exact),("15:55",offset))
        if stock and side=="entry":
            clocks+=(("10:00|(?:开市|开盘)后\\s*(?:三十|30)\\s*分钟","open_plus_30m"),)
        for clock,kind in clocks:
            p=r"(?<!\d)(?:"+clock+r")(?!\d)"
            text=re.sub(r"(?:"+p+r"\s*"+verb+r"|"+verb+r"\s*(?:于|在)?\s*"+p+r")",lambda m:timing(side,kind),text)
    if any(len(v)>1 for v in timings.values()):q("同一邊有多個進場或出場時間。請每邊保留一個。")
    if any(timings.values()) and not day:
        q("如要在同一天按指定時點買賣，請明確寫上「日內交易」；跨日輪動只在預定調倉日開市換倉。")
    entry=next(iter(sorted(timings["entry"])),entry) if day else "session_open"
    exit_=next(iter(sorted(timings["exit"])),exit_) if day else "next_rebalance"
    if day:
        if not timings["entry"]: notes.append(f"預設於紐約時間 {ENTRY_CLOCKS[entry]} 那根 5 分鐘線的開市價入場。")
        if not timings["exit"]: notes.append("預設於交易所收市前五分鐘那根線的開市價清倉；半日市隨當日收市時間提前。")
        notes.append("訊號只用前一個已收市交易日的日線。成交價採用封存的分時行情，不保證取得開／收市競價價格。")
    metas={m["id"]:m for m in (vibe_factors.catalog() if archived else vibe_factors.active_catalog())}
    hits=[]
    for m in re.finditer(_CAT_ID,text): hits.append((m.start(),m.end(),m.group(),None))
    for code,d,name,reason,pattern in CONCEPTS:
        for m in re.finditer(pattern,text):
            if not any(m.start()<end and m.end()>start for start,end,_,_ in hits):
                hits.append((m.start(),m.end(),code,d))
    hits.sort()
    chosen={};weights={};directions={}
    original=text
    out="";pos=0
    for start,end,code,d in hits:
        out+=original[pos:start]+" @"+code+"@ ";pos=end
        if code in chosen and d and chosen[code] and d!=chosen[code]:q(f"{code} 同時指定了相反方向，請保留一個。")
        if code not in chosen:chosen[code]=d
        elif d:chosen[code]=d
    text=out+original[pos:]
    suggested_pair=False
    if (len(chosen)==1 and hits and not re.search(_CAT_ID,original) and "%" not in original and
            re.search(r"因子组合|组合因子|帮我搭配|自动搭配|搭配(?:其他)?因子|偏好",original) and
            not re.search(r"只(?:用|要|使用)|仅(?:用|要)|单(?:一)?因子|唯一",original)):
        only=next(iter(chosen));other="qlib158_roc20" if only=="qlib158_std20" else "qlib158_std20"
        chosen[other]="weakest";suggested_pair=True
        notes.append("保留你指定的主題，另加一個互補的本機因子供你確認；建議權重未經參數調優。")
    if not chosen:
        chosen=({"alpha101_101":"strongest","qlib158_roc20":"weakest","qlib158_std20":"weakest"} if day else
                {"qlib158_roc20":"weakest","qlib158_std20":"weakest"})
        notes.append("未指定因子，由 Winter 提出起始組合。權重沒有以回測結果調優。")
    if len(chosen)>5:q("每份草稿最多組合五個因子。")
    ref=r"@([a-z0-9_]+)@"
    def capture_direction(m):
        i,word=m.groups();new="strongest" if word in ("由高至低","从高到低","降序","高分优先","强者优先") else "weakest"
        if i in directions and directions[i]!=new:q(f"{i} 同時指定了兩種原始因子排名方向。")
        directions[i]=new
        return "@"+i+"@ "
    text=re.sub(ref+r"\s*(?:分数|排序|排名)?\s*(由高至低|由低至高|从高到低|从低到高|降序|升序|高分优先|低分优先|强者优先|弱者优先)",capture_direction,text)
    def save_w(key,value):
        v=_number(value)
        if not 0<v<=100 or v.as_tuple().exponent < -2:q("因子權重須大於零，最多兩位小數。")
        if key in weights:q("同一個因子被指定了多次權重，請各填一次。")
        weights[key]=v
    pct=r"("+_NUM+r")\s*%"
    bridge=r"\s*(?:占(?:比)?|比重|权重|用|配|配置|为|给|给到|设为|用作|的|是|:|=|\s)*\s*"
    pats=[(ref+bridge+pct,False),(pct+bridge+ref,True)]
    prefix=re.search(pct+bridge+ref,text)
    if prefix and not re.search(ref,text[:prefix.start()]): pats.reverse()
    for pat,reverse in pats:
        def alloc(m):
            key,val=(m[2],m[1]) if reverse else (m[1],m[2]);save_w(key,val);return " "
        text=re.sub(pat,alloc,text)
    half=r"(?:两个|两项|两个因子|这两个因子|两项因子)?\s*(?:各占一半|各(?:占)?\s*50\s*%|一半一半)"
    if re.search(half,text) and len(chosen)!=2:q("「各佔一半」需要恰好兩個因子。")
    equal_pat=half+r"|因子等权|因子(?:各|等)权重|权重(?:平均|均分)|平均(?:分配|加权)|各占相同|等权组合|等权重"
    equal=bool(re.search(equal_pat,text))
    if equal and weights:q("同時指定了因子等權和個別權重，請選擇其中一種。")
    text=re.sub(equal_pat," ",text)
    # If total weights are partially specified, leave the proposal unconfirmable rather than guessing the split.
    if weights and (set(weights)!=set(chosen) or sum(weights.values())!=100):
        q("請為每個因子各填一個百分比，合計 100%。")
    if not weights:
        if suggested_pair and not equal:
            vals=[60,40]
        elif not hits and not equal:
            vals=([40,35,25] if day else [60,40])
        else:
            vals=[Decimal(100)/len(chosen)]*len(chosen)
            if len(chosen)>1:notes.append("這些因子按相同權重合成，每項佔總分的 1/"+str(len(chosen))+"。")
        weights.update(zip(chosen,map(Decimal,vals)))
    factors=[]
    for code,pref in chosen.items():
        meta=metas.get(code)
        if meta is None:
            q(f"本機因子庫沒有 {code}，請改用已安裝的代碼。");continue
        missing=vibe_factors.missing_inputs(meta)
        if missing:q(f"{code} 缺少資料欄位 {', '.join(missing)}，無法按這項條件回測。")
        cm=next((c for c in CONCEPTS if c[0]==code and (not pref or c[1]==pref)),None)
        direction=directions.get(code) or pref or (cm[1] if cm else "strongest")
        if direction in ("strongest","weakest") and code in directions:
            reason="按你指定的原始因子分數方向排列。"
        else:reason=cm[3] if cm else "使用你指定的已安裝因子；預設優先選因子分數較高的 ETF。"
        if stock:reason=reason.replace("板塊","標的").replace(" ETF","標的")
        factors.append(dict(id=code,factor_id=code,name=cm[2] if cm else (meta.get("name_zh") or meta.get("nickname") or code),
            direction=direction,weight_pct=float(weights.get(code,0)),reason=reason,source_sha256=meta["source_sha256"],
            fields=sorted(vibe_factors.required_fields(meta)),warmup=meta["min_warmup_bars"]))
    if any("volume" in f["fields"] for f in factors):
        if day:notes.append("成交量只取前一交易日及較早的日線。確認前會核對全段訊號的預熱期都在已核實的最後一次拆股之後。")
        else:q("六段長期行情跨越拆股，目前未獨立驗證拆股前後的成交量口徑。請改用價格因子，或選用目前的日內樣本。")
    text=re.sub(ref," ",text)
    # Strict residue check catches symbols, stops, VWAP, special auctions, minute triggers, dates,
    # arbitrary market filters and freeform clauses. Never silently omit them from a runnable draft.
    text=re.sub(r"(?:11|十一)\s*(?:只|支|个)?\s*(?:美国|美股)?\s*(?:行业|板块)?\s*etfs?"," ",text)
    noise=r"美股|美国|板块|行业|etfs?|winter|请先|请|麻烦|我提出|我想要|我想|我要|帮我|让我|我|自动|提供|提出|建议|挑选|选择|组合|因子库|因子|构建|打造|生成|建立|设计|一个|一套|策略|想法|草稿|规则|回测|重新|调仓|换仓|轮动|持仓|股票|研究|可以|希望|运行|测试|看看|比较|按|根据|采用|对应|做|基于|使用|以及|并且|同时|然后|并|加上|搭配|配合|结合|混合|与|以|用|和|及|跟|的|来|把|先|再|给|等权持有|等权配置|等权|\band\b|\bthe\b|\bstrategy\b|\bfactor[s]?\b"
    text=re.sub(r"偏好|为主|于|只要|优先考虑|在纽(?:约)?时间|美国东部时间|美东时间","",text)
    # Only the declared sector ETF universe is available. A request for
    # individual equities may not be reinterpreted as the 11 ETFs.
    if not stock and re.search(r"股票|个股|美股全市场|全市场|美股市场",text):
        q("這個回測只支援已封存的 11 隻美國板塊 ETF。個股或其他股票池需要另外的行情及規則。")
    residue=re.sub(noise,"",re.sub(r"多因子|multi[- ]factor|为(?=板块\s*etf)", "", text, flags=re.I))
    residue=re.sub(r"[\s,.，。、;&+()（）:：!?！？、/「」“”'\-]+","",residue)
    if residue:q("有條件尚未能轉成可執行規則，請刪除或改寫：" + residue[:100])
    if day and freq!="daily":freq="daily"
    periods=[DAY_WINDOW] if day else sc.PERIODS
    sources=_source_contract(day)
    if stock:
        periods=[(market["start"],market["end"],"日內股票池 / Intraday stock pool")]
        sources={"market":market["id"]}
        if roster:sources["holdings"]=roster["sha256"]
        if n==len(universe):notes.append("每天選入全部代碼，因子排名不影響持倉，三組比較不能衡量選股能力。")
        blocked=market['blocked_entries'][ENTRY_CLOCKS[entry]]
        if blocked:
            possible="、".join(t for t,rows in market["blocked_entries"].items() if not rows)
            q(f"{ENTRY_CLOCKS[entry]} 有 {len(blocked)} 筆缺價或零成交量，無法比較。請明確指定可用的入場時間 {possible}。")
        if not timings["entry"] and market["blocked_entries"]["09:35"]:
            notes.append(f"09:35 有 {len(market['blocked_entries']['09:35'])} 筆缺價或零成交量。請核對建議的入場時間。")
        for f in factors:
            if f["warmup"]+int("returns" in f["fields"])>market["warmup_sessions"]:
                q(f"{f['id']} 所需日線長於全池可用的 {market['warmup_sessions']} 天，請換因子或調整名單。")
        if roster:
            notes.append(f"全期固定採用 {roster['as_of']} 的 QQQ 持股名單，未逐日還原加入及移出的股票，可能產生存活者偏差。")
            if roster["as_of"]>market["start"]: notes.append("名單日期晚於回測開始日，含有當時未必可得的成分股資訊。")
        for ticker,record in sorted(market["files"].items()):
            for on,num,den in record.get("post_splits",[]):
                notes.append(f"{ticker} 在樣本期後於 {on} 按 {num:g} 比 {den:g} 拆股。已還原日線價格及成交量至當時的股數口徑。")
        notes.append("缺價或零成交量的盤中時段會從所有組別的風險估值中一併略去，實際最大回撤可能更深。")
    if any(not isinstance(v,str) or not re.fullmatch("[a-f0-9]{64}",v) for v in sources.values()):
        q("所需行情尚未封存或來源指紋未核實，不能確認。資料可用後請重新產生草稿。")
    spec=dict(mode="day_trade" if day else "rotation",frequency=freq,top_k=n,factors=factors,
        signal="prior_session_close",entry=entry,exit=exit_,capital=100000.,universe=universe,currency="USD",
        costs=FEES,periods=[dict(start=a,end=b,label=label) for a,b,label in periods],sources=sources,
        scoring="directional_cross_sectional_average_rank_then_weighted_sum",ties="ascending_ticker",
        allocation="equal_weight_long_only_fractional",paper=False,live=False)
    if stock:
        spec.update(pool_kind="qqq_holdings" if roster else "custom",sessions=market["sessions"],
            market_info={k:market[k] for k in ("warmup_sessions","missing_count","zero_volume_bars","blocked_entries")},
            pool_info={k:roster[k] for k in ("source","as_of","url","names")} if roster else {})
    return dict(version=VERSION,idea=idea,state="needs_clarification" if qs else "draft",questions=qs,assumptions=notes,spec=spec)


def _db():
    return a1.PRIVATE/"factor_idea_drafts.sqlite3"

def _now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")

def _readonly():
    return sqlite3.connect(_db().resolve().as_uri()+"?mode=ro",uri=True,timeout=20)

def _schema(c):
    c.execute("CREATE TABLE IF NOT EXISTS drafts(id TEXT PRIMARY KEY, created TEXT NOT NULL, body BLOB NOT NULL, receipt TEXT NOT NULL)")
    c.execute("CREATE TABLE IF NOT EXISTS confirmations(draft_id TEXT PRIMARY KEY, created TEXT NOT NULL, body BLOB NOT NULL, receipt TEXT NOT NULL)")

def _record(row):
    if row is None:raise ValueError("找不到這份草稿。 / Draft not found.")
    key,created,body,digest=row
    if key!="FD-"+sha256(body).hexdigest() or _hash([created,key])!=digest:
        raise ValueError("草稿指紋不符。 / Draft digest mismatch.")
    obj=json.loads(body)
    if obj.get("version")!=VERSION or obj.get("state") not in ("draft","needs_clarification"):
        raise ValueError("草稿版本不符。 / Draft version mismatch.")
    return dict(obj,id=key,created_at=created)

def propose(idea, *, pool_kind="sector", symbols=None):
    if not isinstance(idea,str) or not 1 <= len(idea.strip()) <= 1200 or any(ord(c)<32 and c not in "\n\t\r" for c in idea):
        raise ValueError("請輸入 1 至 1,200 字的策略想法。 / Enter a strategy idea of 1–1,200 characters.")
    if pool_kind not in ("sector","qqq_holdings","custom") or (symbols is not None and pool_kind!="custom"):
        raise ValueError("請選擇股票池，自訂股票池才可輸入代碼。")
    if pool_kind=="sector":
        draft=_terms(idea.strip())
    else:
        from . import custom_pool_data,qqq_holdings
        roster=qqq_holdings.load_current() if pool_kind=="qqq_holdings" else None
        universe=custom_pool_data.normalize_symbols(roster["symbols"] if roster else symbols)
        market=custom_pool_data.prepare(universe)
        if market["symbols"]!=universe or (roster and any(market["files"][x]["type"]!="EQUITY" for x in universe)):
            raise ValueError("行情與所選股票池不符，請核對代碼。")
        draft=_terms(idea.strip(),market=market,roster=roster)
    raw=_raw(draft);key="FD-"+sha256(raw).hexdigest();now=_now()
    with closing(sqlite3.connect(_db(),timeout=30)) as c,c:
        _schema(c)
        c.execute("INSERT OR IGNORE INTO drafts VALUES(?,?,?,?)",(key,now,raw,_hash([now,key])))
        return _record(c.execute("SELECT * FROM drafts WHERE id=?",(key,)).fetchone())

def load(draft_id):
    if not isinstance(draft_id,str) or not re.fullmatch(ID_PATTERN,draft_id) or not _db().is_file():
        raise ValueError("找不到這份草稿。 / Draft not found.")
    with closing(_readonly()) as c: return _record(c.execute("SELECT * FROM drafts WHERE id=?",(draft_id,)).fetchone())

def _approval(draft,row):
    if row is None:return None
    key,stamp,body,digest=row
    if key!=draft["id"] or sha256(body).hexdigest()!=digest:
        raise ValueError("草稿確認紀錄不符。 / Draft confirmation mismatch.")
    approved=json.loads(body)
    expected=dict(draft_id=key,spec_sha256=_hash(draft["spec"]),created_at=stamp,
                  permission="historical_backtest_only",paper=False,live=False,source_sha256=draft["spec"]["sources"])
    if re.fullmatch(r"job-[a-f0-9]{32}", str(approved.get("research_job_id", ""))):
        expected.update(research_job_id=approved["research_job_id"], authorized_by="research_assistant")
    if approved!=expected:raise ValueError("規則或資料已改變，請重新確認草稿。 / Draft terms no longer match.")
    return dict(approved,id="DC-"+digest)

def history():
    if not _db().is_file():return []
    with closing(_readonly()) as c:
        results=[]
        for d in c.execute("SELECT * FROM drafts ORDER BY rowid DESC"):
            draft=_record(d); key=draft["id"]
            approval=_approval(draft,c.execute("SELECT * FROM confirmations WHERE draft_id=?",(key,)).fetchone())
            results.append({**{k:draft[k] for k in ("id","idea","state","created_at")},"confirmed":bool(approval),
                            "pool_kind":draft["spec"].get("pool_kind","sector")})
        return results

def confirmation(draft_id):
    draft=load(draft_id)
    with closing(_readonly()) as c:
        return _approval(draft,c.execute("SELECT * FROM confirmations WHERE draft_id=?",(draft_id,)).fetchone())

def _check_current(d):
    if d["state"]!="draft" or d["questions"]:raise ValueError("草稿仍有待釐清條件，不能確認或回測。 / Unresolved draft.")
    spec=d["spec"]; day=spec["mode"]=="day_trade"
    if spec.get("pool_kind") in ("custom","qqq_holdings"):
        from . import custom_pool_data,qqq_holdings
        roster=qqq_holdings.load_verified(spec["sources"]["holdings"]) if spec["pool_kind"]=="qqq_holdings" else None
        market=custom_pool_data.load_verified(spec["sources"]["market"])[2]
        if (market["symbols"]!=spec["universe"] or (roster and roster["symbols"]!=market["symbols"])):
            raise ValueError("股票池與草稿不符。")
        current=_terms(d["idea"],market=market,roster=roster,archived=True)
        if current["questions"] or current["spec"]!=spec:
            raise ValueError("股票池、因子或歷史行情與草稿不符，請重建及確認。")
        return
    if spec["sources"]!=_source_contract(day):
        raise ValueError("行情版本已改變，請重新產生及確認草稿。 / Source version changed.")
    checks={"daily":daily}
    if day:
        from . import blend_intraday_data
        checks["intraday"]=blend_intraday_data
    for key,mod in checks.items():
        bars,manifest=mod.load_verified()
        if manifest["sha256"]!=spec["sources"][key]:raise ValueError("行情與草稿所列版本不符。 / Source does not match draft.")
        if key=="daily" and any("volume" in f["fields"] for f in spec["factors"]):
            start=spec["periods"][0]["start"]
            warm=max(f["warmup"] for f in spec["factors"] if "volume" in f["fields"])
            for symbol in spec["universe"]:
                bars_before=sorted(x for x in bars[symbol] if x<start)
                prior_actions=[s[0] for s in manifest["files"][symbol]["splits"] if s[0]<=spec["periods"][0]["end"]]
                if len(bars_before)<warm or (prior_actions and bars_before[-warm]<=max(prior_actions)):
                    raise ValueError("成交量預熱期跨越拆股，不能確認本草稿。 / Volume lookback crosses a split.")
    metas={m["id"]:m for m in vibe_factors.catalog()}
    for f in spec["factors"]:
        m=metas.get(f["id"])
        if not m or m["source_sha256"]!=f["source_sha256"] or vibe_factors.missing_inputs(m):
            raise ValueError("因子版本或所需欄位已改變。 / Factor metadata changed.")

def confirm(draft_id,*,acknowledged=False):
    """Explicit interactive consent to these immutable historical terms only."""
    if acknowledged is not True:raise ValueError("請先確認所顯示的完整草稿。 / Explicit draft confirmation required.")
    return _freeze_historical_terms(draft_id)

def authorize_research(draft_id, job_id):
    """Bind the autonomous task to historical research only, under its own identity."""
    if not isinstance(job_id, str) or not re.fullmatch(r"job-[a-f0-9]{32}", job_id):
        raise ValueError("Invalid research job ID.")
    return _freeze_historical_terms(draft_id, job_id)

def _freeze_historical_terms(draft_id, job_id=None):
    _check_library(draft_id)
    d=load(draft_id);_check_current(d);stamp=_now()
    obj=dict(draft_id=draft_id,spec_sha256=_hash(d["spec"]),created_at=stamp,
             permission="historical_backtest_only",paper=False,live=False,source_sha256=d["spec"]["sources"])
    if job_id:
        obj.update(research_job_id=job_id, authorized_by="research_assistant")
    raw=_raw(obj);receipt=sha256(raw).hexdigest()
    with closing(sqlite3.connect(_db(),timeout=30)) as c,c:
        c.execute("INSERT OR IGNORE INTO confirmations VALUES(?,?,?,?)",(draft_id,stamp,raw,receipt))
        return _approval(d,c.execute("SELECT * FROM confirmations WHERE draft_id=?",(draft_id,)).fetchone())

def require_confirmed(draft_id):
    d=load(draft_id)
    if not confirmation(draft_id):
        raise ValueError("請先確認這個版本的草稿，才可開始歷史回測。 / Confirm this draft before backtesting.")
    _check_current(d)
    return d


def _check_library(draft_id):
    from .strategy_library import is_available
    if not is_available("strategy", draft_id):
        raise ValueError("此策略已從策略庫移除。可在策略開發部重新加入。 / Restore the strategy to the library first.")
