"""Bounded research functions for the task runner, never arbitrary code tools.

Evidence and receipts returned here belong in the source-managed knowledge
database. This adapter does not save drafts, mutate knowledge, or read secrets.
External retrieval happens only through an explicitly enabled, bounded search.
"""
from __future__ import annotations

from contextlib import closing
from copy import deepcopy
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import re
import sqlite3
from urllib.parse import urlsplit

from .knowledge_chat import build_knowledge_context, validate_source_snapshot
from ..research_methods import method_catalog, execute_method_plan


MAX_EVIDENCE = 24
MAX_TEXT = 10000
MAX_STATE_CHARS = 320000
MAX_SEARCHES = 2
MAX_FETCHES = 6
METHOD_IDS = ["wk%02d" % i for i in range(1, 12)]


def _json(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, allow_nan=False, separators=(",", ":"))


def _hash(value):
    return hashlib.sha256(_json(value).encode("utf-8")).hexdigest()


def experiment_evidence(experiment_id, case_ids):
    from .data import build_context
    text = build_context(Path(__file__).resolve().parents[3], experiment_id, case_ids)
    return dict(id="E1", origin="experiment", kind="backtest_summary", source_ids=[experiment_id],
                title=json.loads(text)["label"], case_ids=list(case_ids), revision=_hash(text), text=text,
                total_chars=len(text), notice="指定策略實驗與方案的摘要，保留回測期間、口徑及限制。")


def _time(value):
    if not isinstance(value, str):
        raise ValueError("時間需為含時區的 ISO 格式。")
    result = datetime.fromisoformat(value.replace("Z", "+00:00"))
    if result.tzinfo is None:
        raise ValueError("時間需包含時區。")
    return result.astimezone(timezone.utc)


def _text_schema(limit, *, minimum=1):
    return {"type": "string", "minLength": minimum, "maxLength": limit}


def _list_schema(items, maximum=24):
    return {"type": "array", "items": items, "maxItems": maximum}


def _definition(name, description, properties):
    return {"type": "function", "name": name, "description": description, "strict": True,
            "parameters": {"type": "object", "properties": properties,
                           "required": list(properties), "additionalProperties": False}}


def _validate(value, schema):
    kind = schema["type"]
    matches = {"string": isinstance(value, str), "integer": type(value) is int,
               "boolean": type(value) is bool, "array": isinstance(value, list),
               "object": isinstance(value, dict)}
    if not matches.get(kind, False):
        raise ValueError("工具參數類型無效。")
    if "enum" in schema and value not in schema["enum"]:
        raise ValueError("工具參數不在允許範圍。")
    if kind == "object":
        if set(value) != set(schema["properties"]):
            raise ValueError("工具參數缺少欄位或含未允許欄位。")
        for key, spec in schema["properties"].items():
            _validate(value[key], spec)
    elif kind == "array":
        if len(value) > schema.get("maxItems", 24):
            raise ValueError("工具清單超過上限。")
        for item in value:
            _validate(item, schema["items"])
    elif kind == "string":
        if not schema.get("minLength", 0) <= len(value) <= schema.get("maxLength", 40000):
            raise ValueError("工具文字參數過長或為空。")
        if schema.get("minLength", 0) and not value.strip():
            raise ValueError("工具文字參數不能只有空白。")
    elif kind == "integer":
        if not schema.get("minimum", 0) <= value <= schema.get("maximum", 10000):
            raise ValueError("工具數值參數超出範圍。")


def _url(value):
    if not isinstance(value, str) or len(value) > 2000:
        return ""
    try:
        parsed = urlsplit(value)
        valid = (parsed.scheme == "https" and parsed.hostname and not parsed.username and not parsed.password
                 and parsed.port in (None, 443))
    except ValueError:
        return ""
    if not valid:
        return ""
    return value


class ResearchTools:
    def __init__(self, knowledge_store, *, source_ids, as_of, news_db_path=None,
                 search_enabled=False, search_api_key="", include_x=False,
                 retrieval_mode=None, state=None, searcher=None, evidence_fetcher=None,
                 financial_news_enabled=False, live_news=False, financial_news_searcher=None, include_relations=True):
        self.knowledge = knowledge_store
        if (not isinstance(source_ids, (list, tuple)) or len(source_ids) > 8
                or any(not isinstance(s, str) or not s or len(s) > 100 for s in source_ids)
                or len(set(source_ids)) != len(source_ids)):
            raise ValueError("請選擇最多八個不重複的知識來源。")
        self.source_ids = list(source_ids)
        self.as_of = _time(as_of).isoformat()
        self.news_db_path = Path(news_db_path) if news_db_path else None
        self.search_enabled = bool(search_enabled)
        self.search_api_key = search_api_key
        self.include_x = bool(include_x)
        self.retrieval_mode = retrieval_mode
        self.include_relations = include_relations
        self._searcher = searcher
        self._evidence_fetcher = evidence_fetcher
        self.financial_news_enabled = bool(financial_news_enabled)
        self.live_news = bool(live_news)
        self._financial_news_searcher = financial_news_searcher
        self.state = deepcopy(state) if state is not None else {
            "version": 1, "evidence": {}, "knowledge_snapshots": [], "search_count": 0,
            "method_runs": [], "searched_queries": [], "fetch_count": 0}
        if (not isinstance(self.state, dict) or self.state.get("version") != 1
                or not isinstance(self.state.get("evidence"), dict)
                or len(self.state["evidence"]) > MAX_EVIDENCE
                or len(_json(self.state)) > MAX_STATE_CHARS):
            raise ValueError("研究工具狀態無效或超過上限。")
        for key in ("knowledge_snapshots", "method_runs", "searched_queries"):
            if not isinstance(self.state.get(key), list):
                raise ValueError("研究工具狀態無效。")
        if type(self.state.get("search_count")) is not int or not 0 <= self.state["search_count"] <= MAX_SEARCHES:
            raise ValueError("研究搜尋次數無效。")
        self.state.setdefault("fetch_count", 0)
        if type(self.state["fetch_count"]) is not int or not 0 <= self.state["fetch_count"] <= MAX_FETCHES:
            raise ValueError("原文讀取次數無效。")

    def definitions(self):
        query = {"query": _text_schema(1200), "limit": {"type": "integer", "minimum": 1, "maximum": 6}}
        result = [
            _definition("search_knowledge", "搜尋使用者選定的書籍、方法、原文與反例。結果區分原文、保存理解和推論；保留引用 ID。", query),
            _definition("search_saved_news", "搜尋已保存新聞的全文；只取截止時間前已發布且已收集的版本。無資料時列缺口。", query),
            _definition("read_source", "讀取已發現的證據 ID，offset 為字元位置。fetch_original=true 僅允許已啟用網絡且 URL 符合既有公開來源白名單；其他搜尋結果仍是摘要。",
                        {"evidence_id": _text_schema(100), "offset": {"type": "integer", "minimum": 0, "maximum": 100000},
                         "max_chars": {"type": "integer", "minimum": 200, "maximum": 6000}, "fetch_original": {"type": "boolean"}}),
            _definition("run_method_checks", "catalog 返回11個分析方法與所需輸入；execute 以已取得的原文和 inputs_json 執行真正的機械核對。inputs_json 是 case_data JSON，僅接受 method_evidence、company_model、expectations、deadline、metrics、invalidation。來源引用必須用 evidence_ids 中的 ID，數字必須有原文摘錄。缺資料可用 {} 取得明確缺口；不可編造數字。",
                        {"mode": {"type": "string", "enum": ["catalog", "execute"]},
                         "sector": {"type": "string", "enum": ["ai_infrastructure", "consumer_retail"]},
                         "method_ids": _list_schema({"type": "string", "enum": METHOD_IDS}, 11),
                         "evidence_ids": _list_schema(_text_schema(100)), "inputs_json": _text_schema(35000)}),
            _definition("save_research_result", "保存有引用的研究草稿並完成任務。正文以 [證據ID] 引用實際取得的材料；citations 列出引用 ID，gaps 保留未解決事項。不得聲稱未執行的計算已完成。",
                        {"title": _text_schema(200), "text": _text_schema(18000),
                         "citations": _list_schema(_text_schema(100)), "gaps": _list_schema(_text_schema(500), 20)}),
        ]
        if self.search_enabled:
            result.insert(2, _definition("search_external_evidence", "針對具體缺口使用 xAI 搜尋；最多兩次，每次最多兩個服務商搜尋步數。結果是未獨立核實的搜尋摘要，不等同已讀原文。",
                                         {"query": _text_schema(1200)}))
        if self.financial_news_enabled:
            from .chat_news import NEWS_TOOL
            result.insert(2, deepcopy(NEWS_TOOL))
        return deepcopy(result)

    def _search_financial_news(self, query, symbols, limit):
        signature = _hash(["financial_news", query.strip().casefold(), symbols])
        if signature in self.state["searched_queries"]:
            return {"evidence": [], "gap": "本次已查詢相同新聞，請使用已取得的證據。"}
        if self.state["search_count"] >= MAX_SEARCHES:
            return {"status": "unavailable", "evidence": [], "gap": "已達本次新聞與補證搜尋上限。"}
        self.state["search_count"] += 1
        self.state["searched_queries"].append(signature)
        searcher = self._financial_news_searcher
        if searcher is None:
            from early_winter.news_evidence import search_research_news
            searcher = search_research_news
        result = searcher(query, symbols=symbols, limit=limit,
            as_of=None if self.live_news else self.as_of, news_db=self.news_db_path,
            search_api_key=self.search_api_key, include_x=self.include_x)
        evidence = []
        for source in result.get("sources", [])[:limit]:
            url = _url(source.get("url"))
            if not url:
                continue
            text = str(source.get("text") or source.get("summary") or source.get("title") or "")[:3000]
            entry = {"id": "F" + str(int(_hash([source.get("source_id"), url, text])[:18], 16)),
                "origin": "external", "kind": "news_summary", "url": url,
                "title": str(source.get("title") or "金融新聞")[:250], "text": text,
                "source_ids": [str(source.get("source_id") or source.get("id") or url)],
                "published_at": source.get("published_at"), "available_at": source.get("available_at"),
                "retrieved_at": source.get("retrieved_at"),
                "publication_status": source.get("publication_status"),
                "publication_basis": source.get("publication_basis"),
                "original_published_at": source.get("original_published_at"),
                "notice": "新聞摘要／片段，不等同已讀全文；發布日期未知時不能當成指定日期的事實。"}
            evidence.append(self._remember(entry))
        return {"status": result.get("status"), "evidence": evidence,
                "provider_status": result.get("provider_status", {}),
                "effective_as_of": result.get("effective_as_of"),
                "usage": result.get("usage", {}),
                "gap": "本次未取得可引用的新聞。" if not evidence else ""}

    def validate_state(self):
        try:
            if not all(validate_source_snapshot(self.knowledge, snap) for snap in self.state["knowledge_snapshots"]):
                return False
            for identifier, evidence in self.state["evidence"].items():
                if evidence.get("id") != identifier:
                    return False
                if evidence["origin"] == "knowledge":
                    item = self.knowledge.memory_detail(evidence["memory_id"])["memory"]
                    if (item["status"] != "active" or item["revision"] != evidence["revision"]
                            or not set(item["source_ids"]).issubset(self.source_ids)
                            or _hash(item["text"]) != evidence["content_sha256"]):
                        return False
                elif evidence["origin"] == "news":
                    row = self._news_row(evidence["article_id"])
                    if row is None or _hash(dict(row)) != evidence["record_sha256"]:
                        return False
                elif evidence["origin"] == "method":
                    record = next((run for run in self.state["method_runs"] if run["id"] == identifier), None)
                    if (record is None or evidence["kind"] != "method_result"
                            or any(eid not in self.state["evidence"] for eid in record["evidence_ids"])
                            or evidence["content_sha256"] != _hash(record["result"])):
                        return False
                elif evidence["origin"] == "weekly":
                    from ..weekly_archive import format_weekly_context, load_report
                    report = load_report(evidence["revision"])
                    if not report or format_weekly_context(report) != evidence["text"]:
                        return False
                elif evidence["origin"] == "experiment":
                    current = experiment_evidence(evidence["source_ids"][0], evidence["case_ids"])
                    if current["text"] != evidence["text"]:
                        return False
                elif evidence["origin"] != "external":
                    return False
            return True
        except (ValueError, KeyError, TypeError, OSError, sqlite3.Error):
            return False

    def execute(self, name, args):
        definitions = {d["name"]: d for d in self.definitions()}
        if name not in definitions:
            raise ValueError("這項工具未啟用或不存在。")
        _validate(args, definitions[name]["parameters"])
        if not self.validate_state():
            raise ValueError("來源已修改或移除，請重新建立研究任務。")
        if name == "save_research_result":
            raise ValueError("研究保存由任務執行器處理。")
        before = deepcopy(self.state)
        try:
            result = getattr(self, "_" + name)(**args)
            if len(_json(self.state)) > MAX_STATE_CHARS or len(_json(result)) > 50000:
                raise ValueError("研究材料超過單次工具上限，請縮小範圍。")
            return result
        except Exception:
            # Never keep a partially executed local tool as usable evidence.
            # Remote reservations remain consumed even when decoding fails.
            attempted = self.state
            self.state = before
            for key in ("search_count", "searched_queries", "fetch_count"):
                self.state[key] = deepcopy(attempted[key])
            for eid, entry in attempted["evidence"].items():
                if eid in self.state["evidence"] and entry.get("fetch_attempted"):
                    self.state["evidence"][eid]["fetch_attempted"] = True
            raise

    def _remember(self, entry):
        existing = self.state["evidence"].get(entry["id"])
        if existing is not None and entry["origin"] == "external":
            # Another query can return the same summary. Preserve the fetched
            # original and consumed attempt instead of reopening the URL.
            return self._public(existing)
        if entry["id"] not in self.state["evidence"] and len(self.state["evidence"]) >= MAX_EVIDENCE:
            raise ValueError("本次研究已達證據數量上限。")
        self.state["evidence"][entry["id"]] = entry
        return self._public(entry)

    @staticmethod
    def _public(entry, *, text=None):
        result = {k: deepcopy(entry[k]) for k in ("id", "title", "kind", "source_ids", "url", "published_at",
                 "available_at", "retrieved_at", "locator", "notice", "understanding", "revision",
                 "evidence_ids", "method_ids", "status", "publication_status", "publication_basis", "original_published_at") if k in entry}
        result["text"] = entry["text"][:1500] if text is None else text
        result["truncated"] = len(result["text"]) < entry.get("total_chars", len(entry["text"]))
        return result

    def _search_knowledge(self, query, limit):
        if not self.source_ids:
            return {"evidence": [], "gap": "本任務未選擇知識來源。"}
        context = build_knowledge_context(self.knowledge, self.source_ids, query, max_memories=limit,
            max_chars=14000, as_of=self.as_of, retrieval_mode=self.retrieval_mode, retrieval_profile="research",
            include_relations=self.include_relations)
        snap = context["snapshot"]
        if snap not in self.state["knowledge_snapshots"]:
            self.state["knowledge_snapshots"].append(snap)
        result = []
        for row in context["memories"]:
            item = self.knowledge.memory_detail(row["memory_id"])["memory"]
            entry = {"id": "K" + str(row["memory_id"]), "origin": "knowledge", "memory_id": row["memory_id"],
                     "revision": row["revision"], "source_ids": row["source_ids"], "title": row["title"],
                     "kind": "original" if row["kind"] == "source_excerpt" else "user_note" if row["kind"] == "user_added" else "inference",
                     "text": item["text"][:MAX_TEXT], "total_chars": len(item["text"]), "content_sha256": _hash(item["text"]),
                     "understanding": row.get("understanding", {}), "locator": row.get("locator", ""),
                     "published_at": item["created_at"], "available_at": item["updated_at"],
                     "notice": "書籍或筆記的取得時間不等於其中事件的發生時間；保存理解另列，不當成作者原文。"}
            self._remember(entry)
            result.append(self._public(entry, text=row["text"]))
        return {"evidence": result, "retrieval": context.get("retrieval_diagnostics", {}),
                "gap": "沒有找到相關有效片段。" if not result else ""}

    def _open_news(self):
        if not self.news_db_path or not self.news_db_path.is_file():
            return None
        db = sqlite3.connect(self.news_db_path.resolve().as_uri() + "?mode=ro", uri=True, timeout=5)
        db.row_factory = sqlite3.Row
        return db

    def _news_row(self, article_id):
        db = self._open_news()
        if db is None:
            return None
        with closing(db):
            return db.execute("SELECT id,metadata_json,canonical_url,first_seen,updated_at FROM articles WHERE id=?", (article_id,)).fetchone()

    def _search_saved_news(self, query, limit):
        db = self._open_news()
        if db is None:
            return {"evidence": [], "gap": "尚未找到本機新聞資料庫；未啟動收集或建立空資料庫。"}
        terms = list(dict.fromkeys(re.findall(r"[a-zA-Z0-9_]+|[\u3400-\u9fff]{1,8}", query.casefold())))[:6]
        if not terms:
            return {"evidence": [], "gap": "請使用公司名稱或研究關鍵詞。"}
        clauses = ["lower(metadata_json) LIKE ? ESCAPE '\\'" for _ in terms]
        escaped = ["%" + term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_") + "%" for term in terms]
        with closing(db):
            rows = db.execute("SELECT id,metadata_json,canonical_url,first_seen,updated_at FROM articles WHERE "
                              + " OR ".join(clauses) + " ORDER BY published_sort DESC LIMIT 120", escaped).fetchall()
        candidates = []
        for row in rows:
            try:
                article = json.loads(row["metadata_json"])
                published = _time(article.get("published_at"))
                captured = _time(row["updated_at"] or row["first_seen"])
            except (ValueError, TypeError):
                continue
            if max(published, captured) > _time(self.as_of):
                continue
            body = str(article.get("content") or article.get("summary") or "")
            if not body.strip():
                continue
            title = str(article.get("title") or "已保存新聞")[:500]
            score = sum((title + " " + body).casefold().count(term) for term in terms)
            scope = article.get("content_scope", "unknown")
            original = bool(article.get("content")) and scope in {"full_text", "full", "original", "full_document", "article_full_text", "html_full_text", "pdf_full_text"}
            source_excerpt = bool(article.get("content")) and scope in {"provided_text", "partial_text", "html_excerpt", "pdf_excerpt", "official_evidence"}
            entry = {"id": "N" + str(int(_hash(row["id"])[:12], 16)), "origin": "news", "article_id": row["id"],
                     "record_sha256": _hash(dict(row)), "title": title, "text": body[:MAX_TEXT], "total_chars": len(body),
                     "kind": "original" if original else "source_excerpt" if source_excerpt else "saved_news_excerpt", "source_ids": ["news:" + row["id"]],
                     "url": _url(row["canonical_url"] or ""), "published_at": published.isoformat(),
                     "available_at": max(published, captured).isoformat(),
                     "notice": "新聞保存範圍：" + str(scope) + "；來源原文與轉述仍需判別。"}
            candidates.append((score, entry))
        candidates.sort(key=lambda pair: (-pair[0], pair[1]["id"]))
        result = [self._remember(entry) for _, entry in candidates[:limit]]
        return {"evidence": result, "gap": "沒有找到截止時間前可用的相關新聞。" if not result else "",
                "search_scope": "完整資料庫關鍵詞匹配，最多120筆候選再排序。"}

    def _search_external_evidence(self, query):
        if not self.search_enabled or not self.search_api_key:
            raise ValueError("外部搜尋尚未啟用或沒有 xAI Key。")
        signature = _hash(query.strip().casefold())
        if signature in self.state["searched_queries"]:
            return {"evidence": [], "gap": "相同搜尋已執行；請使用既有結果或提出不同的具體缺口。"}
        if self.state["search_count"] >= MAX_SEARCHES:
            return {"evidence": [], "gap": "已達本任務外部搜尋上限。"}
        self.state["search_count"] += 1
        self.state["searched_queries"].append(signature)
        if self._searcher is None:
            from early_winter_news.event_search import search_event_evidence
            searcher = search_event_evidence
        else:
            searcher = self._searcher
        try:
            found = searcher(query + "\n資料截止時間：" + self.as_of, api_key=self.search_api_key,
                             include_x=self.include_x, max_turns=2, max_output_tokens=1500)
        except Exception:
            return {"status": "failed", "evidence": [], "gap": "補證搜尋未完成；已計入請求上限，不自動重試。", "search_failed": True}
        result = []
        if not isinstance(found, dict):
            return {"status": "failed", "evidence": [], "gap": "搜尋結果格式無效。"}
        for item in found.get("sources", [])[:6]:
            if not isinstance(item, dict):
                continue
            url = _url(item.get("url"))
            body = item.get("content")
            if not url or not isinstance(body, str) or not body.strip():
                continue
            identifier = "W" + str(int(_hash([url, body])[:12], 16))
            entry = {"id": identifier, "origin": "external", "title": str(item.get("title") or "搜尋補證")[:500],
                     "text": body[:3000], "total_chars": len(body), "kind": "search_summary", "url": url,
                     "retrieved_at": datetime.now(timezone.utc).isoformat(), "source_ids": [url],
                     "notice": "模型搜尋摘要，未獨立核實；發布時間及是否符合資料截止時間尚未驗證。不可作數字原文核對。"}
            result.append(self._remember(entry))
        usage = found.get("usage", {})
        usage = {k: v for k, v in usage.items() if k in {"input_tokens", "output_tokens", "total_tokens", "num_sources_used", "num_server_side_tools_used"}
                 and type(v) is int and v >= 0} if isinstance(usage, dict) else {}
        return {"evidence": result, "usage": usage, "gap": "未取得可引用的補證。" if not result else "",
                "notice": "搜尋摘要保留未核實身份；搜尋步數不是費用硬上限。"}

    def _read_source(self, evidence_id, offset, max_chars, fetch_original):
        if evidence_id not in self.state["evidence"]:
            raise ValueError("只能讀取本次研究已找到的證據 ID。")
        entry = self.state["evidence"][evidence_id]
        notice = ""
        if fetch_original and entry["kind"] == "search_summary":
            if not self.search_enabled:
                raise ValueError("本任務未允許外部讀取。")
            from early_winter_news.research_retrieval import _safe_url, _enrich, RetrievalError
            try:
                _safe_url(entry["url"], resolve=False)
                allowed = True
            except RetrievalError:
                allowed = False
            if not allowed:
                notice = "此網址不在已接通的公開原文讀取範圍；仍只有搜尋摘要，請補充原文到新聞或知識庫。"
            elif entry.get("fetch_attempted"):
                notice = "已嘗試讀取此來源，本任務不自動重送。"
            elif any(other.get("url") == entry["url"] and other.get("fetch_attempted")
                     for other in self.state["evidence"].values()):
                notice = "本任務已嘗試取得相同網址的原文；請使用先前來源，不重複請求。"
            elif self.state["fetch_count"] >= MAX_FETCHES:
                notice = "已達本任務六次原文讀取上限，保留目前證據及缺口。"
            else:
                entry["fetch_attempted"] = True
                self.state["fetch_count"] += 1
                try:
                    source = {"id": entry["id"], "title": entry["title"], "url": entry["url"],
                              "content": entry["text"], "content_scope": "search_summary"}
                    fetched, outcome = (self._evidence_fetcher or _enrich)(source, entry["title"][:500], None)
                    if outcome.get("status") != "ok":
                        raise ValueError("fetch_failed")
                    body = fetched["content"]
                    if not isinstance(body, str) or not body.strip():
                        raise ValueError("empty")
                    entry.update(text=body[:MAX_TEXT], total_chars=len(body), kind="original_unverified_date",
                                 retrieved_at=fetched.get("retrieved_at"), notice="已擷取公開原文；發布日和歷史截止適用性仍需核對，暫不作定量方法輸入。")
                except Exception:
                    notice = "公開原文讀取未完成，保留搜尋摘要及缺口。"
        if entry["origin"] == "knowledge":
            full = self.knowledge.memory_detail(entry["memory_id"])["memory"]["text"]
        elif entry["origin"] == "news":
            row = self._news_row(entry["article_id"])
            article = json.loads(row["metadata_json"])
            full = str(article.get("content") or article.get("summary") or "")
        elif entry["origin"] == "method":
            record = next(run for run in self.state["method_runs"] if run["id"] == evidence_id)
            full = _json(record["result"])
        else:
            full = entry["text"]
        text = full[offset:offset + max_chars]
        result = self._public(entry, text=text)
        result.update(offset=offset, next_offset=offset + len(text), total_chars=len(full),
                      has_more=offset + len(text) < len(full))
        if notice:
            result["gap"] = notice
        return result

    def _method_source_text(self, entry):
        # Verification uses the actual registered source, not only its first
        # search excerpt. A later read_source page may contain the cited fact.
        if entry["origin"] == "knowledge":
            return self.knowledge.memory_detail(entry["memory_id"])["memory"]["text"]
        if entry["origin"] == "news":
            article = json.loads(self._news_row(entry["article_id"])["metadata_json"])
            return str(article.get("content") or article.get("summary") or "")
        return entry["text"]

    def _run_method_checks(self, mode, sector, method_ids, evidence_ids, inputs_json):
        if len(set(method_ids)) != len(method_ids) or len(set(evidence_ids)) != len(evidence_ids):
            raise ValueError("方法與證據 ID 不可重複。")
        catalog = method_catalog()
        if mode == "catalog":
            return {"methods": [{k: row[k] for k in ("id", "title", "required_evidence", "checks", "stop_criteria")}
                                for row in catalog if not method_ids or row["id"] in method_ids],
                    "inputs_guide": {"method_evidence": "按 wkXX 分組；每個事實附 source_ids:[證據ID] 與 evidence_quote:逐字原文。",
                        "scalar": {"value": "原文支持的數值", "unit": "USD/shares/ratio 或指定單位", "period": "指定期間",
                            "source_ids": ["已取得的原文ID"], "evidence_quote": "包含數值的逐字摘錄"},
                        "assumptions": "僅情境假設可使用 value,unit,period,assumption:true,reason；須明示依據，不得把缺失的觀察值改作假設。",
                        "company_model_format": {
                            "path": "company_model.spec",
                            "metadata": "company,sector,currency(僅USD),base_period(FYyyyy)；可另指定 balance_period 和 working_capital_period",
                            "base": "revenue,gross_profit,operating_expenses,depreciation_amortization,capital_expenditure,operating_working_capital,cash,debt,diluted_shares；每欄是 scalar，股數單位 shares，其餘 USD。",
                            "forecasts": "2至10個連續年度清單：{period:Y1/Y2/...,inputs:{各比率:scalar或明示假設}}；比率 unit=ratio，period 必須等於年度。",
                            "forecast_common_inputs": "gross_margin,opex_ratio,tax_rate,da_ratio,capex_ratio,nwc_ratio,dilution_rate",
                            "forecast_sector_inputs": "ai_infrastructure:exposed_share,demand_growth,realization_rate,other_growth；consumer_retail:comparable_share,traffic_growth,ticket_growth,new_space_growth",
                            "valuation": "cashflow_timing:forward_12_month_periods；wacc,terminal_growth,terminal_roic 是 period=valuation 的比率 scalar；price 為直接原文 scalar，unit=USD/share,period=YYYY-MM-DD，另附 observed_at 含時區時間和 price_type(close/intraday)。",
                            "scenarios": "可選清單：{name,overrides:{預測比率欄:period=forecast的scalar},valuation_overrides:{估值比率欄:period=valuation的scalar}}；wk08至少需基準以外兩個有理由的情境。"},
                        "expectations_format": {
                            "path": "expectations:[{spec:{...}}]",
                            "metadata": "company,metric,period,unit,basis；每個actual和estimate/range端點也須包含相同五欄。",
                            "actual": "scalar 加 reported_at 含時區發布時間；不接受情境假設。",
                            "benchmarks": "清單：{kind:company_guidance或analyst_consensus,issued_at,estimate:scalar} 或 {kind,issued_at,range:{low:scalar,high:scalar}}；共識另需 provider 和 contributor_count(未知可null)。",
                            "timing": "基準引文必須來自獨立、在實績發布前已存在的來源；公司指引不等於分析師共識。"},
                        "wk02": {"links": [{"from": "需求", "to": "交付", "direction": "positive 或 negative", "lag_days": 30,
                            "alternative": "替代解釋", "source_ids": ["已取得的ID"], "evidence_quote": "逐字摘錄"}]},
                        "wk03": "method_evidence.wk03: required_by日期、stages清單(name,stage,expected_date,source_ids,evidence_quote)、substitute引文。",
                        "wk06": "method_evidence.wk06.layers:至少兩層 name,revenue,gross_profit；數字以 value,unit,period,source_ids,evidence_quote 表達。",
                        "wk01": "expectations:同期間指引/共識/實績比較規格；缺完整規格時執行 {} 返回缺口。",
                        "wk04_wk05_wk07_wk08": "需有完整 company_model.spec；缺公司模型時執行 {} 返回缺口，不得自行補數字。",
                        "wk09": "method_evidence.wk09: participant,measure(net_flow或position_shares),before,after,catalyst引文；before/after包含value,unit,period,basis,window_days,source_ids,evidence_quote。",
                        "wk10": "method_evidence.wk10.series:至少兩條{name,kind(price/yield/spread),start,end}；start/end包含value,unit,period,date,source_ids,evidence_quote，日期窗口必須相同。",
                        "wk11": "deadline日期、metrics:[target,metric,period,unit,operator,value]，可選 method_evidence.wk11.prior_versions。"},
                    "notice": "這是方法目錄，不表示已執行檢查。"}
        if not method_ids:
            raise ValueError("執行檢查至少要選一項方法。")
        try:
            case = json.loads(inputs_json, parse_constant=lambda _: (_ for _ in ()).throw(ValueError()))
            if not isinstance(case, dict) or set(case) - {"method_evidence", "company_model", "expectations", "deadline", "metrics", "invalidation"}:
                raise ValueError()
            _json(case)
        except (ValueError, TypeError, RecursionError):
            raise ValueError("方法輸入 JSON 無效，或包含未允許的頂層欄位。") from None
        sources, excluded = [], []
        for identifier in evidence_ids:
            if identifier not in self.state["evidence"]:
                raise ValueError("方法引用了尚未取得的證據。")
            evidence = self.state["evidence"][identifier]
            if evidence["kind"] not in {"original", "source_excerpt"}:
                excluded.append({"id": identifier, "reason": "需要原文；摘要、筆記或模型推論不能充當數字原文。"})
                continue
            sources.append({"id": identifier, "title": evidence["title"], "text": self._method_source_text(evidence),
                            "published_at": evidence["published_at"], "available_at": evidence["available_at"],
                            "url": evidence.get("url", ""), "origin_id": "|".join(evidence["source_ids"])})
        case.update(sector=sector, as_of=self.as_of)
        plan = {"as_of": self.as_of, "sector": sector,
                "selected": [{"method_id": mid, "reason": "任務模型依研究問題選擇；需以實際證據核對適用性。",
                              "trigger_source_ids": [s["id"] for s in sources]} for mid in method_ids]}
        result = execute_method_plan(plan, sources, case, self.as_of)
        result["excluded_evidence"] = excluded
        record = {"id": "M" + str(len(self.state["method_runs"]) + 1), "method_ids": method_ids,
                  "evidence_ids": evidence_ids, "input_sha256": _hash(case), "result": result}
        self.state["method_runs"].append(record)
        receipt_text = _json(result)
        receipt = self._remember({"id": record["id"], "origin": "method", "kind": "method_result",
            "title": "方法核對紀錄 " + ", ".join(method_ids), "text": receipt_text[:MAX_TEXT],
            "total_chars": len(receipt_text), "content_sha256": _hash(result),
            "evidence_ids": evidence_ids, "method_ids": method_ids, "status": result["status"],
            "source_ids": list(dict.fromkeys(sid for eid in evidence_ids
                for sid in self.state["evidence"][eid].get("source_ids", []))),
            "retrieved_at": datetime.now(timezone.utc).isoformat(),
            "notice": "本次實際執行的方法核對紀錄，可引用但不是來源原文；pass 僅表示列出的機械核對通過。"})
        return {"method_run_id": record["id"], "receipt": receipt, **result}
