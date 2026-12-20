"""Deterministic research-data search, driven by the mandate before prices are opened."""
from __future__ import annotations

import re
from . import sources

GROUPS = {
    "晶片與半導體":("NVDA","AMD","MU","ON","INTC","AVGO","QCOM","TXN"),
    "ETF":("SPY","QQQ","IWM","DIA","XLK","XLF","XLE","XLV"),
    "銀行與金融":("JPM","BAC","WFC","GS","MS","C","USB","AXP"),
    "能源":("XOM","CVX","COP","OXY","SLB","EOG","PSX","VLO"),
    "科技":("MSFT","AAPL","GOOGL","AMZN","NVDA","AMD","INTC","CSCO"),
    "跨行業股票及指數 ETF":("BAC","JPM","XOM","CSCO","MU","ON","SPY","QQQ"),
}
THEMES = (
    ("晶片與半導體",r"晶片|芯片|半導體|半导体|semiconduct|chips?"),
    ("ETF",r"\bETFs?\b|指數基金|指数基金"),
    ("銀行與金融",r"銀行|银行|金融股|banking|banks?"),
    ("能源",r"油股|能源|oil stocks|energy stocks"),
    ("科技",r"科技股|tech stocks"),
)
_IGNORE = {"MACD","RSI","ETF","SMA","EMA","AI","US","USD","API","ATR","CEO","PPT","VWAP","AND","OR",
           "CPU","BPS","NYSE","OPEN","HIGH","LOW","CLOSE","SP","NDX","NASDAQ","VIX","PYTHON","PPTX"}


def intent(text):
    """An explicit chat handoff only, never a trading or spending instruction."""
    if not isinstance(text,str) or len(text)>2000 or not text.strip():
        return None
    if re.search(r"先討論|先讨论|暫時不要|暂时不要|不要執行|不要执行|如何使用|怎[麼么]用|怎[麼么]做|甚麼是|什么是|解釋|解释",text):
        return None
    m = re.search(r"(?i)(?<![a-z0-9])([ABC])\s*(?:模式|mode\b)|(?:模式|mode)\s*([ABC])(?![a-z0-9])",text)
    # A5 already uses 「自主研究」 for its factor/idea lab and its own per-question consent.
    # Only an explicit programme/mode request should redirect it to this studio.
    if m and re.fullmatch(r"(?i)\s*(?:我要|開始|開始用|打開|打开|請用|请用|進入|进入|用)?\s*"
                          r"(?:[ABC]\s*(?:模式|mode)|(?:模式|mode)\s*[ABC])\s*[。！!]?\s*",text):
        return (m[1] or m[2]).upper()
    if not (m or re.search(r"自主(?:研[究發发](?:交易)?策略|[寫写]策[略畧])|策略自我迭代|策略\s*RSI|"
                            r"自己[寫写].{0,10}(?:策略|Python).{0,16}回[測测]|自主研究.{0,60}(?:自我迭代|自動改寫|自己寫程式)",text,re.I)):
        return None
    if not re.search(r"策略|研究|回[測测]|美股|[纏缠][論论]|[一二三]買|[一二三]买|原稿|Python|迭代|自主",text,re.I):
        return None
    return (m[1] or m[2]).upper() if m else ("B" if re.search(r"保留|依照|原稿|[纏缠][論论]",text) else "C")


def goal_hints(goal):
    objective = ("excess" if re.search("跑贏|跑赢|超越|outperform|beat the",goal,re.I) else
                 "defensive" if re.search("低回撤|減少回撤|控制回撤|低風險|低风险|defensive",goal,re.I) else "robust")
    flat = bool(re.search("不(?:可|留|要|能|得)?隔夜|不留倉|日內平倉|日内平仓|no overnight|flat daily",goal,re.I))
    dd = re.search(r"(?:最大回撤|回撤|drawdown)\s*(?:不得|不|上限|控制在|低於|低于|小於|小于|最多|少於|超過|超过|[≤<]){0,4}\s*(\d{1,2}(?:\.\d+)?)\s*%",goal,re.I)
    return dict(objective=objective,flat_daily=flat,max_dd=float(dd[1]) if dd and 0<float(dd[1])<=50 else 10.)


def settings(goal):
    """Conservative, visible suggestions. They take effect only on submitting the displayed form."""
    found = {}
    if re.search(r"不支持|不支援",goal):
        return found
    picks = re.search(r"(?:只(?:要|做|看|留|測|测|用|研究|保留|驗證|验证)?|僅用|仅用|保留)\s*(?:第)?([一二三123](?:[、和及與与或, ]?[一二三123])*)\s*[買买]",goal)
    if picks:
        after=goal[picks.end():]
        more=re.match(r"((?:\s*[、和及與与或,]\s*[一二三123]\s*[買买])+)",after)
        chars=picks[1]+(more[1] if more else "")
        found["picks"]="".join(k for k,ch in zip("123","一二三") if k in chars or ch in chars)
    remove=re.findall(r"(?:排除|刪除|删除|不要|不做|去掉)\s*([一二三123])\s*[買买]",goal)
    if remove:
        found["picks"]="".join(k for k,ch in zip("123","一二三") if k in found.get("picks","123")
                               and k not in remove and ch not in remove)
    between=re.search(r"(?<!\d)(20\d\d)\s*年?\s*(?:至|到|–|—|~|-)\s*(20\d\d)\s*年?(?![-\d])",goal)
    if between:
        found.update(start=between[1]+"-01-01",end=between[2]+"-12-31")
    precise=re.search(r"(20\d\d-\d\d-\d\d)\s*(?:至|到|–|—|~)\s*(20\d\d-\d\d-\d\d)",goal)
    if precise:
        found.update(start=precise[1],end=precise[2])
    cash=re.search(r"(?:本金|初始資金|初始资金|起始資金|初始現金)\s*(?:為|为|是)?\s*(?:US\$|USD|\$)?\s*([\d,]+(?:\.\d+)?)\s*([萬万]?)",goal,re.I)
    if cash and re.fullmatch(r"(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?",cash[1]):
        found["initial_cash"]=float(cash[1].replace(",",""))*(10000 if cash[2] else 1)
    for key,label in (("risk_pct","止蝕|止損|止损"),("profit_pct","止盈|停利|獲利了結"),("allocation_pct","每隻上限|單股上限|每隻倉位|每只仓位|每隻|倉位|仓位"),
                      ("trade_risk_pct","每筆風險|單筆風險|每笔风险|单笔风险")):
        match=re.search(r"(?:"+label+r")\s*(?:為|为|上限|不超過|最多)?\s*(\d{1,3}(?:\.\d+)?)\s*%",goal)
        if match:
            found[key]=float(match[1])
    slots=re.search(r"(?:同時|同时|最多|持倉上限|持仓上限)(?:最多|持有|持倉|持仓|同時|同时|買入|买入|\s){0,8}"
                    r"(\d{1,2}|十[一二三四五六]?|[一二兩两三四五六七八九])\s*[隻只個个]",goal)
    if slots:
        amount=slots[1].replace("兩","二").replace("两","二")
        found["max_slots"]=(int(amount) if amount.isdigit() else
                            10*amount.count("十")+"〇一二三四五六七八九".index(amount.replace("十","") or "〇"))
    for key,label in (("fee_bps","佣金|手續費|手续费"),("slip_bps","滑價|滑點|滑价|滑点")):
        match=re.search(r"(?:"+label+r")\s*(?:為|为|每邊|每边|單邊|单边)?\s*(\d+(?:\.\d+)?)\s*(?:基點|基点|bps?\b)",goal,re.I)
        if match:
            found[key]=float(match[1])
    return found


def incompatible(goal):
    cleaned=re.sub(r"(?:不|不要|禁止|不准|不允許|不允许|不可|不含|不用|不碰|排除|不包括|不做|無|无|不用做|不使用|不加)\s*"
                   r"(?:做空|沽空|放空|盤前|盤後|盘前|盘后|槓桿|杠杆|港股|期貨|期货|期權|期权|BTC|比特幣|比特币|加密幣|加密币)", "", goal,flags=re.I)
    if re.search(r"做空|做多空|沽空|放空|港股|港幣|(?<![A-Z])A股|期貨|期货|期权|期權|加密幣|加密币|比特幣|比特币|"
                 r"槓桿|杠杆|[盤盘][前後后]交易|short.only|long.short|(?<![A-Z])BTC(?![A-Z])",cleaned,re.I):
        return "這段文字涉及美股常規時段做多以外的條件。請另選對應研究工具，或先界定本題要測的美股多頭部分。"
    return ""


def requested(goal):
    """Extract the requested instruments, excluding negative instructions and benchmarks."""
    catalog = sources.catalog()["files"]
    goal=re.sub(r"(?:排除|不做|不要|不用|剔除|基準|基准|benchmark|對比|比較|比较|不含)\s*(?:用|為|为|採用|采用|是|[:=：])?\s*"
                r"(?:US\.|\$)?[A-Z]{1,6}(?![A-Za-z])","",goal,flags=re.I)
    explicit = [s.upper() for s in re.findall(r"(?:US\.|\$)([A-Z]{1,6}(?:-[A-Z])?)(?![a-zA-Z])",goal,re.I)]
    for line in re.findall(r"(?:股票代號|股票代码|指定股票|美股代號|標的|ticker[s]?|只研究|只測|只测|只要|只做)\s*[：:=]?\s*"
                           r"([a-zA-Z\-,，、 ]+)",goal,re.I):
        for s in re.split(r"[,，、 ]+",line.upper()):
            if s not in _IGNORE and re.fullmatch(r"[A-Z]{2,6}(?:-[A-Z])?",s):
                explicit.append(s)
    tickers = list(dict.fromkeys(x for x in re.findall(r"(?<![a-zA-Z])(?:US\.)?([A-Z]{2,6}(?:-[A-Z])?)(?![a-zA-Z])",goal)
                                 if x not in _IGNORE and x in catalog))
    return list(dict.fromkeys(explicit+tickers))


def excluded(goal):
    return {s.upper() for s in re.findall(r"(?:排除|不做|不要|不用|剔除|不含)\s*(?:US\.|\$)?([A-Z]{1,6})(?![A-Za-z])",goal,re.I)}


def find(goal, *,network=False,limit=8):
    """Never substitute a ticker explicitly requested by the user. No return-based symbol selection."""
    if type(limit) is not int or not 1<=limit<=sources.SOURCE_CAP:
        raise ValueError("超出搜尋上限。")
    catalog=sources.catalog()["files"]
    tickers=requested(goal)
    if any(x not in catalog for x in tickers):
        raise ValueError("指定代號 "+"、".join(sorted(set(tickers)-set(catalog)))+" 不在學術清單，請核對或自備 CSV。")
    group = next((k for k,pattern in THEMES if re.search(pattern,goal,re.I)),"跨行業股票及指數 ETF")
    candidates = [t for t in (tickers or list(GROUPS[group])) if t not in excluded(goal)]
    cache = set(sources.available())
    if tickers and len(tickers)>sources.SOURCE_CAP:
        raise ValueError("明確指定超過 16 隻股票。")
    selected = [s for s in candidates if s in catalog and (network or s in cache)]
    unavailable = [s for s in candidates if s not in selected]
    if tickers and unavailable:
        raise ValueError("目標內指定的 "+"、".join(unavailable)+" 尚未快取。請核准學術資料下載或自備 CSV。")
    if not selected:
        raise ValueError("找不到符合題目的已快取代號，請核准學術資料下載或另選來源。")
    if not tickers:
        selected = selected[:limit]
    return dict(symbols=selected,theme="目標內指定" if tickers else group,
                origin="公開學術目錄及已驗證快取",searched=len(catalog),unavailable=unavailable,
                cached=[s for s in selected if s in cache],
                fetch_bytes=sum(catalog[s][0] for s in selected if s not in cache))
