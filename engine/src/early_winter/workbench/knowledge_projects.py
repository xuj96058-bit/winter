"""Durable display projects for the knowledge map; source content is never edited.

Reading needs no migration. Only explicit settings writes initialize the two
small tables. A source belongs to at most one project; unassigned ready sources
form their own fallback system. Project membership is not a knowledge relation.
"""
from contextlib import closing
import hashlib
import sqlite3
import uuid

from memory_training import memory_agent as memory


PALETTE = ('#69d8df', '#f3bf72', '#b399ef', '#7cdeb0', '#e69ec6', '#8baaf2', '#ef9c82')


def _has_schema(db):
    return db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='knowledge_projects'").fetchone() is not None


def _schema(db):
    db.execute('''CREATE TABLE IF NOT EXISTS knowledge_projects (
        id TEXT PRIMARY KEY, name TEXT NOT NULL, name_key TEXT NOT NULL UNIQUE,
        color TEXT NOT NULL, position INTEGER NOT NULL, created_at TEXT NOT NULL, updated_at TEXT NOT NULL)''')
    db.execute('''CREATE TABLE IF NOT EXISTS knowledge_project_sources (
        source_id TEXT PRIMARY KEY REFERENCES knowledge_sources(id),
        project_id TEXT NOT NULL REFERENCES knowledge_projects(id))''')


def project_snapshot(db, sources, *, include_empty=False):
    """Project metadata scoped to the supplied ready/visible source rows."""
    source_map = {source['id']: source for source in sources}
    configured, assigned = [], {}
    if _has_schema(db):
        configured = [dict(row) for row in db.execute('SELECT * FROM knowledge_projects ORDER BY position,id')]
        assigned = {row['source_id']: row['project_id'] for row in db.execute('SELECT * FROM knowledge_project_sources')
                    if row['source_id'] in source_map}
    result = []
    for row in configured:
        ids = sorted(key for key, value in assigned.items() if value == row['id'])
        if ids or include_empty:
            result.append({'id': row['id'], 'name': row['name'], 'color': row['color'],
                           'source_ids': ids, 'source_titles': [source_map[key]['title'] for key in ids],
                           'configured': True, 'position': row['position']})
    for source in sources:
        if source['id'] not in assigned:
            seed = int(hashlib.sha256(source['id'].encode()).hexdigest()[:8], 16)
            result.append({'id': 'source:' + source['id'], 'name': source['title'],
                           'color': PALETTE[seed % len(PALETTE)], 'source_ids': [source['id']],
                           'source_titles': [source['title']], 'configured': False,
                           'position': len(configured) + len(result)})
    return result


class KnowledgeProjects:
    def __init__(self, store):
        self.path = store.path

    def _connect(self, *, write=False):
        path = self.path.resolve()
        db = sqlite3.connect(path if write else path.as_uri() + '?mode=ro', uri=not write)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA foreign_keys=ON')
        return db

    def list_projects(self):
        with closing(self._connect()) as db:
            db.execute('BEGIN')
            sources = [dict(row) for row in db.execute("SELECT id,title FROM knowledge_sources WHERE status='ready' ORDER BY created_at,id")]
            return project_snapshot(db, sources, include_empty=True)

    def save_project(self, name, source_ids, *, project_id=None, color=PALETTE[0]):
        if (not isinstance(name, str) or not name.strip() or len(name.strip()) > 80
                or any(ord(c) < 32 for c in name)):
            raise ValueError('恆星名稱需為 1 至 80 字，不能包含控制字元。')
        if color not in PALETTE:
            raise ValueError('請選擇有效的恆星顏色。')
        if (not isinstance(source_ids, (list, tuple)) or any(not isinstance(x, str) or not x for x in source_ids)
                or len(source_ids) != len(set(source_ids))):
            raise ValueError('知識來源選擇無效。')
        if project_id is not None and (not isinstance(project_id, str) or not project_id.startswith('project:')):
            raise ValueError('專案識別無效。')
        name = name.strip()
        with closing(self._connect(write=True)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            _schema(db)
            for source_id in source_ids:
                row = db.execute("SELECT status FROM knowledge_sources WHERE id=?", (source_id,)).fetchone()
                if row is None or row[0] != 'ready':
                    raise ValueError('來源已刪除或不存在，請重新選擇。')
            existing = db.execute('SELECT * FROM knowledge_projects WHERE id=?', (project_id,)).fetchone() if project_id else None
            if project_id and existing is None:
                raise ValueError('專案已不存在，請重新開啟設定。')
            duplicate = db.execute('SELECT id FROM knowledge_projects WHERE name_key=?', (name.casefold(),)).fetchone()
            if duplicate and duplicate[0] != project_id:
                raise ValueError('已有同名恆星，請選取它編輯或使用其他名稱。')
            now = memory.utc_now()
            if existing:
                db.execute('UPDATE knowledge_projects SET name=?,name_key=?,color=?,updated_at=? WHERE id=?',
                           (name, name.casefold(), color, now, project_id))
            else:
                project_id = 'project:' + str(uuid.uuid4())
                position = db.execute('SELECT COALESCE(MAX(position),-1)+1 FROM knowledge_projects').fetchone()[0]
                db.execute('INSERT INTO knowledge_projects VALUES(?,?,?,?,?,?,?)',
                           (project_id, name, name.casefold(), color, position, now, now))
            db.execute('DELETE FROM knowledge_project_sources WHERE project_id=?', (project_id,))
            for source_id in source_ids:
                db.execute('INSERT INTO knowledge_project_sources VALUES(?,?) ON CONFLICT(source_id) DO UPDATE SET project_id=excluded.project_id',
                           (source_id, project_id))
            return project_id

    def delete_project(self, project_id):
        if not isinstance(project_id, str) or not project_id.startswith('project:'):
            raise ValueError('專案識別無效。')
        with closing(self._connect(write=True)) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if not _has_schema(db):
                return False
            db.execute('DELETE FROM knowledge_project_sources WHERE project_id=?', (project_id,))
            return bool(db.execute('DELETE FROM knowledge_projects WHERE id=?', (project_id,)).rowcount)
