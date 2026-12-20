"""Offline exchange of structured development hypotheses. No remote calls or model code."""
from __future__ import annotations

import json
import re
import sqlite3

from ..alpha_lab import dependencies, hub, insights, protocol, registry, service

_SOURCES = {"1m":"1 分鐘盤後摘要","5m":"5 分鐘盤後摘要","30m":"30 分鐘盤後摘要",
            "form4":"Form 4 內部人交易","13f":"13F 申報特徵","xbrl":"財務指標","factors":"數學因子組"}
_BAD = "請貼上這輪摘要所列的一項提案，只保留 source 和 action 兩欄。"


def usable(doc):
    """Reported estimates from unclosed or missed orders must never seed a research suggestion."""
    if (doc.get("kind") != "development" or doc.get("state") != "completed"
            or doc.get("research_only") is not True or doc.get("cloud") is not False
            or doc.get("execution_authorized") is not False or not doc.get("signature")
            or not re.fullmatch("[a-f0-9]{64}", str(doc.get("protocol_hash","")))):
        return False
    try:
        cfg = protocol.checked(doc["config"])
        if "minute_audit" in cfg["extras"] and doc.get("coverage",{}).get("minute_audit",{}).get("status")!="available":
            return False
        pair = insights.agenda(cfg)
        for k in ("primary","control"):
            book = doc["portfolio"][pair[k]]
            if (not book["matched"] or book["trades"] < 1 or book["unresolved"] or book["stale_marks"]
                    or any(book["rejected"].values())):
                return False
        return True
    except (TypeError, KeyError, ValueError, AttributeError):
        return False


def _matches(doc):
    return (doc["engine"] == protocol.engine_hash()
            and doc["versions"] == dependencies.versions()
            and doc["coverage"]["version"] == hub.inventory(service.market_root())["version"])


def planner_proposals():
    """Find the most recent analysable local result, never the one with the best P&L."""
    if not registry.path().is_file():
        return []
    try:
        with registry.db() as db:
            ids = [r[0] for r in db.execute("""SELECT id FROM jobs WHERE state='completed'
                        AND parent IS NULL ORDER BY created DESC,id DESC LIMIT 24""")]
        for rid in ids:
            doc = registry.read(rid)
            if usable(doc) and _matches(doc):
                return insights.proposals(doc)
    except (OSError, KeyError, AttributeError, ValueError, TypeError, IndexError, sqlite3.Error, ImportError):
        # A missing, inconsistent, or unreadable report must not disrupt older workflows.
        return []
    return []


def options(doc):
    """A reply is a single option, not a patch. All other controls are reconstructed locally."""
    if not usable(doc):
        return {}
    cfg = protocol.checked(doc["config"])
    old = {(row["hypothesis"],row["horizon"]) for row in doc.get("rounds",[])}
    old.add((cfg["hypothesis"],cfg["horizon"]))
    choices = {}
    if "factors" not in cfg["extras"]:
        choices["add_factors"]=("只加入已登記的數學因子組，核對相同股票的增量",dict(extras=[*cfg["extras"],"factors"]))
    if doc.get("version")==protocol.VERSION:
        other = "xgboost" if cfg["model"]=="lightgbm" else "lightgbm"
        choices["switch_"+other]=("只把主要模型改成 "+insights.MODELS[other],dict(model=other))
        for key,name in zip(protocol.POLICIES,("原規則","降低換手","市場狀態限制","兩項限制並用")):
            if key!=cfg["policy"]:
                choices["test_policy_"+key]=("只改用"+name+"，其餘設定不變",dict(policy=key))
    primary=insights.agenda(cfg)["primary"]
    view="all" if cfg["hypothesis"]=="discovery" else "filtered"
    fitted={key for fold in doc.get("learning",{}).get("folds",[]) if primary in fold.get("fitted",[])
            for key in fold.get("views",{}).get(view,{}).get("features",[])}
    for source in cfg["extras"]:
        if source=="minute_audit":
            continue
        detail=doc["coverage"].get("extras",{}).get(source) or {}
        # Only actual fitted inputs can motivate removal. Peer-only coverage does not qualify.
        active=(bool(fitted.intersection(detail.get("features",()))) if doc.get("version")==protocol.VERSION
                else detail.get("rows",0)>0)
        if active:
            choices["omit_"+source] = ("移除"+_SOURCES[source]+"，檢查模型對這組資料的依賴",
                dict(extras=[x for x in cfg["extras"] if x!=source]))
    if cfg["mode"]=="daily":
        for h in (1,5,10,20):
            if (cfg["hypothesis"],h) not in old:
                choices["hold_"+str(h)] = (f"只把持有期改為 {h} 日，檢查成本與訊號衰減",dict(horizon=h))
    for key,label in insights.THEORIES.items():
        if (key,cfg["horizon"]) not in old:
            choices["test_"+key] = ("用「"+label+"」對照原假設，檢查方向或公式依賴",dict(hypothesis=key))
    return choices


def brief(doc):
    """Explicit allowlist. Never project text, symbols, prices, returns, dates, or validation data."""
    choices = options(doc)
    if not choices:
        raise ValueError("此輪成交資料不完整或沒有可用的開發提案。")
    cfg = protocol.checked(doc["config"])
    lesson = insights.summarize(doc)
    lead = lesson["feature"]
    return {"task":"請從 actions 選一個最能反駁目前解釋的測試。只回傳 source、action 兩個字串欄位的 JSON。",
            "source":doc["protocol_hash"], "mode":cfg["mode"], "hypothesis":cfg["hypothesis"],
            "holding_sessions":cfg["horizon"] if cfg["mode"]=="daily" else None,
            "model":cfg["model"],"policy":cfg["policy"],
            "development_only":True, "relative_result":lesson["outcome"],"issue":lesson["focus"],
            "top_training_gain":lead if lead in insights.FEATURES else None,
            "actions":{code:item[0] for code,item in choices.items()}}


def _unique(pairs):
    if len(pairs)!=len(dict(pairs)):
        raise ValueError(_BAD)
    return dict(pairs)


def preview(doc, response):
    """Strict schema, no fallback parsing, no eval, no free text stored in the job."""
    if type(response) is not str or not 0 < len(response) <= 512:
        raise ValueError(_BAD)
    try:
        obj = json.loads(response, object_pairs_hook=_unique)
    except (ValueError,RecursionError):
        raise ValueError(_BAD) from None
    if (type(obj) is not dict or set(obj)!={"source","action"}
            or not all(type(x) is str for x in obj.values())
            or obj["source"]!=doc.get("protocol_hash")):
        raise ValueError(_BAD)
    code = obj["action"]
    choices = options(doc)
    if code not in choices:
        raise ValueError(_BAD)
    label, change = choices[code]
    cfg = protocol.checked({**doc["config"], **change, "rounds":1, "use_agenda":False})
    return {"config":cfg,"action":code,"label":label,"agenda":insights.agenda(cfg)}


def submit(source_id, response):
    """Only the explicit submit button may reach this path. Re-read signatures on click."""
    registry.check_id(source_id)
    with registry.db() as db:
        parent = db.execute("SELECT 1 FROM jobs WHERE id=? AND state='completed' AND parent IS NULL",
                            (source_id,)).fetchone()
    if not parent:
        raise ValueError("只接受已完成的開發研究。")
    doc = registry.read(source_id)
    plan = preview(doc, response)
    if not _matches(doc):
        raise ValueError("來源研究的程式、套件或資料已更新，請另建開發研究。")
    label = "離線提案 · "+doc["protocol_hash"]+" · "+plan["action"]
    return service._submit(plan["config"],label,cohort_source=source_id,action=plan["action"])
