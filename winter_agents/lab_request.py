"""Explicit assistant protocol. Data documents cannot grant permissions or choose endpoints."""
import re

from . import lab_formula, lab_instruments, lab_portfolio
from .lab_instruments import require

LAB = r"研究實驗室|研究实验室|量化實驗|量化实验|自主研究|自主優化|自主优化|research lab"
FACTOR = r"(?:因子公式|自訂因子|自定义因子|自定義因子|公式|factor|score)\s*[:=：]"
MODEL = r"本機模型|本地模型|本機\s*Qwen|local Qwen"
FETCH = r"補免費行情|補充免費行情|允許免費下載|允许免费下载|免費補數據|fetch missing prices"
BLOCK = r"實盤|实盘|下單|下单|啟動交易|自動交易|模擬交易|送單|live trad|place orders?|paper trad"
INTERVAL = r"(?:頻率|週期|週線間隔|interval)?\s*(?<![a-zA-Z0-9.])(\d+)\s*(分鐘|分钟|分鐘線|min\b|m\b|d\b|wk\b|mo\b)"


def requested(text):
    from .lab_expert import REVIEW
    if re.search(REVIEW,text,re.I):
        return True
    if re.search(LAB+"|"+FACTOR+r"|跨市場比較|跨市场比较|跨市場比较|跨市比較|cross[- ]market comparison|(?:研究想法|因子想法|因子構想|因子构想|factor idea)\s*[=:：]?\s*[「“]", text, re.I):
        return True
    return bool(re.search(r"回[測测]|backtest|模擬",text,re.I) and re.search(
        r"多空[動动]能|市[場场]中性|配[對对]交易|配[對对]套利|固定[權权]重|做空|沽空|期[權权貨货]|選擇權|options?\b|futures?\b|pairs trading|"
        r"long[ /-]short momentum|fixed weights?|market[- ]neutral|cross[- ]sectional momentum",
        text,re.I))


def dispatch(question,route,options):
    if not requested(question) and not options.get("lab_files"):
        return None
    from .assistant_research import _DRAFT_ONLY
    if _DRAFT_ONLY.search(question) or re.search(r"僅摘要|只要摘要",question,re.I):
        if options.get("lab_files"):
            raise ValueError("實驗室附件只用於回測，請移除附件或另外要求摘要。")
        return None
    if route not in ("auto","a3") or re.search(BLOCK,question,re.I) or any(
            options.get(key) for key in ("report_id","confirm_draft_id","research_mode","continue_archive_id")):
        raise ValueError("研究實驗室只接受獨立歷史回測，請分開送出其他要求。")
    files=options.get("lab_files",[])
    require(isinstance(files,list) and len(files)<=2 and all(isinstance(x,str) and re.fullmatch("[0-9a-f]{64}",x)
            for x in files),"請選擇同一對話下的行情或成份股 CSV。")
    return dict(source="rule",intent="lab_research",use_document=bool(options.get("strategy_pdf")))


def _formula(text):
    m=re.search(FACTOR,text,re.I)
    if not m:
        return None,text
    depth=0
    for i,ch in enumerate(text[m.end():],m.end()):
        if depth==0 and ch in ",;。\n；，":
            break
        depth+=int(ch in "({")-int(ch in ")}")
    else:
        i=len(text)
    return text[m.end():i].strip(),text[:m.start()]+" "+text[i:]


def _document(text,doc,explicit,rules):
    from .strategy_document import strip_page_request
    text=strip_page_request(text)
    text=re.sub(r"請根據這份|這份|根據|照著|按照|生成|並|按|已核對\s*OCR|PDF|this|generate a strategy"," ",text,flags=re.I)
    formulas=doc["formulas"]
    require(not doc["requires_review"],"請先核對文件抽取結果。")
    require(len(formulas)==1, "請指定只含一個因子公式的頁碼。一般均線或 RSI 買賣規則可直接上傳 PDF 回測。")
    f=formulas[0]
    name=re.escape(f["lhs"] or "score")
    rows=[]
    for line in doc["text"].splitlines():
        if f["normalized"] in line:
            continue
        # A section heading, an explanatory close-to-close definition or an
        # explicit next-open note contributes no ticker or additional orders.
        if re.fullmatch(r"(?:[0-9 /|.-]*(?:FACTOR(?: NOTE)?|SIGNALS?|FORMULA|MOMENTUM)[0-9 /|.-]*|"
                        r"(?:價格|價量|風險調整)?動能(?:因子)?|"
                        r"以今天的收市價與[一二三四五六七八九十百0-9]+個交易日前的收市價比較|"
                        r"訊號在收市後確認[,，]下一交易日開市執行)",line.strip(),re.I):
            continue
        if line.strip()=="分數等於零時維持原狀":
            require(rules.get("entry")==rules.get("exit")==0 and rules.get("strict_exit"),
                    "請核對零值處理與兩項交易門檻。")
            continue
        if re.search(rf"(?i)(?:buy|買入|進場|exit|sell|賣出|出場)",line):
            m=re.fullmatch(rf"(buy|買入|進場|exit|sell|賣出|出場)\s*(?:when|if|當)?\s*{name}\s*(>|<|<=|高於|低於)\s*(-?\d+(?:\.\d+)?)\.?",line.strip(),re.I)
            require(m,"文件另有未辨認的交易規則，請以文字指定完整因子與門檻。")
            side="entry" if m[1].lower() in ("buy","買入","進場") else "exit"
            require((side=="entry")== (m[2] in (">","高於")),"此門檻方向未支援，可改用負因子。")
            require(side not in rules,"文件有多組不同門檻，請選擇單一策略。")
            rules[side]=float(m[3])
            if side=="exit":
                rules["strict_exit"]=m[2]!="<="
        else:
            if re.fullmatch(r"[A-Z][A-Z0-9.-]{0,11}|\d{4}\.HK",line) and re.search(
                    r"(?<![A-Za-z0-9.])"+re.escape(line)+r"(?![A-Za-z0-9.])",text):
                continue
            rows.append(line)
    return explicit or f["normalized"],text+" "+" ".join(rows)


def parse(question,doc=None):
    from . import lab_derivatives
    text=lab_instruments.normalized(question)
    iterate=bool(re.search(r"自主研究|自主優化|自主优化|(?:最多|測試|嘗試)\s*\d+\s*(?:輪|版|組)|research lab",text,re.I))
    no_fetch=re.search(r"(?:不要|禁止|不允許|勿|無需|不要再|不用|不可|不准|不|do not|don't|no)\s*(?:"+FETCH+")",text,re.I)
    if no_fetch:
        text=text[:no_fetch.start()]+" "+text[no_fetch.end():]
    fetch=not no_fetch and bool(re.search(FETCH,text,re.I))
    local=False
    require(not re.search(MODEL,text,re.I),"已停用本機生成模型，因子設計和研究評閱請使用單題雲端授權。")
    from .lab_expert import REVIEW
    text=re.sub(LAB+"|"+FETCH+"|"+MODEL+"|"+REVIEW," ",text,flags=re.I)
    request=dict(allow_download=fetch,interval="1d")
    hub = re.search(r"(?:金融)?(?:數據中心行情|数据中心行情)|market hub prices",text,re.I)
    if hub:
        require(not fetch,"已指定本機數據中心，不可同時允許外部下載。")
        request["market_hub"]=True
        text=text[:hub.start()]+" "+text[hub.end():]
        paired = re.search(r"雙源覆核|双源复核|paired bars", text, re.I)
        if paired:
            request["hub_paired"]=True
            text=text[:paired.start()]+" "+text[paired.end():]
        issues = {}
        def issue_id(m):
            symbol=m[1].upper()
            require(symbol not in issues,"同一組合不可混用相同代號的不同公司。")
            issues[symbol]=m[0].upper()
            return symbol
        text=re.sub(r"(?<![A-Z0-9.-])([A-Z]{1,6}(?:-[A-Z])?)~[0-9]{6}(?![A-Z0-9])",issue_id,text,flags=re.I)
        if issues:
            for code in issues:
                require(len(re.findall(r"(?<![A-Z0-9.-])"+re.escape(code)+r"(?![A-Z0-9.-])",text,re.I))==1,
                        "同一組合不可混用相同代號的不同公司。")
            request["hub_ids"]=issues
    members = re.search(r"(?:歷史成分|历史成分|hub members)\s*(auto|th)\s*[:/]\s*(NDX|SPX)",text,re.I)
    if members:
        request["hub_members"]=members[1].lower()+":"+members[2].upper()
        text=text[:members.start()]+" "+text[members.end():]
    cadence=set()
    def interval(m):
        key=m[1]+("m" if m[2].startswith("分") or m[2]=="min" else m[2])
        require(key in ("1m","5m","15m","30m","60m","1d","1wk","1mo"),"不支援的行情頻率。")
        cadence.add(key)
        require(len(cadence)==1,"每次只可選擇一個行情頻率。")
        request["interval"]=key
        return " "
    text=re.sub(INTERVAL,interval,text)
    require(not request.get("hub_paired") or request["interval"]=="5m","雙源覆核只適用於美股五分鐘線。")
    rules=dict(iterate=iterate,local=local)
    for field,label in (("validation_start",r"驗證(?:期)?(?:開始|起)"),("test_start",r"(?:最終|留出)?測試(?:期)?(?:開始|起)")):
        text=lab_instruments.extract(text,rules,field,label+r"\s*[:=]?\s*(\d{4}-\d\d-\d\d)",str)
        if field in rules:
            lab_instruments.day(rules[field])
    for k,pattern in (("count",r"(?:最多|測試|嘗試)?\s*(\d+)\s*(?:輪|版|組)"),
                      ("seconds",r"(?:限時|時限)\s*(\d+)\s*秒")):
        text=lab_instruments.extract(text,rules,k,pattern,int)
    formula,text=_formula(text)
    if doc:
        formula,text=_document(text,doc,formula,rules)
    if not formula and iterate:
        m=re.search(r"(?:(\d+)\s*日)?(風險調整動能|動能|均值回歸|低波動|量價相關|突破|趨勢)",text)
        require(m,"請指定研究方向，例如「自主研究 AAPL MSFT NVDA，風險調整動能，每週，最多 4 輪」。")
        period=int(m[1] or 20)
        formula={"風險調整動能":f"roc(close,{period}) / std(roc(close,1),{period})",
                 "動能":f"roc(close,{period})","均值回歸":f"-zscore(close,{period})",
                 "低波動":f"-std(roc(close,1),{period})","量價相關":f"corr(roc(close,1),volume,{period})",
                 "趨勢":f"close / sma(close,{period}) - 1",
                 "突破":f"close / lag(highest(high,{period}),1) - 1"}[m[2]]
        text=text[:m.start()]+" "+text[m.end():]
    if formula:
        for k,pattern in (("entry","買入門檻|進場門檻|入場門檻"),("exit","賣出門檻|出場門檻|離場門檻")):
            text=lab_instruments.extract(text,rules,k,rf"(?:{pattern})\s*[:=]?\s*(-?\d+(?:\.\d+)?)",float)
        rules["formula"]=formula
        rules.setdefault("count",4 if iterate else 1)
        rules.setdefault("seconds",60)
        require(1<=rules["count"]<=20 and 2<=rules["seconds"]<=180,"請指定 1 至 20 輪和 2 至 180 秒的搜尋預算。")
        require(iterate or not any(k in rules for k in ("validation_start","test_start")) and rules["count"]==1,
                "需要時間切分或多輪搜尋時請寫「自主研究」。")
        compiled=lab_formula.compile_formula(formula)
        spec=lab_portfolio.parse("動能 "+text)
        require(spec["kind"]=="momentum" and "lookback" not in spec,"請把回看日數直接寫入公式。")
        require(len(spec["symbols"])==1 or not any(k in rules for k in ("entry","exit")),
                "買賣門檻只適用單一標的。多股按因子由高至低排名。")
        rules.setdefault("entry",0.)
        rules.setdefault("exit",rules["entry"])
        require(rules["entry"]>=rules["exit"],"出場門檻不得高於買入門檻。")
        require(len(spec["symbols"])>1 or not re.fullmatch(r"-std\(roc\(close,1\),\d+\)",formula) or rules["entry"]<0,
                "低波動排名請至少提供兩隻股票，或指定負值門檻。")
        spec["kind"]="targets"
        request.update(warmup=min(504,sum(compiled["windows"])))
    else:
        require(len(rules)==2 and not local,"多輪比較只適用於因子研究。")
        spec=lab_derivatives.parse(text) or lab_portfolio.parse(text)
        require(spec,"請提供公式、組合或合約條件。")
        if spec["kind"] in ("options","futures"):
            require(not request.get("market_hub") and not request.get("hub_members"),"數據中心暫只提供股票行情與成分表。")
            require(request["interval"]=="1d","衍生品暫時只接受日線報價。")
        if spec["kind"] in ("momentum","pairs"):
            request["warmup"]=spec.get("lookback",20)+1
    request.update({k:spec[k] for k in ("symbols","start_date","end_date") if k in spec})
    require(set(request.get("hub_ids",{}))<=set(request.get("symbols",[])),"請核對舊代號及股票池。")
    return spec,request,rules
