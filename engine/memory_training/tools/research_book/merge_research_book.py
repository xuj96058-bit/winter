"""Schema-aware, reversible source consolidation for the authorized research book.

There is no public merge API. This migration never calls delete_source: it keeps
source blobs, old summaries and all memory text/IDs/revisions/understandings.
Only ownership links change. Old containers become status='merged' and are
excluded by existing ready-only UI. No OpenAI/model/network operation exists.

Library interface: merge_into(path, source_ids, canonical_id=CANONICAL, title=TITLE)
expects an explicit target DB. Parent must choose staging versus live safely.
"""
from __future__ import annotations
import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import sqlite3
import sys

REPO=Path(__file__).resolve().parents[3]
ROOT=Path(os.environ.get('EARLYWINTER_RESEARCH_ARTIFACT_DIR',str(REPO/'memory_training/private/research_book_updates'))).resolve()
LIVE_DB=REPO/'memory_training/private/knowledge.db'
CANONICAL='d7bbab40-ec0b-4e78-bb8c-6d3ce1f5c674'
TITLE='Earlywinter｜機構研究、圖表與成敗記憶'
DEFAULT_SOURCES=[CANONICAL,'2c3cdcdf-a5c6-43ec-9321-7178ce1e5d60','e55728d6-de83-4ec6-ae03-333ff2edd317','1ca26061-371d-409d-9b6a-bedfc7c84867']

def offline(event,args):
    if event in {'socket.connect','socket.getaddrinfo','socket.sendto'}:
        raise RuntimeError('Network disabled during source merge')
sys.addaudithook(offline)

def connect(path,readonly=False):
    p=Path(path).resolve()
    db=sqlite3.connect(p.as_uri()+'?mode=ro',uri=True) if readonly else sqlite3.connect(p,timeout=30)
    db.row_factory=sqlite3.Row
    db.execute('PRAGMA foreign_keys=ON')
    return db

def digest(value): return hashlib.sha256(repr(value).encode('utf-8')).hexdigest()
def serialize(value): return json.dumps(value,ensure_ascii=False,sort_keys=True,separators=(',',':'))
def has_table(db,name): return bool(db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name=?",(name,)).fetchone())
def source_rows(db,ids):
    return [dict(db.execute('SELECT * FROM knowledge_sources WHERE id=?',(sid,)).fetchone()) for sid in ids]

def immutable_snapshot(db):
    """All old memories, not just the four source groups, must be byte-identical."""
    ans={}
    for t in ['notes','cards','evidence','knowledge_memories','knowledge_original_sections','knowledge_memory_state','knowledge_memory_learning','knowledge_parents','knowledge_evidence','knowledge_relations','knowledge_hierarchy','knowledge_method_cases']:
        if has_table(db,t):
            rows=[tuple(r) for r in db.execute(f'SELECT * FROM {t} ORDER BY rowid')]
            ans[t]=dict(count=len(rows),sha256=digest(rows))
    images=[tuple(r) for r in db.execute('SELECT id,note_id,filename,media_type,data,sha256,width,height,size_bytes FROM knowledge_images ORDER BY id')]
    ans['image_payloads']=dict(count=len(images),sha256=digest(images))
    sources=[tuple(r) for r in db.execute('SELECT id,filename,media_type,content,content_hash,warnings,created_at,deleted_at FROM knowledge_sources ORDER BY id')]
    ans['source_original_payloads']=dict(count=len(sources),sha256=digest(sources))
    return ans

def whole_fingerprint(path):
    with closing(connect(path,True)) as db:
        out={}
        for row in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%' ORDER BY name").fetchall():
            t=row[0]; rows=[tuple(r) for r in db.execute(f'SELECT * FROM "{t}" ORDER BY rowid')]
            out[t]=dict(count=len(rows),sha256=digest(rows))
        return out

def initialize_journal(db):
    db.execute('''CREATE TABLE IF NOT EXISTS knowledge_source_merges (
        source_id TEXT PRIMARY KEY REFERENCES knowledge_sources(id),
        canonical_source_id TEXT NOT NULL REFERENCES knowledge_sources(id),
        merged_at TEXT NOT NULL, source_metadata_json TEXT NOT NULL,
        source_learning_json TEXT NOT NULL, origin_links_json TEXT NOT NULL,
        CHECK(source_id != canonical_source_id))''')
    db.execute('''CREATE TABLE IF NOT EXISTS knowledge_memory_origin_sources (
        note_id INTEGER NOT NULL REFERENCES notes(id),source_id TEXT NOT NULL REFERENCES knowledge_sources(id),
        canonical_source_id TEXT NOT NULL REFERENCES knowledge_sources(id),recorded_at TEXT NOT NULL,
        PRIMARY KEY(note_id,source_id))''')

def merge_into(path,source_ids,canonical_id=CANONICAL,title=TITLE):
    ids=list(dict.fromkeys([canonical_id,*source_ids])); changed=[]
    with closing(connect(path)) as db,db:
        db.execute('BEGIN IMMEDIATE')
        target=db.execute('SELECT * FROM knowledge_sources WHERE id=?',(canonical_id,)).fetchone()
        assert target and target['status']=='ready','Canonical book is missing or unavailable'
        assert target['kind']=='book','Canonical destination must already be a book'
        before=immutable_snapshot(db)
        for sid in ids:
            source=db.execute('SELECT * FROM knowledge_sources WHERE id=?',(sid,)).fetchone()
            assert source is not None,('Source missing',sid)
            assert source['status'] in {'ready','merged'},('Unexpected source status',sid,source['status'])
        ph=','.join('?' for _ in ids)
        running=db.execute(f"SELECT j.id FROM knowledge_jobs j JOIN knowledge_job_sources s ON s.job_id=j.id WHERE j.status='running' AND s.source_id IN ({ph})",ids).fetchall()
        assert not running,'A learning/research job is active; do not mutate its source scope'
        updating=db.execute(f"SELECT m.note_id FROM knowledge_memory_learning m JOIN knowledge_memory_sources s ON s.note_id=m.note_id WHERE m.status='updating' AND s.source_id IN ({ph})",ids).fetchall()
        assert not updating,'A memory understanding is being updated'
        source_updating=db.execute(f"SELECT source_id FROM knowledge_source_learning WHERE status='updating' AND source_id IN ({ph})",ids).fetchall()
        assert not source_updating,'A source summary is being updated'
        initialize_journal(db)
        now=datetime.now(timezone.utc).isoformat()
        # Record original membership even for canonical notes, preserving origin.
        for row in db.execute(f'SELECT note_id,source_id FROM knowledge_memory_sources WHERE source_id IN ({ph})',ids).fetchall():
            if row['source_id']==canonical_id and db.execute('SELECT 1 FROM knowledge_memory_origin_sources WHERE note_id=?',(row['note_id'],)).fetchone():
                # A previous merge already recorded this note's true origin.
                # Do not re-label its new canonical owner as an original source.
                continue
            db.execute('INSERT OR IGNORE INTO knowledge_memory_origin_sources VALUES(?,?,?,?)',(row['note_id'],row['source_id'],canonical_id,now))
        for sid in ids:
            if sid==canonical_id: continue
            source=dict(db.execute('SELECT * FROM knowledge_sources WHERE id=?',(sid,)).fetchone())
            if source['status']=='merged':
                redir=db.execute('SELECT canonical_source_id FROM knowledge_source_merges WHERE source_id=?',(sid,)).fetchone()
                assert redir and redir[0]==canonical_id,'Merged source points to a different book'
                continue
            prior_learning=db.execute('SELECT * FROM knowledge_source_learning WHERE source_id=?',(sid,)).fetchone()
            origin={}
            for t in ['knowledge_memory_sources','knowledge_sections','knowledge_legacy_sources','knowledge_relation_sources','knowledge_project_sources']:
                if has_table(db,t):origin[t]=[dict(r) for r in db.execute(f'SELECT * FROM {t} WHERE source_id=?',(sid,))]
            origin['knowledge_images']=[dict(r) for r in db.execute('SELECT id,source_id,note_id,ordinal,filename,sha256 FROM knowledge_images WHERE source_id=? ORDER BY ordinal',(sid,))]
            metadata={k:v for k,v in source.items() if k!='content'}
            db.execute('INSERT INTO knowledge_source_merges VALUES(?,?,?,?,?,?)',(sid,canonical_id,now,serialize(metadata),serialize(dict(prior_learning) if prior_learning else {}),serialize(origin)))
            for row in origin['knowledge_memory_sources']:
                db.execute('INSERT OR IGNORE INTO knowledge_memory_sources VALUES(?,?)',(row['note_id'],canonical_id))
            db.execute('DELETE FROM knowledge_memory_sources WHERE source_id=?',(sid,))
            next_ordinal=db.execute('SELECT COALESCE(MAX(ordinal),0) FROM knowledge_sections WHERE source_id=?',(canonical_id,)).fetchone()[0]
            for row in sorted(origin['knowledge_sections'],key=lambda r:(r['ordinal'],r['id'])):
                next_ordinal+=1
                db.execute('UPDATE knowledge_sections SET source_id=?,ordinal=? WHERE id=?',(canonical_id,next_ordinal,row['id']))
            next_image=db.execute('SELECT COALESCE(MAX(ordinal),0) FROM knowledge_images WHERE source_id=?',(canonical_id,)).fetchone()[0]
            for row in origin['knowledge_images']:
                next_image+=1
                db.execute('UPDATE knowledge_images SET source_id=?,ordinal=? WHERE id=?',(canonical_id,next_image,row['id']))
            for row in origin.get('knowledge_legacy_sources',[]):
                db.execute('INSERT OR IGNORE INTO knowledge_legacy_sources VALUES(?,?)',(canonical_id,row['note_id']))
            if origin.get('knowledge_legacy_sources'):db.execute('DELETE FROM knowledge_legacy_sources WHERE source_id=?',(sid,))
            for row in origin.get('knowledge_relation_sources',[]):
                db.execute('INSERT OR IGNORE INTO knowledge_relation_sources VALUES(?,?)',(row['relation_id'],canonical_id))
            if origin.get('knowledge_relation_sources'):db.execute('DELETE FROM knowledge_relation_sources WHERE source_id=?',(sid,))
            # Project memberships are presentation-only; retain archived originals
            # and keep the canonical book's existing project selection unchanged.
            db.execute("UPDATE knowledge_sources SET status='merged' WHERE id=?",(sid,))
            changed.append(sid)
        db.execute("UPDATE knowledge_sources SET title=?,kind='book' WHERE id=?",(title,canonical_id))
        if changed:
            db.execute("UPDATE knowledge_source_learning SET status=CASE WHEN body='{}' THEN 'pending' ELSE 'stale' END,token='',fingerprint='',error='',updated_at=? WHERE source_id=?",(now,canonical_id))
        after=immutable_snapshot(db)
        assert before==after,'Unexpected content, revision, understanding or original-source mutation'
        assert db.execute('PRAGMA foreign_key_check').fetchall()==[],'Foreign-key violation'
        note_ids=[r[0] for r in db.execute('SELECT note_id FROM knowledge_memory_sources WHERE source_id=? ORDER BY note_id',(canonical_id,))]
        archived=[sid for sid in ids if sid!=canonical_id]
        for sid in archived:
            assert db.execute('SELECT count(*) FROM knowledge_memory_sources WHERE source_id=?',(sid,)).fetchone()[0]==0
            assert db.execute('SELECT count(*) FROM knowledge_images WHERE source_id=?',(sid,)).fetchone()[0]==0
        statuses=[dict(r) for r in db.execute('SELECT l.status,count(*) AS n FROM knowledge_memory_learning l JOIN knowledge_memory_sources s ON s.note_id=l.note_id WHERE s.source_id=? GROUP BY l.status',(canonical_id,))]
        image_count=db.execute('SELECT count(*) FROM knowledge_images WHERE source_id=?',(canonical_id,)).fetchone()[0]
    with closing(connect(path,True)) as db: assert db.execute('PRAGMA quick_check').fetchone()[0]=='ok'
    return dict(canonical_source_id=canonical_id,title=title,memory_count=len(note_ids),memory_ids=note_ids,learning_statuses=statuses,image_count=image_count,
        merged_source_ids=archived,newly_merged=changed,all_memory_payloads_unchanged=True,source_original_blobs_unchanged=True,
        provenance_table='knowledge_source_merges / knowledge_memory_origin_sources',immutable_snapshot=after,
        summary_needs_refresh=bool(changed),historical_context_note='Historical run and chat snapshots keep original source IDs; refresh new retrieval with the canonical ID. No historical source text was overwritten.')

def backup(source,dest):
    with closing(connect(source,True)) as src,closing(sqlite3.connect(dest)) as dst:src.backup(dst)

def main():
    (ROOT/'work').mkdir(parents=True,exist_ok=True);(ROOT/'outputs').mkdir(exist_ok=True)
    p=argparse.ArgumentParser();p.add_argument('phase',choices=['stage','apply']);p.add_argument('--source-id',action='append',default=[]);args=p.parse_args()
    state=ROOT/'work/merge_research_stage.json'
    ids=DEFAULT_SOURCES+args.source_id
    if args.phase=='stage':
        before=whole_fingerprint(LIVE_DB)
        stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        safe=ROOT/f'work/knowledge_before_merge_{stamp}.db';stage=ROOT/f'work/knowledge_merge_stage_{stamp}.db'
        backup(LIVE_DB,safe);backup(safe,stage)
        report=merge_into(stage,ids)
        again=merge_into(stage,ids)
        assert not again['newly_merged'] and report['memory_ids']==again['memory_ids']
        report.update(phase='staged',database=str(stage),backup=str(safe),live_before_fingerprint=before,idempotent=True)
        state.write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    else:
        staged=json.loads(state.read_text(encoding='utf-8'))
        assert whole_fingerprint(LIVE_DB)==staged['live_before_fingerprint'],'Live content changed after staging; stage again'
        stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        safe=ROOT/f'work/knowledge_before_merge_apply_{stamp}.db';backup(LIVE_DB,safe)
        report=merge_into(LIVE_DB,ids)
        report.update(phase='applied',database=str(LIVE_DB),backup=str(safe))
        (ROOT/'outputs/merged_book_receipt.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps({k:report[k] for k in ['phase','canonical_source_id','memory_count','learning_statuses','image_count','newly_merged']},ensure_ascii=False))

if __name__=='__main__':main()
