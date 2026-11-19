"""Canonical-book-only text appends. No API calls and no new source creation.

Input JSON: {"records":[{"key":"stable-versioned-key", "title":"...",
  "text":"...", "understanding":{"summary":"...", "conditions":"...",
  "limitations":"...", "research_use":"...", "source_quote":"literal text substring"}}]}
"""
import argparse
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import json
from pathlib import Path
import sys
try:
    from . import merge_research_book as merger
except ImportError:
    import merge_research_book as merger

sys.path[:0]=[str(merger.REPO),str(merger.REPO/'src')]
from memory_training.knowledge_store import KnowledgeStore
from early_winter.workbench.knowledge_learning import validate_understanding

POLICY=merger.REPO/'memory_training/private/research_book_manifest.json'

def dump(path,obj):Path(path).write_text(json.dumps(obj,ensure_ascii=False,indent=2),encoding='utf-8')
def digest(obj):return hashlib.sha256(json.dumps(obj,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode()).hexdigest()
def load_policy():
    if not POLICY.is_file():raise RuntimeError('Canonical book manifest not installed; do not create another source.')
    p=json.loads(POLICY.read_text(encoding='utf-8-sig'))
    assert p['canonical_source_id']==merger.CANONICAL,'Unexpected canonical book identity'
    return p

def append_records(path,payload,*,canonical_id=None):
    policy=load_policy();sid=canonical_id or policy['canonical_source_id']
    assert sid==policy['canonical_source_id'],'All research updates must use the same canonical book'
    rows=payload['records'];assert rows and len({r['key'] for r in rows})==len(rows)
    for row in rows:
        assert isinstance(row['key'],str) and row['key'] and len(row['key'])<=500
        assert isinstance(row['title'],str) and 0<len(row['title'])<=200
        assert isinstance(row['text'],str) and 0<len(row['text'])<=24000
        validate_understanding(row['understanding'],row['text'])
    store=KnowledgeStore(path)
    source=store.source_detail(sid)['source'];assert source['status']=='ready' and source['kind']=='book'
    with closing(merger.connect(path)) as db,db:
        db.execute('''CREATE TABLE IF NOT EXISTS knowledge_book_update_keys (
            update_key TEXT PRIMARY KEY,canonical_source_id TEXT NOT NULL REFERENCES knowledge_sources(id),
            note_id INTEGER NOT NULL REFERENCES notes(id),payload_sha256 TEXT NOT NULL,created_at TEXT NOT NULL)''')
    saved=[]
    for row in rows:
        fingerprint=digest(row)
        with closing(merger.connect(path,True)) as db:
            previous=db.execute('SELECT * FROM knowledge_book_update_keys WHERE update_key=?',(row['key'],)).fetchone()
        reused=bool(previous)
        if previous:
            assert previous['canonical_source_id']==sid and previous['payload_sha256']==fingerprint,'Key already exists with different content; use explicit new version or deliberate revision workflow'
            mid=previous['note_id']
        else:
            # Recovery-safe if a process stopped between add_memory and registry.
            matched=[m for m in store.source_detail(sid)['memories'] if m['title']==row['title'] and m['text']==row['text']]
            assert len(matched)<=1,'Duplicate existing content requires manual reconciliation'
            m=matched[0] if matched else store.add_memory(sid,row['text'],title=row['title'])
            mid=m['id'];reused=bool(matched)
            with closing(merger.connect(path)) as db,db:
                db.execute('INSERT INTO knowledge_book_update_keys VALUES(?,?,?,?,?)',(row['key'],sid,mid,fingerprint,datetime.now(timezone.utc).isoformat()))
        memory=store.memory_detail(mid)['memory']
        assert memory['text']==row['text'] and sid in memory['source_ids']
        if memory['learning']['status']=='ready':
            assert memory['learning']['body']==row['understanding'],'Existing ready understanding differs; explicit revision required'
        else:
            ticket=store.begin_memory_learning(mid)
            validate_understanding(row['understanding'],ticket['text'])
            store.complete_memory_learning(ticket,row['understanding'],metadata=dict(author='Codex',update_key=row['key'],model_api_called=False,generation_method='source_attributed_manual_reading',canonical_book=True))
        saved.append(dict(key=row['key'],memory_id=mid,reused=reused))
    with closing(merger.connect(path,True)) as db:assert db.execute('PRAGMA quick_check').fetchone()[0]=='ok'
    return dict(canonical_source_id=sid,records=saved,added_count=sum(not r['reused'] for r in saved),reused_count=sum(r['reused'] for r in saved),summary_needs_refresh=True,model_api_calls=0)

def main():
    p=argparse.ArgumentParser();p.add_argument('phase',choices=['stage','apply']);p.add_argument('--input',type=Path,required=True);p.add_argument('--db',type=Path,default=merger.LIVE_DB);args=p.parse_args()
    load_policy()
    payload=json.loads(args.input.read_text(encoding='utf-8-sig'))
    root=merger.ROOT; (root/'work').mkdir(parents=True,exist_ok=True);(root/'outputs').mkdir(exist_ok=True)
    state=root/'work/text_append_stage.json';stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
    if args.phase=='stage':
        before=merger.whole_fingerprint(args.db)
        target=root/f'work/text_append_stage_{stamp}.db';merger.backup(args.db,target)
        report=append_records(target,payload)
        after=merger.whole_fingerprint(target);again=append_records(target,payload)
        assert not again['added_count'] and after==merger.whole_fingerprint(target)
        report.update(phase='staged',database=str(target),base_database=str(args.db.resolve()),base_fingerprint=before,input_sha256=digest(payload),idempotent=True)
        dump(state,report)
    else:
        prior=json.loads(state.read_text(encoding='utf-8'))
        assert prior['input_sha256']==digest(payload),'Input changed since stage'
        assert str(args.db.resolve())==prior['base_database'] and merger.whole_fingerprint(args.db)==prior['base_fingerprint'],'Target changed since stage'
        backup=root/f'work/knowledge_before_text_append_{stamp}.db';merger.backup(args.db,backup)
        report=append_records(args.db,payload);report.update(phase='applied',backup=str(backup))
        dump(root/'outputs/text_append_receipt.json',report)
    print(json.dumps(report,ensure_ascii=False))

if __name__=='__main__':main()
