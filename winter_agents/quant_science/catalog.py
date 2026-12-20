"""Versioned, dimensionless (or explicitly labelled) model outputs for US equity research.

The cards describe the actual computation. A factor name or a paper alone never grants execution.
"""
from __future__ import annotations

from functools import lru_cache
from hashlib import sha256
from pathlib import Path
import json
import re

from . import VERSION

# name, role, minimum completed observations, units / meaning, assumption or limitation
DEFS = {
    "tsmom": ("Winter 時序動量","trend",253,"252 日方向按 60 日波動調整的相對分數","借用原論文庫的時間序列動量核心，僅在同步收市序列計算"),
    "bab": ("Winter 低 Beta 對照","exposure",253,"同池等權市場的 252 日 Beta 排名及風險縮放","沿用論文庫的 BAB 作特徵，負值不代表允許做空"),
    "statarb": ("Winter 統計套利","reversion",61,"60 日相對等權市場的累計殘差 OU 反向分數","單向測試原統計套利核心，不交易對沖腿或做空"),
    "kalman": ("Kalman 局部趨勢","trend",12,"對數價格的兩狀態單向濾波斜率 / 日波幅","固定過程噪音，沒有使用雙向平滑"),
    "adaptive": ("自適應 Kalman","trend",12,"按已知波動調整狀態噪音的濾波斜率 / 日波幅","候選變體，與固定噪音版比較"),
    "hurst": ("Hurst 變差估計","regime",126,"對數差分標準差對滯後 2–20 的對數斜率","有限樣本有偏，門檻以同窗隨機對照估計"),
    "hurst_rs": ("Hurst R/S","regime",127,"8、16、32、63 期重標極差斜率","短窗與趨勢可能扭曲讀數"),
    "dfa": ("一階去趨勢波動分析","regime",127,"累計去均值收益的分段線性去趨勢尺度斜率","對分段長度敏感"),
    "entropy": ("Shannon 熵","regime",21,"20 日方向熵，單位 bit","不衡量預測正確率"),
    "mi": ("滯後互資訊","regime",42,"40 組前後漲跌方向的互資訊，單位 bit","小樣本有偏，僅作依賴診斷"),
    "cusum": ("雙向 CUSUM","event",13,"標準化日收益累計超限事件，方向 ±1","飄移扣減 0.5，門檻 3，超限後重置"),
    "hmm": ("二狀態 Gaussian HMM","regime",13,"截至收市的高波動狀態過濾概率","固定轉移及觀測方差，只用當時已知資料。"),
    "hmm_fit": ("自估 HMM","regime",126,"Baum–Welch 估計 2 至 4 狀態，按標準差排序，輸出最高波動狀態的濾波概率","獨立狀態共享參數。新參數與缺值會重設濾波。BIC 支持單一分布時只保留診斷。"),
    "garch_fit": ("自估 GARCH(1,1)","volatility",126,"受約束最大似然估計，下期日對數收益波動率","共用參數，零均值，以長期方差重啟。缺口切段。"),
    "vr": ("Variance ratio","regime",65,"五日收益方差 / 五倍單日方差","重疊窗口，未當成顯著性檢驗"),
    "ewma": ("EWMA","volatility",13,"λ=0.94 的日對數收益均方根","無方向性"),
    "rv": ("已實現波動","volatility",1,"日內五分鐘對數收益平方和的平方根","常規交易時段，隔夜另計"),
    "har": ("HAR-RV","volatility",65,"以日、5 日、22 日已實現方差滾動預測下一日波動","僅截至當日的已實現標籤，負方差截於零"),
    "garch": ("GARCH(1,1)","volatility",21,"預設 α=.08，β=.90，滾動方差目標的下期日波動","固定係數對照，與自估版比較下一期預測密度。"),
    "beta": ("Rolling OLS β","exposure",41,"對其餘樣本等權日收益的 40 日斜率","股票少時基準不穩，並非全市場 Beta"),
    "resid": ("市場殘差","reversion",42,"用截至昨日的 OLS 參數計算當日殘差","基準排除自身"),
    "peer": ("同組其餘資產","exposure",2,"其餘股票的等權平均日對數收益","只用開發組或獨立留出組內資料，缺少任何成員時跳過"),
    "transfer": ("淨轉移熵","regime",82,"其他股票傳入減傳出，過去 80 組正負方向轉移，單位 bit","有限樣本有偏。測量條件依賴，不能證明經濟因果或獲利"),
    "adf": ("ADF(1)","reversion",64,"64 日對數收盤，含常數與一階差分滯後的水準項 t 值","研究特徵，未套用普通 t 分布"),
    "kpss": ("KPSS","reversion",64,"64 日對數收盤去均值，Bartlett 4 階長期方差","平穩性診斷，非單獨買賣條件"),
    "coint": ("Engle–Granger 殘差檢查","reversion",64,"相對其他股票等權對數價的殘差 ADF(0)，第一階段含截距","MacKinnon 雙變數臨界值。需 I(1) 假設，滾動拒絕率不代表穩定協整。"),
    "ou": ("OU 殘差回歸","reversion",64,"穩定殘差 AR(1) 偏離均衡的負標準分","只接受 0 < φ < 1，僅作多頭相對強弱"),
    "half": ("OU 半衰期","reversion",64,"−log(2) / log(φ)，單位交易日","φ 非正或不穩定時缺值"),
    "pca": ("PCA 殘差","exposure",42,"移除截至昨日的首個主成分後的日收益","至少兩個同步資產，窗口 40 日"),
    "elastic": ("Elastic Net","learning",66,"按時序訓練的次日對數收益預測","只用已實現開發標籤，驗證及留出用鎖定權重"),
    "ridge": ("Ridge","learning",66,"同一組輸入的 L2 線性對照","按時間訓練，與 Elastic Net 對照"),
    "shrink": ("Ledoit–Wolf","exposure",41,"向等方差單位陣收縮的 40 日協方差之邊際等權風險","樣本組合風險，無直接調倉權"),
    "amihud": ("Amihud","liquidity",21,"20 日平均絕對簡單收益 / 百萬美元成交額","日內成交額為價格乘量的近似值"),
    "impact": ("平方根衝擊","liquidity",21,"固定 1 萬美元名義額下的衝擊代理，基點","情景參數，非真實成交成本"),
    "hawkes": ("離散事件自激","event",14,"日度尾部下跌事件的指數衰減次日強度","Hawkes 類離散代理，非逐筆連續時間擬合"),
    "mom": ("20 日動量","trend",21,"20 日累計對數收益","單一基準"),
    "ret": ("單日收益","trend",2,"單日對數收益","收市後可見"),
    "gap": ("隔夜跳空","event",2,"開盤相對前收對數收益","公司行動需覆核"),
    "volume": ("相對量能","liquidity",20,"當日成交量對 20 日均值之比","拆股及短日會影響結果"),
    "range": ("日內振幅","volatility",1,"最高與最低價的對數差","收市後可見"),
    "roc4h": ("四小時動量","trend",1,"最後一根已確認四小時報酬，每日收市取樣","沿用交易時段時間鐘，無完整棒時缺值"),
    "parkinson": ("Parkinson","volatility",20,"20 日高低價對數極差法日波動率","不含隔夜"),
    "efficiency": ("有向路徑效率","trend",21,"20 日淨對數變動 / 絕對變動總和","區別趨勢與來回震盪"),
    "drawdown": ("滾動回撤","exposure",21,"相對 21 日高點回撤","僅採收盤價"),
    "js": ("Jensen–Shannon","regime",41,"相鄰兩段 20 日方向分布差異，bit","零差異不等於穩定可預測"),
}
AUX = {
    "psr": ("概率 Sharpe 與最低觀察期 MinTRL","統計驗證","以日收益偏度與原始峰度估算。多重搜尋基準另列，未達基準時沒有有限期。"),
    "lo": ("Sharpe 自相關調整","統計驗證","五階 Bartlett 權重，並列獨立假設與調整後 t。"),
    "underwater": ("回撤與恢復期","風險診斷","按日終淨值，未收復前高時保留未恢復狀態。"),
    "gmv": ("限權最小方差","資金研究","Ledoit–Wolf 協方差、條件數、單股上限與獨立求解，限診斷。"),
    "shortfall": ("執行落差與 VWAP、TWAP","交易摩擦","Implementation Shortfall 僅核對可配對成交，供事後歸因。五分鐘棒無法還原訂單簿。"),
    "scenarios": ("人工市場壓力","風險診斷","同一批人工路徑和凍結公式。沒有真實樣本外證明力。"),
    "benford": ("Benford 首位數","資料品質","僅供成交量分布稽核，不能用於訂單或認定造假"),
    "kelly": ("分數 Kelly","風險診斷","只作歷史二元盈虧診斷，不改實際配置"),
    "dsr": ("Deflated Sharpe Ratio","統計驗證","需至少 252 日及可比較多版本淨報酬"),
    "pbo": ("CSCV / PBO","統計驗證","只在開發面板比較，不能代替獨立封存測試"),
    "hac": ("Newey–West","統計驗證","滯後 5 日的均值標準誤及 t 統計量"),
    "bootstrap": ("區塊重抽樣","統計驗證","配對增量及多版本最大值檢查"),
    "invvol": ("逆波動率組合","資金研究","診斷用權重、相關性與風險集中度，不下單"),
    "es": ("VaR / Expected Shortfall","風險診斷","按歷史淨收益左尾，不估計未見崩盤"),
}
PIN = "ae85d152b7a4cbfc6a49564290ea8e73dc76de88afc58c8c66c5928d27def5b6"
CODE = Path(__file__).resolve().parents[2]


def fingerprint(x):
    return sha256(json.dumps(x,ensure_ascii=False,sort_keys=True,separators=(",",":"),allow_nan=False).encode()).hexdigest()


@lru_cache(maxsize=1)
def _runtime():
    import sys
    from importlib.metadata import version
    from ..vibe_factor_worker import VERSION as vibe, SOURCE_TREE_SHA256
    from runtime import ROOT
    lock=ROOT/"requirements-winter-win-py314.lock"
    from importlib.metadata import distributions
    lib=ROOT/"engine/.venv-gsquant/Lib/site-packages"
    packages={d.name.lower():d.version for d in distributions(path=[str(lib)])
              if d.name and d.name.lower() in ("scipy","numpy","statsmodels","pandas")}
    return {"python":sys.version.split()[0],"vibe-trading-ai":vibe,"reference":packages,
            "vibe_sha256":SOURCE_TREE_SHA256,
            "lock":sha256(lock.read_bytes()).hexdigest() if lock.is_file() else None,
            **{p:version(p) for p in ("numpy","pandas","pyarrow","pypdf","requests")}}


def environment():
    return dict(_runtime())


def source_hash():
    folder=Path(__file__).resolve().parent
    files=[p for p in folder.glob("*.py") if p.stem!="views"]
    from runtime import ROOT
    files += [ROOT/"winter_agents"/f for f in ("quant_statistics.py","quant_papers.py","vibe_factor_worker.py","vibe_factors.py")]
    return fingerprint([environment(),{p.name:sha256(p.read_bytes()).hexdigest() for p in files}])


@lru_cache(maxsize=1)
def zoo():
    """Metadata only. Never consume lab ICs, directions, dates, ranks or returns."""
    from runtime import ROOT
    directory=ROOT/"engine/memory_training/private/quant_factor_lab"
    for path in sorted(directory.glob("*/catalog.json")):
        if path.stat().st_size>4_000_000:
            continue
        try:
            rows=json.loads(path.read_bytes())["body"]
            if fingerprint(rows)!=PIN:
                continue
            return {r["id"]:r for r in rows}
        except (ValueError,KeyError,TypeError,OSError):
            continue
    return {}


def compatible(meta, days, *, universe="equity_us"):
    from ..vibe_factor_worker import missing_inputs, required_fields
    return (universe in meta["universe"] and not missing_inputs(meta) and bool(required_fields(meta))
            and meta["min_warmup_bars"]+20<=days and bool(re.fullmatch(r"[a-z][a-z0-9_]{1,55}",meta["id"])))


def definitions():
    return {k:dict(title=t,role=r,warmup=n,units=u,caution=c,version=VERSION,clock="1d+1")
            for k,(t,r,n,u,c) in DEFS.items()}


# One read model for the workbench and its offline export. These are display descriptions, never
# alternative implementations. Strategy/feature computation remains with each owning clock.
_FAMILIES={
    "HMM":("hmm","hmm_fit"),"GARCH":("garch","garch_fit"),
    "Kalman":("kalman","adaptive"),"尺度與記憶":("hurst","hurst_rs","dfa"),
    "協整與平穩性":("coint","adf","kpss","ou","half","statarb"),
    "Sharpe":("lo","psr","dsr","hac"),"回撤":("drawdown","underwater"),
    "協方差與配置":("shrink","gmv","invvol","pca"),"成交成本":("impact","shortfall","distance_vwap"),
    "隔夜跳空":("gap",),"低 Beta":("bab","academic_bab"),"Amihud":("amihud","academic_illiq"),
    "日收益":("ret","daily_return","d1_ret"),"四小時動量":("h4_ret","roc4h"),
    "振幅":("range","range_pct"),"相對量能":("volume","rel_volume","volume_shock"),
}
_FAMILY={k:name for name,items in _FAMILIES.items() for k in items}
_VARIANT={"hmm":"固定基準","garch":"固定基準","hmm_fit":"自主估計","garch_fit":"自主估計",
          "kalman":"固定基準","adaptive":"自適應"}
_BAR={
    "momentum30":"已完成半小時收市價相對六根五分鐘棒前的變動",
    "distance_vwap":"收市價 / 時段內累計 VWAP − 1","stretch":"(收市價 − 24 棒均值) / 24 棒標準差",
    "gap":"當日開盤 / 前收 − 1","intraday":"現價 / 當日開盤 − 1","vol12":"最近 12 棒簡單收益標準差",
    "volume_shock":"rel_volume − 1","range_pct":"(最高 − 最低) / 開盤",
    "position":"(收市 − 最低) / (最高 − 最低)，零振幅取 0.5","pressure":"(position − 0.5) × rel_volume",
    "range_break":"收市 / 之前 12 棒最高價 − 1","low_break":"收市 / 之前 12 棒最低價 − 1",
    "daily_return":"前一完整交易日簡單收益","body":"收市 / 開盤 − 1",
    "upper_wick":"(最高 − max(開盤, 收市)) / 開盤","lower_wick":"(min(開盤, 收市) − 最低) / 開盤",
    "trend":"收市 / 24 棒均價 − 1","rel_volume":"當棒成交量 / 12 棒均量",
    "h4_buy3":"已確認四小時中樞的三買條件","d1_breakout":"已確認日線中樞突破條件",
    "h4_ret":"已完成四小時區間的收益","d1_ret":"已完成日線的收益",
}
SECTIONS=("全部公式","原生模型","原有策略","因子目錄","風險與驗證","文獻與組合")
ADVICE={"continue":"繼續驗證","more_data":"累積證據","redesign":"重新設計","retire":"撤回此式"}


def inventory(db,*,days=346,removed=None):
    """Read-only canonical index. Clock-sensitive identifiers preserve genuinely different versions.

    No P&Ls, ICs or cross-sectional rankings enter the author. Do not use this UI join for
    experiment selection. That path must apply its own as-of and eligibility rules.
    """
    from . import algebra,ledger,papers
    from .. import factor_guide,strategy_library
    from ..continuous import planner
    from ..vibe_factor_worker import missing_inputs,required_fields
    inactive=strategy_library.removed("factor") if removed is None else removed
    index={}
    def put(uid,key,title,section,formula,clock,status,source,*,scope="",warmup=None,notes="",version=""):
        if uid not in index:
            index[uid]=dict(uid=uid,key=key,title=title,section=section,family=_FAMILY.get(key,title),
                            formula=formula,clock=clock,status=status,scope=scope,warmup=warmup,
                            notes=notes,variant=_VARIANT.get(key,""),sources=[],records=[],version=version)
        x=index[uid]
        if source and source not in x["sources"]:
            x["sources"].append(source)
        return x
    zoo_data=zoo()
    available=set(DEFS)|set(zoo_data)
    for key,title in planner.FEATURES.items():
        formula=(_BAR.get(key) or (f"收市 / {key[3:]} 棒前收市 − 1" if key.startswith("roc") else title))
        put("bar."+key,"bar."+key,title,"原有策略",formula,"策略棒確認後","原有策略輸入","strategy_rsi.signals",
            scope="盤中及已確認高週期",notes="用 bar 欄位讀取，五分鐘策略不能回看未完成棒。")["family"]=_FAMILY.get(key,title)
    for key,(title,role,n,unit,caution) in DEFS.items():
        uid=algebra.describe(key,available)["identity"]
        state=("歷史不足" if n>=days else "須通過預測對照" if key in ("hmm_fit","garch_fit") else "可選輸入")
        put(uid,key,title,"原生模型",unit,"收市後計算，翌日使用",state,"quant_science.daily",
            scope=role,warmup=n,notes=caution,version=VERSION)
    for key,(title,role,note) in AUX.items():
        put("audit."+key,key,title,"風險與驗證",note,"僅研究診斷","不可當訊號","quant_science.audit",scope=role)
    guides=factor_guide.guides()
    for key,r in sorted(zoo_data.items()):
        eligible=compatible(r,days-1) and key not in inactive and key not in DEFS
        reason=("已停用" if key in inactive else "市場不符" if "equity_us" not in r["universe"] else
                "缺少 "+", ".join(sorted(missing_inputs(r))) if missing_inputs(r) else
                "可試算" if eligible else "缺輸入或天數不足")
        try:
            uid=algebra.describe(key,available)["identity"] if key not in DEFS else "external."+key
        except ValueError:
            uid="external."+key
        guide=guides.get(key)
        title=(guide.title if guide else "") or r["name_zh"] or r.get("nickname") or key
        row=put(uid,key,title,"因子目錄",r["formula_latex"],"日頻，翌日使用",reason,r["zoo"],
                warmup=r["min_warmup_bars"],scope=", ".join(sorted(required_fields(r))),
                notes=r.get("notes",""),version=r["source_sha256"])
        aliases=dict.fromkeys((r["name_zh"],r.get("nickname")))
        row.update(eligible=eligible,universe=list(r["universe"]),
                   aliases=[s for s in aliases if s and s not in (title,key)])
        if guide:
            row["guide"]=dict(measure=guide.measure,reading=guide.reading,caution=guide.caution)
        # The parameter window and minimum warmup differ for changes that need a prior close.
        if r["zoo"]=="qlib158":
            group=re.fullmatch(r"(5|10|20|30|60) 日(.+)",title)
            if group and key.endswith(group[1]):
                row.update(family=group[2].strip(),window=int(group[1]))
    # This display-only join never extends the verified input set used by the formula language.
    # Choose an active alias as the visible name, retaining each alias's own status and digest.
    for r in sorted(strategy_library.custom_catalog(),key=lambda r:(r["id"] in inactive,r["id"])):
        definition=r["definition"]
        op,n=definition["formula"],definition["window"]
        uid="custom."+fingerprint([definition["version"],op,n])
        key,title=r["id"],r["name_zh"]
        status="已停用" if key in inactive else "自訂，僅查閱"
        row=put(uid,key,title,"因子目錄",r["formula_latex"],"日頻，收市後",status,key,
                warmup=r["min_warmup_bars"],scope="close",version=uid)
        row.update(eligible=False,family="自訂 · "+strategy_library.FORMULAS[op][0],window=n)
        aliases=row.setdefault("aliases",[])
        aliases.extend(s for s in (key,title) if s not in (row["key"],row["title"]) and s not in aliases)
        row["records"].append(dict(source=key,title=title,level=status,version=r["source_sha256"]))
    def derived(expr,source,title,stage,*,ident=None,details=""):
        try:
            spec=algebra.describe(expr,available)
        except ValueError:
            spec=None
        if not spec or (ident and spec["identity"]!=ident):
            # A legacy entry stays visible but must never silently acquire a newer implementation.
            uid="archive."+(ident or fingerprint(expr))
            return put(uid,uid[:17],title,"文獻與組合",expr,"舊版","僅查閱",source,notes=details)
        uid=spec["identity"]
        terms="、".join(spec["inputs"])
        x=put(uid,uid[:12],title+" · "+terms,"文獻與組合",spec["formula"],"收市後計算，翌日使用",stage,source,
              scope=terms,notes=details,version=spec["version"])
        if x["section"]=="文獻與組合":
            x["family"]=terms
        return x
    for card in papers.archive(db,limit=-1):
        for eq in card.get("math",[]):
            if eq.get("formula"):
                ref=card["id"]+" "+eq["label"]
                x=derived(eq["formula"],ref,"文獻改寫 "+eq["label"],"待市場檢驗",details=eq["assumptions"])
                x["records"].append(dict(source=ref,title=card["title"],original=eq["math"],level=eq["level"]))
        for m in card.get("theory",{}).get("tests",[]):
            if m.get("formula"):
                level="合成檢查通過" if m["passed"] else "合成檢查失敗"
                x=derived(m["formula"],card["id"],"文獻假設 · "+m["relation"],level)
                x["records"].append(dict(source=card["id"],level=level,generation=m["generation"]))
    for body,seal in db.execute("SELECT body,seal FROM cr_formula_trials ORDER BY rowid"):
        item=ledger._unpack(body,seal)
        if not item.get("formula"):
            continue
        ref=item["run"]+f" · V{item['version']}"
        row=derived(item["formula"],ref,"自主研究公式","開發試驗",ident=item["identity"])
        action=item.get("advice",{}).get("action")
        row["records"].append(dict(source=ref,level=ADVICE.get(action,item["outcome"]),
                                    result=item["outcome"],parents=item["parents"],papers=item["source_ids"]))
    for model in reversed(ledger.records(db,limit=-1)):
        row=derived(model["formula"],"模型履歷","自主研究公式","已登記",ident=model["identity"])
        state=ledger.STATES[model["state"]]
        row["records"].append(dict(implementation=model["implementation"],level=state))
        if row["section"]=="文獻與組合" and row["clock"]!="舊版":
            row["status"]=state
    return sorted(index.values(),key=lambda r:(r["family"] not in _FAMILIES,r["family"],
                                                r["variant"]=="自主估計",r["section"],r.get("window",0),r["key"]))
