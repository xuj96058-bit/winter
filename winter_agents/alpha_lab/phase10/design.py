"""Local Phase 10 precommitment. Phase 9 is unchanged, including its engine hash."""
from __future__ import annotations

import hashlib
import json
import importlib.metadata as metadata
from pathlib import Path

from .. import dependencies, hub, protocol, registry, service
from ... import qlib_portfolio_data

VERSION = "selection-10.0"
KIND = "selection_study"
METHODS = ("xgboost", "lightgbm")
SEEDS = tuple(73001 + 977 * i for i in range(64))
PLAN = dict(primary="D", control="C", model="xgboost",
    question="公式通過後，專門重訓模型能否提高扣費回報，同時限制回撤？",
    contrast="D 子群重訓 對 C 全樣本分數限買",
    negative_control="64 次保留同日、同池結果分布的置換，另列跨日打亂。",
    secondary=["C−B 限制候選", "D−A 相對公式", "F−C 共用前處理", "D−F 變換差異",
               "D−G 跨日打亂", "共同市場特徵、個股特徵與聯合模型", "LightGBM 全組"],
    decision="主要組只看 XGBoost 的 D 對 C，次要比較不晉級。研究結果不可下單。",
    independent_release=False, execution_authorized=False)
ARMS = {"A":"公式排序", "B":"全池訓練及排序", "C":"全池分數限買", "D":"公式子群重訓",
        "E":"同日打亂", "F":"沿用 B 轉換後重訓", "G":"跨日打亂",
        "market":"共同市場特徵", "stock":"個股特徵"}
ACTIONS = ("A", "B", "C", "D", "F")
PAIRS = (("D","C"),("C","B"),("D","A"),("F","C"),("D","F"),("D","G"))
DEFAULT = dict(start="2021-01-04", end="2025-12-31", model="xgboost", policy="standard",
               mode="daily", hypothesis="discovery", fresh_only=True, top_k=10, limit=192,
               horizon=10, folds=4, train_days=252, rounds=1, cost_bps=20,
               extras=["30m","5m","1m","form4","13f"])


def checked(params):
    if not isinstance(params,dict):
        raise ValueError("請核對選股實驗設定。")
    cfg=protocol.checked({**DEFAULT,**params})
    frozen=("model","policy","mode","hypothesis","horizon","rounds","cost_bps")
    if (any(cfg[k]!=DEFAULT[k] for k in frozen) or cfg["use_agenda"]
            or "xbrl" in cfg["extras"] or cfg["limit"] > 384 or cfg["top_k"] < 2):
        raise ValueError("選股驗證僅接受預先指定的美股日線方案，最多 384 隻股票。")
    return cfg


def calendar(root, cfg):
    days=protocol.dates(root,cfg)
    if len(days)*cfg["limit"]>480_000:
        raise ValueError("選股驗證每項最多 48 萬個證券日，請縮短期間或減少股票。")
    return days


def _hash(p):
    with Path(p).open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def engine_hash():
    here=Path(__file__).resolve().parent
    agents=here.parent.parent
    pieces={p.name:_hash(p) for p in sorted(here.glob("*.py")) if p.name!="console.py"}
    for name in ("evidence_forward_cost.py","evidence_forward_tca.py","ten_qlib_worker.py",
                 "qlib_worker_io.py","qlib_portfolio_data.py"):
        pieces[name]=_hash(agents/name)
    return protocol.digest({"alpha":protocol.engine_hash(),"phase10":pieces})


def qlib_build():
    """Check the separate interpreter and the exact package supplying calc_ic."""
    try:
        exe=qlib_portfolio_data.worker_python()
    except RuntimeError as exc:
        raise ValueError("無法核對本機隔離的 Qlib 環境。") from exc
    base=exe.parent.parent
    roots=[base/"Lib"/"site-packages", *base.glob("lib/python*/site-packages")]
    for root in roots:
        target=root/"qlib"/"contrib"/"eva"/"alpha.py"
        if not target.is_file():
            continue
        found={d.name.lower():d.version for d in metadata.distributions(path=[str(root)])
               if (d.name or "").lower() in ("pyqlib","numpy","pandas","scipy")}
        if "pyqlib" in found:
            return dict(versions=found, interpreter=_hash(exe), alpha=_hash(target))
    raise ValueError("找不到已安裝的 Qlib 分析模組。")


def qlib_processor():
    base=qlib_portfolio_data.worker_python().parent.parent
    for root in (base/"Lib"/"site-packages", *base.glob("lib/python*/site-packages")):
        path=root/"qlib"/"data"/"dataset"/"processor.py"
        if path.is_file():
            return _hash(path)
    raise ValueError("無法核對 Qlib 的截面排名模組。")


def rules():
    from . import ten_execution
    return dict(agenda=PLAN, model_order=list(METHODS), arms=ARMS,
                cost=ten_execution.spec(), permutations=list(SEEDS), seed=protocol.SEED,
                guards=protocol.GUARDS, paired_windows=10, same_day_tail=.05,
                random_baskets=64, risk_units="daily_net_returns",
                matching="同日 A、C、D 交集公式正分池，先固定可用名額及排序，再檢查未來標籤。按同日完整籃子記錄可比性。",
                pretrade="成本歷史只准使用當次開盤前已公開的資料。未實現的收益絕不決定候選。",
                gate="以 D 對 C 含容量和成本的基準帳戶逐日淨回報作配對區塊試驗。訓練標籤仍為 20 bp 來回成本。",
                permutation_tail="每個 E 種子跨折串接一個帳戶。完整時以 (1 + 淨回報不低於 D 的 E 個數) / 65 計算。缺失時只列描述。",
                distinction="D 與 F 可能同時改變篩後訓練列、前處理與葉節點最少樣本。以各折實際紀錄為準。",
                extra="A、B、C、D、F 對同一批意圖重播。完整記錄隨機對照，不挑最佳路徑。",
                research_only=True, cloud=False, execution_authorized=False, independent_release=False)


def _source(cfg, source_id, market):
    if source_id is None:
        return None
    doc=registry.read(registry.check_id(source_id))
    reg=doc.get("registration",{})
    allowed=(doc.get("kind")=="development" and doc.get("version")==protocol.VERSION
             and doc.get("engine")==protocol.engine_hash() and doc.get("versions")==dependencies.versions()
             and doc.get("research_only") is True and doc.get("cloud") is False
             and doc.get("execution_authorized") is False and doc.get("state")=="completed"
             and doc.get("coverage",{}).get("version")==market and reg.get("id")==source_id
             and doc.get("config")==reg.get("config")==cfg and cfg["rounds"]==1
             and reg.get("selection",{}).get("selection")==protocol.digest(reg.get("names",[])))
    if not allowed:
        raise ValueError("只允許核對相同程式、數據、設定及既有股票分組的日線開發研究。")
    return doc


def _binding(preregistration, cfg, source_id, expected_selection, props):
    """Validate optional external protocol content, not a caller-supplied label."""
    if preregistration is None:
        return None
    if isinstance(preregistration,bytes):
        if len(preregistration)>128_000:
            raise ValueError("事前登記內容過長。")
        preregistration=preregistration.decode("utf-8")
    if not isinstance(preregistration,str) or len(preregistration.encode())>128_000:
        raise ValueError("請傳入完整的事前登記內容。")
    data=json.loads(preregistration)
    expected=dict(version=VERSION,alpha_engine=props["alpha_engine"],snapshot=props["market"],
                  models=props["versions"],qlib=props["qlib"],permutations=list(SEEDS),guard=protocol.GUARDS,
                  agenda=PLAN,arms=ARMS,costs=rules()["cost"],research_only=True,cloud=False,
                  execution_authorized=False,independent_release=False)
    if not isinstance(data,dict) or any(protocol.encode(data.get(k))!=protocol.encode(v) for k,v in expected.items()):
        raise ValueError("事前登記與引擎、統計或成交條件不同。")
    studies=data.get("studies")
    if not isinstance(studies,dict) or not expected_selection:
        raise ValueError("缺少已登記的樣本。")
    matching=[name for name,item in studies.items() if isinstance(item,dict)
              and protocol.encode(item.get("config"))==protocol.encode(cfg) and "source_id" in item
              and item["source_id"]==source_id and item.get("selection")==expected_selection]
    if len(matching)!=1:
        raise ValueError("事前登記與本次研究樣本不一致。")
    return dict(key=matching[0],text=preregistration,sha256=hashlib.sha256(preregistration.encode()).hexdigest())


def prepare(cfg, source_id=None, *, expected_selection=None, preregistration=None):
    cfg=checked(cfg)
    root=service.market_root()
    calendar(root,cfg)
    if len(dependencies.models())!=4:
        raise ValueError("需要本機 XGBoost 和 LightGBM。")
    market=hub.inventory(root)["version"]
    parent=_source(cfg,source_id,market)
    for val in (expected_selection,):
        if val is not None and (not isinstance(val,str) or len(val)!=64 or any(c not in "0123456789abcdef" for c in val)):
            raise ValueError("預登記指紋格式錯誤。")
    seal=dict(kind=KIND,version=VERSION,market=market,engine=engine_hash(),versions=dependencies.versions(),
              qlib=qlib_build(),qlib_processor_sha256=qlib_processor(),
              rules=protocol.digest(rules()),configuration=protocol.digest(cfg),
              alpha_engine=protocol.engine_hash(),source_id=source_id,
              source_signature=parent["signature"] if parent else None,
              expected_selection=expected_selection)
    seal["preregistration"]=_binding(preregistration,cfg,source_id,expected_selection,seal)
    return cfg,seal,parent


def verify(job):
    if job["parent"] is not None:
        raise ValueError("選股實驗不讀取獨立封存樣本。")
    seal=json.loads(job["seal"])
    cfg,expected,source=prepare(json.loads(job["config"]),seal.get("source_id"),
                                expected_selection=seal.get("expected_selection"),
                                preregistration=(seal.get("preregistration") or {}).get("text"))
    if protocol.encode(seal)!=protocol.encode(expected):
        raise ValueError("程式、樣本、設定、Qlib 或市場數據指紋變動，無法沿用原登記。")
    return cfg,seal,source
