"""Native knowledge connections with explicitly requested semantic analysis."""
from __future__ import annotations

from early_winter.workbench.i18n import tr
from .knowledge_market_labels import display_label

import math
import sqlite3
import streamlit as st
from memory_training.knowledge_graph import KnowledgeGraph

KINDS = {"related": "主題相關", "supports": "支持", "contradicts": "反駁／衝突",
         "qualifies": "補充適用條件", "supersedes": "取代", "derived_from": "衍生自"}
STATES = {"candidate": "待確認候選", "inferred": "Agent 推斷，可供召回", "confirmed": "已確認關係",
          "invalidated": "來源已變更，關係待重建", "deleted": "已移除"}
ERRORS = (ValueError, OSError, sqlite3.Error)


def _label(item):
    return f"#{item['id']} · {(item.get('title') or item.get('locator') or '記憶')[:90]}"


def _memory(store, memory_id, cache):
    if memory_id not in cache:
        try:
            cache[memory_id] = store.memory_detail(memory_id)["memory"]
        except (ValueError, TypeError):
            cache[memory_id] = {"id": memory_id, "title": "無法讀取的記憶", "status": "deleted", "sources": []}
    return cache[memory_id]


def _page(items, key, size=8):
    pages = max(1, math.ceil(len(items) / size))
    if key in st.session_state and not 1 <= st.session_state[key] <= pages:
        st.session_state[key] = 1
    if pages == 1:
        return items
    current = st.number_input(tr("關係頁次", "Relationship page"), min_value=1, max_value=pages, step=1, key=key)
    return items[(current - 1) * size:current * size]


def _notice(message):
    st.session_state["ew_knowledge_notice"] = message
    st.rerun()


def _open_memory(item, navigate, key):
    if item["status"] != "deleted":
        st.button(tr(f"查看記憶 #{item['id']}", f"View memory #{item['id']}"), key=key, on_click=navigate,
                  args=("記憶追溯",), kwargs={"ew_memory_id": item["id"], "ew_memory_book_id": None})


def _relation_card(graph, relation, navigate, cache, prefix, focus=None):
    left = _memory(graph.store, relation["from_id"], cache)
    right = _memory(graph.store, relation["to_id"], cache)
    with st.container(border=True):
        arrow = "↔" if relation["kind"] in {"related", "contradicts"} else "→"
        st.text(f"{_label(left)}  {arrow}  {display_label(KINDS[relation['kind']])}  {arrow}  {_label(right)}")
        origin = tr("來源依賴，自動追溯", "Source dependency, traced automatically") if relation["synthetic"] else {
            "keyword": tr("共同詞彙建議", "Shared-term suggestion"), "agent": tr("Agent 語義分析", "Agent semantic analysis"), "user": tr("使用者標註", "User annotation")}.get(relation["origin"], tr("來源未標註", "Unspecified origin"))
        state = tr("使用者已確認 Agent 推斷", "Agent inference confirmed by user") if relation["origin"] == "agent" and relation["status"] == "confirmed" else display_label(STATES[relation["status"]])
        st.caption(f"{state} · {origin}")
        if relation["reason"]:
            st.text(relation["reason"])
        inference = relation.get("inference")
        if inference and relation["status"] != "deleted":
            st.caption(tr(f"模型：{inference['provider']} / {inference['model']} · "
                       f"模型自評：{inference['confidence']:.0%}（不是正確率或驗證結果）", f"Model: {inference['provider']} / {inference['model']} · Self-rating: {inference['confidence']:.0%} (not a measure of accuracy or validation)"))
            st.text(tr(f"記憶 #{left['id']} 依據：{inference['from_quote']}", f"Memory #{left['id']} evidence: {inference['from_quote']}"))
            st.text(tr(f"記憶 #{right['id']} 依據：{inference['to_quote']}", f"Memory #{right['id']} evidence: {inference['to_quote']}"))
            st.text(tr("條件與限制：", "Conditions and limitations: ") + inference["conditions"])
        titles = sorted({source["title"] for item in (left, right) for source in item.get("sources", [])
                         if source["status"] == "ready"})
        if titles:
            st.text(tr("來源：", "Sources: ") + "、".join(titles))
        st.caption(tr(f"依據記憶版本：#{left['id']} 第 {relation['from_revision']} 版、"
                   f"#{right['id']} 第 {relation['to_revision']} 版 · 建立時間：{relation['known_at']}", f"Memory revisions: #{left['id']} revision {relation['from_revision']}, #{right['id']} revision {relation['to_revision']} · Created {relation['known_at']}"))
        with st.container(horizontal=True):
            for item in (left, right):
                if item["id"] != focus:
                    _open_memory(item, navigate, f"{prefix}_open_{relation['id']}_{item['id']}")
            if not relation["synthetic"]:
                if relation["status"] in {"candidate", "inferred"} and st.button(tr("確認此關係", "Confirm relationship"), key=f"{prefix}_confirm_{relation['id']}"):
                    try:
                        graph.confirm_relation(relation["id"])
                        _notice("關係已確認，可在相關對話中使用；這不代表主張已被驗證。")
                    except ERRORS as error:
                        st.error(str(error))
                if relation["status"] in {"candidate", "inferred", "confirmed", "invalidated"}:
                    if st.button(tr("移除關係", "Remove relationship"), key=f"{prefix}_remove_{relation['id']}"):
                        try:
                            graph.remove_relation(relation["id"])
                            _notice("關係已移除，兩端的知識內容保留。")
                        except ERRORS as error:
                            st.error(str(error))


def _diagram(relations, memory_id):
    edges = [edge for edge in relations if edge["status"] in {"confirmed", "inferred"}][:12]
    if not edges:
        return
    # Only server-validated numeric IDs and fixed vocabulary enter diagram syntax.
    lines = ["flowchart LR"]
    for ident in sorted({edge[key] for edge in edges for key in ("from_id", "to_id")}):
        lines.append(f'  m{ident}["記憶 #{ident}"]')
    for edge in edges:
        arrow = "<-->" if edge["kind"] in {"related", "contradicts"} else "-->"
        label = display_label(KINDS[edge["kind"]]) + ("・Agent 推斷" if edge["status"] == "inferred" else "")
        lines.append(f"  m{edge['from_id']} {arrow}|{label}| m{edge['to_id']}")
    st.mermaid_chart("\n".join(lines), alt=f"記憶 {memory_id} 的可召回知識關係，包含已確認與 Agent 推斷；詳細來源及說明列於下方")
    if sum(edge["status"] in {"confirmed", "inferred"} for edge in relations) > len(edges):
        st.caption(tr("圖中顯示前 12 條可召回關係；完整關係可在下方分頁查看。", "The diagram shows the first 12 relationships available for retrieval. Browse all relationships below."))


def _reset_form(snapshot_key):
    st.session_state.pop(snapshot_key, None)


def _add_connection(graph, current):
    memory_id = current["id"]
    if not st.toggle(tr("新增知識關係", "Add a relationship"), key=f"ew_graph_add_open_{memory_id}"):
        return
    sources = {source["id"]: source["title"] for source in graph.store.list_sources(False)}
    source_key = f"ew_graph_target_source_{memory_id}"
    if st.session_state.get(source_key, "") not in ("", *sources):
        st.session_state[source_key] = ""
    source_id = st.selectbox(tr("尋找來源", "Find a source"), ["", *sources],
                             format_func=lambda value: sources.get(value, tr("全部來源", "All sources")), key=source_key)
    query = st.text_input(tr("搜尋要連接的記憶", "Search memories to link"), key=f"ew_graph_target_search_{memory_id}",
                          placeholder=tr("輸入標題或內容中的關鍵字", "Enter words from the title or text")).strip()
    candidates = [item for item in graph.store.list_memories(query) if item["id"] != memory_id
                  and (not source_id or source_id in item["source_ids"])]
    if not candidates:
        st.info(tr("沒有符合條件的其他記憶。請調整搜尋或先加入另一份知識。", "No other memories match. Adjust your search or add another source."))
        return
    if len(candidates) > 40:
        st.caption(tr(f"共有 {len(candidates)} 條符合條件，先顯示最近 40 條；可用來源與關鍵字縮小範圍。", f'{len(candidates)} matches. Showing the 40 most recent. Narrow the results by source or keyword.'))
    candidates = {item["id"]: item for item in candidates[:40]}
    generation_key = f"ew_graph_form_generation_{memory_id}"
    generation = st.session_state.get(generation_key, 0)
    snapshot_key = f"ew_graph_form_snapshot_{memory_id}"
    signature = [source_id, query, generation]
    snapshot = st.session_state.get(snapshot_key)
    if not snapshot or snapshot["signature"] != signature:
        snapshot = {"signature": signature, "from_revision": current["revision"],
                    "targets": {key: value["revision"] for key, value in candidates.items()}}
        st.session_state[snapshot_key] = snapshot
    target_key = f"ew_graph_target_{memory_id}_{generation}"
    if st.session_state.get(target_key) not in candidates:
        st.session_state[target_key] = next(iter(candidates))
    st.caption(tr("方向由目前記憶指向所選記憶。例如「支持」表示目前記憶支持對方；"
               "「取代」表示目前記憶是新的理解。關係是可追溯的判斷，並非驗證結果。", "The relationship points from this memory to the selected memory. For example, Supports means this memory supports the other one. Supersedes means this is the newer interpretation. Each link records a judgment that can be checked against its evidence."))
    with st.form(f"ew_graph_add_form_{memory_id}_{generation}"):
        target_id = st.selectbox(tr("連接到", "Link to"), list(candidates),
                                 format_func=lambda value: _label(candidates[value]), key=target_key)
        kind = st.selectbox(tr("關係類型", "Relationship type"), [key for key in KINDS if key != "derived_from"],
                            format_func=lambda value: display_label(KINDS[value]), key=f"ew_graph_kind_{memory_id}_{generation}")
        reason = st.text_area(tr("關係依據", "Supporting evidence"), max_chars=2000, key=f"ew_graph_reason_{memory_id}_{generation}",
                              placeholder=tr("說明兩條記憶如何相連、適用條件或仍待核對的地方。", "Explain how these memories relate, the conditions that apply or what still needs checking."))
        candidate = st.checkbox(tr("先存為待確認候選", "Save as a pending candidate"), key=f"ew_graph_pending_{memory_id}_{generation}")
        submitted = st.form_submit_button(tr("儲存知識關係", "Save relationship"), type="primary")
    if submitted:
        try:
            if target_id not in snapshot["targets"] or target_id not in candidates:
                raise ValueError("候選記憶已變更，請重新載入關係表單後再儲存。")
            relation = graph.add_relation(memory_id, target_id, kind, reason,
                status="candidate" if candidate else "confirmed", origin="user",
                expected_from_revision=snapshot["from_revision"], expected_to_revision=snapshot["targets"][target_id])
            st.session_state[generation_key] = generation + 1
            st.session_state.pop(snapshot_key, None)
            _notice("關係已保存為待確認候選。" if relation["status"] == "candidate" else "知識關係已保存。")
        except ERRORS as error:
            st.error(str(error))
    st.button(tr("重新載入關係表單", "Reload relationship form"), key=f"ew_graph_refresh_form_{memory_id}",
              on_click=_reset_form, args=(snapshot_key,))


def _suggest_connections(graph, current, navigate, cache):
    memory_id = current["id"]
    st.caption(tr("共同詞彙候選只表示可能相關，不代表支持、反駁或因果；尋找候選不呼叫模型。", "Shared terms suggest potential connections. They do not establish support, contradiction or causation. This search runs locally."))
    opened_key = f"ew_graph_suggestions_open_{memory_id}"
    if st.button(tr("尋找相關記憶", "Find related memories"), key=f"ew_graph_find_{memory_id}"):
        st.session_state[opened_key] = True
    if not st.session_state.get(opened_key):
        return
    # Recompute from current sources; no candidate text retained in session state.
    suggestions = graph.suggest_relations(memory_id, limit=5)
    if not suggestions:
        st.info(tr("目前沒有新的共同詞彙候選，仍可手動建立有依據的關係。", "No new candidates share terms. You can still add a relationship manually and record its evidence."))
    for proposal in suggestions:
        target = _memory(graph.store, proposal["to_id"], cache)
        stamp = f"{memory_id}_{proposal['to_id']}_{proposal['from_revision']}_{proposal['to_revision']}"
        with st.container(border=True):
            st.text(_label(target))
            st.text(proposal["reason"])
            st.text(target["text"][:350])
            with st.container(horizontal=True):
                _open_memory(target, navigate, f"ew_graph_suggest_open_{stamp}")
                save = st.button(tr("存為候選", "Save as candidate"), key=f"ew_graph_suggest_save_{stamp}")
                confirm = st.button(tr("確認為主題相關", "Confirm as thematically related"), key=f"ew_graph_suggest_confirm_{stamp}")
            if save or confirm:
                try:
                    relation = graph.add_relation(proposal["from_id"], proposal["to_id"], "related", proposal["reason"],
                        status="candidate", origin="keyword",
                        expected_from_revision=proposal["from_revision"], expected_to_revision=proposal["to_revision"])
                    if confirm:
                        graph.confirm_relation(relation["id"])
                    _notice("主題相關關係已保存。" if confirm else "已保存候選，可稍後核對。")
                except ERRORS as error:
                    st.error(str(error))


def _semantic_connections(graph, current, connection):
    memory_id = current["id"]
    prefix = f"ew_semantic_{memory_id}"
    panel = st.expander(tr("Agent 語義連結", "Agent semantic links"), key=f"{prefix}_open", on_change="rerun", icon=":material/hub:")
    if not panel.open:
        return
    with panel:
        from .knowledge_semantics import infer_semantic_links, plan_semantic_links
        from .providers import PROVIDERS

        st.write(tr("讓 Agent 閱讀兩端內容，判斷概念、證據、反例及適用條件。掃描範圍不以共同詞彙篩選。", "The agent reads both memories to evaluate concepts, evidence, counterexamples and applicable conditions. The scan can find connections even without shared terms."))
        sources = {item["id"]: item["title"] for item in graph.store.list_sources(False)}
        required = set(current["source_ids"])
        scope_key = f"{prefix}_sources"
        if scope_key in st.session_state:
            valid_scope = [value for value in st.session_state[scope_key] if value in sources][:8]
            if valid_scope != st.session_state[scope_key]:
                st.session_state[scope_key] = valid_scope
        else:
            st.session_state[scope_key] = [value for value in sources if value in required][:8]
        scope = st.multiselect(tr("語義分析的來源範圍", "Sources for semantic analysis"), list(sources),
                               format_func=sources.get, max_selections=8, key=scope_key)
        if not required.issubset(scope):
            st.info(tr("請在範圍內保留目前記憶的全部來源，再加入要交叉比較的書籍或經驗。", "Keep all sources for the current memory in scope, then add books or experiences to compare."))
            return
        with st.container(horizontal=True):
            limit = int(st.number_input(tr("本次最多比較的記憶", "Maximum memories to compare"), min_value=1, max_value=24, value=12, step=1,
                                        key=f"{prefix}_limit"))
            offset = int(st.number_input(tr("略過前幾條記憶", "Number of memories to skip"), min_value=0, value=0, step=1,
                                         key=f"{prefix}_offset", help=tr("依固定次序分批掃描，可從下一批繼續。", "The scan uses a fixed order. Skip earlier entries to continue with the next batch.")))
        try:
            plan = plan_semantic_links(graph.store, memory_id, scope, limit=limit, offset=offset)
        except ERRORS:
            st.warning(tr("目前來源或記憶已變更，請重新載入後選擇分析範圍。", "The source or memory changed. Reload before selecting the analysis scope."))
            return
        st.caption(tr(f"範圍內共有 {plan['eligible_count']} 條可比較記憶；本次分析 {plan['selected_count']} 條。"
                   f"最多 {plan['estimated_calls']} 次模型請求。", f"{plan['eligible_count']} comparable memories in scope. This batch covers {plan['selected_count']} with up to {plan['estimated_calls']} model requests."))
        if plan["truncated"]:
            st.caption(tr("本次只處理範圍內的一批；調整略過數量可查看後續記憶。", "One batch runs at a time. Change the number to skip to see later memories."))
        if plan.get("excerpted_count"):
            st.warning(tr(f"本批有 {plan['excerpted_count']} 條較長記憶只提供部分原文；語義判斷僅涵蓋這些片段。", f"{plan['excerpted_count']} longer memories will be truncated in this batch. Interpretations cover only the excerpts provided."))
        auto_link = st.toggle(tr("自動採用有充分依據的語義連結", "Automatically use well-supported semantic links"), value=True, key=f"{prefix}_auto")
        st.caption(tr("開啟時，通過格式與原文引用檢查、模型自評至少 85% 的關係會標為「Agent 推斷」並參與召回；"
                   "其餘有效建議保留為候選。模型自評不是正確率，仍可逐條確認或移除。取代關係仍由使用者決定。", "Links passing the format and quotation checks with a model self-rating of at least 85% are marked Agent-inferred and can be retrieved. Other valid suggestions remain candidates. Self-ratings do not measure accuracy. You can confirm or remove links. Superseding relationships require your decision."))
        provider = PROVIDERS.get(connection[0]) if connection else None
        provider_label = provider.label if provider else tr("所選 AI 服務商", "the selected AI provider")
        st.caption(tr(f"按下分析後，會將所選範圍內本批記憶的原文傳送至 {provider_label}，可能產生模型費用。"
                   "展開面板、調整範圍或重新整理不會呼叫模型。", f'Starting analysis sends this batch of original memories to {provider_label} and may incur model charges. Opening the panel, changing scope and refreshing do not call the model.'))
        ready = bool(len(connection) >= 4 and connection[3] and connection[2])
        if not ready:
            st.info(tr("先在「設定 → AI 與研究」配置連線，即可進行語義分析。", "Configure a connection under Settings → AI and research to run semantic analysis."))
        if not st.button(tr("讓 Agent 分析並建立連結", "Analyze and link memories"), type="primary", key=f"{prefix}_run",
                         disabled=not ready or plan["selected_count"] == 0):
            return
        try:
            with st.spinner(tr("Agent 正在比較知識與核對連結依據…", "Comparing memories and checking the supporting evidence…")):
                result = infer_semantic_links(graph.store, memory_id, scope, *connection[:3],
                                              auto_link=auto_link, limit=limit, offset=offset)
        except Exception:
            # Never surface provider response/error text or store it in session state.
            st.error(tr("語義分析未完成。請檢查 AI 連線及來源是否仍有效，再重試；詳細模型回應不會存入此頁。", "Semantic analysis did not finish. Check your AI connection and source availability before trying again. Detailed model responses are not stored here."))
            return
        _notice(f"已比較 {result['analysed_count']} 條記憶，建立 {result['inferred_count']} 條 Agent 推斷、"
                f"{result['candidate_count']} 條候選，略過 {result['skipped_count']} 條；使用 {result['calls']} 次模型請求。")


def show_memory_connections(store, memory, navigate, connection=(None, None, None, False)):
    st.subheader(tr("知識連結", "Knowledge links"), anchor=False)
    st.caption(tr("連接不同來源的概念、證據和反例。Agent 推斷與使用者確認會分別標示，兩者都不代表主張已被證實；"
               "知識不因時間久或使用次數少而自動遺忘。", "Link concepts, evidence and counterexamples across sources. Inferred and user-confirmed links are labeled separately. Neither verifies a claim. Memories are retained regardless of age or frequency of use."))
    graph = KnowledgeGraph(store)
    include_inactive = st.checkbox(tr("顯示已失效或移除的關係", "Show inactive or removed relationships"), key=f"ew_graph_inactive_{memory['id']}")
    relations = graph.list_relations(memory["id"], include_inactive=include_inactive)
    cache = {memory["id"]: memory}
    if not relations:
        st.info(tr("這條記憶尚無可用關係。可讓 Agent 分析語義、手動連接知識，或尋找共同詞彙候選。", "No available relationships. Run semantic analysis, add a link manually or look for memories with shared terms.") if memory["status"] == "active"
                else tr("目前沒有可用的知識關係。", "No knowledge relationships available."))
    _diagram(relations, memory["id"])
    for relation in _page(relations, f"ew_graph_page_{memory['id']}"):
        _relation_card(graph, relation, navigate, cache, f"ew_graph_{memory['id']}", focus=memory["id"])
    if memory["status"] == "active":
        _semantic_connections(graph, memory, connection)
        _add_connection(graph, memory)
        _suggest_connections(graph, memory, navigate, cache)


def show_relationship_overview(store, navigate):
    if not st.toggle(tr("瀏覽知識連結總覽", "Browse knowledge relationships"), key="ew_graph_overview_open"):
        return
    st.caption(tr("從關係進入不同來源的記憶；來源依賴會自動顯示，其他關係可在記憶詳情中新增。", "Follow links to memories from different sources. Source dependencies appear automatically. Add other links from a memory's details."))
    selected_kind = st.selectbox(tr("篩選關係類型", "Filter by relationship type"), ["", *KINDS],
                                 format_func=lambda value: display_label(KINDS.get(value, "全部類型")), key="ew_graph_overview_kind")
    query = st.text_input(tr("搜尋關係依據", "Search supporting evidence"), key="ew_graph_overview_search").strip().casefold()
    graph = KnowledgeGraph(store)
    relations = [edge for edge in graph.list_relations() if (not selected_kind or edge["kind"] == selected_kind)
                 and (not query or query in edge["reason"].casefold())]
    st.caption(tr(f"{len(relations)} 條可用關係（包含待確認候選）", f'{len(relations)} available relationships (including pending candidates)'))
    if not relations:
        st.info(tr("目前沒有符合條件的關係。開啟任一記憶，可新增知識連結。", "No matching relationships. Open a memory to add a link."))
    cache = {}
    for relation in _page(relations, "ew_graph_overview_page"):
        _relation_card(graph, relation, navigate, cache, "ew_graph_overview")
