"""Read-only, bounded projections of the live knowledge graph for the star map.

All source, memory and edge reads share one SQLite snapshot. No model is called,
no store migration is triggered, and no content is retained in a module cache.
Returned text is data; rendering clients must escape it for their own surface.
"""
from collections import deque
from contextlib import closing
import unicodedata
import math

from memory_training import memory_agent as memory
from memory_training.knowledge_graph import (
    ACTIVE_STATUSES, RELATION_KINDS, RETRIEVABLE_STATUSES,
    KnowledgeGraph, _endpoint, _identifier, _relations, _scope,
)
from .knowledge_projects import project_snapshot
from .knowledge_hierarchy import project_hierarchy


def _choices(values, allowed, label):
    if values is None:
        return set(allowed)
    if (not isinstance(values, (list, tuple, set))
            or any(not isinstance(value, str) or value not in allowed for value in values)):
        raise ValueError(f"{label}篩選無效。")
    return set(values)


def _normal(value):
    return unicodedata.normalize("NFKC", value).casefold()


def _degrees(ids, edges):
    result = dict.fromkeys(ids, 0)
    for edge in edges:
        result[edge["from_id"]] += 1
        result[edge["to_id"]] += 1
    return result


def _stats(ids, edges):
    return {"nodes": len(ids), "edges": len(edges),
            "isolated": sum(value == 0 for value in _degrees(ids, edges).values())}


def _neighborhood(seeds, adjacency, hops):
    distances = {ident: 0 for ident in seeds}
    pending = deque(sorted(seeds))
    while pending:
        ident = pending.popleft()
        if distances[ident] >= hops:
            continue
        for other in sorted(adjacency.get(ident, ())):
            if other not in distances:
                distances[other] = distances[ident] + 1
                pending.append(other)
    return distances


def build_constellation(store, *, source_ids=None, kinds=None, statuses=None,
                        query="", focus_id=None, hops=1, max_nodes=160,
                        max_edges=360, include_isolated=True, as_of=None,
                        view='all', expanded_method_id=None):
    """Return current scoped nodes and relationships, ready for visualization.

    ``None`` source scope means all ready sources; ``[]`` means none. Search
    keeps matching memories and their bounded neighborhoods. An explicit focus
    takes precedence over search expansion; matches still receive highlights.
    ``available`` counts the eligible scope before search/focus, ``totals`` the
    filtered graph before caps, and ``visible`` the graph actually returned.
    Degree is incident edge count in the visible graph, including parallel
    relationship types. ``scope_degree`` records the pre-cap scoped count.
    """
    scope = _scope(source_ids)
    if view not in ('all', 'methods'):
        raise ValueError('星圖層級無效。')
    if expanded_method_id is not None:
        _identifier(expanded_method_id)
    selected_kinds = _choices(kinds, RELATION_KINDS, "關係類型")
    selected_statuses = (_choices(statuses, ACTIVE_STATUSES, "關係狀態")
                         if statuses is not None else set(RETRIEVABLE_STATUSES))
    if not isinstance(query, str) or len(query) > 300:
        raise ValueError("搜尋文字需在 300 字元以內。")
    needle = _normal(query.strip())
    if focus_id is not None:
        _identifier(focus_id)
    if type(hops) is not int or not 0 <= hops <= 2:
        raise ValueError("關係展開層數需介於 0 與 2。")
    if type(max_nodes) is not int or not 1 <= max_nodes <= 2000:
        raise ValueError("星圖節點上限需介於 1 與 2000。")
    if type(max_edges) is not int or not 0 <= max_edges <= 2000:
        raise ValueError("星圖連線上限需介於 0 與 2000。")
    if type(include_isolated) is not bool:
        raise ValueError("孤立記憶顯示選項無效。")
    cutoff = memory.timestamp(as_of if as_of is not None else memory.utc_now())
    cutoff_text = cutoff.isoformat()
    graph = KnowledgeGraph(store)
    with closing(graph._read()) as db:
        # Keep every source status/date for the endpoint validity checks, even
        # when that source is deleted, outside the scope, or beyond the cutoff.
        # This metadata is discarded when this read-only snapshot closes.
        source_metadata = {row["id"]: dict(row) for row in db.execute(
            "SELECT id,status,created_at FROM knowledge_sources")}
        sources = [dict(row) for row in db.execute(
            "SELECT id,title,kind,created_at FROM knowledge_sources WHERE status='ready' ORDER BY id")
            if memory.timestamp(row["created_at"], legacy=True) <= cutoff
            and (scope is None or row["id"] in scope)]
        source_map = {row["id"]: row for row in sources}
        allowed_sources = set(source_map)
        nodes, cache = {}, {}
        if allowed_sources:
            rows = db.execute("""SELECT n.id,n.raw,k.kind,COALESCE(s.title,'') title
                FROM notes n JOIN knowledge_memories k ON k.note_id=n.id
                LEFT JOIN knowledge_memory_state s ON s.note_id=n.id
                WHERE n.deleted_at IS NULL ORDER BY n.id""")
            for row in rows:
                item = _endpoint(db, row["id"], cache, source_metadata=source_metadata)
                if (not item or not item["active"] or item["visible_at"] > cutoff
                        or not set(item["source_ids"]).issubset(allowed_sources)):
                    continue
                titles = [source_map[ident]["title"] for ident in item["source_ids"]]
                raw = row["raw"]
                title = row["title"].strip() or (raw.strip().splitlines() or [""])[0][:80]
                matched = bool(needle and needle in _normal("\n".join([title, raw, *titles])))
                nodes[item["id"]] = {"id": item["id"], "title": title or f"記憶 #{item['id']}",
                    "source_ids": item["source_ids"], "source_titles": titles,
                    "kind": row["kind"], "revision": item["revision"],
                    "text_preview": raw[:320], "matched": matched}
        edges = [edge for edge in _relations(db, sorted(allowed_sources), as_of=cutoff_text,
                                           endpoint_cache=cache, source_metadata=source_metadata)
                 if edge["kind"] in selected_kinds and edge["status"] in selected_statuses
                 and edge["from_id"] in nodes and edge["to_id"] in nodes]
        projects = project_snapshot(db, sources)
        nodes, edges, hierarchy = project_hierarchy(db, nodes, edges, view=view,
            expanded_method_id=expanded_method_id, needle=needle, cutoff=cutoff)
    actual_view = 'methods' if view == 'methods' and hierarchy['configured'] else 'all'
    if actual_view == 'methods':
        # Expansion selects satellites without removing other method planets.
        focus_id = None
    project_order = {project['id']: index for index, project in enumerate(projects)}
    source_projects = {source_id: project['id'] for project in projects for source_id in project['source_ids']}
    project_map = {project['id']: project for project in projects}
    for node in nodes.values():
        memberships = sorted({source_projects[source_id] for source_id in node['source_ids']}, key=project_order.get)
        node.update(project_id=memberships[0], project_ids=memberships,
                    project_names=[project_map[key]['name'] for key in memberships])
    for node in nodes.values():
        parent = nodes.get(node.get('parent_method_id'))
        if actual_view == 'methods' and parent is not None:
            node['source_project_id'] = node['project_id']
            node['project_id'] = parent['project_id']
        node['display_project_name'] = project_map[node['project_id']]['name']
    for project in projects:
        planets = sorted((node for node in nodes.values() if node['project_id'] == project['id']
                          and (actual_view != 'methods' or node['hierarchy_role'] == 'method')), key=lambda node: node['id'])
        ring, slot = 0, 0
        for node in planets:
            capacity = (6 + ring * 4) if actual_view == 'methods' else (12 + ring * 8)
            node.update(orbit_ring=ring, orbit_radius=(170 + ring * 155) if actual_view == 'methods' else (68 + ring * 28),
                        orbit_angle=2 * math.pi * slot / capacity + ring * .41)
            slot += 1
            if slot == capacity:
                ring, slot = ring + 1, 0
        project.update(total_count=len(planets), shared_count=sum(len(node['project_ids']) > 1 for node in planets),
                       orbit_radius=max((node['orbit_radius'] for node in planets), default=68),
                       primary_assignment='first_project_by_saved_order')
        project['method_count'] = sum(node['project_id'] == project['id'] and node['hierarchy_role'] == 'method' for node in nodes.values())
        project['case_count'] = len({ident for node in planets for ident in node.get('case_ids', [])})
    edges = [{**edge, 'cross_system': nodes[edge['from_id']]['project_id'] != nodes[edge['to_id']]['project_id']}
             for edge in edges]
    available = _stats(nodes, edges)
    scope_degrees = _degrees(nodes, edges)
    adjacency = {ident: set() for ident in nodes}
    for edge in edges:
        adjacency[edge["from_id"]].add(edge["to_id"])
        adjacency[edge["to_id"]].add(edge["from_id"])
    matches = {ident for ident, node in nodes.items() if node["matched"]}
    if focus_id is not None:
        distances = _neighborhood({focus_id} if focus_id in nodes else set(), adjacency, hops)
        selected_ids = set(distances)
    elif needle:
        distances = _neighborhood(matches, adjacency, hops)
        selected_ids = set(distances)
    else:
        distances = {}
        selected_ids = set(nodes)
    if actual_view == 'methods' and hierarchy['expanded_method_id'] in selected_ids:
        selected_ids.update(ident for ident, node in nodes.items()
                            if node.get('parent_method_id') == hierarchy['expanded_method_id'])
    if not include_isolated:
        selected_ids = {ident for ident in selected_ids if scope_degrees[ident]
                        or (actual_view == 'methods' and nodes[ident].get('parent_method_id') in selected_ids)}
    selected_edges = [edge for edge in edges
                      if edge["from_id"] in selected_ids and edge["to_id"] in selected_ids]
    totals = _stats(selected_ids, selected_edges)
    ordered_ids = sorted(selected_ids, key=lambda ident: (
        ident != focus_id, distances.get(ident, 0) if focus_id is not None else 0,
        ident not in matches, distances.get(ident, 0),
        -scope_degrees[ident], ident))[:max_nodes]
    visible_ids = set(ordered_ids)
    # A capped or filtered-out parent cannot leave a floating satellite behind.
    if actual_view == 'methods':
        visible_ids = {ident for ident in visible_ids if not nodes[ident].get('parent_method_id')
                       or nodes[ident]['parent_method_id'] in visible_ids}
    visible_edges = [edge for edge in selected_edges
                     if edge["from_id"] in visible_ids and edge["to_id"] in visible_ids]
    visible_edges.sort(key=lambda edge: (
        focus_id not in (edge["from_id"], edge["to_id"]),
        -int(edge["from_id"] in matches) - int(edge["to_id"] in matches),
        edge["status"] == "candidate", edge["kind"], str(edge["id"])))
    visible_edges = visible_edges[:max_edges]
    degrees = _degrees(visible_ids, visible_edges)
    if not include_isolated:
        visible_ids = {ident for ident in visible_ids if degrees[ident]
                       or (actual_view == 'methods' and nodes[ident].get('parent_method_id') in visible_ids)}
    if actual_view == 'methods':
        visible_ids = {ident for ident in visible_ids if not nodes[ident].get('parent_method_id')
                       or nodes[ident]['parent_method_id'] in visible_ids}
    visible_edges = [edge for edge in visible_edges if edge['from_id'] in visible_ids and edge['to_id'] in visible_ids]
    degrees = _degrees(visible_ids, visible_edges)
    visible_nodes = [{**nodes[ident], "degree": degrees[ident], "scope_degree": scope_degrees[ident]}
                     for ident in ordered_ids if ident in visible_ids]
    visible = _stats(visible_ids, visible_edges)
    for project in projects:
        project['visible_count'] = sum(node['project_id'] == project['id'] for node in visible_nodes)
    hierarchy['visible_cases'] = sum(node['hierarchy_role'] == 'case' for node in visible_nodes)
    return {"nodes": visible_nodes, "edges": visible_edges,
        'view': actual_view, 'hierarchy': hierarchy,
        "projects": projects,
        "cross_system_edges": sum(edge['cross_system'] for edge in visible_edges),
        "sources": [{key: row[key] for key in ("id", "title", "kind")} for row in sources],
        "available": available, "totals": totals, "visible": visible,
        "truncated": visible["nodes"] < totals["nodes"] or visible["edges"] < totals["edges"],
        "matched_count": len(matches), "focus_id": focus_id,
        "as_of": cutoff_text if as_of is not None else None}
