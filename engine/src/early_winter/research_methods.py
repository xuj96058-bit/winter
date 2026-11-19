"""Executable, offline checks for the eleven William/Ape research procedures.

These procedures operationalise saved notes 575--585. They are the organiser's
checks, not the author's private algorithm. A passed check means the specified
calculation or provenance constraint passed; it never proves a causal story.
No remote model, network, credential, database mutation, or supplied code is executed.

``select_method_plan`` ranks suggestions with BM25 and optional local embeddings. ``execute_method_plan``
recomputes financial inputs and ignores any caller-provided result/status. Extra
evidence lives in ``case_data['method_evidence']['wk02' ...]``; missing evidence
creates explicit research actions instead of a fabricated positive verdict.
"""
from __future__ import annotations

from copy import deepcopy
from datetime import date
from decimal import Decimal
import hashlib
import json

from .research_engine import (_available, _citation, _number, _source_families,
                              _source_map, _time, _validate_quote)

VERSION = 1
TEACHER_SOURCE_IDS = ["a1fc0fa8-549f-4d0b-9900-5a1fae024046", "b280e137-12ba-4e31-9f23-888c71d0484f"]
_ATTRIBUTION = "依使用者提供的 William Kong／牆街研究猿材料整理的可執行檢查；不是作者逐字規則或經驗證交易演算法。"
_ROWS = [
    ("wk01", 575, "先問市場已相信甚麼，再找資訊增量", "guidance consensus outlook estimate earnings 指引 共識 財報 預期", ["有時點及種類的事前基準", "同期間、同單位的新實績或情境"], ["重算預期差", "核對基準在事件前可用", "分開公司指引、共識、研究情境"], "基準缺失、已過時或口徑不一致時，停止宣稱市場驚喜。", [194,218,245,247,281,295,378,493,525,538]),
    ("wk02", 576, "把大敘事拆成傳導鏈，並補上反向力量", "demand pricing cost policy efficiency 需求 定價 成本 政策 效率", ["有來源的相連傳導環節", "反向力量與各環節時滯"], ["檢查鏈條連通", "核對正反方向及來源", "指出未證實因果"], "中間環節缺證據，保留待查而不跨級推論。", [202,203,213,296,444,451,452,469,470,471,483,516,529,530,531,535]),
    ("wk03", 577, "沿實物依賴找瓶頸，計算真正供給何時到來", "capacity delivery power grid qualification inventory 產能 交付 電力 電網 認證 庫存", ["容量的階段與日期", "需求期限", "替代供應的來源"], ["區分宣布與合格交付", "計算交付相對需求的延遲", "檢查替代證據"], "只有擴產公告時，不能宣稱可交付容量已到位。", [184,204,216,253,271,272,306,373,382,392,393,410,429,433,517,518,519,536]),
    ("wk04", 578, "先校正數字與證據階段，再解釋增長", "revenue margin growth price sales 收入 毛利 增長 價格 銷售", ["數值、單位、期間和證據摘錄", "預測／實績身份"], ["重算模型並核對引用倍率", "輸出假設清單", "來源內容與附件指紋"], "量綱、期間或原文不符時，阻止該計算。", [199,237,254,255,265,274,297,361,384,387,391,394,420,465,520,532]),
    ("wk05", 579, "追到最終付款人，由投入反推需要的回報", "capex capital financing cash payer 資本開支 融資 現金 付款", ["公司現金流與資本投入", "付款鏈與融資鏈的區別", "終端客戶支付證據", "投入資本存量、要求回報率及稅後營業利潤率"], ["計算現金覆蓋及資金缺口", "核對付款者引文", "以投入資本乘要求回報率、除以稅後營業利潤率反推所需年收入", "終端需求不足時保留缺口"], "供應商訂單或投資不能直接證明獨立終端付費；年資本開支不能冒充投入資本存量。", [139,148,179,181,186,259,260,298,299,327,376,442,467,521,537]),
    ("wk06", 580, "拆開技術採用與價值分配，尋找利潤移往哪一層", "competition margin price platform value 競爭 毛利 價格 平台 價值", ["至少兩個價值鏈層次的同口徑收入與毛利", "期間、單位及公司範圍"], ["逐層重算毛利率", "避免將互相交易收入加總", "區分份額與絕對利潤"], "沒有商業數據時，技術採用不能升格為利潤護城河。", [159,160,163,168,189,190,221,227,277,300,385,459,484,523,540]),
    ("wk07", 581, "拆財報、融資與權利分配，問每股價值有否改善", "earnings income shares dilution debt cash 財報 盈利 股份 稀釋 負債 現金", ["損益至現金的可重算橋", "稀釋後股份", "融資及非經常項目"], ["重算盈利與現金橋", "重算每股數字", "保留融資及調整假設"], "缺股份或現金橋時，不能用集團增長宣稱每股改善。", [144,148,173,237,238,246,257,258,274,284,301,302,522]),
    ("wk08", 582, "用估值與歷史情境界定風險回報，再另問交易時點", "valuation price multiple discount target 估值 股價 倍數 折現 目標價", ["有時間的市場價格", "同口徑估值情境", "研究期限與反證"], ["重算估值及相對價格差", "區分估值與時點", "禁止將情境當勝率"], "價格、期限或關鍵估值假設缺失時，只保留情境。", [142,143,156,162,226,241,289,291,293,303,310,321,359,419,425,426,427,498,526,541]),
    ("wk09", 583, "辨認誰被迫交易，區分賣壓減弱與催化發生", "redemption liquidation fund flow short interest 強平 贖回 資金流 空頭 持倉", ["參與者與流量或持倉種類", "同長度觀察窗", "獨立催化證據"], ["區分流量與存量", "重算同窗差值", "催化單獨驗證"], "只有成交額或價格變化，不能推出被迫交易或底部。", [140,180,230,236,243,278,279,280,290,292,304,305,357,400,404,443,485,488,527,541]),
    ("wk10", 584, "讓不同市場互相質疑，將背離當作診斷入口", "yield spread credit currency bond 利率 利差 信用 匯率 債券", ["至少兩個市場同起迄日期數列", "價格／收益率／利差種類", "替代解釋"], ["日期對齊", "價格算百分比、利率算基點", "不從背離推出因果"], "日期、數列種類或可用時間不一致時，不能比較背離。", [167,177,188,214,248,249,288,307,354,365,366,444,499,524,528,539]),
    ("wk11", 585, "保存版本、錯誤與矛盾，用可追溯證據校準自己", "revision correction review update 修正 覆盤 更新 版本", ["證據截止、期限與鎖定指標", "來源和舊版本指紋", "新證據而非覆寫"], ["時點邊界", "來源去重與內容指紋", "版本截止不能倒退"], "資料晚於截止、舊版被改寫或無可驗證門檻時停止完成標記。", [137,138,164,170,171,206,257,262,264,266,308,309,311,380,458,465,483,512,513,514,515,532,533,534,542,543]),
]
_CATALOG = {row[0]: {"id": row[0], "parent_memory_id": row[1], "title": row[2],
    "trigger_terms": row[3].split(), "required_evidence": row[4], "checks": row[5],
    "stop_criteria": row[6], "original_memory_ids": row[7],
    "teacher_source_ids": TEACHER_SOURCE_IDS[:], "attribution": _ATTRIBUTION}
    for row in _ROWS}


def _hash(value):
    return hashlib.sha256(json.dumps(value, sort_keys=True, ensure_ascii=False,
                                    separators=(",", ":"), default=str).encode()).hexdigest()


def method_catalog():
    """Return an independent copy of the eleven procedures with original IDs."""
    return deepcopy(list(_CATALOG.values()))


def select_method_plan(sources, sector, as_of, requested_method_ids=None, *,
                       retrieval_mode="bm25", knowledge_context=None):
    """Suggest a bounded subset using visible evidence, never a model claim."""
    if sector not in {"ai_infrastructure", "consumer_retail"}:
        raise ValueError("unsupported research sector")
    smap = _source_map(sources, as_of)
    if len(smap) != len({s["id"] for s in sources}):
        # A selector must disclose excluded late evidence, not silently use it.
        excluded = sorted({s["id"] for s in sources} - set(smap))
    else:
        excluded = []
    matches = {}
    for method in _CATALOG.values():
        triggers = method["trigger_terms"]
        if method["id"] == "wk09":
            triggers = ("redemption", "liquidation", "fund flow", "short interest", "強平", "贖回", "資金流", "空頭", "持倉")
        ids = [sid for sid, source in smap.items() if any(term in
               (str(source.get("title", "")) + " " + str(source.get("text", "")) + " " +
                " ".join(source.get("drivers", []))).lower() for term in triggers)]
        if ids:
            matches[method["id"]] = ids
    from .workbench.knowledge_retrieval import rank_documents
    from .research_knowledge import knowledge_receipt, DIAGNOSTIC_KEYS
    query = "\n".join(str(source.get(key, "")) for source in smap.values() for key in ("title", "text"))[:8500]
    if knowledge_context:
        if _time(knowledge_context.get("as_of")) != _time(as_of):
            raise ValueError("knowledge context cutoff differs from method cutoff")
        # Teaching prose can guide method choice. Cases and past hypotheses
        # remain review actions; they never become financial evidence.
        query += "\n" + "\n".join(item.get("text", "") for item in knowledge_context.get("methods", []))[:3500]
    documents = {mid: (method["title"], " ".join(method["trigger_terms"] +
                  method["required_evidence"] + method["checks"]) + " " + method["stop_criteria"], "")
                 for mid, method in _CATALOG.items()}
    ranked_matches, profile = rank_documents(query, documents, retrieval_mode=retrieval_mode,
        namespace="research-method-catalog:" + _hash(_CATALOG),
        identities={mid: {"revision": VERSION, "content_hash": _hash(fields)} for mid, fields in documents.items()})
    ranked = sorted(_CATALOG, key=lambda mid: (-ranked_matches[mid]["score"], mid))
    ranks = {mid: rank for rank, mid in enumerate(ranked, 1)}
    if requested_method_ids is not None:
        if (not isinstance(requested_method_ids, list) or not 1 <= len(requested_method_ids) <= 11
                or any(not isinstance(mid, str) or mid not in _CATALOG for mid in requested_method_ids)
                or len(set(requested_method_ids)) != len(requested_method_ids)):
            raise ValueError("requested_method_ids must contain one to eleven unique known method ids")
        selected = [{"method_id": mid,
                     "reason": "研究者指定；來源亦有觸發線索，仍需核對適用性。" if mid in matches else "研究者指定；未見自動觸發線索，須檢查適用性及補齊證據。",
                     "trigger_source_ids": matches.get(mid, sorted(smap))} for mid in requested_method_ids]
    else:
        selected = [{"method_id": mid, "reason": "所有研究均需核對數字證據與保存時間邊界。",
                     "trigger_source_ids": sorted(smap)} for mid in ("wk04", "wk11")]
        for mid in ranked:
            hit = ranked_matches[mid]
            # A lone incidental word (e.g. "flow" in "cash flow") must not
            # turn into a forced-liquidation method. Keep exact trigger and
            # shared-concept support alongside genuine semantic candidates.
            supported = mid in matches or bool(hit.get("matched_concepts")) or hit.get("semantic_score", 0) > 0
            if mid not in {"wk04", "wk11"} and hit["score"] > 0 and supported and len(selected) < 8:
                selected.append({"method_id": mid, "reason": "共用檢索找到相關方法；相似度只決定覆核順序，仍須逐項取得適用證據。",
                                 "trigger_source_ids": matches.get(mid, sorted(smap))})
    for item in selected:
        mid = item["method_id"]
        item["retrieval"] = {"rank": ranks[mid], "score": ranked_matches[mid]["score"],
                             "source_ids": sorted(smap), "catalog_method_id": mid}
        for key in ("bm25_score", "lexical_score", "vector_score", "semantic_score", "bm25_rank", "vector_rank", "lexical_rank", "semantic_rank"):
            if type(ranked_matches[mid].get(key)) in (int, float):
                item["retrieval"][key] = ranked_matches[mid][key]
        item["applicability"] = {"status": "requires_evidence_check",
            "reason": "文字或語意相關不能證明方法適用；以下必要條件由執行器逐項核對。",
            "required_evidence": deepcopy(_CATALOG[mid]["required_evidence"]),
            "stop_criteria": _CATALOG[mid]["stop_criteria"]}
    active = {x["method_id"] for x in selected}
    return {"version": VERSION, "sector": sector, "as_of": as_of,
            "selection_method": "researcher_requested_review_required" if requested_method_ids is not None else "retrieval_ranked_review_required", "selected": selected,
            "not_selected": [{"method_id": mid, "reason": "未見足夠觸發線索或未列本輪優先；可在有證據後另選。"}
                             for mid in _CATALOG if mid not in active],
            "excluded_future_source_ids": excluded,
            "requested_method_ids": deepcopy(requested_method_ids),
            "research_source_sha256": _hash([smap[sid] for sid in sorted(smap)]),
            "retrieval_diagnostics": {key: deepcopy(value) for key, value in profile.get("retrieval", {}).items()
                if key in DIAGNOSTIC_KEYS},
            "knowledge_retrieval": knowledge_receipt(knowledge_context),
            "catalog_sha256": _hash(_CATALOG), "attribution": _ATTRIBUTION}


class _Missing(ValueError):
    pass


class _Run:
    def __init__(self, sources, cutoff):
        self.sources = sources
        self.cutoff = _time(cutoff)
        self.actions = []

    def need(self, value, label):
        if value is None or value == "" or value == [] or value == {}:
            raise _Missing("缺少：" + label)
        return value

    def cite(self, item, label):
        if not isinstance(item, dict):
            raise _Missing("缺少有來源的證據：" + label)
        ids = _citation(item, self.sources, label)
        quote = item.get("evidence_quote")
        if not isinstance(quote, str) or not quote.strip():
            raise _Missing("缺少原文摘錄：" + label)
        if not any(quote in str(self.sources[sid].get("text") or self.sources[sid].get("content") or "") for sid in ids):
            raise ValueError(label + " 摘錄不在所引來源")
        self.actions.append({"action": "validate_source_quote", "label": label, "source_ids": ids,
                             "quote_sha256": hashlib.sha256(quote.encode()).hexdigest()})
        return ids

    def fact(self, item, label, *, allow_assumption=False):
        if not isinstance(item, dict):
            raise _Missing("缺少數值及來源：" + label)
        value = _number(item.get("value"), label)
        if not isinstance(item.get("unit"), str) or not item["unit"]:
            raise ValueError(label + " 缺少單位")
        if not isinstance(item.get("period"), str) or not item["period"]:
            raise ValueError(label + " 缺少期間")
        if item.get("assumption"):
            if not allow_assumption:
                raise ValueError(label + " 必須是有來源的觀察，不能以假設代替")
            self.need(item.get("reason"), label + " 的假設理由")
            self.actions.append({"action": "register_assumption", "label": label})
        else:
            self.cite(item, label)
            if "evidence_unit_quote" in item:
                from .research_valuation import _table_quote
                _table_quote(item, value, self.sources, label, item["unit"])
            else:
                _validate_quote(item, value, self.sources, label)
        return value

    def compute(self, label, result, formula):
        self.actions.append({"action": "calculate", "label": label, "formula": formula, "result": result})
        return result


def _same(items, keys=("period", "unit")):
    for key in keys:
        if len({item.get(key) for item in items}) != 1:
            raise ValueError("比較的 " + key + " 不一致")


def _chain(run, payload, case):
    links = run.need(payload.get("links"), "有來源的正反傳導鏈 links")
    if not isinstance(links, list) or len(links) < 2:
        raise ValueError("至少需要兩個相連傳導環節")
    nodes, edges, directions = set(), [], set()
    for index, link in enumerate(links):
        if not isinstance(link, dict):
            raise ValueError("傳導環節必須為物件")
        left, right = link.get("from"), link.get("to")
        if not isinstance(left, str) or not left or not isinstance(right, str) or not right or left == right:
            raise ValueError("傳導環節須有不同的起點與終點")
        if link.get("direction") not in {"positive", "negative"}:
            raise ValueError("傳導方向須為 positive 或 negative")
        lag = _number(link.get("lag_days"), "lag_days")
        if lag < 0:
            raise ValueError("傳導時滯不能為負")
        run.cite(link, "傳導環節 " + str(index + 1))
        run.need(link.get("alternative"), "每個環節的替代解釋")
        nodes.update((left, right)); edges.append((left, right)); directions.add(link["direction"])
    visited = {edges[0][0]}
    for _ in nodes:
        for left, right in edges:
            if left in visited or right in visited:
                visited.update((left, right))
    if visited != nodes:
        raise ValueError("傳導鏈存在未連接的環節")
    if directions != {"positive", "negative"}:
        raise _Missing("缺少可能抵銷原方向的反向傳導證據")
    return run.compute("傳導鏈結構", {"nodes": len(nodes), "links": len(edges), "connected": True},
                       "檢查同一無向連通圖並保留正反方向；不等同因果證明")


def _capacity(run, payload, case):
    stages = run.need(payload.get("stages"), "容量階段 stages")
    if not isinstance(stages, list):
        raise ValueError("容量階段必須為清單")
    required_by = date.fromisoformat(run.need(payload.get("required_by"), "需求期限 required_by"))
    allowed = {"announced", "construction", "trial", "qualified", "delivered"}
    results = []
    for index, stage in enumerate(stages):
        if not isinstance(stage, dict):
            raise ValueError("容量階段項目必須為物件")
        if stage.get("stage") not in allowed:
            raise ValueError("未知容量階段")
        run.cite(stage, "容量階段 " + str(index + 1))
        day = date.fromisoformat(run.need(stage.get("expected_date"), "容量階段日期"))
        if stage["stage"] == "delivered" and day > run.cutoff.date():
            raise ValueError("未來交付日期不能標成已交付")
        results.append({"name": stage.get("name", ""), "stage": stage["stage"],
                        "date": day.isoformat(), "days_after_requirement": (day - required_by).days,
                        "is_delivered": stage["stage"] == "delivered"})
    run.cite(payload.get("substitute"), "替代供應證據")
    return run.compute("交付時程", results, "days_after_requirement = stage_date − required_by；宣布／試產不計作已交付")


def _layers(run, payload, case):
    layers = run.need(payload.get("layers"), "價值鏈層次 layers")
    if not isinstance(layers, list) or len(layers) < 2:
        raise _Missing("至少需要兩個層次的收入與毛利")
    results, all_facts, names = [], [], set()
    for layer in layers:
        if not isinstance(layer, dict):
            raise ValueError("價值鏈層次必須為物件")
        name = run.need(layer.get("name"), "層次名稱")
        if not isinstance(name, str):
            raise ValueError("層次名稱須為文字")
        if name in names:
            raise ValueError("重複價值鏈層次")
        names.add(name)
        revenue = run.fact(layer.get("revenue"), name + "收入")
        profit = run.fact(layer.get("gross_profit"), name + "毛利")
        if revenue <= 0 or profit > revenue:
            raise ValueError("收入須為正，毛利不能大於收入")
        _same([layer["revenue"], layer["gross_profit"]])
        all_facts.extend((layer["revenue"], layer["gross_profit"]))
        results.append({"name": name, "gross_margin": float(profit / revenue)})
    _same(all_facts)
    return run.compute("各層毛利率", results, "gross_margin = gross_profit / revenue；不加總互相交易的收入或推定利潤轉移因果")


def _flows(run, payload, case):
    run.need(payload.get("participant"), "參與者及約束")
    if payload.get("measure") not in {"net_flow", "position_shares"}:
        raise ValueError("需要 net_flow 或 position_shares；總成交或持倉市值不能代替")
    before, after = payload.get("before"), payload.get("after")
    b, a = run.fact(before, "先前流量／持倉"), run.fact(after, "目前流量／持倉")
    _same([before, after], ("unit", "basis"))
    if not before.get("basis") or not after.get("basis"):
        raise ValueError("流量及持倉須標示相同樣本 basis")
    days = [item.get("window_days") for item in (before, after)]
    if any(isinstance(d, bool) or not isinstance(d, int) or d <= 0 for d in days) or days[0] != days[1]:
        raise ValueError("比較窗口須為相同正整數天數")
    if payload["measure"] == "position_shares" and before["unit"] != "shares":
        raise ValueError("持倉存量須以 shares 計，避免價格效應")
    run.cite(payload.get("catalyst"), "獨立催化證據")
    return run.compute("流量／持倉變化", {"difference": float(a - b), "measure": payload["measure"],
                       "unit": before["unit"], "window_days": days[0]}, "after − before；變化不證明強平、底部或催化已生效")


def _markets(run, payload, case):
    series = run.need(payload.get("series"), "同時點的市場數列 series")
    if not isinstance(series, list) or len(series) < 2:
        raise _Missing("至少需要兩個市場數列")
    alternatives = run.need(payload.get("alternative_explanations"), "至少兩項背離替代解釋")
    if not isinstance(alternatives, list) or len(alternatives) < 2 or any(not isinstance(s, str) or not s.strip() for s in alternatives):
        raise _Missing("至少需要兩項背離替代解釋")
    periods, names, results = set(), set(), []
    for item in series:
        if not isinstance(item, dict):
            raise ValueError("市場數列項目必須為物件")
        name = run.need(item.get("name"), "數列名稱")
        if not isinstance(name, str):
            raise ValueError("數列名稱須為文字")
        if name in names:
            raise ValueError("比較數列不可重複")
        names.add(name)
        kind = item.get("kind")
        if kind not in {"price", "yield", "spread"}:
            raise ValueError("數列須為 price、yield 或 spread")
        start, end = item.get("start"), item.get("end")
        b, a = run.fact(start, name + "期初"), run.fact(end, name + "期末")
        _same([start, end], ("unit",))
        d1, d2 = date.fromisoformat(start["date"]), date.fromisoformat(end["date"])
        if d2 <= d1 or d2 > run.cutoff.date():
            raise ValueError("數列日期須遞增且不晚於截止日")
        periods.add((d1, d2))
        if kind == "price":
            if a <= 0 or b <= 0 or start["unit"] == "ratio":
                raise ValueError("價格必須為正，不能使用利率單位")
            change, unit = float((a / b - 1) * 100), "percent"
        else:
            if start["unit"] not in {"ratio", "basis_points"}:
                raise ValueError("收益率／利差須以 ratio 或 basis_points 記錄")
            change, unit = float((a - b) * (10000 if start["unit"] == "ratio" else 1)), "basis_points"
        results.append({"name": name, "kind": kind, "change": change, "change_unit": unit})
    if len(periods) != 1:
        raise ValueError("跨市場比較必須使用相同起迄日期")
    return run.compute("跨市場變化", results, "價格=(end/start−1)×100%；利率=(end−start)×10000bp，不相加不同量綱")


def _versions(run, payload, case):
    cutoff = _time(run.need(case.get("as_of"), "研究證據截止時間"))
    if cutoff != run.cutoff:
        raise ValueError("研究截止與執行截止不一致")
    deadline = date.fromisoformat(run.need(case.get("deadline"), "驗證期限"))
    if deadline < cutoff.date():
        raise ValueError("驗證期限早於證據截止")
    run.need(case.get("metrics"), "可驗證的數字門檻")
    for metric in case["metrics"]:
        for key in ("target", "metric", "period", "unit"):
            run.need(metric.get(key), "驗證指標 " + key)
        if metric.get("operator") not in {"gte", "lte", "between"}:
            raise ValueError("未知驗證運算")
        for key in (("low", "high") if metric["operator"] == "between" else ("value",)):
            _number(metric.get(key), "驗證門檻")
        if metric["operator"] == "between" and metric["low"] > metric["high"]:
            raise ValueError("驗證區間上下界倒置")
    versions = payload.get("prior_versions", [])
    if not isinstance(versions, list):
        raise ValueError("舊版本必須為清單")
    last_time, last_version = None, 0
    for version in versions:
        if not isinstance(version, dict):
            raise ValueError("舊版本項目必須為物件")
        n, timestamp = version.get("version"), _time(version.get("as_of"))
        if isinstance(n, bool) or not isinstance(n, int) or n != last_version + 1 or timestamp > cutoff or (last_time and timestamp < last_time):
            raise ValueError("舊版本序號或截止時間不連續／倒退")
        original = version.get("snapshot")
        if not isinstance(original, dict) or version.get("snapshot_sha256") != _hash(original):
            raise ValueError("舊版本快照 SHA256 不符")
        if original.get("version") != n or original.get("as_of") != version.get("as_of"):
            raise ValueError("舊版本標頭與快照不符")
        last_time, last_version = timestamp, n
    fingerprints = [{"id": sid, "text_sha256": hashlib.sha256(str(s.get("text", "")).encode()).hexdigest(),
                     "available_at": _available(s).isoformat(),
                     "attachment_sha256": [a.get("sha256") for a in s.get("attachments", [])]}
                    for sid, s in sorted(run.sources.items())]
    return run.compute("研究版本與來源指紋", {"sources": fingerprints,
                       "independent_origins": len(set(_source_families(list(run.sources.values())).values())),
                       "prior_versions_checked": len(versions), "metric_count": len(case["metrics"])},
                       "原始來源以內容／原始事件去重；比較舊版本SHA，不以本文程序代替資料庫不可改寫保障")


_HANDLERS = {"wk02": _chain, "wk03": _capacity, "wk06": _layers,
             "wk09": _flows, "wk10": _markets, "wk11": _versions}


def execute_method_plan(plan, sources, case_data, as_of):
    """Run each chosen method, record computations and the next missing evidence.

    Missing data remains unresolved and does not forbid saving a research lead.
    Invalid evidence is blocked. Method completeness never certifies investment
    success or causal truth, and no user-supplied status/result is accepted.
    """
    if not isinstance(plan, dict) or not isinstance(case_data, dict):
        raise ValueError("plan and case_data must be objects")
    if plan.get("version", VERSION) != VERSION:
        raise ValueError("unsupported method plan version")
    if plan.get("catalog_sha256", _hash(_CATALOG)) != _hash(_CATALOG):
        raise ValueError("method catalog has changed; select and review a new plan")
    cutoff = _time(as_of)
    if _time(plan.get("as_of")) != cutoff:
        raise ValueError("method plan cutoff differs from research cutoff")
    if plan.get("sector") not in {"ai_infrastructure", "consumer_retail"}:
        raise ValueError("unknown method plan sector")
    if case_data.get("sector") and case_data["sector"] != plan["sector"]:
        raise ValueError("method plan sector differs from case")
    smap = _source_map(sources, as_of)
    selected = plan.get("selected")
    if not isinstance(selected, list) or not selected or len(selected) > 11:
        raise ValueError("select between one and eleven methods")
    ids = [item.get("method_id") for item in selected if isinstance(item, dict)]
    if (len(ids) != len(selected) or any(not isinstance(mid, str) for mid in ids)
            or len(set(ids)) != len(ids) or any(mid not in _CATALOG for mid in ids)):
        raise ValueError("unknown or duplicate method id")
    for item in selected:
        if not isinstance(item.get("reason"), str) or not item["reason"].strip():
            raise ValueError("each selected method needs a selection reason")
        if any(sid not in smap for sid in item.get("trigger_source_ids", [])):
            raise ValueError("method selection cites an unknown or future source")
    evidence = case_data.get("method_evidence", {})
    if not isinstance(evidence, dict):
        raise ValueError("method_evidence must be an object")
    if any(mid not in _CATALOG for mid in evidence):
        raise ValueError("unknown method_evidence key")
    results, actions = [], []
    for selected_item in selected:
        mid = selected_item["method_id"]
        method = _CATALOG[mid]
        run = _Run(smap, as_of)
        payload = evidence.get(mid, {})
        checks, output = [], None
        try:
            if not smap:
                raise _Missing("缺少截止時間前可用的來源")
            if not isinstance(payload, dict):
                raise ValueError("方法證據必須為物件")
            handler = _HANDLERS.get(mid)
            if handler is None:
                output = _financial_check(mid, run, payload, case_data, as_of)
            else:
                output = handler(run, payload, case_data)
            status = output.pop("_status", "pass") if isinstance(output, dict) else "pass"
            checks.append({"status": "pass", "label": "指定的計算及證據格式檢查完成"})
            if status == "unresolved":
                reason = output.get("gap", "尚有必要證據未取得")
                checks.append({"status": status, "label": reason})
                run.actions.append({"action": "request_evidence", "label": reason})
        except _Missing as error:
            status = "unresolved"
            checks.append({"status": status, "label": str(error)})
            run.actions.append({"action": "request_evidence", "label": str(error),
                                "required_evidence": method["required_evidence"]})
        except (ValueError, KeyError, TypeError, ArithmeticError) as error:
            status = "blocked"
            checks.append({"status": status, "label": str(error)})
            run.actions.append({"action": "stop_invalid_evidence", "label": str(error)})
        method_actions = [{"method_id": mid, **a} for a in run.actions]
        actions.extend(method_actions)
        results.append({"method_id": mid, "title": method["title"],
                        "parent_memory_id": method["parent_memory_id"], "status": status,
                        "selection_reason": selected_item["reason"], "checks": checks,
                        "output": output, "actions": method_actions,
                        "stop_criteria": method["stop_criteria"]})
    from .research_knowledge import knowledge_review_actions
    actions.extend(knowledge_review_actions(plan.get("knowledge_retrieval")))
    statuses = {r["status"] for r in results}
    return {"version": VERSION, "as_of": as_of, "sector": plan["sector"],
            "status": "blocked" if "blocked" in statuses else "needs_evidence" if "unresolved" in statuses else "ready_for_review",
            "selected_count": len(results), "results": results, "actions": actions,
            "not_selected": [{"method_id": mid, "status": "not_applicable", "reason": "本次未選用；不表示方法普遍不適用。"}
                             for mid in _CATALOG if mid not in ids],
            "catalog_sha256": _hash(_CATALOG), "source_fingerprint": _hash([smap[sid] for sid in sorted(smap)]),
            "input_sha256": _hash({"plan": plan, "case_data": _method_inputs(case_data), "as_of": as_of}),
            "attribution": _ATTRIBUTION,
            "limitations": ["pass 僅表示列出的機械核對通過，不證明來源語義、因果、方法有效或投資成功。",
                            "規則選法需要人工覆核；未自行上網補證，缺失資料會列為研究動作。",
                            "原分析師觀點與本次研究須分開評分，歷史教材不作事前績效。"]}


def _method_inputs(case):
    """Exclude saved result/identity metadata so registration and replay agree."""
    result = {key: deepcopy(case.get(key)) for key in
              ("sector", "as_of", "deadline", "metrics", "invalidation", "method_evidence")}
    company = case.get("company_model")
    if isinstance(company, dict):
        result["company_model"] = deepcopy(company.get("spec", company))
    expectations = case.get("expectations", [])
    if isinstance(expectations, dict):
        expectations = [expectations]
    result["expectations"] = [deepcopy(item.get("spec", item)) for item in expectations]
    return result


def _financial_check(mid, run, payload, case, as_of):
    # The finance engine validates raw inputs and recomputes all outputs. Never
    # trust a result cached in case_data or a caller's 'verified' flag.
    from .research_valuation import analyze_company, compare_expectations
    sources = list(run.sources.values())
    if mid == "wk01":
        items = run.need(case.get("expectations"), "事件前基準與新實績／情境的比較輸入")
        if isinstance(items, dict):
            items = [items]
        outputs = []
        for item in items:
            if not isinstance(item, dict):
                raise ValueError("預期比較項目必須為物件")
            value = compare_expectations(item.get("spec", item), sources, as_of)
            outputs.append(value)
            run.actions.append({"action": "recompute_expectation_comparison", "input_hash": value.get("input_hash"),
                                "metric": value.get("metric"), "period": value.get("period")})
        has_consensus = any(item.get("consensus_status") == "available" for item in outputs)
        result = {"comparisons": outputs, "market_consensus_available": has_consensus,
                  "interpretation": "公司指引、自設情境與市場共識分開；價差本身不證明錯價。"}
        if not has_consensus:
            result.update(_status="unresolved", gap="已完成可用基準比較，但缺少同時點的真正分析師共識，不能宣稱市場預期差。")
        return result
    packet = run.need(case.get("company_model"), "可重算的公司模型 company_model.spec")
    if not isinstance(packet, dict):
        raise ValueError("公司模型必須為物件")
    model = analyze_company(packet.get("spec", packet), sources, as_of)
    run.actions.append({"action": "recompute_company_model", "input_hash": model.get("input_hash"),
                        "company": model.get("company"), "base_period": model.get("base_period")})
    if mid == "wk04":
        trace = run.need(model.get("trace"), "公司數值核對軌跡")
        return {"numeric_fields_checked": len(trace),
                "assumption_fields": [item.get("field") for item in trace if item.get("assumption")],
                "source_fields": [item.get("field") for item in trace if item.get("source_ids")],
                "derived_fields": [item.get("field") for item in trace if item.get("derivation")],
                "source_hashes": model.get("source_hashes"),
                "interpretation": "數值、倍率與引文機械核對已重跑；分部、會計語義與圖像仍需人工覆核。"}
    if mid == "wk05":
        cash = model.get("base", {}).get("cash")
        gaps = [{"period": row["period"], "forecast_fcff": row["fcff"],
                 "modeled_cash_gap": max(-row["fcff"], 0)} for row in model["forecasts"]]
        run.compute("未融資營運投資缺口", gaps, "modeled_cash_gap = max(−forecast_FCFF, 0)；未包含融資、股息及其他資本權利，不等同全部外部融資需求")
        chain = payload.get("payer_chain", [])
        if not isinstance(chain, list):
            raise ValueError("付款鏈必須為清單")
        linked = []
        for link in chain:
            if not isinstance(link, dict):
                raise ValueError("付款鏈項目必須為物件")
            payer, payee = run.need(link.get("payer"), "付款者"), run.need(link.get("payee"), "收款者")
            if payer == payee:
                raise ValueError("付款者和收款者不能相同")
            if link.get("funding_type") not in {"operating_cash", "debt", "equity", "unknown"}:
                raise ValueError("付款來源須區分營運、借貸、股權或未知")
            ids = run.cite(link, payer + " → " + payee)
            linked.append({"payer": payer, "payee": payee, "funding_type": link["funding_type"], "source_ids": ids})
        terminal = payload.get("end_customer")
        result = {"base_cash": cash, "forecast_cash_gaps": gaps, "payer_chain": linked,
                  "interpretation": "供應商的FCFF及公司現金不證明最終客戶的可持續付款能力。"}
        requirement = payload.get("return_requirement")
        gaps_remaining = []
        if not chain or not terminal:
            gaps_remaining.append("付款鏈或獨立終端客戶支付證據")
        else:
            result["end_customer_source_ids"] = run.cite(terminal, "獨立終端客戶付款證據")
            if any(link["funding_type"] == "unknown" for link in chain):
                gaps_remaining.append("付款鏈中的資金來源")
        if requirement:
            if not isinstance(requirement, dict):
                raise ValueError("資本回報要求必須為物件")
            scope = run.need(requirement.get("scope"), "投入資本範圍（不可把年度CapEx當資本存量）")
            capital = run.fact(requirement.get("invested_capital"), "投入資本存量", allow_assumption=True)
            roic = run.fact(requirement.get("required_roic"), "要求年度資本回報", allow_assumption=True)
            margin = run.fact(requirement.get("after_tax_operating_margin"), "稅後營業利潤率", allow_assumption=True)
            if requirement["invested_capital"]["unit"] != model["currency"]:
                raise ValueError("投入資本與公司模型貨幣不一致")
            _same([requirement["required_roic"], requirement["after_tax_operating_margin"]])
            if requirement["required_roic"]["unit"] != "ratio" or capital <= 0 or roic <= 0 or not 0 < margin <= 1:
                raise ValueError("資本回報及稅後利潤率需要正的ratio，資本存量須為正")
            result["capital_return_check"] = run.compute("投入反推必要年度收入",
                {"scope": scope, "invested_capital": float(capital), "required_roic": float(roic),
                 "after_tax_operating_margin": float(margin), "required_annual_revenue": float(capital * roic / margin),
                 "return_period": requirement["required_roic"]["period"], "currency": model["currency"]},
                "required_annual_revenue = invested_capital_stock × required_annual_ROIC / after_tax_operating_margin；條件式情境，非回報保證")
        else:
            result["capital_return_check"] = {"status": "missing", "reason": "需要明確投入資本存量、要求年度回報及稅後利潤率。"}
            gaps_remaining.append("投入資本存量與回報要求的反推")
        if gaps_remaining:
            result.update(_status="unresolved", gap="公司現金情境已重算；待補：" + "、".join(gaps_remaining) + "。")
        return result
    if mid == "wk07":
        forecasts = run.need(model.get("forecasts"), "盈利與現金流橋")
        bridges = []
        for row in forecasts:
            expected = (Decimal(str(row["nopat"])) + Decimal(str(row["depreciation_amortization"]))
                        - Decimal(str(row["capital_expenditure"])) - Decimal(str(row["change_working_capital"])))
            if abs(expected - Decimal(str(row["fcff"]))) > max(Decimal(".01"), abs(expected) * Decimal("1e-9")):
                raise ValueError("重算後的現金流橋不平衡")
            if row["diluted_shares"] <= 0:
                raise ValueError("稀釋後股數必須為正")
            bridges.append({"period": row["period"], "ebit": row["ebit"], "nopat": row["nopat"],
                            "fcff": row["fcff"], "diluted_shares": row["diluted_shares"]})
        valuation = model["valuation"]
        return run.compute("盈利現金與每股估值橋", {"base_reconciliation": model.get("base_reconciliation"),
                           "forecasts": bridges, "net_debt": valuation["net_debt"],
                           "equity_value": valuation["equity_value"], "per_share_value": valuation["per_share"]},
                           "FCFF=NOPAT+D&A−CapEx−ΔNWC；equity=enterprise−net_debt；每股DCF不等同EPS")
    if mid == "wk08":
        valuation = model["valuation"]
        run.need(case.get("invalidation"), "估值研究的撤回條件")
        deadline = date.fromisoformat(run.need(case.get("deadline"), "研究期限"))
        if deadline < run.cutoff.date():
            raise ValueError("估值研究期限已早於截止日")
        result = {"valuation": valuation, "scenarios": [{"name": item["name"], "valuation": item["valuation"]}
                  for item in model.get("scenarios", [])], "reverse_valuation": model.get("reverse_valuation"),
                  "deadline": deadline.isoformat(),
                  "interpretation": "估值情境不是買點或概率；不能由上行空間推出勝率、倉位或進出場。"}
        run.actions.append({"action": "compare_valuation_with_price", "price_date": valuation.get("price_date"),
                            "upside_ratio": valuation.get("upside_ratio")})
        if len(result["scenarios"]) < 3:
            result.update(_status="unresolved", gap="估值已重算，但至少還需兩個有理由的替代情境檢查下行與上行。")
        return result
    raise ValueError("未知財務方法")
