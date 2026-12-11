"""Managed local knowledge with revocable provenance and content-free tombstones.

The original file, extracted sections, memory cards and API copies live in the
same SQLite database. Research result files are referenced, never rewritten.
"""
from contextlib import closing
import hashlib
import json
from pathlib import Path
import uuid

from . import memory_agent as memory
from .knowledge_import import extract_document


def _placeholders(values):
    return ','.join('?' for _ in values)


def _schema(db):
    db.executescript("""
    CREATE TABLE IF NOT EXISTS knowledge_sources (
      id TEXT PRIMARY KEY, title TEXT NOT NULL, filename TEXT NOT NULL, kind TEXT NOT NULL,
      media_type TEXT NOT NULL, content BLOB, content_hash TEXT NOT NULL,
      status TEXT NOT NULL, warnings TEXT NOT NULL, created_at TEXT NOT NULL, deleted_at TEXT);
    CREATE UNIQUE INDEX IF NOT EXISTS knowledge_active_content
      ON knowledge_sources(content_hash) WHERE status='ready';
    CREATE TABLE IF NOT EXISTS knowledge_shared_pdf (
      source_id TEXT PRIMARY KEY REFERENCES knowledge_sources(id), doc_id TEXT NOT NULL UNIQUE);
    CREATE TABLE IF NOT EXISTS knowledge_sections (
      id INTEGER PRIMARY KEY, source_id TEXT NOT NULL REFERENCES knowledge_sources(id),
      note_id INTEGER NOT NULL UNIQUE REFERENCES notes(id), ordinal INTEGER NOT NULL,
      locator TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS knowledge_images (
      id TEXT PRIMARY KEY, source_id TEXT NOT NULL REFERENCES knowledge_sources(id),
      note_id INTEGER NOT NULL REFERENCES notes(id), ordinal INTEGER NOT NULL,
      filename TEXT NOT NULL, media_type TEXT NOT NULL, data BLOB NOT NULL,
      sha256 TEXT NOT NULL, width INTEGER NOT NULL, height INTEGER NOT NULL,
      size_bytes INTEGER NOT NULL,
      UNIQUE(source_id,ordinal));
    CREATE INDEX IF NOT EXISTS knowledge_images_by_memory ON knowledge_images(note_id,ordinal);
    CREATE TABLE IF NOT EXISTS knowledge_legacy_sources (
      source_id TEXT NOT NULL REFERENCES knowledge_sources(id), note_id INTEGER NOT NULL REFERENCES notes(id),
      PRIMARY KEY(source_id,note_id));
    CREATE TABLE IF NOT EXISTS knowledge_memories (
      note_id INTEGER PRIMARY KEY REFERENCES notes(id), kind TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS knowledge_memory_sources (
      note_id INTEGER NOT NULL REFERENCES notes(id), source_id TEXT NOT NULL REFERENCES knowledge_sources(id),
      PRIMARY KEY(note_id,source_id));
    CREATE INDEX IF NOT EXISTS knowledge_memory_sources_by_source ON knowledge_memory_sources(source_id,note_id);
    CREATE TABLE IF NOT EXISTS knowledge_parents (
      note_id INTEGER NOT NULL REFERENCES notes(id), parent_note_id INTEGER NOT NULL REFERENCES notes(id),
      PRIMARY KEY(note_id,parent_note_id));
    CREATE INDEX IF NOT EXISTS knowledge_parents_by_parent ON knowledge_parents(parent_note_id,note_id);
    CREATE TABLE IF NOT EXISTS knowledge_evidence (
      id INTEGER PRIMARY KEY, note_id INTEGER NOT NULL REFERENCES notes(id),
      experiment_id TEXT NOT NULL, verdict TEXT NOT NULL, summary TEXT NOT NULL,
      relation TEXT NOT NULL DEFAULT 'manual_evidence', created_at TEXT NOT NULL, deleted_at TEXT);
    CREATE TABLE IF NOT EXISTS knowledge_jobs (
      id TEXT PRIMARY KEY, revision INTEGER NOT NULL, status TEXT NOT NULL,
      created_at TEXT NOT NULL, completed_at TEXT);
    CREATE TABLE IF NOT EXISTS knowledge_job_sources (
      job_id TEXT NOT NULL REFERENCES knowledge_jobs(id), source_id TEXT NOT NULL REFERENCES knowledge_sources(id),
      PRIMARY KEY(job_id,source_id));
    CREATE TABLE IF NOT EXISTS knowledge_job_memories (
      job_id TEXT NOT NULL REFERENCES knowledge_jobs(id), note_id INTEGER NOT NULL REFERENCES notes(id),
      PRIMARY KEY(job_id,note_id));
    CREATE TABLE IF NOT EXISTS knowledge_deletions (
      id INTEGER PRIMARY KEY, source_id TEXT NOT NULL REFERENCES knowledge_sources(id),
      counts TEXT NOT NULL, created_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS knowledge_original_sections (
      note_id INTEGER PRIMARY KEY REFERENCES notes(id), text TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS knowledge_memory_state (
      note_id INTEGER PRIMARY KEY REFERENCES notes(id), title TEXT NOT NULL DEFAULT '',
      revision INTEGER NOT NULL DEFAULT 1, updated_at TEXT NOT NULL,
      edited INTEGER NOT NULL DEFAULT 0, stale INTEGER NOT NULL DEFAULT 0);
    CREATE TABLE IF NOT EXISTS knowledge_memory_learning (
      note_id INTEGER PRIMARY KEY REFERENCES notes(id), revision INTEGER NOT NULL,
      status TEXT NOT NULL, body TEXT NOT NULL DEFAULT '{}', metadata TEXT NOT NULL DEFAULT '{}',
      error TEXT NOT NULL DEFAULT '', token TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL);
    CREATE TABLE IF NOT EXISTS knowledge_source_learning (
      source_id TEXT PRIMARY KEY REFERENCES knowledge_sources(id), status TEXT NOT NULL,
      body TEXT NOT NULL DEFAULT '{}', metadata TEXT NOT NULL DEFAULT '{}', error TEXT NOT NULL DEFAULT '',
      token TEXT NOT NULL DEFAULT '', fingerprint TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL);
    CREATE TRIGGER IF NOT EXISTS knowledge_source_guard BEFORE INSERT ON knowledge_memory_sources
    WHEN NOT EXISTS(SELECT 1 FROM knowledge_sources WHERE id=NEW.source_id AND status='ready')
    BEGIN SELECT RAISE(ABORT,'Source has been deleted or is unavailable'); END;
    """)
    if 'memory_revision' not in {row[1] for row in db.execute('PRAGMA table_info(knowledge_evidence)')}:
        db.execute('ALTER TABLE knowledge_evidence ADD COLUMN memory_revision INTEGER NOT NULL DEFAULT 1')
    from .knowledge_graph import initialize_schema
    initialize_schema(db)
    db.commit()


def _editor_rows(db):
    """Idempotently adopt old books without changing their IDs or working text."""
    with db:
        db.execute('INSERT OR IGNORE INTO knowledge_original_sections(note_id,text) '
                   'SELECT s.note_id,n.raw FROM knowledge_sections s JOIN notes n ON n.id=s.note_id')
        db.execute('INSERT OR IGNORE INTO knowledge_memory_state(note_id,updated_at) '
                   'SELECT k.note_id,n.created FROM knowledge_memories k JOIN notes n ON n.id=k.note_id')
        db.execute("INSERT OR IGNORE INTO knowledge_memory_learning(note_id,revision,status,updated_at) "
                   "SELECT k.note_id,1,CASE WHEN n.deleted_at IS NULL THEN 'pending' ELSE 'deleted' END,n.created "
                   'FROM knowledge_memories k JOIN notes n ON n.id=k.note_id')
        db.execute("INSERT OR IGNORE INTO knowledge_source_learning(source_id,status,updated_at) "
                   "SELECT id,CASE WHEN status='ready' THEN 'pending' ELSE 'deleted' END,created_at FROM knowledge_sources")


class KnowledgeStore:
    """Public methods open/close their own connection; safe for HTTP request threads."""
    def __init__(self, db_path):
        self.path = Path(db_path)
        with closing(memory.connect(self.path)) as db:
            # A managed deletion must not leave an old readable WAL snapshot.
            # SQLite checkpoints when converting an idle WAL database; an active
            # competing connection causes initialization to fail rather than
            # pretending deletion can meet that contract.
            mode = db.execute('PRAGMA journal_mode=DELETE').fetchone()[0]
            if mode.lower() != 'delete':
                raise ValueError('知識庫需要 DELETE journal 模式；請關閉其他資料庫使用者後重試。')
            _schema(db)
            self._adopt_legacy(db)
            _editor_rows(db)

    def _open(self):
        db = memory.connect(self.path)
        if db.execute('PRAGMA journal_mode').fetchone()[0].lower() != 'delete':
            db.close()
            raise ValueError('知識庫日誌模式已變更；請關閉其他使用者並重新啟動知識區。')
        self._adopt_legacy(db)
        _editor_rows(db)
        return db

    @staticmethod
    def _adopt_legacy(db):
        """Expose prior CLI experiences without changing their note/card identities.

        Event-import notes remain research evidence, not user-uploaded books.
        Tombstones are never candidates for adoption.
        """
        pending = db.execute('SELECT n.id,n.raw,n.created FROM notes n '
            'LEFT JOIN knowledge_memories k ON k.note_id=n.id LEFT JOIN event_imports e ON e.note_id=n.id '
            'WHERE k.note_id IS NULL AND e.note_id IS NULL AND n.deleted_at IS NULL').fetchall()
        if not pending:
            return
        with db:
            db.execute('BEGIN IMMEDIATE')
            for row in pending:
                if db.execute('SELECT 1 FROM knowledge_memories WHERE note_id=?', (row['id'],)).fetchone():
                    continue
                content = row['raw'].encode('utf-8')
                fingerprint = hashlib.sha256(content).hexdigest()
                existing = db.execute("SELECT id FROM knowledge_sources WHERE content_hash=? AND status='ready'", (fingerprint,)).fetchone()
                source_id = existing[0] if existing else str(uuid.uuid4())
                if not existing:
                    db.execute('INSERT INTO knowledge_sources VALUES(?,?,?,?,?,?,?,?,?,?,NULL)',
                        (source_id, f'既有經驗 #{row["id"]}', f'legacy-note-{row["id"]}.txt', 'experience',
                         'text/plain', content, fingerprint, 'ready', '[]', row['created']))
                ordinal = db.execute('SELECT COALESCE(max(ordinal),0)+1 FROM knowledge_sections WHERE source_id=?', (source_id,)).fetchone()[0]
                db.execute('INSERT INTO knowledge_sections(source_id,note_id,ordinal,locator) VALUES(?,?,?,?)',
                           (source_id, row['id'], ordinal, f'既有經驗 #{row["id"]}'))
                db.execute("INSERT INTO knowledge_memories VALUES(?,'source_excerpt')", (row['id'],))
                db.execute('INSERT INTO knowledge_memory_sources VALUES(?,?)', (row['id'], source_id))
                db.execute('INSERT INTO knowledge_legacy_sources VALUES(?,?)', (source_id, row['id']))
                for card in db.execute('SELECT api_run_id FROM cards WHERE note_id=? AND api_run_id IS NOT NULL', (row['id'],)):
                    if db.execute('SELECT 1 FROM runs WHERE id=?', (card[0],)).fetchone():
                        db.execute('INSERT OR IGNORE INTO knowledge_run_sources VALUES(?,?)', (card[0], source_id))
            # Prior retrieval snapshots contain their note IDs; bind them now so
            # later deletion can scrub those managed historical copies as well.
            for run in db.execute('SELECT id,body FROM runs'):
                try:
                    sources = memory.data_source_ids(db, json.loads(run['body']))
                except (TypeError, ValueError):
                    continue
                db.executemany('INSERT OR IGNORE INTO knowledge_run_sources VALUES(?,?)', [(run['id'], s) for s in sources])

    @staticmethod
    def _source(db, source_id):
        row = db.execute('SELECT id,title,filename,kind,media_type,status,warnings,created_at,deleted_at '
                         'FROM knowledge_sources WHERE id=?', (str(source_id),)).fetchone()
        if row is None:
            raise ValueError('找不到這筆知識來源。')
        result = dict(row)
        result['warnings'] = json.loads(result['warnings'])
        result['section_count'] = db.execute('SELECT count(*) FROM knowledge_sections WHERE source_id=?', (source_id,)).fetchone()[0]
        result['memory_count'] = db.execute('SELECT count(*) FROM knowledge_memory_sources s JOIN notes n ON n.id=s.note_id '
            'LEFT JOIN knowledge_memory_state m ON m.note_id=n.id '
            'WHERE s.source_id=? AND n.deleted_at IS NULL AND COALESCE(m.stale,0)=0', (source_id,)).fetchone()[0]
        result['experiment_count'] = db.execute('SELECT count(DISTINCT e.experiment_id) FROM knowledge_evidence e '
                    'JOIN knowledge_memory_sources s ON s.note_id=e.note_id WHERE s.source_id=?', (source_id,)).fetchone()[0]
        result['learning'] = KnowledgeStore._source_learning(db, source_id)
        result['image_count'] = db.execute('SELECT count(*) FROM knowledge_images i JOIN notes n ON n.id=i.note_id '
            'WHERE i.source_id=? AND n.deleted_at IS NULL', (source_id,)).fetchone()[0] if result['status'] == 'ready' else 0
        return result

    def list_sources(self, include_deleted=True):
        with closing(self._open()) as db:
            clause = '' if include_deleted else "WHERE status='ready'"
            ids = [row[0] for row in db.execute('SELECT id FROM knowledge_sources ' + clause + ' ORDER BY created_at DESC,id')]
            return [self._source(db, source_id) for source_id in ids]

    @staticmethod
    def _prepare_pdf(db, body):
        """Run potentially slow local parsing before reserving the knowledge DB for writes."""
        from early_winter.document_library import document_info
        from early_winter.document_parser import parse_pdf, parser_revision
        info = document_info(hashlib.sha256(body).hexdigest(), store_path=db)
        if not info or info['retryable'] or info['parser_revision'] != parser_revision():
            return parse_pdf(body)
        return None

    @staticmethod
    def _share_pdf(db, source_id, pages):
        """Index an active PDF and bind it to the source in the same transaction."""
        from early_winter.document_library import index_pdf
        existing = db.execute('SELECT doc_id FROM knowledge_shared_pdf WHERE source_id=?', (source_id,)).fetchone()
        if existing and pages is None:
            return existing[0]
        source = db.execute("SELECT filename,content FROM knowledge_sources "
                            "WHERE id=? AND media_type='application/pdf' AND status='ready'", (source_id,)).fetchone()
        if not source:
            raise ValueError('找不到可加入部門搜尋的 PDF。')
        doc_id = index_pdf(bytes(source['content']), source['filename'], store_path=db, pages=pages)
        if not existing:
            db.execute('INSERT INTO knowledge_shared_pdf(source_id,doc_id) VALUES(?,?)', (source_id, doc_id))
        return doc_id

    def shared_pdf(self, source_id):
        with closing(self._open()) as db:
            row = db.execute("SELECT p.doc_id FROM knowledge_shared_pdf p JOIN knowledge_sources s "
                             "ON s.id=p.source_id WHERE p.source_id=? AND s.status='ready'", (source_id,)).fetchone()
            return row[0] if row else None

    def share_pdf(self, source_id):
        """Opt an older library document or chat attachment into department search."""
        with closing(self._open()) as db, db:
            row = db.execute("SELECT content FROM knowledge_sources WHERE id=? AND media_type='application/pdf' "
                             "AND status='ready'", (source_id,)).fetchone()
            if not row:
                raise ValueError('找不到可加入部門搜尋的 PDF。')
            pages = self._prepare_pdf(db, row[0])
            db.execute('BEGIN IMMEDIATE')
            return self._share_pdf(db, source_id, pages)

    def import_source(self, filename, data, title='', kind='book', *, share_pdf=True):
        if kind not in ('book', 'experience'):
            raise ValueError('知識類型必須為 book 或 experience。')
        filename = str(filename).replace('\\', '/').split('/')[-1]
        title = str(title).strip() or filename
        if not filename or not title or len(title) > 200 or len(filename) > 240:
            raise ValueError('請提供有效的名稱（200 字以內）。')
        is_shared_pdf = share_pdf and filename.lower().endswith('.pdf')
        parsed = extract_document(filename, data, allow_image_only_pdf=is_shared_pdf)
        fingerprint = hashlib.sha256(data).hexdigest()
        with closing(self._open()) as db, db:
            pages = self._prepare_pdf(db, data) if is_shared_pdf else None
            db.execute('BEGIN IMMEDIATE')
            old = db.execute("SELECT id FROM knowledge_sources WHERE content_hash=? AND status='ready'", (fingerprint,)).fetchone()
            if old:
                if is_shared_pdf:
                    self._share_pdf(db, old[0], pages)
                return {**self._source(db, old[0]), 'duplicate': True}
            source_id, created = str(uuid.uuid4()), memory.utc_now()
            db.execute('INSERT INTO knowledge_sources VALUES(?,?,?,?,?,?,?,?,?,?,NULL)',
                (source_id, title, filename, kind, parsed['media_type'], data, fingerprint, 'ready',
                 memory.dump(parsed['warnings']), created))
            for ordinal, section in enumerate(parsed['sections'], 1):
                note_id = db.execute('INSERT INTO notes(raw,created) VALUES(?,?)', (section['text'], created)).lastrowid
                db.execute('INSERT INTO knowledge_sections(source_id,note_id,ordinal,locator) VALUES(?,?,?,?)',
                           (source_id, note_id, ordinal, section['locator']))
                db.execute("INSERT INTO knowledge_memories VALUES(?,'source_excerpt')", (note_id,))
                db.execute('INSERT INTO knowledge_memory_sources VALUES(?,?)', (note_id, source_id))
                self._new_editor_memory(db, note_id, created, original=section['text'])
            db.execute("INSERT INTO knowledge_source_learning(source_id,status,updated_at) VALUES(?,'pending',?)", (source_id, created))
            if is_shared_pdf:
                self._share_pdf(db, source_id, pages)
            result = self._source(db, source_id)
            result['duplicate'] = False
            return result

    def import_experience(self, text, title='', images=None):
        """Atomically save original charts and their full accompanying text together.

        Image evidence is immutable. Ordinary text experiences retain the
        existing paragraph extraction and content-deduplication behavior.
        """
        from .knowledge_images import (IMAGE_ONLY_TEXT, MAX_IMAGE_EXPERIENCE_CHARS,
                                       experience_fingerprint, validate_images)
        if not isinstance(text, str):
            raise ValueError('經驗原文必須為文字。')
        attachments = validate_images(images)
        if not attachments:
            if not text.strip():
                raise ValueError('請提供經驗原文或至少一張圖片。')
            return self.import_source('experience.txt', text.encode('utf-8'), title, 'experience')
        title = str(title).strip()
        if not title or len(title) > 200:
            raise ValueError('請提供有效的名稱（200 字以內）。')
        if len(text) > MAX_IMAGE_EXPERIENCE_CHARS:
            raise ValueError('附圖經驗的文字最多 24000 字元；請按完整分析案例分開匯入。')
        if '\x00' in text:
            raise ValueError('經驗原文包含無效字元，請移除後重試。')
        original_text = text
        note_text = text if text.strip() else IMAGE_ONLY_TEXT
        fingerprint = experience_fingerprint(original_text, attachments)
        with closing(self._open()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            old = db.execute("SELECT id FROM knowledge_sources WHERE content_hash=? AND status='ready'", (fingerprint,)).fetchone()
            if old:
                return {**self._source(db, old[0]), 'duplicate': True}
            source_id, created = str(uuid.uuid4()), memory.utc_now()
            db.execute('INSERT INTO knowledge_sources VALUES(?,?,?,?,?,?,?,?,?,?,NULL)',
                (source_id, title, 'experience.txt', 'experience', 'text/plain',
                 original_text.encode('utf-8'), fingerprint, 'ready', '[]', created))
            note_id = db.execute('INSERT INTO notes(raw,created) VALUES(?,?)', (note_text, created)).lastrowid
            db.execute('INSERT INTO knowledge_sections(source_id,note_id,ordinal,locator) VALUES(?,?,1,?)',
                       (source_id, note_id, '圖文經驗 · 完整貼文與圖片'))
            db.execute("INSERT INTO knowledge_memories VALUES(?,'source_excerpt')", (note_id,))
            db.execute('INSERT INTO knowledge_memory_sources VALUES(?,?)', (note_id, source_id))
            self._new_editor_memory(db, note_id, created, original=note_text)
            for item in attachments:
                db.execute('INSERT INTO knowledge_images VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                    (str(uuid.uuid4()), source_id, note_id, item['ordinal'], item['filename'], item['media_type'],
                     item['data'], item['sha256'], item['width'], item['height'], item['size_bytes']))
            db.execute("INSERT INTO knowledge_source_learning(source_id,status,updated_at) VALUES(?,'pending',?)", (source_id, created))
            return {**self._source(db, source_id), 'duplicate': False}

    @staticmethod
    def _images(db, *, source_id=None, memory_id=None, include_content=False):
        columns = 'i.id,i.source_id,i.note_id,i.ordinal,i.filename,i.media_type,i.sha256,i.width,i.height,i.size_bytes'
        if include_content:
            columns += ',i.data'
        selector, value = ('i.source_id', str(source_id)) if source_id is not None else ('i.note_id', int(memory_id))
        return [dict(row) for row in db.execute('SELECT ' + columns + ' FROM knowledge_images i '
            'JOIN knowledge_sources s ON s.id=i.source_id JOIN notes n ON n.id=i.note_id '
            'JOIN knowledge_memories m ON m.note_id=i.note_id '
            "WHERE s.status='ready' AND n.deleted_at IS NULL AND m.kind='source_excerpt' AND " + selector + '=? '
            'ORDER BY i.source_id,i.ordinal', (value,))]

    def source_images(self, source_id, include_content=False):
        with closing(self._open()) as db:
            self._source(db, source_id)
            return self._images(db, source_id=source_id, include_content=include_content)

    def memory_images(self, memory_id, include_content=False):
        with closing(self._open()) as db:
            self._memory(db, int(memory_id))
            return self._images(db, memory_id=memory_id, include_content=include_content)

    @staticmethod
    def _memory(db, note_id, source_cache=None):
        row = db.execute('SELECT n.id,n.raw,n.created,n.deleted_at,k.kind FROM notes n '
                         'JOIN knowledge_memories k ON k.note_id=n.id WHERE n.id=?', (note_id,)).fetchone()
        if row is None:
            raise ValueError('找不到這條記憶。')
        result = dict(row)
        result['text'] = result['raw']
        result['created_at'] = result.pop('created')
        result['status'] = 'deleted' if result['deleted_at'] else 'active'
        state = db.execute('SELECT * FROM knowledge_memory_state WHERE note_id=?', (note_id,)).fetchone()
        result.update(title=state['title'] if state else '', revision=state['revision'] if state else 1,
                      updated_at=state['updated_at'] if state else result['created_at'],
                      edited=bool(state['edited']) if state else False)
        if state and state['stale'] and result['status'] != 'deleted':
            result['status'] = 'stale'
        result['learning'] = KnowledgeStore._memory_learning(db, note_id, result['revision'], result['status'])
        card = None if result['deleted_at'] else db.execute(
            'SELECT id,body,approved,created FROM cards WHERE note_id=? AND invalidated_at IS NULL ORDER BY id DESC LIMIT 1', (note_id,)).fetchone()
        result['card'] = json.loads(card['body']) if card else None
        result['card_id'] = card['id'] if card else None
        result['approved'] = bool(card['approved']) if card else False
        result['source_ids'] = memory.note_source_ids(db, [note_id])
        source_cache = {} if source_cache is None else source_cache
        for source_id in result['source_ids']:
            if source_id not in source_cache:
                source_cache[source_id] = KnowledgeStore._source(db, source_id)
        result['sources'] = [source_cache[source_id] for source_id in result['source_ids']]
        result['locator'] = next((r[0] for r in db.execute('SELECT locator FROM knowledge_sections WHERE note_id=?', (note_id,))), '')
        result['evidence_count'] = db.execute('SELECT count(*) FROM knowledge_evidence WHERE note_id=? AND deleted_at IS NULL', (note_id,)).fetchone()[0]
        result['image_count'] = db.execute('SELECT count(*) FROM knowledge_images WHERE note_id=?', (note_id,)).fetchone()[0] if result['status'] == 'active' else 0
        return result

    def list_memories(self, query=''):
        with closing(self._open()) as db:
            ids = [row[0] for row in db.execute('SELECT n.id FROM notes n JOIN knowledge_memories k ON k.note_id=n.id '
                'JOIN knowledge_memory_state m ON m.note_id=n.id WHERE n.deleted_at IS NULL AND m.stale=0 ORDER BY n.id DESC')]
            source_cache = {}
            result = [self._memory(db, note_id, source_cache) for note_id in ids]
            if query and str(query).strip():
                needle = str(query).casefold().strip()
                result = [item for item in result if needle in item['raw'].casefold() or needle in item['title'].casefold() or
                          any(needle in source['title'].casefold() for source in item['sources']) or
                          (item['card'] and needle in memory.dump(item['card']).casefold()) or
                          (item['learning']['status'] == 'ready' and needle in memory.dump(item['learning']['body']).casefold())]
            return result

    def memory_detail(self, memory_id):
        with closing(self._open()) as db:
            source_cache = {}
            item = self._memory(db, int(memory_id), source_cache)
            parents = [self._memory(db, row[0], source_cache) for row in db.execute('SELECT parent_note_id FROM knowledge_parents WHERE note_id=?', (memory_id,))]
            evidence = [dict(row) for row in db.execute('SELECT * FROM knowledge_evidence WHERE note_id=? ORDER BY id', (memory_id,))]
            for record in evidence:
                record['memory_changed'] = record['memory_revision'] != item['revision']
            return {'memory': item, 'sources': item['sources'], 'parents': parents, 'evidence': evidence,
                    'experiments': self._experiments(evidence)}

    @staticmethod
    def _experiments(evidence):
        output = {}
        for row in evidence:
            output.setdefault(row['experiment_id'], {'id': row['experiment_id'], 'relation': row['relation'],
                              'source_deleted': bool(row['deleted_at'])})
            output[row['experiment_id']]['source_deleted'] |= bool(row['deleted_at'])
        return list(output.values())

    def source_detail(self, source_id):
        with closing(self._open()) as db:
            source = self._source(db, source_id)
            sections = [dict(row) for row in db.execute('SELECT s.id,s.ordinal,s.locator,s.note_id,o.text '
                        'FROM knowledge_sections s JOIN knowledge_original_sections o ON o.note_id=s.note_id '
                        'WHERE s.source_id=? ORDER BY ordinal', (source_id,))]
            ids = [row[0] for row in db.execute('SELECT m.note_id FROM knowledge_memory_sources m '
                'LEFT JOIN knowledge_sections s ON s.note_id=m.note_id AND s.source_id=m.source_id '
                'WHERE m.source_id=? ORDER BY CASE WHEN s.ordinal IS NULL THEN 1 ELSE 0 END,s.ordinal,m.note_id', (source_id,))]
            source_cache = {source_id: source}
            memories = [self._memory(db, note_id, source_cache) for note_id in ids]
            evidence = [dict(row) for row in db.execute('SELECT e.* FROM knowledge_evidence e JOIN knowledge_memory_sources s '
                        'ON s.note_id=e.note_id WHERE s.source_id=? ORDER BY e.id', (source_id,))]
            return {'source': source, 'sections': sections, 'memories': memories, 'experiments': self._experiments(evidence)}

    def add_derived_memory(self, text, source_ids=None, parent_memory_ids=None, kind='hypothesis'):
        if not isinstance(text, str) or not text.strip() or len(text) > 24000:
            raise ValueError('記憶內容必須為 1 至 24000 字元。')
        if kind not in ('hypothesis', 'observation', 'summary'):
            raise ValueError('衍生記憶類型無效。')
        with closing(self._open()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            return self._derive(db, text, source_ids or [], parent_memory_ids or [], kind)

    def _derive(self, db, text, source_ids, parent_ids, kind):
        parents = sorted(set(int(i) for i in parent_ids))
        sources = set(str(i) for i in source_ids)
        for parent_id in parents:
            parent = self._memory(db, parent_id)
            if parent['status'] != 'active':
                raise ValueError('不能引用已刪除的記憶。')
            sources.update(parent['source_ids'])
        if not sources:
            raise ValueError('衍生記憶必須附有仍存在的來源或父記憶。')
        for source_id in sources:
            if self._source(db, source_id)['status'] != 'ready':
                raise ValueError('不能引用已刪除的知識來源。')
        note_id = db.execute('INSERT INTO notes(raw,created) VALUES(?,?)', (text.strip(), memory.utc_now())).lastrowid
        db.execute('INSERT INTO knowledge_memories VALUES(?,?)', (note_id, kind))
        db.executemany('INSERT INTO knowledge_memory_sources VALUES(?,?)', [(note_id, source_id) for source_id in sorted(sources)])
        db.executemany('INSERT INTO knowledge_parents VALUES(?,?)', [(note_id, parent_id) for parent_id in parents])
        self._new_editor_memory(db, note_id, memory.utc_now())
        self._invalidate_summaries(db, sources)
        return self._memory(db, note_id)

    @staticmethod
    def _new_editor_memory(db, note_id, created, title='', original=None):
        db.execute('INSERT INTO knowledge_memory_state(note_id,title,updated_at) VALUES(?,?,?)', (note_id, title, created))
        db.execute("INSERT INTO knowledge_memory_learning(note_id,revision,status,updated_at) VALUES(?,1,'pending',?)", (note_id, created))
        if original is not None:
            db.execute('INSERT INTO knowledge_original_sections VALUES(?,?)', (note_id, original))

    @staticmethod
    def _memory_learning(db, note_id, revision, status):
        row = db.execute('SELECT * FROM knowledge_memory_learning WHERE note_id=?', (note_id,)).fetchone()
        if not row:
            return {'status': 'pending', 'body': {}, 'metadata': {}, 'error': '', 'revision': revision, 'updated_at': None}
        result = {key: row[key] for key in ('status', 'error', 'revision', 'updated_at')}
        result.update(body=json.loads(row['body']), metadata=json.loads(row['metadata']))
        if status == 'deleted':
            result.update(status='deleted', body={}, metadata={}, error='')
        elif status == 'stale' or (result['status'] == 'ready' and row['revision'] != revision):
            result['status'] = 'stale'
        return result

    @staticmethod
    def _source_learning(db, source_id):
        row = db.execute('SELECT * FROM knowledge_source_learning WHERE source_id=?', (source_id,)).fetchone()
        counts = db.execute("SELECT count(*) total_count,COALESCE(sum(CASE WHEN l.status='ready' AND l.revision=m.revision THEN 1 ELSE 0 END),0) ready_count "
            'FROM knowledge_memory_sources s JOIN notes n ON n.id=s.note_id '
            'JOIN knowledge_memory_state m ON m.note_id=n.id LEFT JOIN knowledge_memory_learning l ON l.note_id=n.id '
            'WHERE s.source_id=? AND n.deleted_at IS NULL AND m.stale=0', (source_id,)).fetchone()
        result = {'status': row['status'] if row else 'pending', 'body': json.loads(row['body']) if row else {},
                  'metadata': json.loads(row['metadata']) if row else {}, 'error': row['error'] if row else '',
                  'updated_at': row['updated_at'] if row else None, **dict(counts)}
        return result

    @staticmethod
    def _invalidate_summaries(db, source_ids, clear=False):
        now = memory.utc_now()
        for source_id in set(source_ids):
            db.execute("UPDATE knowledge_source_learning SET status=CASE WHEN body='{}' THEN 'pending' ELSE 'stale' END,"
                       "token='',fingerprint='',error='',updated_at=? WHERE source_id=? AND status!='deleted'", (now, source_id))
            if clear:
                db.execute("UPDATE knowledge_source_learning SET body='{}',metadata='{}',status='pending' WHERE source_id=? AND status!='deleted'", (source_id,))

    @staticmethod
    def _validate_edit(text, title):
        if not isinstance(text, str) or not text.strip() or len(text) > 24000:
            raise ValueError('記憶內容必須為 1 至 24000 字元。')
        if not isinstance(title, str) or len(title) > 200:
            raise ValueError('記憶標題不可超過 200 字元。')
        return text.strip(), title.strip()

    @staticmethod
    def _check_revision(item, expected_revision):
        if expected_revision is not None and (type(expected_revision) is not int or expected_revision != item['revision']):
            raise ValueError('這條記憶已被其他操作修改，請重新載入後再儲存。')

    @staticmethod
    def _dependent_ids(db, note_id):
        return [r[0] for r in db.execute('''WITH RECURSIVE impacted(id) AS (
            SELECT ? UNION SELECT p.note_id FROM knowledge_parents p JOIN impacted i ON p.parent_note_id=i.id
        ) SELECT id FROM impacted ORDER BY id''', (note_id,))]

    @staticmethod
    def _invalidate_notes(db, ids, now, deleted=False):
        """Fence legacy and new writers; prevent re-approval of old note versions."""
        if not ids:
            return
        from .knowledge_graph import invalidate_relations
        invalidate_relations(db, ids, now, deleted=deleted)
        ph = _placeholders(ids)
        cards = [r[0] for r in db.execute('SELECT id FROM cards WHERE note_id IN (' + ph + ')', ids)]
        if cards:
            db.execute('DELETE FROM evidence WHERE card_id IN (' + _placeholders(cards) + ')', cards)
            for card_id in cards:
                db.execute("DELETE FROM state WHERE key LIKE 'research_draft:%' AND value=?", (memory.dump(card_id),))
        db.execute("UPDATE cards SET approved=0,approved_at=NULL,invalidated_at=?,body='{}',api_run_id=NULL "
                   'WHERE note_id IN (' + ph + ') AND note_id IN (SELECT id FROM notes WHERE deleted_at IS NULL)', [now] + ids)
        db.execute("UPDATE knowledge_memory_learning SET status=CASE WHEN body='{}' THEN 'pending' ELSE 'stale' END,"
                   "token='',error='',updated_at=? WHERE note_id IN (" + ph + ')', [now] + ids)
        if deleted:
            db.execute("UPDATE knowledge_memory_learning SET status='deleted',body='{}',metadata='{}' WHERE note_id IN (" + ph + ')', ids)
        db.execute("UPDATE knowledge_jobs SET status='cancelled',completed_at=? WHERE status='running' AND id IN "
                   '(SELECT job_id FROM knowledge_job_memories WHERE note_id IN (' + ph + '))', [now] + ids)
        sources = memory.note_source_ids(db, ids)
        if sources:
            # A legacy source-only job may have read any memory in its source.
            db.execute("UPDATE knowledge_jobs SET status='cancelled',completed_at=? WHERE status='running' AND id IN "
                       '(SELECT job_id FROM knowledge_job_sources WHERE source_id IN (' + _placeholders(sources) + '))', [now] + sources)

    @staticmethod
    def _clear_managed_runs(db, source_ids, now, reason):
        """Old API/snapshot logs only record source-level provenance; clear conservatively."""
        source_ids = sorted(set(source_ids))
        if not source_ids:
            return
        rows = db.execute('SELECT DISTINCT r.id,r.kind,r.body FROM runs r JOIN knowledge_run_sources s ON s.run_id=r.id '
                          'WHERE s.source_id IN (' + _placeholders(source_ids) + ')', source_ids).fetchall()
        for row in rows:
            if row['kind'] == 'improve' and json.loads(row['body']).get('promoted'):
                memory.set_state(db, 'raw_weight', .5)
            db.execute('UPDATE runs SET body=? WHERE id=?', (memory.dump({'memory_changed': True, 'reason': reason, 'changed_at': now}), row['id']))

    def add_memory(self, source_id, text, title=''):
        text, title = self._validate_edit(text, title)
        with closing(self._open()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            if self._source(db, source_id)['status'] != 'ready':
                raise ValueError('不能在已刪除的書籍新增記憶。')
            now = memory.utc_now()
            note_id = db.execute('INSERT INTO notes(raw,created) VALUES(?,?)', (text, now)).lastrowid
            db.execute("INSERT INTO knowledge_memories VALUES(?,'user_added')", (note_id,))
            db.execute('INSERT INTO knowledge_memory_sources VALUES(?,?)', (note_id, source_id))
            self._new_editor_memory(db, note_id, now, title)
            self._invalidate_summaries(db, [source_id])
            memory.set_state(db, '_knowledge_revision', memory.knowledge_revision(db) + 1)
            return self._memory(db, note_id)

    def update_memory(self, memory_id, text, title='', expected_revision=None):
        text, title = self._validate_edit(text, title)
        with closing(self._open()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            item = self._memory(db, int(memory_id))
            if item['status'] == 'deleted':
                raise ValueError('記憶已刪除，不能修改。')
            self._check_revision(item, expected_revision)
            for parent in db.execute('SELECT parent_note_id FROM knowledge_parents WHERE note_id=?', (memory_id,)):
                if not memory.note_is_current(db, parent[0]):
                    raise ValueError('父記憶仍待修訂或已刪除，請先處理來源記憶。')
            if text == item['text'] and title == item['title'] and item['status'] == 'active':
                return item
            ids, now = self._dependent_ids(db, memory_id), memory.utc_now()
            sources = memory.note_source_ids(db, ids)
            self._invalidate_notes(db, ids, now)
            descendants = [i for i in ids if i != int(memory_id)]
            if descendants:
                db.execute('UPDATE knowledge_memory_state SET stale=1,revision=revision+1,updated_at=? WHERE note_id IN (' + _placeholders(descendants) + ')', [now] + descendants)
            db.execute('UPDATE notes SET raw=? WHERE id=?', (text, memory_id))
            db.execute('UPDATE knowledge_memory_state SET title=?,revision=revision+1,updated_at=?,edited=1,stale=0 WHERE note_id=?', (title, now, memory_id))
            self._invalidate_summaries(db, sources)
            self._clear_managed_runs(db, sources, now, 'memory_edited')
            memory.set_state(db, '_knowledge_revision', memory.knowledge_revision(db) + 1)
            return {**self._memory(db, memory_id), 'affected_sources': sources}

    def memory_deletion_preview(self, memory_id):
        with closing(self._open()) as db:
            item = self._memory(db, int(memory_id))
            ids = self._dependent_ids(db, memory_id)
            active = [i for i in ids if db.execute('SELECT deleted_at FROM notes WHERE id=?', (i,)).fetchone()[0] is None]
            count = db.execute('SELECT count(DISTINCT experiment_id) FROM knowledge_evidence WHERE note_id IN (' + _placeholders(ids) + ')', ids).fetchone()[0]
            return {'memory': item, 'memory_count': len(active), 'derived_memory_count': max(0, len(active)-1), 'experiment_count': count}

    def delete_memory(self, memory_id, expected_revision=None):
        with closing(self._open()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            item = self._memory(db, int(memory_id))
            self._check_revision(item, expected_revision)
            if item['status'] == 'deleted':
                return {'memory_id': int(memory_id), 'already_deleted': True, 'status': 'deleted', 'historical_data_preserved': True, 'affected_sources': item['source_ids']}
            ids, now = self._dependent_ids(db, memory_id), memory.utc_now()
            sources = memory.note_source_ids(db, ids)
            self._invalidate_notes(db, ids, now, deleted=True)
            ph = _placeholders(ids)
            db.execute("UPDATE knowledge_memory_state SET title='',revision=revision+1,updated_at=?,stale=0 WHERE note_id IN (" + ph + ')', [now] + ids)
            db.execute("UPDATE knowledge_evidence SET summary='',verdict='inconclusive',deleted_at=? WHERE note_id IN (" + ph + ')', [now] + ids)
            db.execute('DELETE FROM event_imports WHERE note_id IN (' + ph + ')', ids)
            db.execute("UPDATE notes SET raw='',deleted_at=COALESCE(deleted_at,?) WHERE id IN (" + ph + ')', [now] + ids)
            # Attachments belong to the original memory, not derived memories.
            # Secure deletion also erases filenames, digests and payload pages.
            image_sources = [row[0] for row in db.execute('SELECT DISTINCT source_id FROM knowledge_images WHERE note_id IN (' + ph + ')', ids)]
            db.execute('DELETE FROM knowledge_images WHERE note_id IN (' + ph + ')', ids)
            for image_source in image_sources:
                db.execute('UPDATE knowledge_sources SET content_hash=? WHERE id=?', ('removed-images:' + str(uuid.uuid4()), image_source))
            self._invalidate_summaries(db, sources, clear=True)
            self._clear_managed_runs(db, sources, now, 'memory_deleted')
            memory.set_state(db, '_knowledge_revision', memory.knowledge_revision(db) + 1)
            return {'memory_id': int(memory_id), 'memory_count': len(ids), 'already_deleted': False, 'status': 'deleted',
                    'historical_data_preserved': True, 'affected_sources': sources}

    @staticmethod
    def _json_object(value, limit, label):
        if not isinstance(value, dict):
            raise ValueError(label + '必須為 JSON 物件。')
        try:
            encoded = json.dumps(value, ensure_ascii=False, allow_nan=False, sort_keys=True)
        except (TypeError, ValueError):
            raise ValueError(label + '包含無效資料。') from None
        if len(encoded) > limit:
            raise ValueError(label + '超過長度上限。')
        return encoded

    def begin_memory_learning(self, memory_id):
        with closing(self._open()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            item = self._memory(db, int(memory_id))
            if item['status'] != 'active':
                raise ValueError('記憶已刪除或來源已變更，不能學習。')
            memory.require_active_sources(db, item['source_ids'])
            token = str(uuid.uuid4())
            db.execute("UPDATE knowledge_memory_learning SET status='updating',token=?,error='',updated_at=? WHERE note_id=?", (token, memory.utc_now(), memory_id))
            self._invalidate_summaries(db, item['source_ids'])
            return {'memory_id': int(memory_id), 'revision': item['revision'], 'text': item['text'], 'title': item['title'],
                    'source_ids': item['source_ids'], 'token': token, 'edited': item['edited'], 'kind': item['kind'],
                    'images': self._images(db, memory_id=memory_id, include_content=True)}

    @staticmethod
    def _source_fingerprint(db, source_id):
        rows = [dict(r) for r in db.execute('SELECT n.id,n.deleted_at,m.revision,m.stale,l.revision AS learned_revision,l.status,l.body '
            'FROM knowledge_memory_sources s JOIN notes n ON n.id=s.note_id JOIN knowledge_memory_state m ON m.note_id=n.id '
            'JOIN knowledge_memory_learning l ON l.note_id=n.id WHERE s.source_id=? ORDER BY n.id', (source_id,))]
        return memory.digest(rows)

    def _validate_ticket(self, db, ticket, kind):
        if not isinstance(ticket, dict) or not isinstance(ticket.get('token'), str) or not ticket['token']:
            raise ValueError('學習工作識別無效。')
        if kind == 'memory':
            item = self._memory(db, int(ticket['memory_id']))
            row = db.execute('SELECT token,status FROM knowledge_memory_learning WHERE note_id=?', (item['id'],)).fetchone()
            valid = item['status'] == 'active' and item['revision'] == ticket.get('revision') and row and row['token'] == ticket['token'] and row['status'] == 'updating'
            memory.require_active_sources(db, item['source_ids'])
        elif kind == 'source':
            source = self._source(db, ticket['source_id'])
            row = db.execute('SELECT * FROM knowledge_source_learning WHERE source_id=?', (ticket['source_id'],)).fetchone()
            valid = source['status'] == 'ready' and row and row['token'] == ticket['token'] and row['status'] == 'updating' and row['fingerprint'] == self._source_fingerprint(db, ticket['source_id'])
        else:
            raise ValueError('學習工作類型無效。')
        if not valid:
            raise ValueError('記憶已變更，這次學習回應已作廢，請重新更新。')
        return True

    def validate_learning_ticket(self, ticket, kind='memory'):
        with closing(self._open()) as db:
            return self._validate_ticket(db, ticket, kind)

    def complete_memory_learning(self, ticket, body, metadata=None):
        content = self._json_object(body, 24000, '學習結果')
        meta = self._json_object(metadata or {}, 8000, '模型資訊')
        with closing(self._open()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            self._validate_ticket(db, ticket, 'memory')
            db.execute("UPDATE knowledge_memory_learning SET revision=?,status='ready',body=?,metadata=?,error='',token='',updated_at=? WHERE note_id=?",
                (ticket['revision'], content, meta, memory.utc_now(), ticket['memory_id']))
            self._invalidate_summaries(db, memory.note_source_ids(db, [ticket['memory_id']]))
            return self._memory(db, ticket['memory_id'])

    def fail_memory_learning(self, ticket, error):
        return self._fail_learning(ticket, error, 'memory')

    def _fail_learning(self, ticket, error, kind):
        with closing(self._open()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            try:
                self._validate_ticket(db, ticket, kind)
            except (ValueError, KeyError, TypeError):
                return False
            table, key, ident = ('knowledge_memory_learning', 'note_id', ticket['memory_id']) if kind == 'memory' else ('knowledge_source_learning', 'source_id', ticket['source_id'])
            # Only safe caller-supplied public messages belong here, never raw provider errors.
            message = str(error)[:1000]
            db.execute(f"UPDATE {table} SET status='error',error=?,token='',updated_at=? WHERE {key}=?", (message, memory.utc_now(), ident))
            return True

    def begin_source_summary(self, source_id):
        with closing(self._open()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            source = self._source(db, source_id)
            if source['status'] != 'ready':
                raise ValueError('來源已刪除，不能更新摘要。')
            token, fingerprint = str(uuid.uuid4()), self._source_fingerprint(db, source_id)
            db.execute("UPDATE knowledge_source_learning SET status='updating',token=?,fingerprint=?,error='',updated_at=? WHERE source_id=?", (token, fingerprint, memory.utc_now(), source_id))
            memories = [dict(row) for row in db.execute("SELECT n.id,m.title,m.revision,l.body AS understanding FROM knowledge_memory_sources s "
                'JOIN notes n ON n.id=s.note_id JOIN knowledge_memory_state m ON m.note_id=n.id JOIN knowledge_memory_learning l ON l.note_id=n.id '
                "WHERE s.source_id=? AND n.deleted_at IS NULL AND m.stale=0 AND l.status='ready' AND l.revision=m.revision ORDER BY n.id", (source_id,))]
            for item in memories:
                item['understanding'] = json.loads(item['understanding'])
            return {'source_id': source_id, 'title': source['title'], 'token': token, 'memories': memories,
                    'total_count': source['learning']['total_count'], 'ready_count': len(memories)}

    def complete_source_summary(self, ticket, body, metadata=None):
        content = self._json_object(body, 24000, '書籍摘要')
        meta = self._json_object(metadata or {}, 8000, '模型資訊')
        with closing(self._open()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            self._validate_ticket(db, ticket, 'source')
            status = 'ready' if ticket['ready_count'] else 'pending'
            db.execute("UPDATE knowledge_source_learning SET status=?,body=?,metadata=?,error='',token='',updated_at=? WHERE source_id=?",
                (status, content, meta, memory.utc_now(), ticket['source_id']))
            return self._source(db, ticket['source_id'])

    def fail_source_summary(self, ticket, error):
        return self._fail_learning(ticket, error, 'source')

    def add_evidence(self, memory_id, experiment_id, verdict, summary, *, relation='manual_evidence'):
        if verdict not in ('support', 'counter', 'inconclusive'):
            raise ValueError('證據判定無效。')
        if not isinstance(experiment_id, str) or not experiment_id.strip() or len(experiment_id) > 500:
            raise ValueError('請選擇有效實驗。')
        if not isinstance(summary, str) or not summary.strip() or len(summary) > 8000:
            raise ValueError('證據說明必須為 1 至 8000 字元。')
        if relation not in ('manual_evidence', 'research_use', 'experiment_feedback'):
            raise ValueError('證據關係類型無效。')
        with closing(self._open()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            item = self._memory(db, int(memory_id))
            if item['status'] != 'active':
                raise ValueError('記憶已刪除，不能新增證據。')
            ident = db.execute('INSERT INTO knowledge_evidence(note_id,experiment_id,verdict,summary,created_at,memory_revision,relation) VALUES(?,?,?,?,?,?,?)',
                               (memory_id, experiment_id, verdict, summary.strip(), memory.utc_now(), item['revision'], relation)).lastrowid
            return dict(db.execute('SELECT * FROM knowledge_evidence WHERE id=?', (ident,)).fetchone())

    def experiment_provenance(self, experiment_id):
        with closing(self._open()) as db:
            evidence = [dict(row) for row in db.execute('SELECT * FROM knowledge_evidence WHERE experiment_id=? ORDER BY id', (experiment_id,))]
            ids = sorted({row['note_id'] for row in evidence})
            source_cache = {}
            memories = [self._memory(db, note_id, source_cache) for note_id in ids]
            return {'memories': memories, 'evidence': evidence, 'source_deleted': any(row['deleted_at'] for row in evidence)}

    def experiment_evidence(self, experiment_id):
        """Flat HTTP-friendly relation list; manual links never assert historic use."""
        with closing(self._open()) as db:
            source_cache = {}
            return [{**dict(row), 'memory': self._memory(db, row['note_id'], source_cache)} for row in db.execute(
                'SELECT * FROM knowledge_evidence WHERE experiment_id=? ORDER BY id', (experiment_id,))]

    @staticmethod
    def _affected(db, source_id):
        return [row[0] for row in db.execute('''WITH RECURSIVE impacted(id) AS (
          SELECT note_id FROM knowledge_memory_sources WHERE source_id=?
          UNION SELECT p.note_id FROM knowledge_parents p JOIN impacted i ON p.parent_note_id=i.id
        ) SELECT id FROM impacted ORDER BY id''', (source_id,))]

    def _preview(self, db, source_id):
        source = self._source(db, source_id)
        ids = self._affected(db, source_id)
        active = [i for i in ids if db.execute('SELECT deleted_at FROM notes WHERE id=?', (i,)).fetchone()[0] is None]
        direct = db.execute('SELECT count(*) FROM knowledge_sections s JOIN notes n ON n.id=s.note_id '
                            'WHERE s.source_id=? AND n.deleted_at IS NULL', (source_id,)).fetchone()[0]
        mixed = sum(len(memory.note_source_ids(db, [i])) > 1 for i in active)
        experiments = [row[0] for row in db.execute('SELECT DISTINCT e.experiment_id FROM knowledge_evidence e '
                       'JOIN knowledge_memory_sources s ON s.note_id=e.note_id WHERE s.source_id=?', (source_id,))]
        jobs = db.execute("SELECT count(*) FROM knowledge_jobs j JOIN knowledge_job_sources s ON s.job_id=j.id "
                          "WHERE s.source_id=? AND j.status='running'", (source_id,)).fetchone()[0]
        return {'source': source, 'memory_count': len(active), 'direct_memory_count': direct if source['status']=='ready' else 0,
                'derived_memory_count': max(0, len(active)-direct), 'mixed_memory_count': mixed,
                'experiment_count': len(experiments), 'experiment_ids': experiments, 'active_job_count': jobs,
                'unattributed_legacy_api_count': len(self._legacy_unattributed_api_runs(db, source_id)),
                'historical_data_preserved': True}

    @staticmethod
    def _legacy_unattributed_api_runs(db, source_id):
        """Old failed distillations can have API output but no card/source link.

        There is no reliable way to assign those responses retrospectively. Only
        when deleting an adopted legacy source, conservatively redact the old
        unbound API response records, with an explicit unknown-attribution audit.
        Modern API records always carry a source_ids field, even when empty.
        """
        adopted = db.execute('SELECT 1 FROM knowledge_legacy_sources WHERE source_id=?', (source_id,)).fetchone()
        source = db.execute('SELECT status FROM knowledge_sources WHERE id=?', (source_id,)).fetchone()
        if not adopted or source is None or source[0] != 'ready':
            return []
        result = []
        for row in db.execute("SELECT r.id,r.body FROM runs r WHERE r.kind='api' AND NOT EXISTS "
                              '(SELECT 1 FROM knowledge_run_sources s WHERE s.run_id=r.id)'):
            try:
                body = json.loads(row['body'])
            except (TypeError, ValueError):
                # A malformed old API body may also contain unbound source text.
                result.append(row['id'])
                continue
            if isinstance(body, dict) and 'source_ids' not in body and 'legacy_response_removed' not in body and 'response' in body:
                result.append(row['id'])
        return result

    def deletion_preview(self, source_id):
        with closing(self._open()) as db:
            return self._preview(db, source_id)

    def delete_source(self, source_id):
        with closing(self._open()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            preview = self._preview(db, source_id)
            if preview['source']['status'] == 'deleted':
                return {**preview, 'already_deleted': True, 'status': 'deleted'}
            shared = db.execute('SELECT doc_id FROM knowledge_shared_pdf WHERE source_id=?', (source_id,)).fetchone()
            if shared:
                from early_winter.document_library import delete_document
                delete_document(shared[0], store_path=db)
                db.execute('DELETE FROM knowledge_shared_pdf WHERE source_id=?', (source_id,))
            ids, now = self._affected(db, source_id), memory.utc_now()
            affected_sources = memory.note_source_ids(db, ids)
            self._invalidate_notes(db, ids, now, deleted=True)
            self._invalidate_summaries(db, affected_sources, clear=True)
            if ids:
                db.execute("UPDATE knowledge_memory_state SET title='',revision=revision+1,updated_at=?,stale=0 WHERE note_id IN (" + _placeholders(ids) + ')', [now] + ids)
            unattributed_runs = self._legacy_unattributed_api_runs(db, source_id)
            # The transaction takes an exclusive write reservation. No API writer can
            # commit a stale result between revision checking and this cleanup.
            memory.set_state(db, '_knowledge_revision', memory.knowledge_revision(db) + 1)
            runs = {row[0] for row in db.execute('SELECT run_id FROM knowledge_run_sources WHERE source_id=?', (source_id,))}
            if ids:
                ph = _placeholders(ids)
                cards = [row[0] for row in db.execute('SELECT id FROM cards WHERE note_id IN (' + ph + ')', ids)]
                runs.update(row[0] for row in db.execute('SELECT api_run_id FROM cards WHERE api_run_id IS NOT NULL AND note_id IN (' + ph + ')', ids))
                if cards:
                    db.execute('DELETE FROM evidence WHERE card_id IN (' + _placeholders(cards) + ')', cards)
                    for card_id in cards:
                        db.execute("DELETE FROM state WHERE key LIKE 'research_draft:%' AND value=?", (memory.dump(card_id),))
                # Keep only identity metadata so an old card ID can never approve
                # or receive evidence for a newly created, unrelated card.
                # This runs before marking notes deleted; the SQL guard prevents
                # any future update to these content-free card tombstones.
                db.execute("UPDATE cards SET body='{}',approved=0,api_run_id=NULL,approved_at=NULL "
                           'WHERE note_id IN (' + ph + ') AND note_id IN '
                           '(SELECT id FROM notes WHERE deleted_at IS NULL)', ids)
                db.execute('DELETE FROM event_imports WHERE note_id IN (' + ph + ')', ids)
                db.execute("UPDATE knowledge_evidence SET summary='',verdict='inconclusive',deleted_at=? WHERE note_id IN (" + ph + ')', [now] + ids)
                db.execute("UPDATE notes SET raw='',deleted_at=COALESCE(deleted_at,?) WHERE id IN (" + ph + ')', [now] + ids)
            for run_id in runs:
                row = db.execute('SELECT kind,body FROM runs WHERE id=?', (run_id,)).fetchone()
                if row and row['kind'] == 'improve' and json.loads(row['body']).get('promoted'):
                    memory.set_state(db, 'raw_weight', .5)
                db.execute('UPDATE runs SET body=? WHERE id=?', (memory.dump({'source_deleted': True, 'deleted_at': now}), run_id))
            for run_id in unattributed_runs:
                db.execute('UPDATE runs SET body=? WHERE id=?', (memory.dump({
                    'legacy_response_removed': True, 'attribution': 'unknown', 'deleted_at': now,
                    'reason': 'Unbound legacy API text conservatively cleared when deleting an adopted source.'}), run_id))
            db.execute("UPDATE knowledge_jobs SET status='cancelled',completed_at=? WHERE id IN "
                       '(SELECT job_id FROM knowledge_job_sources WHERE source_id=?) AND status=\'running\'', (now, source_id))
            db.execute("UPDATE knowledge_sources SET title='已刪除的來源',filename='',content=NULL,warnings='[]',"
                       "status='deleted',deleted_at=? WHERE id=?", (now, source_id))
            if preview['source']['image_count']:
                db.execute("UPDATE knowledge_sources SET content_hash='' WHERE id=?", (source_id,))
            db.execute('DELETE FROM knowledge_images WHERE source_id=?', (source_id,))
            # Chapter filenames/headings can themselves contain book text.
            db.execute("UPDATE knowledge_sections SET locator='來源已刪除' WHERE source_id=?", (source_id,))
            db.execute("UPDATE knowledge_original_sections SET text='' WHERE note_id IN (SELECT note_id FROM knowledge_sections WHERE source_id=?)", (source_id,))
            db.execute("UPDATE knowledge_source_learning SET status='deleted',body='{}',metadata='{}',error='',token='',fingerprint='',updated_at=? WHERE source_id=?", (now, source_id))
            counts = {k: v for k, v in preview.items() if k.endswith('_count')}
            counts['cleared_run_count'] = len(runs) + len(unattributed_runs)
            db.execute('INSERT INTO knowledge_deletions(source_id,counts,created_at) VALUES(?,?,?)', (source_id, memory.dump(counts), now))
            return {'source': self._source(db, source_id), **counts, 'experiment_ids': preview['experiment_ids'],
                    'historical_data_preserved': True, 'already_deleted': False, 'status': 'deleted',
                    'privacy_cleanup': {'unattributed_legacy_api_count': len(unattributed_runs),
                                        'attribution': 'unknown' if unattributed_runs else 'not_applicable'}}

    def begin_job(self, memory_ids=None, source_ids=None):
        """Reserve managed sources before a background agent step; no text in job ledger."""
        ids = sorted(set(int(i) for i in (memory_ids or [])))
        with closing(self._open()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            sources = set(str(i) for i in (source_ids or []))
            for note_id in ids:
                item = self._memory(db, note_id)
                if item['status'] != 'active':
                    raise ValueError('記憶已刪除。')
                sources.update(item['source_ids'])
            for source_id in sources:
                if self._source(db, source_id)['status'] != 'ready':
                    raise ValueError('來源已刪除。')
            job_id, revision = str(uuid.uuid4()), memory.knowledge_revision(db)
            db.execute('INSERT INTO knowledge_jobs VALUES(?,?,\'running\',?,NULL)', (job_id, revision, memory.utc_now()))
            db.executemany('INSERT INTO knowledge_job_sources VALUES(?,?)', [(job_id, i) for i in sorted(sources)])
            db.executemany('INSERT INTO knowledge_job_memories VALUES(?,?)', [(job_id, i) for i in ids])
            return {'id': job_id, 'revision': revision, 'status': 'running', 'source_ids': sorted(sources), 'memory_ids': ids}

    def complete_job(self, job_id, text, kind='hypothesis'):
        if not isinstance(text, str) or not text.strip() or len(text) > 24000 or kind not in ('hypothesis','observation','summary'):
            raise ValueError('無效的記憶回應。')
        with closing(self._open()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            job = db.execute('SELECT * FROM knowledge_jobs WHERE id=?', (job_id,)).fetchone()
            if not job or job['status'] != 'running':
                raise ValueError('知識來源已變更，此工作回應已作廢。')
            sources = [r[0] for r in db.execute('SELECT source_id FROM knowledge_job_sources WHERE job_id=?', (job_id,))]
            parents = [r[0] for r in db.execute('SELECT note_id FROM knowledge_job_memories WHERE job_id=?', (job_id,))]
            # Job provenance is explicit, so an unrelated source deletion must
            # not strand this job. _derive rechecks every source and parent under
            # this write reservation; impacted jobs are cancelled by deletion.
            item = self._derive(db, text, sources, parents, kind)
            db.execute("UPDATE knowledge_jobs SET status='complete',completed_at=? WHERE id=?", (memory.utc_now(), job_id))
            return item
