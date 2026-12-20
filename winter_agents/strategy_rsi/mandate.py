"""Explicit task contract, separate from everything the author is allowed to revise."""
from __future__ import annotations

from datetime import date
import hashlib
import json
import re

from .. import intraday_program, chan_data
from ..lab_cloud import _SECRET
from . import machine, portfolio, sources, VERSION

MODES = {"A":"忠實驗證", "B":"保留核心改良", "C":"自主研究"}
OBJECTIVES = {"robust":"扣成本後穩健性", "defensive":"優先控制回撤", "excess":"超越等權持有基準"}
BASES = {"chan":"纏論多週期", "formula":"自訂進出場", "python":"自訂 Python", "idea":"自然語言想法",
         "discovery":"從研究目標出發"}
CHAN_GOAL = "檢驗美股日線方向、30 分鐘中樞買點與 5 分鐘背馳的先後次序，保留進場結構，找出失效原因。"
FREE_GOAL = "在美股常規時段自行尋找扣除交易成本後仍能跨時段重現的交易假設，允許推翻原方法。"
DEFAULT_CONSTRAINTS = "美股，常規時段，五分鐘收線後決策，只做多，共用現金，無槓桿。"
LOCK = ("日線比較前兩個完整收盤。保留指定的 30 分鐘買點及其結構失效位。二、三買須有 5 分鐘底背馳。"
        "容許同日先確認買點，18 根內等首次新背馳，或記住三買回踩過程的背馳。跌破原失效位即取消。")


def fingerprint(value):
    return hashlib.sha256(json.dumps(value,ensure_ascii=False,allow_nan=False,sort_keys=True,
                                      separators=(",",":")).encode()).hexdigest()


def _text(value, limit=2000):
    if (not isinstance(value,str) or len(value)>limit or _SECRET.search(value)
            or re.search(r"[\x00-\x08\x0b\x0c\x0e-\x1f]|\b(?:data:|file:|[A-Za-z]:\\)|BEGIN (?:RSA |OPENSSH )?PRIVATE",value,re.I)):
        raise ValueError("請縮短輸入並移除密鑰、個人路徑或控制字元。")
    return value.strip().replace("\r\n","\n")


def chan_rules(picks):
    clauses = {"1":"buy1","2":"(buy2 and bull5)","3":"(buy3 and bull5)"}
    if not isinstance(picks,str) or picks not in ("1","2","3","12","13","23","123"):
        raise ValueError("請明確選擇要保留的買點。")
    return intraday_program.compile_rules("daily_up and ("+" or ".join(clauses[p] for p in picks)+")",
                                           "exit and bear5")


def from_draft(draft):
    """Use only the user's visible draft as input. No execution permission is inherited."""
    if not isinstance(draft,dict) or draft.get("type") != "strategy_draft":
        raise ValueError("未找到可引用的策略草稿。")
    prefs = draft.get("preferences") or {}
    if prefs.get("market") not in (None,"US") or prefs.get("direction") not in (None,"long"):
        raise ValueError("此入口只做美股多頭研究，請勿改寫原稿的市場或方向。")
    rules, note = intraday_program.proposal(draft)
    picks = "".join(str(i+1) for i in range(3) if "buy"+str(i+1) in rules["entry"])
    basis = ("chan" if picks and rules == chan_rules(picks) else "formula" if rules["entry"] else "idea")
    additions={}
    book={}
    for old,new in (("target_pct","allocation_pct"),("initial_cash","initial_cash"),
                    ("stop_loss_pct","risk_pct"),("take_profit_pct","profit_pct")):
        if old in prefs:
            if type(prefs[old]) not in (int,float):
                raise ValueError("草稿中的本金、倉位或退出設定無效。")
            book[new]=float(prefs[old])
    if book:
        portfolio.checked(book)
        additions["book"]=book
    universe=str(prefs.get("universe","")).strip()
    if universe and re.fullmatch(r"(?:US\.)?[A-Z]{1,6}(?:[.-][A-Z])?(?:\s*[/,、]\s*(?:US\.)?[A-Z]{1,6}(?:[.-][A-Z])?)*",universe):
        additions["symbols"]=[s.removeprefix("US.").replace(".","-") for s in re.split(r"\s*[/,、]\s*",universe)]
    return dict(**additions,basis=basis, picks=picks or "123",entry=rules["entry"],exit=rules["exit"],
                goal=CHAN_GOAL if basis=="chan" else (draft.get("revision_text") or draft.get("summary") or note)[:1500],
                draft_id=draft.get("draft_job_id",""), draft_hash=fingerprint(draft.get("markdown","")),
                draft_text=draft.get("markdown","")[:5500])


def _clean_date(value):
    if value in (None,""):
        return ""
    try:
        return date.fromisoformat(str(value)).isoformat()
    except (ValueError,TypeError):
        raise ValueError("請使用 YYYY-MM-DD 日期。") from None


def create(*,mode="B", basis=None, goal="", picks="123", entry="", exit="", must="", code="",
           draft_id="",draft_hash="",draft_text="", source="academic", symbols=None, network=False,
           start="",end="",book=None,max_rounds=5,max_seconds=900,flat_daily=False,
           objective="robust",max_dd=10.,cloud=False,max_usd=0.,model="",version=VERSION,search=None,
           higher=False):
    basis = basis or ("discovery" if mode=="C" else "chan")
    if (version != VERSION or mode not in MODES or basis not in BASES or objective not in OBJECTIVES
            or source not in ("academic","winter","csv","hub")):
        raise ValueError("研究版本、模式、目標或行情來源不支援。")
    if (any(type(v) is not bool for v in (network,flat_daily,cloud,higher))
            or type(max_rounds) is not int or not 1<=max_rounds<=16 or type(max_seconds) is not int
            or not 30<=max_seconds<=7200 or type(max_dd) not in (int,float) or not 0<max_dd<=50):
        raise ValueError("請檢查時間、輪數、最大回撤與研究授權。")
    if (type(max_usd) not in (int,float) or not 0<=max_usd<=5
            or (cloud and (not model or max_usd<=0)) or (not cloud and max_usd!=0)):
        raise ValueError("雲端寫碼須逐題開啟並指定可用模型及本題上限。")
    if network and source!="academic":
        raise ValueError("只可為學術資料啟用匿名下載。")
    if symbols is None:
        if source!="academic":
            raise ValueError("請選擇本機或自備資料的代號。")
        if mode=="C":
            from .scout import find
            search = find(_text(goal) or FREE_GOAL,network=network)
            symbols = search["symbols"]
        else:
            symbols = sources.REFERENCE
    if not isinstance(symbols,(list,tuple)) or not 1<=len(symbols)<=sources.SOURCE_CAP:
        raise ValueError("請選 1 至 16 隻美股。")
    tickers = [sources.key(s) if source=="academic" else chan_data._symbol(s) for s in symbols]
    if len(set(tickers)) != len(tickers):
        raise ValueError("股票代號重複。")
    if search is not None and (not isinstance(search,dict) or source!="academic"
            or sorted(search.get("symbols",[]))!=sorted(tickers) or set(search)!={
                "symbols","theme","origin","searched","unavailable","cached","fetch_bytes"}):
        raise ValueError("資料搜尋紀錄與已鎖定的股票不符。")
    goal = _text(goal)
    if not goal and basis not in ("chan","discovery","formula","python"):
        raise ValueError("請提供策略想法或研究問題。")
    if basis=="discovery" and mode!="C":
        raise ValueError("未指定交易方法的自主研究請使用 C 模式。")
    if basis=="idea" and not cloud:
        raise ValueError("自由文字寫碼需要本題的雲端授權。亦可輸入中文進出場、纏論設定或 Python。")
    if mode=="B" and basis in ("idea","python") and not must:
        raise ValueError("請提供 B 模式不可改動的進場條件，供獨立檢查器執行。")
    if mode=="A" and basis=="idea":
        raise ValueError("A 只執行已確認規則。請先將自由文字寫成公式或核對 Python。")
    if basis=="chan":
        rules = chan_rules(picks)
        entry,exit = rules["entry"],rules["exit"]
        goal = goal or CHAN_GOAL
    elif basis=="formula":
        rules = intraday_program.compile_rules(entry,exit)
        entry,exit = rules["entry"],rules["exit"]
        goal = goal or "檢驗使用者的進出場條件。"
    else:
        entry = exit = ""
    if basis=="python":
        info = machine.describe(_text(code,machine.LIMIT))
        code = info["source"]
        used = set(info["fields"]) | {window[1] for window in info["series"].values()}
        higher = higher or bool(used & (machine.HIGH_NUMBERS | machine.HIGH_FLAGS))
        goal = goal or "檢驗自訂 Python 策略。"
    else:
        code = ""
    if must:
        must = intraday_program.compile_rules(must,"close > 0")["entry"]
    start,end = _clean_date(start),_clean_date(end)
    if start and end and start>end:
        raise ValueError("開始日應早於結束日。")
    if mode=="A":
        max_rounds = 1
        if cloud:
            raise ValueError("A 已有固定程式，毋須開啟雲端。")
    if draft_id and (not re.fullmatch(r"job-[a-f0-9]{32}",draft_id) or not re.fullmatch("[a-f0-9]{64}",draft_hash)):
        raise ValueError("原草稿識別或指紋無效。")
    return dict(version=VERSION,mode=mode,basis=basis,goal=goal or FREE_GOAL,
                picks=picks if basis=="chan" else "",entry=entry,exit=exit,must=must,code=code,
                draft_id=draft_id,draft_hash=draft_hash,draft_text=_text(draft_text,5500),
                source=source,symbols=sorted(tickers),network=network,start=start,end=end,search=search,
                book=portfolio.checked(book or {}),max_rounds=max_rounds,max_seconds=max_seconds,
                flat_daily=flat_daily,objective=objective,max_dd=float(max_dd),
                cloud=cloud,max_usd=float(max_usd),model=_text(model,80) if cloud else "",
                **({"higher":True} if higher else {}))


def scope(plan):
    clauses = [DEFAULT_CONSTRAINTS, OBJECTIVES[plan["objective"]],f"回撤上限 {plan['max_dd']:g}%。"]
    if plan.get("higher"):
        from .higher import NOTE
        clauses.append(NOTE)
    if plan["flat_daily"]:
        clauses.append("收市前平倉。")
    if plan["book"].get("profit_pct"):
        clauses.append(f"固定止盈 {plan['book']['profit_pct']:g}%，同棒同時觸發先算停損。")
    if plan["mode"]=="A":
        clauses.append("執行一次已確認規則，不改版。")
    elif plan["mode"]=="C":
        clauses.append("可放棄起始交易理論，保留硬性條件及交易範圍。")
    elif plan["basis"]=="chan":
        clauses.append("保留買點 "+"、".join(plan["picks"])+"。"+LOCK)
    elif plan["basis"]=="formula":
        clauses.append("每次進場都必須符合原進場公式，可重新設計確認、排序及退出。")
    if plan.get("must"):
        clauses.append("所有版本必須符合 "+plan["must"])
    return " ".join(clauses)
