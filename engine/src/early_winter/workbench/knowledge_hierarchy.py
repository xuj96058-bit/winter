"""Curated methods and reusable cases, with original memories kept as evidence.

Membership is organizational, not a claim that a case proves a method. Reads
never migrate the database; publishing is explicit and validates live parents.
"""
import math

from memory_training import memory_agent as memory


def hierarchy_snapshot(db, allowed_ids, *, as_of=None):
    exists = db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_hierarchy'").fetchone()
    if not exists:
        return {}, []
    allowed = set(allowed_ids)
    roles = {row['note_id']: dict(row) for row in db.execute('SELECT * FROM knowledge_hierarchy ORDER BY position,note_id')
             if row['note_id'] in allowed and (as_of is None or memory.timestamp(row['created_at']) <= as_of)}
    links = [dict(row) for row in db.execute('''SELECT c.* FROM knowledge_method_cases c
             JOIN knowledge_memory_state m ON m.note_id=c.method_id
             JOIN knowledge_memory_state s ON s.note_id=c.case_id
             WHERE c.method_revision=m.revision AND c.case_revision=s.revision
             AND m.stale=0 AND s.stale=0 ORDER BY c.position,c.method_id,c.case_id''')
             if row['method_id'] in roles and row['case_id'] in roles
             and (as_of is None or memory.timestamp(row['created_at']) <= as_of)]
    return roles, links


def publish_hierarchy(db, entries, links):
    """Append a validated release inside the caller's transaction.

    Each entry is {note_id, role, key, position}; links also carry an authored
    reason. Existing classifications are immutable: replacement needs an
    explicit new release, rather than silently overwriting concurrent work.
    """
    from memory_training.knowledge_store import KnowledgeStore
    ids = {row['note_id'] for row in entries}
    if len(ids) != len(entries) or len({r['key'] for r in entries}) != len(entries):
        raise ValueError('方法與案例識別重複。')
    roles, versions = {}, {}
    for row in entries:
        if (type(row['note_id']) is not int or row['role'] not in ('method', 'case', 'evidence')
                or not isinstance(row['key'], str) or not 1 <= len(row['key']) <= 150
                or type(row['position']) is not int or row['position'] < 0):
            raise ValueError('方法與案例層級無效。')
        item = KnowledgeStore._memory(db, row['note_id'])
        if item['status'] != 'active' or item['learning']['status'] != 'ready':
            raise ValueError('只能編排仍有效並完成理解的記憶。')
        roles[row['note_id']] = row['role']
        versions[row['note_id']] = item['revision']
    pairs = set()
    for row in links:
        pair = row['method_id'], row['case_id']
        if (pair in pairs or roles.get(pair[0]) != 'method' or roles.get(pair[1]) != 'case'
                or not isinstance(row['reason'], str) or not 1 <= len(row['reason']) <= 1500
                or type(row['position']) is not int or row['position'] < 0):
            raise ValueError('方法與案例的歸屬無效。')
        pairs.add(pair)
    if any(role == 'case' and not any(case == ident for _, case in pairs) for ident, role in roles.items()):
        raise ValueError('每個案例需要至少一個方法。')
    db.execute('''CREATE TABLE IF NOT EXISTS knowledge_hierarchy (
        note_id INTEGER PRIMARY KEY REFERENCES notes(id), role TEXT NOT NULL,
        stable_key TEXT NOT NULL UNIQUE, position INTEGER NOT NULL, created_at TEXT NOT NULL)''')
    db.execute('''CREATE TABLE IF NOT EXISTS knowledge_method_cases (
        method_id INTEGER NOT NULL REFERENCES notes(id), case_id INTEGER NOT NULL REFERENCES notes(id),
        reason TEXT NOT NULL, position INTEGER NOT NULL, created_at TEXT NOT NULL,
        method_revision INTEGER NOT NULL, case_revision INTEGER NOT NULL,
        PRIMARY KEY(method_id,case_id))''')
    # Existing source/memory deletion paths scrub notes. These triggers extend
    # the same content-erasure guarantee to authored membership explanations.
    db.execute('''CREATE TRIGGER IF NOT EXISTS hierarchy_scrub_deleted_note
        AFTER UPDATE OF deleted_at ON notes WHEN NEW.deleted_at IS NOT NULL BEGIN
        DELETE FROM knowledge_method_cases WHERE method_id=NEW.id OR case_id=NEW.id;
        DELETE FROM knowledge_hierarchy WHERE note_id=NEW.id; END''')
    db.execute('''CREATE TRIGGER IF NOT EXISTS hierarchy_scrub_removed_note
        BEFORE DELETE ON notes BEGIN
        DELETE FROM knowledge_method_cases WHERE method_id=OLD.id OR case_id=OLD.id;
        DELETE FROM knowledge_hierarchy WHERE note_id=OLD.id; END''')
    now = memory.utc_now()
    db.executemany('INSERT INTO knowledge_hierarchy VALUES(?,?,?,?,?)',
                   [(r['note_id'],r['role'],r['key'],r['position'],now) for r in entries])
    db.executemany('INSERT INTO knowledge_method_cases VALUES(?,?,?,?,?,?,?)',
                   [(r['method_id'],r['case_id'],r['reason'],r['position'],now,
                     versions[r['method_id']],versions[r['case_id']]) for r in links])


def project_hierarchy(db, nodes, edges, *, view, expanded_method_id, needle, cutoff):
    roles, links = hierarchy_snapshot(db, nodes, as_of=cutoff)
    methods = {ident for ident, row in roles.items() if row['role'] == 'method'}
    cases = {ident for ident, row in roles.items() if row['role'] == 'case'}
    info = {'configured': bool(roles), 'method_count': len(methods), 'case_count': len(cases),
            'evidence_count': len(nodes) - len(methods) - len(cases), 'expanded_method_id': None,
            'visible_cases': 0, 'view': view}
    parents = {}
    for row in db.execute('SELECT note_id,parent_note_id FROM knowledge_parents ORDER BY note_id,parent_note_id'):
        if row[0] in nodes and row[1] in nodes:
            parents.setdefault(row[0], []).append(row[1])
    memberships = {}
    for link in links:
        memberships.setdefault(link['case_id'], []).append(link)
    for ident, node in nodes.items():
        node['hierarchy_role'] = roles.get(ident, {}).get('role', 'evidence')
        node['evidence_count'] = len(parents.get(ident, []))
        if ident in methods:
            node['case_ids'] = [link['case_id'] for link in links if link['method_id'] == ident]
            node['case_count'] = len(node['case_ids'])
        if ident in cases:
            node['method_ids'] = [r['method_id'] for r in memberships.get(ident, [])]
    if view == 'all' or not roles:
        return nodes, edges, info
    expanded = expanded_method_id if expanded_method_id in methods else None
    info['expanded_method_id'] = expanded
    selected_cases = {r['case_id'] for r in links if r['method_id'] == expanded}
    if needle:
        hits = {ident for ident, node in nodes.items() if node['matched']}
        matched_cases = {ident for ident in cases if ident in hits or set(parents.get(ident, ())) & hits}
        matched_methods = {ident for ident in methods if ident in hits or set(parents.get(ident, ())) & hits}
        matched_methods.update(r['method_id'] for r in links if r['case_id'] in matched_cases)
        for ident in matched_methods | matched_cases:
            nodes[ident]['matched'] = True
        selected_cases.update(matched_cases)
    selected_cases = {ident for ident in selected_cases if memberships.get(ident)}
    case_groups = {}
    for ident in sorted(selected_cases):
        options = memberships[ident]
        relation = next((r for r in options if r['method_id'] == expanded), options[0])
        parent = relation['method_id']
        group = case_groups.setdefault(parent, [])
        index = len(group); group.append(ident)
        nodes[ident].update(parent_method_id=parent, membership_reason=relation['reason'],
                            satellite_radius=46 + (index // 10) * 24,
                            satellite_angle=2 * math.pi * (index % 10) / min(10, sum(r['method_id'] == parent for r in links)))
    selected = methods | selected_cases
    nodes = {ident: node for ident, node in nodes.items() if ident in selected}
    edges = [edge for edge in edges if edge['from_id'] in nodes and edge['to_id'] in nodes]
    info['visible_cases'] = len(selected_cases)
    return nodes, edges, info


def ranked_hierarchy(db, candidates, ranked, *, overview=False, cutoff=None, limit=8, mandatory_pairs=()):
    """Prefer a grounded method → case → original bundle within the same scope.

    The caller keeps the normal keyword ranking for explicit original/visual or
    experiment requests. No hidden or stale parent is admitted by this helper.
    """
    by_id = {row['id']: row for row in candidates}
    roles, links = hierarchy_snapshot(db, by_id, as_of=cutoff)
    methods = {ident for ident, row in roles.items() if row['role'] == 'method'
               and by_id[ident]['learning']['status'] == 'ready'}
    if not methods:
        return ranked, {}
    parents = {ident: [] for ident in roles}
    for row in db.execute('SELECT note_id,parent_note_id FROM knowledge_parents'):
        if row[0] in roles and row[1] in by_id:
            parents[row[0]].append(row[1])
    priority = {row['id']: index for index, row in enumerate(ranked)}
    hits = set(priority)
    method_order = sorted(methods, key=lambda ident: (
        min([priority.get(ident, 10**9)] + [priority.get(p, 10**9) + 1 for p in parents[ident]]
            + [priority.get(r['case_id'], 10**9) + 1 for r in links if r['method_id'] == ident]),
        roles[ident]['position'], ident))
    if not overview:
        method_order = [ident for ident in method_order if ident in hits or set(parents[ident]) & hits
                        or any(r['case_id'] in hits for r in links if r['method_id'] == ident)]
    if not method_order:
        return ranked, {}
    selected = []
    def add(ident):
        if ident in by_id and ident not in selected and len(selected) < limit:
            selected.append(ident)
    # Counterevidence only has meaning alongside the statement it qualifies.
    # Keep each pair whole before allocating space to the preferred bundle.
    for anchor, target in mandatory_pairs:
        pair = [ident for ident in dict.fromkeys((anchor,target)) if ident in by_id]
        if len(pair) == 2 and len(set(pair)-set(selected)) <= limit-len(selected):
            for ident in pair:
                add(ident)
    # Lead with a transferable method, immediately accompanied by a case and
    # original evidence. Further methods cannot displace this first bundle.
    for ident in method_order:
        add(ident)
        choices = [r['case_id'] for r in links if r['method_id'] == ident and r['case_id'] in by_id]
        choices.sort(key=lambda key: (priority.get(key, 10**9), key))
        if choices:
            case = choices[0]; add(case)
            evidence = sorted(parents[case], key=lambda key: (by_id[key]['kind'] not in ('source_excerpt','user_added'), priority.get(key, 10**9), key))
            if evidence: add(evidence[0])
        elif parents[ident]:
            add(sorted(parents[ident], key=lambda key: (by_id[key]['kind'] not in ('source_excerpt','user_added'), priority.get(key, 10**9), key))[0])
        if len(selected) >= limit: break
    for item in ranked:
        add(item['id'])
    return [by_id[ident] for ident in selected], roles
