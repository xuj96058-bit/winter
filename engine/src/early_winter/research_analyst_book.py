"""Append executable analyst procedures to the existing book with teacher lineage."""
from contextlib import closing
import hashlib
import sqlite3
from pathlib import Path

from .research_book import _append, _json, _record, CANONICAL_SOURCE_ID

ANALYST_RELEASE = "analyst-procedures-v2"
TEACHER_SOURCES = {"a1fc0fa8-549f-4d0b-9900-5a1fae024046", "b280e137-12ba-4e31-9f23-888c71d0484f"}


def import_analyst_methods(knowledge_db):
    from .research_methods import method_catalog
    path = Path(knowledge_db).resolve()
    originals = {}
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        for method in method_catalog():
            mid = method["parent_memory_id"]
            row = db.execute("SELECT raw FROM notes WHERE id=? AND deleted_at IS NULL", (mid,)).fetchone()
            owners = {r[0] for r in db.execute("SELECT source_id FROM knowledge_memory_sources WHERE note_id=?", (mid,))}
            if not row or not owners.intersection(TEACHER_SOURCES):
                raise ValueError(f"找不到原分析師方法K{mid}，不建立無來源的方法。")
            originals[mid] = {"memory_id": mid, "source_ids": sorted(owners.intersection(TEACHER_SOURCES)),
                              "text_sha256": hashlib.sha256(row[0].encode("utf-8")).hexdigest()}
    records = []
    for method in method_catalog():
        provenance = originals[method["parent_memory_id"]]
        text = ("分析師方法執行程序｜" + method["title"] + "\n" +
                "本程序依既有William Kong／牆街研究猿蒸餾方法實作；屬整理者操作化，非作者逐字演算法。\n" +
                _json({"procedure": method, "teacher_provenance": provenance}) +
                "\n執行狀態只代表所列證據與算式的檢查結果；缺資料維持待查，不能視為因果、交易或獲利已被證明。")
        records.append(_record(f"{ANALYST_RELEASE}:method:{method['id']}", "執行程序｜" + method["title"],
            text, method["title"] + "；以明確輸入、計算及缺口記錄落實原方法。",
            "按事件內容選擇適用方法；每個事實必須有可用時間、原文定位和口徑。",
            "規則選法與數字核對仍需研究者審閱；不是作者已公開的完整算法，不代表已驗證投資優勢。",
            "將新事件的研究步驟及覆盤錯誤連回原方法，保留反例與後續修訂。"))
    receipt = _append(path, records)
    mapping = {row["key"].rsplit(":", 1)[-1]: row["memory_id"] for row in receipt["records"]}
    with closing(sqlite3.connect(path)) as db, db:
        for method in method_catalog():
            db.execute("INSERT OR IGNORE INTO knowledge_parents(note_id,parent_note_id) VALUES(?,?)",
                       (mapping[method["id"]], method["parent_memory_id"]))
    receipt["method_mapping"] = {key: f"K{mid}" for key, mid in mapping.items()}
    return receipt


def analyst_parents(path, case):
    selected = case.get("analyst_methods", {}).get("plan", {}).get("selected", [])
    ids = [item["method_id"] for item in selected]
    with closing(sqlite3.connect(path)) as db:
        rows = [db.execute("SELECT note_id FROM knowledge_book_update_keys WHERE canonical_source_id=? AND update_key=?",
                           (CANONICAL_SOURCE_ID, f"{ANALYST_RELEASE}:method:{mid}")).fetchone() for mid in ids]
    if any(r is None for r in rows):
        raise ValueError("請先匯入這次研究選用的分析師執行程序。")
    return [r[0] for r in rows]


def compact_analysis(case):
    """Book holds readable results plus hashes; full input evidence remains in ledger."""
    from .research_book import _digest
    content = {key: case.get(key) for key in ("analyst_profile", "research_brief") if case.get(key)}
    if case.get("company_model"):
        packet = case["company_model"]
        result = packet["result"]
        forecast_fields = {"period", "period_start", "period_end", "revenue", "ebit", "nopat", "depreciation_amortization",
                           "capital_expenditure", "change_working_capital", "fcff", "diluted_shares"}
        content["company_model"] = {"spec_sha256": _digest(packet["spec"]),
            "result_sha256": _digest(result), "base": result["base"],
            "forecasts": [{k: v for k, v in row.items() if k in forecast_fields} for row in result["forecasts"]],
            "valuation": result["valuation"], "reverse_valuation": result["reverse_valuation"],
            "scenarios": [{"name": s["name"], "per_share": s["valuation"]["per_share"],
                "upside_ratio": s["valuation"]["upside_ratio"]} for s in result["scenarios"]],
            "assumptions": {"Y1": packet["spec"]["forecasts"][0]["inputs"],
                            "valuation": packet["spec"]["valuation"]},
            "limitations": result["limitations"]}
    if case.get("expectations"):
        content["expectations"] = [{"spec_sha256": _digest(p["spec"]), "result_sha256": _digest(p["result"]),
            "result": {k: v for k, v in p["result"].items() if k not in {"trace", "source_hashes", "limitations"}}} for p in case["expectations"]]
    if case.get("analyst_methods"):
        packet = case["analyst_methods"]
        content["analyst_methods"] = {"catalog_sha256": packet["plan"].get("catalog_sha256"),
            "result_sha256": _digest(packet["result"]), "status": packet["result"]["status"],
            "results": [{"method_id": r["method_id"], "status": r["status"],
                         "checks": r["checks"]} for r in packet["result"]["results"]]}
    if case.get("peer_comparison"):
        packet = case["peer_comparison"]
        content["peer_comparison"] = {"spec_sha256": _digest(packet["spec"]), "result_sha256": _digest(packet["result"]),
            "result": {k: v for k, v in packet["result"].items() if k != "trace"}}
    content["full_record"] = "完整輸入、方法檢查、來源快照及圖片檔案雜湊保存於同版本research.sqlite3，亦可從研究頁匯出。"
    return content
