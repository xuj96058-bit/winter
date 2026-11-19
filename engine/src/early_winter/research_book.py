"""Append research procedures, frozen cases and verified reviews to the one book.

This module does not call a model or create a book. Callers stage against a backup
and verify the live baseline before applying. Existing append keys retain exact
payload identity, and the knowledge store marks its summary stale on additions.
"""
from __future__ import annotations

from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3

from memory_training.knowledge_store import KnowledgeStore
from .workbench.knowledge_learning import validate_understanding

CANONICAL_SOURCE_ID = "d7bbab40-ec0b-4e78-bb8c-6d3ce1f5c674"
RELEASE = "cross-news-research-v1"
POLICY = Path(__file__).resolve().parents[2] / "memory_training/private/research_book_manifest.json"


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, indent=2, allow_nan=False)


def _digest(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def _append_digest(value):
    # Exact encoding used by the established canonical-book append CLI.
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":")).encode()).hexdigest()


def _required(value, label):
    if not isinstance(value, str) or not value.strip():
        raise ValueError(f"缺少{label}")
    return value


def _time(value):
    parsed = datetime.fromisoformat(_required(value, "時間").replace("Z", "+00:00"))
    if parsed.tzinfo is None:
        raise ValueError("研究時間必須包含時區")
    return parsed


def _check_book(path):
    path = Path(path)
    if not path.is_file():
        raise ValueError("固定研究書籍尚未存在；不會建立另一個知識庫")
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        try:
            row = db.execute("SELECT kind,status FROM knowledge_sources WHERE id=?",
                             (CANONICAL_SOURCE_ID,)).fetchone()
        except sqlite3.OperationalError as exc:
            raise ValueError("此資料庫沒有固定研究書籍") from exc
    if not row or row != ("book", "ready"):
        raise ValueError("固定研究書籍不存在、已刪除或不可用；不會另建書籍")
    if not POLICY.is_file():
        raise ValueError("固定研究書籍設定尚未安裝")
    policy = json.loads(POLICY.read_text(encoding="utf-8-sig"))
    if policy.get("canonical_source_id") != CANONICAL_SOURCE_ID:
        raise ValueError("固定書籍設定不一致")


def _manifest(sources):
    """Store provenance, including original image identity, without claiming sight."""
    if not isinstance(sources, list) or not sources:
        raise ValueError("研究缺少已保存的來源快照")
    result = []
    seen = set()
    for source in sources:
        sid = _required(source.get("id"), "來源ID")
        if sid in seen:
            raise ValueError("來源快照ID重複")
        seen.add(sid)
        text = _required(source.get("text"), "來源文字")
        sha = hashlib.sha256(text.encode("utf-8")).hexdigest()
        attachments = []
        for attachment in source.get("attachments", []):
            item = dict(attachment)
            if not re.fullmatch(r"[a-fA-F0-9]{64}", str(item.get("sha256", ""))):
                raise ValueError("圖片追溯缺少有效SHA256")
            if item.get("path"):
                image = Path(item["path"])
                if not image.is_file() or hashlib.sha256(image.read_bytes()).hexdigest() != item["sha256"].lower():
                    raise ValueError("來源圖片已遺失或內容與保存雜湊不符")
            item.setdefault("review_status", "not_visually_reviewed")
            attachments.append(item)
        result.append({key: source.get(key) for key in
                       ("id", "title", "url", "published_at", "available_at", "captured_at", "origin_id")}
                      | {"text_sha256": sha, "attachments": attachments,
                         "text_scope": "完整來源文字保存在研究資料庫的不可變來源快照；本記憶保留定位與雜湊。"})
    return result


def _record(key, title, text, summary, conditions, limitations, research_use):
    if len(text) > 24000:
        raise ValueError("研究卡超過單條記憶上限；請縮小來源範圍，不能靜默截斷追溯")
    return {"key": key, "title": title[:200], "text": text,
            "understanding": {"summary": summary[:600], "conditions": conditions[:800],
                              "limitations": limitations[:800], "research_use": research_use[:800],
                              "source_quote": text.splitlines()[0][:1200]}}


def _preflight(path, records):
    """Reject an entire batch before the legacy append helper starts writing."""
    _check_book(path)
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        has_keys = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_book_update_keys'").fetchone()
        if has_keys:
            for row in records:
                old = db.execute("SELECT canonical_source_id,payload_sha256 FROM knowledge_book_update_keys WHERE update_key=?",
                                 (row["key"],)).fetchone()
                if old and old != (CANONICAL_SOURCE_ID, _append_digest(row)):
                    raise ValueError("既有研究版本內容已變更；請保存新版本，不能覆寫原判斷")


def _append(path, records):
    path = Path(path).resolve()
    _preflight(path, records)
    if not records or len({r["key"] for r in records}) != len(records):
        raise ValueError("追加批次的版本key缺少或重複")
    for row in records:
        if not 0 < len(row["key"]) <= 500 or not 0 < len(row["title"]) <= 200 or not 0 < len(row["text"]) <= 24000:
            raise ValueError("研究記憶長度無效")
        validate_understanding(row["understanding"], row["text"])
    store = KnowledgeStore(path)
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE IF NOT EXISTS knowledge_book_update_keys ("
                   "update_key TEXT PRIMARY KEY,canonical_source_id TEXT NOT NULL REFERENCES knowledge_sources(id),"
                   "note_id INTEGER NOT NULL REFERENCES notes(id),payload_sha256 TEXT NOT NULL,created_at TEXT NOT NULL)")
    saved = []
    for row in records:
        with closing(sqlite3.connect(path)) as db:
            old = db.execute("SELECT canonical_source_id,note_id,payload_sha256 FROM knowledge_book_update_keys WHERE update_key=?", (row["key"],)).fetchone()
        reused = bool(old)
        if old:
            if old[0] != CANONICAL_SOURCE_ID or old[2] != _append_digest(row):
                raise ValueError("研究key內容衝突")
            mid = old[1]
        else:
            matches = [m for m in store.source_detail(CANONICAL_SOURCE_ID)["memories"]
                       if m["title"] == row["title"] and m["text"] == row["text"]]
            if len(matches) > 1:
                raise ValueError("重複研究內容需要先核對")
            note = matches[0] if matches else store.add_memory(CANONICAL_SOURCE_ID, row["text"], title=row["title"])
            mid, reused = note["id"], bool(matches)
            with closing(sqlite3.connect(path)) as db, db:
                db.execute("INSERT INTO knowledge_book_update_keys VALUES(?,?,?,?,?)", (row["key"], CANONICAL_SOURCE_ID,
                           mid, _append_digest(row), datetime.now(timezone.utc).isoformat()))
        note = store.memory_detail(mid)["memory"]
        if note["text"] != row["text"] or CANONICAL_SOURCE_ID not in note["source_ids"]:
            raise ValueError("已保存記憶內容或書籍歸屬已變更")
        if note["learning"]["status"] == "ready":
            if note["learning"]["body"] != row["understanding"]:
                raise ValueError("已保存理解不同，需要明確修訂")
        else:
            ticket = store.begin_memory_learning(mid)
            store.complete_memory_learning(ticket, row["understanding"], metadata={"author": "Earlywinter research workflow",
                "generation_method": "deterministic_evidence_summary", "update_key": row["key"], "model_api_called": False,
                "canonical_book": True})
        saved.append({"key": row["key"], "memory_id": mid, "reused": reused})
    return {"canonical_source_id": CANONICAL_SOURCE_ID, "records": saved,
            "added_count": sum(not r["reused"] for r in saved), "reused_count": sum(r["reused"] for r in saved),
            "summary_needs_refresh": store.source_detail(CANONICAL_SOURCE_ID)["source"]["learning"]["status"] != "ready",
            "release": RELEASE, "model_api_calls": 0}


def _parents(path, child, parent_ids):
    """Only new research notes gain links; original methods and images stay intact."""
    with closing(sqlite3.connect(path)) as db, db:
        for pid in set(parent_ids):
            if pid == child:
                continue
            row = db.execute("SELECT 1 FROM knowledge_memory_sources s JOIN notes n ON n.id=s.note_id "
                             "WHERE s.note_id=? AND s.source_id=? AND n.deleted_at IS NULL",
                             (pid, CANONICAL_SOURCE_ID)).fetchone()
            if not row:
                raise ValueError(f"方法或父記憶K{pid}不屬於此書的有效記憶")
            db.execute("INSERT OR IGNORE INTO knowledge_parents(note_id,parent_note_id) VALUES(?,?)", (child, pid))


def _workflow_parents(path, sector):
    """Link implementation procedures without changing the registered method list."""
    sector_key = {"ai_infrastructure": "ai-capacity-cash", "consumer_retail": "retail-volume-mix"}.get(sector)
    if not sector_key:
        raise ValueError("未知研究行業，不能推定使用的方法程序")
    keys = [f"{RELEASE}:method:{key}" for key in ("evidence-clock", sector_key, "frozen-review")]
    with closing(sqlite3.connect(path)) as db:
        try:
            rows = [db.execute("SELECT note_id FROM knowledge_book_update_keys WHERE update_key=? AND canonical_source_id=?",
                               (key, CANONICAL_SOURCE_ID)).fetchone() for key in keys]
        except sqlite3.OperationalError as exc:
            raise ValueError("請先使用import_methods匯入同本研究流程方法，再同步研究卡") from exc
    if any(row is None for row in rows):
        raise ValueError("請先使用import_methods匯入同本研究流程方法，再同步研究卡")
    return [row[0] for row in rows]


def _price_summary(review):
    """Recalculate price windows; keep compact results and immutable-input hashes."""
    price = review.get("price_evaluation")
    if price is None:
        return None
    if not isinstance(price, dict) or not isinstance(price.get("inputs"), dict):
        raise ValueError("價格覆盤缺少可重算的inputs")
    inputs = price["inputs"]
    required = {"stock", "benchmark", "sector_benchmark", "publication_date", "as_of"}
    if not required.issubset(inputs) or set(inputs) - required - {"windows"}:
        raise ValueError("價格覆盤inputs欄位不完整或未知")
    if _time(inputs["as_of"]) > _time(review["observed_at"]):
        raise ValueError("價格覆盤截止時間不能晚於本次覆盤時間")
    from .research_prices import evaluate_price_windows
    result = evaluate_price_windows(**inputs)
    if price.get("result") != result:
        raise ValueError("價格覆盤結果與原始價格重算不符")
    provenance = price.get("provenance", {})
    if not isinstance(provenance, (dict, list)):
        raise ValueError("價格資料來源追溯必須是物件或陣列")

    def verify_files(item):
        if isinstance(item, dict):
            if "path" in item:
                sha = item.get("sha256")
                if not isinstance(sha, str) or not re.fullmatch(r"[a-fA-F0-9]{64}", sha):
                    raise ValueError("原始價格檔案追溯缺少SHA256")
                file = Path(item["path"])
                if not file.is_file() or hashlib.sha256(file.read_bytes()).hexdigest() != sha.lower():
                    raise ValueError("原始價格檔案已遺失或雜湊不符")
            for value in item.values():
                verify_files(value)
        elif isinstance(item, list):
            for value in item:
                verify_files(value)

    verify_files(provenance)
    return {"result": result, "inputs_sha256": _digest(inputs), "provenance": provenance,
            "provenance_sha256": _digest(provenance),
            "full_inputs_location": "完整價格序列保存在此review的不可變price_evaluation.inputs中。",
            "evaluation_scope": "price_observations_only_not_business_verdict"}


def method_records():
    methods = [
        ("evidence-clock", "跨新聞來源獨立性與證據時鐘",
         "先記錄原始披露、發布時間、可用時間、取得時間、原文雜湊及圖片位置。以原始公告識別去除轉載；不同公司同談AI只構成搜尋線索。僅使用截止時點已可知的材料，逐段記錄傳導機制與反證。歷史重播與事前研究分開計數。",
         "至少兩個不同原始披露，且共同驅動因素與業務關係有來源；來源可追溯及有含時區的時間。",
         "兩個披露可以來自同一公司，不能因此稱為兩家獨立機構確認；規則產生的線索仍需核對。未知發布時間採保守可用時間。"),
        ("ai-capacity-cash", "AI基礎設施：需求到交付、盈利與現金的量化",
         "以基準收入、受影響業務份額、需求增長及實現比例推算收入增量，再扣除增量費用、資本開支與營運資金。保存每個值的幣別、期間、來源或明示情境假設；計算由程式完成。比較容量上線、交付和現金回收，避免把資本支出直接等同回報。",
         "同期間、同幣別的基準與量化輸入可核查；增量利潤率、費用、capex與營運資金有來源或明示假設。",
         "此簡化模型不是完整三表或DCF；現金流結果為稅前未融資代理量，不能直接視作公司披露FCF或股票目標價。"),
        ("retail-volume-mix", "消費零售：交易量、客單價、組合與毛利橋",
         "以同店份額、交易量和客單價的乘法拆解同店增長，再單列新增面積與非同店貢獻。將收入與毛利率變化分開，扣除履約與營運費用，再追蹤庫存、回款和資本開支。保留同比/環比、含燃油/不含燃油、報告/固定匯率及GAAP/調整後口徑。",
         "公司和分部邊界一致；基準收入、量價、毛利與營運資金輸入明示來源及假設。",
         "不同零售商的渠道與會員/廣告商業模式不能直接互換；公司指引不能冒充市場共識，單季毛利改善不保證全年復甦。"),
        ("frozen-review", "事前研究卡、到期核驗與成敗蒸餾",
         "保存不可覆寫的假說、反方、具體量化門檻、截止時間、原定期限、撤回條件與來源快照。修正建立新版本；到期用同標的、同指標、同期間、同單位的後續披露逐項核驗。資料不足維持pending，尚未到期維持provisional。業務結果、股價及因果分開；按資料/機制/幅度/時間/預期比較分類修正。",
         "研究卡已保存原版本；驗證來源晚於研究截止時點且不晚於覆盤時點；原定條件與觀察一一對應。",
         "歷史案例是開發教材而非模型當年預測；多個觀察窗口不增加獨立事件數；已實作程序不等於已證明投資有效。"),
    ]
    rows = []
    for key, name, procedure, conditions, limitations in methods:
        text = f"研究流程方法｜{name}\n狀態：已實作工作流程；尚未驗證投資超額收益。\n版本：{RELEASE}\n操作：{procedure}\n適用條件：{conditions}\n限制：{limitations}\n追溯：本方法來自使用者確認的跨新聞研究升級要求與本機可重算流程，屬整理者新增程序，非外部機構原文。"
        rows.append(_record(f"{RELEASE}:method:{key}", name, text, procedure, conditions,
                            limitations, "用於選擇研究步驟、核對必要證據及保留可被推翻的判斷；不得據此提高勝率評分。"))
    return rows


def import_methods(knowledge_db):
    """Append four operational procedures without replacing the existing 18 methods."""
    receipt = _append(knowledge_db, method_records())
    receipt["method_ids"] = [f"K{row['memory_id']}" for row in receipt["records"]]
    receipt["constellation_changed"] = False
    return receipt


def refresh_book_summary(knowledge_db):
    """Preserve the previous synthesis and append an evidence-backed release index.

    The previous complete body is retained in managed summary metadata. Repeated
    calls with unchanged ready memories are no-ops, including their timestamps.
    """
    from .workbench.knowledge_learning import validate_summary
    path = Path(knowledge_db).resolve()
    _check_book(path)
    store = KnowledgeStore(path)
    detail = store.source_detail(CANONICAL_SOURCE_ID)
    learning = detail["source"]["learning"]
    ready = [m for m in detail["memories"] if m["learning"]["status"] == "ready"]
    fingerprint = _digest([(m["id"], m["revision"], m["learning"]["body"]) for m in ready])
    meta = learning.get("metadata", {})
    if learning["status"] == "ready" and meta.get("research_workflow_fingerprint") == fingerprint:
        return {"canonical_source_id": CANONICAL_SOURCE_ID, "reused": True,
                "ready_count": len(ready), "total_count": len(detail["memories"]), "model_api_calls": 0}
    prior = meta.get("research_workflow_base_summary") or learning.get("body") or {}
    allowed = {m["id"] for m in ready}
    with closing(sqlite3.connect(path)) as db:
        rows = db.execute("SELECT note_id FROM knowledge_book_update_keys WHERE canonical_source_id=? AND update_key LIKE ? ORDER BY note_id",
                          (CANONICAL_SOURCE_ID, RELEASE + ":%")).fetchall()
    new_ids = [r[0] for r in rows if r[0] in allowed]
    if not new_ids:
        raise ValueError("沒有本次已完成理解的研究記憶，不能宣告摘要已更新")
    themes = list(prior.get("themes", []))
    if len(themes) >= 8:
        raise ValueError("原摘要已有八個主題，需要明確重新整理；未截斷原主題")
    themes.append({"title": "跨新聞研究與量化覆盤", "text":
                   "新增來源去重與證據時鐘、AI需求到容量及現金轉換、零售量價組合與毛利橋、不可覆寫研究卡與到期核驗程序。"
                   "研究卡保存來源雜湊、圖片位置、數量模型及情境假設；覆盤重新計算同口徑指標，未到期或缺證據維持待驗。"
                   "歷史重播只作開發教材，不是事前預測或投資勝率。此處引用代表記憶，完整批次以保存版本key追溯。",
                   "memory_ids": new_ids[:16]})
    with closing(sqlite3.connect(path)) as db:
        analyst_rows = db.execute("SELECT note_id FROM knowledge_book_update_keys WHERE canonical_source_id=? AND update_key LIKE ? ORDER BY note_id",
                                 (CANONICAL_SOURCE_ID, "analyst-procedures-v2:%")).fetchall()
        analyst_rows += db.execute("SELECT k.note_id FROM knowledge_book_update_keys k JOIN notes n ON n.id=k.note_id "
            "WHERE k.canonical_source_id=? AND k.update_key LIKE ? AND n.raw LIKE ? ORDER BY k.note_id",
            (CANONICAL_SOURCE_ID, RELEASE + ":case:%", '%"analyst_profile": "william_ape_v2"%')).fetchall()
    analyst_ids = [r[0] for r in analyst_rows if r[0] in allowed]
    if analyst_ids:
        if len(themes) >= 8:
            raise ValueError("摘要主題已滿，需要保留原文後明確重新整理。")
        themes.append({"title": "William／Ape方法執行、公司模型與估值", "text":
            "將原11個蒸餾方法接成規則選法、證據請求、數值核驗及停止條件；程序連回原方法記憶。"
            "公司模型分開已披露基準與前瞻假設，計算收入、營業利潤、營運資金、資本開支及FCFF；以DCF及價格隱含假設檢查估值。"
            "公司指引與分析師共識分開，缺失不補造；新研究在當下保存，未到期不形成勝負。完整研究與方法執行保存在原研究卡版本。",
            "memory_ids": analyst_ids[:16]})
    body = {"summary": ("先前版本摘要（其中計數屬當時記錄）：" + prior.get("summary", "尚無先前摘要。") +
                        f"\n本次研究流程更新後，全書共有{len(detail['memories'])}條記憶，{len(ready)}條理解就緒。新增程序、分析師方法執行及研究版本見後續主題。"),
            "themes": themes,
            "limitations": ("先前版本限制（其中計數屬當時記錄）：" + prior.get("limitations", "先前無摘要；來源範圍以各記憶為準。") +
                             "\n本次新增的是可重算流程與研究記錄，沒有訓練模型權重、呼叫模型API或證明超額收益；圖片閱讀狀態仍按原記憶保留。")}
    validate_summary(body, allowed)
    ticket = store.begin_source_summary(CANONICAL_SOURCE_ID)
    result = store.complete_source_summary(ticket, body, metadata={
        "generation_method": "preserved_synthesis_plus_deterministic_release_index", "model_api_called": False,
        "research_workflow_base_summary": prior, "research_workflow_fingerprint": fingerprint,
        "release": RELEASE, "complete_release_memory_ids": new_ids,
        "analyst_release_memory_ids": analyst_ids,
        "research_analyst_v2_prior_summary": meta.get("research_analyst_v2_prior_summary") or (learning.get("body") if analyst_ids else None)})
    return {"canonical_source_id": CANONICAL_SOURCE_ID, "reused": False, "status": result["learning"]["status"],
            "ready_count": len(ready), "total_count": len(detail["memories"]), "model_api_calls": 0}


def sync_research_case(knowledge_db, case, reviews=()):
    """Append exact case/review versions; recompute outcomes before distilling lessons."""
    path = Path(knowledge_db).resolve()
    _check_book(path)
    case_id = _required(case.get("id"), "已保存研究ID")
    version = case.get("version")
    if isinstance(version, bool) or not isinstance(version, int) or version < 1:
        raise ValueError("只可同步已保存的研究版本")
    if case.get("mode") not in {"historical_replay", "prospective"}:
        raise ValueError("研究必須標明歷史重播或事前模式")
    cutoff = _time(case.get("as_of"))
    provenance = _manifest(case.get("source_snapshots"))
    source_ids = case.get("source_ids")
    if set(source_ids or []) != {s["id"] for s in provenance}:
        raise ValueError("研究來源清單與保存快照不符")
    for source in provenance:
        if max(_time(source["published_at"]), _time(source.get("available_at") or source["published_at"])) > cutoff:
            raise ValueError("研究來源包含截止時間以後的證據")
    parents = []
    for mid in case.get("method_ids", []):
        if not isinstance(mid, str) or not re.fullmatch(r"K[1-9][0-9]*", mid):
            raise ValueError("方法ID必須引用已保存的K記憶")
        parents.append(int(mid[1:]))
    workflow_parents = _workflow_parents(path, case.get("sector")) if not parents else []
    parents += workflow_parents
    if case.get("analyst_profile") == "william_ape_v2":
        from .research_analyst_book import analyst_parents
        from .research_workflow import analyze_case
        recalculated = analyze_case(case, case["source_snapshots"], knowledge_db_path=path)
        for field in ("company_model", "expectations", "analyst_methods", "peer_comparison"):
            if recalculated.get(field) != case.get(field):
                raise ValueError("分析師研究結果與保存來源重算不符：" + field)
        parents += analyst_parents(path, case)
    # Validate parents before creating notes, avoiding a partially linked batch.
    detail = KnowledgeStore(path).source_detail(CANONICAL_SOURCE_ID)
    valid = {m["id"] for m in detail["memories"]}
    if not set(parents).issubset(valid):
        raise ValueError("引用方法不屬於固定書籍")
    label = "歷史重播教材（非事前預測）" if case["mode"] == "historical_replay" else "事前研究記錄（尚待結果驗證）"
    body = {k: case.get(k) for k in ("id", "version", "previous_version", "created_at", "sector", "mode", "as_of", "deadline", "hypothesis", "counterargument", "invalidation", "metrics", "model", "method_ids", "status", "source_fingerprint")}
    if case.get("analyst_profile") == "william_ape_v2":
        from .research_analyst_book import compact_analysis
        body["analyst_research"] = compact_analysis(case)
    text = f"{label}｜{case.get('title', case_id)}\n研究內容：\n{_json(body)}\n來源與圖片追溯：\n{_json(provenance)}"
    key = f"{RELEASE}:case:{case_id}:v{version}"
    sections = []
    if len(text) > 24000 and case.get("analyst_profile") == "william_ape_v2":
        analysis = body["analyst_research"]
        for suffix, title, fields in (
            ("reasoning", "跨新聞研究推理", ("research_brief",)),
            ("financial", "財務模型與預期差", ("company_model", "expectations")),
            ("methods-peers", "方法檢查與同行估值", ("analyst_methods", "peer_comparison")),
        ):
            content = {field: analysis[field] for field in fields if field in analysis}
            if content:
                sections.append({"key": key + ":analysis:" + suffix, "title": title, "content": content})
        body["analyst_research"] = {"analyst_profile": "william_ape_v2", "complete_analysis_sha256": _digest(analysis),
            "sections": [{"key": s["key"], "title": s["title"], "sha256": _digest(s["content"])} for s in sections],
            "full_record": analysis["full_record"]}
        text = f"{label}｜{case.get('title', case_id)}\n研究內容：\n{_json(body)}\n來源與圖片追溯：\n{_json(provenance)}"
    records = [_record(key, f"研究v{version}｜{case.get('title', case_id)}", text,
                       f"{label}。假說：{case.get('hypothesis', '')}",
                       f"截至{case['as_of']}；期限{case.get('deadline')}；以保存的指標、反方與撤回條件核對。",
                       "候選研究線索不等於交易建議；模型內assumption=true均為情境假設。完整來源快照位於研究資料庫；圖片閱讀狀態按原記錄保留。",
                       "供後續更新與覆盤逐版本比較，不能以後來結果覆蓋原判斷。")]
    for section in sections:
        records.append(_record(section["key"], f"{section['title']}｜{case.get('title', case_id)}",
            f"{label}｜{section['title']}\n" + _json({"research_case_id": case_id, "version": version,
            "case_key": key, "as_of": case["as_of"], "source_fingerprint": case["source_fingerprint"], **section["content"]}),
            f"{case.get('title', case_id)}；{section['title']}，保留原版本、數值假設與待查項目。",
            "與主研究卡的同版本來源快照及SHA256共同閱讀；後續修訂追加新版本。",
            "模型為明示情境，機械檢查不代表因果或投資結果成立；同行供應商口徑單獨保留。",
            "用於逐版本重算、比較假設與到期覆盤，不能覆寫原始判斷。"))
    review_keys = []
    for review in reviews:
        if review.get("case_id", case_id) != case_id or review.get("version", version) != version:
            raise ValueError("覆盤引用的研究版本不符")
        rid = _required(review.get("id"), "已保存覆盤ID")
        observed = _time(review.get("observed_at"))
        if observed < cutoff:
            raise ValueError("覆盤不能早於事前證據截止時間")
        review_sources = review.get("source_snapshots")
        refs = _manifest(review_sources)
        from .research_engine import evaluate_metrics
        evaluation = evaluate_metrics(case, review.get("observations", []), review_sources, review["observed_at"])
        supplied = review.get("evaluation")
        if supplied is not None and supplied != evaluation:
            raise ValueError("覆盤評估與來源重算結果不符")
        verified = evaluation["status"] == "final" and evaluation["verdict"] in {"supported", "refuted", "mixed"}
        outcome_label = {"supported": "成立條件", "refuted": "失敗修正", "mixed": "部分成立與修正"}.get(evaluation["verdict"], "待驗證") if verified else "待驗證追蹤"
        lesson = review.get("lesson") if verified else "尚未取得到期且完整的核驗結果；不生成成功或失敗結論。"
        if verified:
            _required(lesson, "經核驗的覆盤教訓")
        content = {"research_case_id": case_id, "research_version": version, "review_id": rid,
                   "mode": case["mode"], "observed_at": review["observed_at"], "evaluation": evaluation,
                   "lesson": lesson, "error_type": review.get("error_type", "none"),
                   "source_provenance": refs, "observations": review.get("observations", [])}
        price_summary = _price_summary(review)
        if price_summary is not None:
            content["price_evaluation"] = price_summary
        heading = f"{label}｜{outcome_label}｜{case.get('title', case_id)}"
        raw = heading + "\n" + _json(content)
        rkey = f"{RELEASE}:case:{case_id}:v{version}:review:{rid}"
        records.append(_record(rkey, f"{outcome_label}｜{case.get('title', case_id)}", raw,
                               f"{label}；機械核驗：{evaluation['verdict']}。{lesson}",
                               "只評估原卡所列同標的、同期間、同單位的指標；未成熟項目不判勝負。",
                               "業務指標的成立不能證明股價便宜或因果已確立；歷史重播不計入事前預測成績。",
                               "依原版本及實際後續披露定位資料、機制、幅度、時間或預期比較的錯誤；保留反證與來源圖片。"))
        review_keys.append(rkey)
    receipt = _append(path, records)
    by_key = {r["key"]: r["memory_id"] for r in receipt["records"]}
    _parents(path, by_key[key], parents)
    for section in sections:
        _parents(path, by_key[section["key"]], [by_key[key], *parents])
    for rkey in review_keys:
        _parents(path, by_key[rkey], [by_key[key], *parents])
    receipt.update(case_id=case_id, case_version=version, case_memory_id=by_key[key],
                   analysis_memory_ids=[by_key[s["key"]] for s in sections],
                   review_memory_ids=[by_key[k] for k in review_keys],
                   workflow_method_ids=[f"K{mid}" for mid in workflow_parents],
                   workflow_method_selection="implementation_by_sector_not_user_method_selection" if workflow_parents else "explicit_case_method_ids")
    return receipt
