"""Browse the live knowledge graph as a constellation; no model requests."""

from early_winter.workbench.i18n import tr
from .knowledge_market_labels import display_label
from datetime import datetime, time, timedelta, timezone
import sqlite3

import streamlit as st

from .knowledge_constellation import build_constellation
from .constellation_canvas import render_constellation
from .knowledge_graph_ui import KINDS, STATES
from .knowledge_projects import KnowledgeProjects, PALETTE


def _choices(key, options, default):
    if key not in st.session_state:
        st.session_state[key] = list(default)
    else:
        current = [value for value in st.session_state[key] if value in options]
        if current != st.session_state[key]:
            st.session_state[key] = current


def _project_focus_changed():
    # A project choice must replace a previous planet focus in the canvas.
    st.session_state['ew_star_selected'] = None
    st.session_state['ew_star_expanded_method'] = None


def _selection_changed(method_ids):
    selected = st.session_state.get('ew_star_selected')
    if selected in method_ids:
        st.session_state['ew_star_expanded_method'] = selected


def _collapse_cases():
    st.session_state['ew_star_selected'] = st.session_state.get('ew_star_expanded_method')
    st.session_state['ew_star_expanded_method'] = None


def _project_settings(store, sources):
    manager = KnowledgeProjects(store)
    projects = manager.list_projects()
    saved = {project['id']: project for project in projects if project['configured']}
    owners = {source_id: project['name'] for project in projects for source_id in project['source_ids']}
    if notice := st.session_state.pop('ew_star_project_notice', None):
        st.success(notice)
    with st.expander(tr('恆星設定', "Star settings"), icon=':material/settings:', expanded=False):
        st.caption(tr('一個專案是一顆恆星。核心方法形成行星，點選方法後展開案例衛星；同一主題的多份來源可放進同一專案。', "Each star represents a project. Its planets are core methods. Select a method to reveal its cases as moons. Group related sources in one project."))
        options = ['new', *saved]
        if st.session_state.get('ew_star_edit_project', 'new') not in options:
            st.session_state['ew_star_edit_project'] = 'new'
        choice = st.selectbox(tr('編輯專案', "Edit project"), options, key='ew_star_edit_project',
                              format_func=lambda key: tr('建立新恆星', "Create a new star") if key == 'new' else saved[key]['name'])
        project = saved.get(choice, {})
        with st.form('ew_star_project_form_' + choice):
            name = st.text_input(tr('恆星／專案名稱', "Star or project name"), value=project.get('name', ''), max_chars=80,
                                 key='ew_star_project_name_' + choice, placeholder=tr('例如：蠟燭圖、致富分析師', "e.g. Candlestick patterns"))
            selected = st.multiselect(tr('包含的書籍或經驗', "Books or experiences to include"), list(sources), default=project.get('source_ids', []),
                key='ew_star_project_sources_' + choice,
                format_func=lambda key: f"{sources.get(key, tr('已移除來源', "Removed source"))} · {owners.get(key, tr('尚未分組', "Ungrouped"))}")
            color = st.selectbox(tr('恆星顏色', "Star color"), list(PALETTE), index=PALETTE.index(project.get('color', PALETTE[0])),
                key='ew_star_project_color_' + choice,
                format_func=dict(zip(PALETTE, map(display_label, ['冰藍', '琥珀', '紫羅蘭', '薄荷', '玫瑰', '星藍', '珊瑚']))).get)
            st.caption(tr('同一來源只能屬於一個專案；儲存會把所選來源移到此專案。原文、理解與知識關係保持原有內容。', "Each source belongs to one project. Saving moves the selected sources here and preserves their text, interpretations and relationships."))
            save = st.form_submit_button(tr('儲存恆星設定', "Save star settings"), icon=':material/save:', type='primary')
        if save:
            try:
                manager.save_project(name, selected, project_id=None if choice == 'new' else choice, color=color)
                st.session_state['ew_star_project_notice'] = tr('恆星設定已儲存，重新開啟工作台仍會保留。', "Star settings saved.")
                st.rerun()
            except (ValueError, sqlite3.Error) as error:
                st.error(str(error))
        if choice != 'new':
            if st.button(tr('移除這個專案分組', "Remove this project grouping"), key='ew_star_delete_project', icon=':material/unarchive:'):
                manager.delete_project(choice)
                st.session_state['ew_star_project_notice'] = tr('專案分組已移除，來源與記憶保留並各自顯示為恆星。', "Project grouping removed. Its sources and memories now appear as individual stars.")
                st.rerun()
        st.caption(tr('未分組的來源各自形成一個星系。跨專案的共用記憶只畫一次，依專案建立順序歸在第一顆恆星，詳情保留全部所屬專案。', "Each ungrouped source forms a system. A shared memory appears once, under the oldest linked project. Its details list every project it belongs to."))


def _detail(store, node, edges, nodes, navigate):
    try:
        detail = store.memory_detail(node["id"])
        item = detail["memory"]
    except (ValueError, TypeError, sqlite3.Error):
        st.info(tr("這條記憶已變更，請重新整理星圖。", "This memory changed. Refresh the map."))
        return
    if (item["status"] != "active" or item["revision"] != node.get("revision", item["revision"])
            or set(item["source_ids"]) != set(node["source_ids"])):
        st.info(tr("這條記憶已變更，請重新整理星圖。", "This memory changed. Refresh the map."))
        return
    with st.container(border=True):
        role = {'method': '核心方法', 'case': '案例'}.get(node.get('hierarchy_role'), '記憶')
        st.subheader(f"{display_label(role)} #{node['id']} · {node['title']}", anchor=False)
        st.text(tr("來源：", "Sources: ") + "、".join(node["source_titles"]))
        st.text(tr('所屬專案：', "Projects: ") + '、'.join(node.get('project_names', [])))
        st.caption(tr(f"目前版本：{item['revision']} · 本圖連結數：{node['degree']}", f"Revision {item['revision']} · {node['degree']} connections on this map"))
        if node.get('hierarchy_role') == 'method':
            st.caption(tr(f"{node.get('case_count', 0)} 個案例 · {node.get('evidence_count', 0)} 條來源證據", f"{node.get('case_count', 0)} cases · {node.get('evidence_count', 0)} pieces of source evidence"))
        elif node.get('hierarchy_role') == 'case':
            owners = node.get('method_ids', [])
            st.caption(tr('所屬方法：', "Methods: ") + '、'.join(f'#{ident}' for ident in owners)
                       + (tr(' · 此案例由多個方法共用', " · Shared by multiple methods") if len(owners) > 1 else ''))
            if node.get('display_project_name'):
                st.caption(tr('目前顯示於：', "Currently shown in: ") + node['display_project_name'])
            if node.get('membership_reason'):
                st.text(tr('歸屬依據：', "Basis for assignment: ") + node['membership_reason'])
        learning = item.get('learning', {})
        if learning.get('status') == 'ready':
            body = learning.get('body', {})
            st.text(body.get('summary', ''))
            if body.get('limitations'):
                st.caption(tr('理解邊界：', "Interpretation limits: ") + body['limitations'])
        with st.expander(tr("查看記憶原文", "Read original memory"), expanded=not bool(node.get('hierarchy_role'))):
            st.text(item["text"])
        parents = [parent for parent in detail.get('parents', []) if parent.get('status') == 'active']
        with st.expander(tr('追溯原始來源與父記憶', "Trace original sources and parent memories"), expanded=False, icon=':material/source:'):
            if parents:
                by_id = {parent['id']: parent for parent in parents}
                key = f"ew_star_evidence_{node['id']}"
                if st.session_state.get(key) not in by_id:
                    st.session_state[key] = next(iter(by_id))
                parent_id = st.selectbox(tr('來源證據', "Source evidence"), list(by_id), key=key,
                    format_func=lambda ident: f"#{ident} · {by_id[ident].get('locator') or by_id[ident].get('title') or by_id[ident]['text'][:60]}")
                parent = by_id[parent_id]
                st.caption('、'.join(source['title'] for source in parent.get('sources', [])))
                st.text(parent['text'])
                st.button(tr('開啟這條來源證據', "Open this evidence"), key=f"ew_star_open_evidence_{node['id']}",
                          icon=':material/open_in_new:', on_click=navigate, args=('記憶追溯',),
                          kwargs={'ew_memory_id': parent_id, 'ew_memory_book_id': None})
            else:
                st.caption(tr('這條記憶直接來自所列來源；可開啟記憶詳情查看來源定位及附圖。', "This memory comes directly from the listed sources. Open its details to see the source location and any attachments."))
        st.button(tr("開啟記憶詳情與語義分析", "Open memory details and semantic analysis"), key="ew_star_open_memory", icon=":material/open_in_new:",
                  on_click=navigate, args=("記憶追溯",),
                  kwargs={"ew_memory_id": node["id"], "ew_memory_book_id": None})
        links = [edge for edge in edges if node["id"] in (edge["from_id"], edge["to_id"])]
        if not links:
            st.caption(tr("這條記憶在目前範圍內尚未連接其他節點。可在記憶詳情中建立連結。", "This memory has no connections in the current scope. Add a link from its details."))
        for edge in links[:24]:
            left, right = nodes[edge["from_id"]], nodes[edge["to_id"]]
            arrow = "↔" if edge["kind"] in {"related", "contradicts"} else "→"
            with st.container(border=True):
                st.text(f"#{left['id']} {left['title']} {arrow} #{right['id']} {right['title']}")
                origin = {"agent": tr("Agent 語義分析", "Agent semantic analysis"), "keyword": tr("共同詞彙候選", "Shared-term candidate"), "user": tr("使用者標註", "User annotation"),
                          "provenance": tr("既有來源依賴", "Existing source dependency")}.get(edge["origin"], tr("來源未標註", "Unspecified origin"))
                st.caption(f"{display_label(KINDS[edge['kind']])} · {display_label(STATES[edge['status']])} · {origin}")
                if edge.get('cross_system'):
                    st.caption(tr('跨星系連線：', "Cross-system links: ") + left.get('display_project_name', left['project_names'][0])
                               + ' → ' + right.get('display_project_name', right['project_names'][0]))
                st.text(edge["reason"])
                info = edge.get("inference")
                if info:
                    st.text(tr(f"#{left['id']} 引句：{info['from_quote']}", f"#{left['id']} quotation: {info['from_quote']}"))
                    st.text(tr(f"#{right['id']} 引句：{info['to_quote']}", f"#{right['id']} quotation: {info['to_quote']}"))
                    st.text(tr("適用條件與限制：", "Conditions and limitations: ") + info["conditions"])
                    st.caption(tr(f"{info['provider']} / {info['model']} · 模型自評 {info['confidence']:.0%}，並非正確率", f"{info['provider']} / {info['model']} · Model self-rating {info['confidence']:.0%} (not a measure of accuracy)"))
        if len(links) > 24:
            st.caption(tr("此處先顯示 24 條關係，完整記錄可在記憶詳情查看。", "Showing 24 relationships. Open memory details for the full record."))


def show_constellation(store, navigate):
    sources = {source["id"]: source["title"] for source in store.list_sources(include_deleted=False)}
    if not sources:
        st.info(tr("識海還沒有記憶。先加入書籍或經驗，星圖就會顯示真實的知識節點。", "Your knowledge map is empty. Add a book or experience to see its memories here."))
        st.button(tr("前往知識庫加入來源", "Add a source in the knowledge base"), key="ew_star_import", on_click=navigate, args=("知識庫",))
        return
    st.caption(tr('專案恆星 → 核心方法行星 → 案例衛星。點選方法才展開案例，跨星系保留已保存的語義關係。', "Stars represent projects, planets represent core methods and moons represent cases. Select a method to expand its cases. Lines between systems show saved semantic relationships."))
    _project_settings(store, sources)
    view = st.segmented_control(tr('星圖層次', "Map hierarchy"), ['methods', 'all'], default='methods', required=True,
        format_func={'methods': tr('核心方法與案例', 'Methods and cases'), 'all': tr('全部記憶（含原始頁）', 'All memories and originals')}.get,
        key='ew_star_view', on_change=_project_focus_changed)
    query = st.text_input(tr("搜尋知識", "Search knowledge"), key="ew_star_query", max_chars=300,
                          placeholder=tr("搜尋概念、記憶內容或書籍名稱…", "Search concepts, memories or book titles…"))
    _choices("ew_star_sources", sources, sources)
    _choices("ew_star_kinds", KINDS, KINDS)
    with st.expander(tr("篩選星圖與顯示設定", "Map filters and display settings"), expanded=False, icon=":material/tune:"):
        scope = st.multiselect(tr("顯示哪些來源", "Sources to display"), list(sources),
                               format_func=lambda value: sources.get(value, tr("已移除來源", "Removed source")), key="ew_star_sources")
        kinds = st.multiselect(tr("顯示哪些關係", "Relationships to display"), list(KINDS), format_func=lambda value: display_label(KINDS[value]), key="ew_star_kinds")
        with st.container(horizontal=True):
            candidates = st.toggle(tr("顯示待確認候選", "Show pending candidates"), value=False, key="ew_star_candidates")
            isolated = st.toggle(tr("顯示未連結記憶", "Show unlinked memories"), value=True, key="ew_star_isolated")
            local = st.toggle(tr("只看選中記憶附近", "Focus on the selected memory"), value=False, key="ew_star_local",
                disabled=view == 'methods' and st.session_state.get('ew_star_hierarchy_configured', False))
        with st.container(horizontal=True):
            hops = st.selectbox(tr("附近關係層數", "Degrees of separation"), [1, 2], key="ew_star_hops", disabled=not local)
            labels = st.toggle(tr("顯示節點名稱", "Show node labels"), value=True, key="ew_star_labels")
            animate = st.toggle(tr("行星公轉", "Animate orbits"), value=True, key="ew_star_animate")
            cross_links = st.toggle(tr('顯示跨星系連線', "Show cross-system links"), value=True, key='ew_star_cross_links')
        as_of = None
        if st.toggle(tr("限制知識可見時間", "Limit by time available"), value=False, key="ew_star_limit_time"):
            zone = timezone(timedelta(hours=8))
            day = st.date_input(tr("知識截止日期（UTC+8）", "Knowledge cutoff (UTC+8)"), value=datetime.now(zone).date(), key="ew_star_date")
            hour = st.time_input(tr("知識截止時間（UTC+8）", "Knowledge cutoff time (UTC+8)"), value=time(23, 59, 59), step=1, key="ew_star_time")
            if day is None or hour is None:
                st.info(tr("請填入完整的截止日期與時間。", "Enter a complete cutoff date and time."))
                return
            as_of = datetime.combine(day, hour, tzinfo=zone).isoformat()
            st.caption(tr("只顯示截止時間前已知且目前仍有效的版本，不還原已修改的歷史正文。", "Shows currently active revisions known by the cutoff. Historical text overwritten by later edits is unavailable."))
    current = st.session_state.get("ew_star_selected")
    current = current if type(current) is int and current > 0 else None
    if local and current is not None and view == 'all':
        st.caption(tr("聚焦模式只展開選中記憶附近的關係；搜尋會標示這個範圍內的命中節點。", "Focus mode expands relationships around the selected memory. Search highlights matches within this scope."))
    expanded = st.session_state.get('ew_star_expanded_method')
    expanded = expanded if type(expanded) is int and expanded > 0 else None
    payload = build_constellation(store, source_ids=scope, kinds=kinds,
        statuses=["confirmed", "inferred", *(["candidate"] if candidates else [])], query=query,
        focus_id=current if local else None, hops=hops, include_isolated=isolated, as_of=as_of,
        max_nodes=1000, max_edges=2000, view=view or 'methods', expanded_method_id=expanded)
    hierarchy = payload.get('hierarchy', {})
    configured = bool(hierarchy.get('configured'))
    st.session_state['ew_star_hierarchy_configured'] = configured
    methods_view = view == 'methods' and configured
    if view == 'methods' and not configured:
        st.caption(tr('目前尚未設定方法與案例層次，先顯示全部記憶。', "No methods and cases have been configured. Showing all memories."))
    expanded = hierarchy.get('expanded_method_id') if methods_view else None
    st.session_state['ew_star_expanded_method'] = expanded
    nodes = {node["id"]: node for node in payload["nodes"]}
    method_ids = {ident for ident, node in nodes.items() if node.get('hierarchy_role') == 'method'}
    projects = {project['id']: project for project in payload['projects']}
    current_project = st.session_state.get('ew_star_project')
    if current_project not in projects:
        current_project = None
        st.session_state['ew_star_project'] = None
    if current not in nodes:
        reset_focus = local and current is not None and not methods_view
        current = None
        st.session_state["ew_star_selected"] = None
        if reset_focus:
            st.rerun()
    if not nodes:
        st.info(tr("目前篩選範圍沒有可顯示的記憶。可調整來源、搜尋詞或開啟未連結記憶。", "No memories match these filters. Adjust the source or search term, or show unlinked memories."))
        return
    with st.container(horizontal=True):
        st.metric(tr('專案恆星', "Project stars"), len(projects), border=True)
        st.metric(tr('核心方法', "Core methods") if methods_view else tr('顯示記憶', "Visible memories"), len(method_ids) if methods_view else len(nodes), border=True)
        st.metric(tr('可見案例', "Visible cases") if methods_view else tr('顯示連結', "Visible links"),
                  sum(node.get('hierarchy_role') == 'case' for node in nodes.values()) if methods_view else len(payload['edges']), border=True)
        st.metric(tr('跨星系連結', "Cross-system links"), payload['cross_system_edges'], border=True)
    if methods_view:
        st.caption(tr(f"範圍內共有 {hierarchy.get('case_count', 0)} 個案例、{hierarchy.get('evidence_count', 0)} 條追溯材料；原文與既有記憶保留在詳情。", f"This scope contains {hierarchy.get('case_count', 0)} cases and {hierarchy.get('evidence_count', 0)} source references. Open the details to see original text and memories."))
        if expanded in nodes:
            with st.container(horizontal=True, vertical_alignment='center'):
                st.caption(tr('已展開：', "Expanded: ") + nodes[expanded]['title'])
                st.button(tr('收起案例', "Collapse cases"), key='ew_star_collapse_cases', icon=':material/unfold_less:', on_click=_collapse_cases)
        if query.strip():
            st.caption(tr('搜尋也會顯示命中的案例及其方法；清除搜尋可回到目前展開的方法。', "Search also shows matching cases and their methods. Clear the search to return to the expanded method."))
    if payload.get("truncated"):
        st.caption(tr("為保持流暢，目前只顯示部分節點或連結。搜尋、選擇來源或聚焦記憶可查看其他範圍；資料仍完整保留。", "Showing a subset for performance. Search, filter by source or focus on a memory to explore other nodes and links."))
    st.caption(tr('點選恆星聚焦專案，點選方法切換案例衛星，點案例查看依據；拖曳平移、滾輪縮放。', "Select a star to focus a project, a method to reveal its cases or a case to see its evidence. Drag to pan and scroll to zoom.") if methods_view else
               tr('點選恆星聚焦專案，點選行星查看記憶；拖曳背景平移，滾輪縮放。', "Select a star to focus a project or a planet to view a memory. Drag to pan and scroll to zoom."))
    event = render_constellation(payload, selected_id=current, project_id=current_project,
        labels=labels, animate=animate, cross_links=cross_links, key="ew_constellation_canvas")
    clicked = getattr(event, "selected_id", None)
    if type(clicked) is int and clicked == 0 and (current is not None or expanded is not None):
        st.session_state["ew_star_selected"] = None
        st.session_state['ew_star_expanded_method'] = None
        st.rerun()
    if type(clicked) is int and clicked in nodes and (clicked != current or
            (methods_view and clicked in method_ids and clicked != expanded)):
        st.session_state["ew_star_selected"] = clicked
        if methods_view and clicked in method_ids:
            st.session_state['ew_star_expanded_method'] = clicked
        st.rerun()
    picked_project = getattr(event, 'project_id', None)
    if isinstance(picked_project, str) and (picked_project in projects or picked_project == ''):
        next_project = picked_project or None
        if next_project != current_project or current is not None:
            st.session_state['ew_star_project'] = next_project
            st.session_state['ew_star_selected'] = None
            st.session_state['ew_star_expanded_method'] = None
            st.rerun()
    st.caption(tr('大小依序區分專案、方法與案例；軌道只表示歸屬。只有已保存的語義關係才會連線，顏色區分類型、虛線表示待確認或推斷。共用案例只畫一次，詳情保留全部所屬方法。', "Sizes distinguish projects, methods and cases. Orbits show membership. Lines represent saved semantic relationships, with color indicating the type and dashes marking pending or inferred links. Shared cases appear once and list all methods in their details.") if methods_view else
               tr('軌道表示專案歸屬，並非知識關係。只有已保存的關係才會連線；顏色區分類型，虛線表示待確認或推斷。大小與距離不代表可信度。', "Orbits show project membership. Lines indicate saved relationships, with color marking the type and dashes marking pending or inferred links. Size and distance do not represent confidence."))
    st.selectbox(tr('聚焦恆星', "Focus on a star"), [None, *projects], key='ew_star_project',
                 format_func=lambda key: tr('全部星系', "All systems") if key is None else projects[key]['name'],
                 on_change=_project_focus_changed)
    if current_project:
        project = projects[current_project]
        counts = (f"{project.get('method_count', 0)} 個方法 · {project.get('case_count', 0)} 個案例" if methods_view else
                  f"{project['visible_count']} / {project['total_count']} 顆行星")
        st.caption(f"{project['name']} · {counts} · " + '、'.join(project['source_titles']))
    selected = st.selectbox(tr("查看記憶", "View a memory"), [None, *nodes], key="ew_star_selected",
        format_func=lambda value: tr("選擇方法或案例", "Choose a method or case") if value is None and methods_view else
        tr("選擇一顆行星，或從這裡選擇記憶", "Select a planet or choose a memory here") if value is None else
        f"{ {'method': '方法', 'case': '案例'}.get(nodes[value].get('hierarchy_role'), '記憶')} #{value} · {nodes[value]['title']}",
        on_change=_selection_changed, args=(method_ids if methods_view else set(),))
    if selected in nodes:
        _detail(store, nodes[selected], payload["edges"], nodes, navigate)
