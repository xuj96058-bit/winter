"""Append actually reviewed images and their understanding to the canonical book.

No network/model calls. One image per source_excerpt memory. Temporary source
containers are merged into the existing book using the audited migration.
The SQLite registry makes re-runs deduplicate even after the temporary source
is no longer ready. Inputs must truthfully carry visually_reviewed=true.
"""
from __future__ import annotations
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
ROOT=merger.ROOT
sys.path[:0]=[str(merger.REPO),str(merger.REPO/'src')]
from memory_training.knowledge_store import KnowledgeStore
from memory_training.knowledge_images import validate_images
from early_winter.workbench.knowledge_learning import validate_understanding
from early_winter.workbench.knowledge_chat import build_knowledge_context,load_knowledge_images
from early_winter.workbench.news_knowledge import NewsKnowledgeBridge

def read(path):return json.loads(Path(path).read_text(encoding='utf-8-sig'))
def sha(data):return hashlib.sha256(data).hexdigest()
def dump(path,data):Path(path).write_text(json.dumps(data,ensure_ascii=False,indent=2),encoding='utf-8')
def norm_text(v):return ' '.join(v) if isinstance(v,list) else str(v)

def records_from(paths):
    records=[]
    for path in paths:
        data=read(path)
        assert isinstance(data,dict) and isinstance(data.get('records'),list)
        for raw in data['records']:
            r=dict(raw)
            assert r.get('visually_reviewed') is True,('Image not visually reviewed',r.get('key'))
            for key in ['key','title','source_url','image_path','observations','inference','limitations']:
                assert r.get(key),('Missing image review field',key,r.get('key'))
            image=Path(r['image_path']).resolve();assert image.is_file(),image
            data_bytes=image.read_bytes();actual=sha(data_bytes)
            assert r.get('image_sha256',r.get('sha256'))==actual,('Image hash mismatch',image)
            validate_images([dict(filename=image.name,data=data_bytes)])
            if r.get('pdf_path') and r.get('pdf_sha256'):
                assert sha(Path(r['pdf_path']).read_bytes())==r['pdf_sha256'],'Parent PDF hash mismatch'
            locator={k:r[k] for k in ['page_number','figure_id','figure_number','image_number','capture_label'] if k in r}
            identity=dict(report_key=r['key'],source_url=r['source_url'],locator=locator,image_sha256=actual)
            visual_key=sha(json.dumps(identity,ensure_ascii=False,sort_keys=True,separators=(',',':')).encode())
            observations=norm_text(r['observations'])
            assert len(observations)<=500 and len(r['inference'])<=350 and len(r['limitations'])<=350,('Image observation field too long',r['key'])
            r.update(_manifest=str(Path(path).resolve()),_identity=identity,_visual_key=visual_key,_bytes=data_bytes,_path=image,_observations=observations)
            records.append(r)
    keys=[r['_visual_key'] for r in records]
    assert len(keys)==len(set(keys)),'Same image identity appears more than once in input manifests'
    return records

def prepare_note(r):
    locator='PDF第'+str(r['page_number'])+'頁' if 'page_number' in r else norm_text(r.get('capture_label',r.get('figure_id','來源圖表')))
    title='圖文｜'+r.get('ticker',r['key'])+'｜'+locator+'｜'+r['title']
    assert len(title)<=200
    text='\n'.join([
        '圖文識別：'+r['_visual_key'],
        title,
        '來源：'+r['source_url'],
        '來源發布：'+str(r.get('published_date','未知'))+'；實際逐圖閱讀：'+str(r.get('reviewed_on','2026-11-04')),
        '圖像身份：'+r.get('image_kind','網站原圖；與正文分開閱讀'),
        '已實際觀看：'+r.get('review_method','檢視可取得的完整圖像，觀察與推論分開記錄。'),
        '直接觀察：'+r['_observations'],
        '整理者推論：'+r['inference'],
        '單位：'+norm_text(r.get('units','圖中未明確標示，保留未知')),
        '期間：'+norm_text(r.get('period','圖中未明確標示，保留未知')),
        '圖例／欄群：'+norm_text(r.get('legend','未獨立提供圖例')),
        '腳註：'+norm_text(r.get('footnotes','沒有可確認的腳註')),
        '限制與不可讀部分：'+r['limitations'],
        '原圖SHA256：'+r['_identity']['image_sha256'],
        '內容身份：Codex逐圖閱讀筆記；不是原報告逐字引句，不是模型權重訓練。圖片與正文若矛盾，保留衝突，另查原始數據。',
        '時間邊界：此記憶及理解於本次閱讀時建立，不能回填為原發布時Earlywinter已知；當前圖像不等於已保存歷史版網頁。',
    ])
    assert len(text)<=24000
    return title,text

def understanding(r,image_id):
    summary=r['_observations']+' '+r['inference']
    research='逐圖核對後再使用。'+r['inference']+' 單位：'+norm_text(r.get('units','未確認'))+'；期間：'+norm_text(r.get('period','未確認'))+'；腳註：'+norm_text(r.get('footnotes','未確認'))+'。將重要圖像資訊保留於摘要與研究用途，讓不傳原圖的新聞方法檢索也能取得。'
    body=dict(summary=summary,
        conditions='適用於'+r.get('ticker',r['key'])+'及相同業務／圖表口徑的研究；先核對圖軸、單位、期間、樣本、來源與腳註。不得只憑形狀或線條交叉推定因果。',
        limitations=r['limitations']+' 這是選定圖頁的閱讀，不代表已讀全部報告圖片。原圖可追溯，但對原始底層資料仍需另行核驗。',
        research_use=research,source_quote=r['_observations'],
        image_observations=[dict(image_id=image_id,observation=r['_observations'],inference=r['inference'],limitations=r['limitations'])])
    return body

def initialize_registry(path):
    with closing(merger.connect(path)) as db,db:
        db.execute('''CREATE TABLE IF NOT EXISTS knowledge_visual_imports (
            visual_key TEXT PRIMARY KEY,canonical_source_id TEXT NOT NULL REFERENCES knowledge_sources(id),
            note_id INTEGER NOT NULL UNIQUE REFERENCES notes(id),image_id TEXT NOT NULL UNIQUE REFERENCES knowledge_images(id) ON DELETE CASCADE,
            source_url TEXT NOT NULL,report_key TEXT NOT NULL,locator_json TEXT NOT NULL,image_sha256 TEXT NOT NULL,
            note_sha256 TEXT NOT NULL,review_json TEXT NOT NULL,imported_at TEXT NOT NULL)''')

def import_visual_records(path,manifest_paths,*,canonical_id=merger.CANONICAL,title=merger.TITLE,verify_retrieval=True):
    records=records_from(manifest_paths)
    store=KnowledgeStore(path)
    assert store.source_detail(canonical_id)['source']['status']=='ready'
    initialize_registry(path)
    with closing(merger.connect(path,True)) as db:
        old_ids=[r[0] for r in db.execute('SELECT note_id FROM knowledge_memory_sources WHERE source_id=? ORDER BY note_id',(canonical_id,))]
        old_hash=protected_old_memories(db,old_ids)
    temporary=[];saved=[]
    for r in records:
        card_title,text=prepare_note(r)
        with closing(merger.connect(path,True)) as db:
            reg=db.execute('SELECT * FROM knowledge_visual_imports WHERE visual_key=?',(r['_visual_key'],)).fetchone()
        if reg:
            assert reg['canonical_source_id']==canonical_id
            assert reg['note_sha256']==sha(text.encode()),'Same image review identity has different note; explicit revision required'
            mid=reg['note_id'];image_id=reg['image_id'];reused=True
        else:
            src=store.import_experience(text,title=card_title,images=[dict(filename=r['_path'].name,data=r['_bytes'])])
            detail=store.source_detail(src['id']);assert len(detail['memories'])==1
            mid=detail['memories'][0]['id'];images=store.memory_images(mid,True);assert len(images)==1
            image_id=images[0]['id'];reused=bool(src.get('duplicate'))
            snapshot={k:v for k,v in r.items() if not k.startswith('_')}
            with closing(merger.connect(path)) as db,db:
                db.execute('INSERT INTO knowledge_visual_imports VALUES(?,?,?,?,?,?,?,?,?,?,?)',
                    (r['_visual_key'],canonical_id,mid,image_id,r['source_url'],r['key'],json.dumps(r['_identity']['locator'],ensure_ascii=False),r['_identity']['image_sha256'],sha(text.encode()),json.dumps(snapshot,ensure_ascii=False),datetime.now(timezone.utc).isoformat()))
        images=store.memory_images(mid,True)
        assert len(images)==1 and images[0]['id']==image_id and images[0]['data']==r['_bytes'] and images[0]['sha256']==r['_identity']['image_sha256']
        item=store.memory_detail(mid)['memory']
        assert item['text']==text and item['kind']=='source_excerpt'
        body=understanding(r,image_id)
        if item['learning']['status']!='ready' or item['learning']['body']!=body:
            ticket=store.begin_memory_learning(mid)
            validate_understanding(body,ticket['text'],images=ticket['images'])
            store.complete_memory_learning(ticket,body,metadata=dict(author='Codex',method='manual_visual_reading_and_synthesis',model_api_called=False,
                visually_reviewed=True,visual_key=r['_visual_key'],image_sha256=r['_identity']['image_sha256'],reviewed_on=r.get('reviewed_on','2026-11-04'),source_url=r['source_url'],original_publication_date=r.get('published_date')))
        for sid in item['source_ids']:
            if sid!=canonical_id:temporary.append(sid)
        saved.append(dict(visual_key=r['_visual_key'],report_key=r['key'],page_number=r.get('page_number'),title=card_title,memory_id=mid,image_id=image_id,image_sha256=r['_identity']['image_sha256'],source_url=r['source_url'],reused=reused))
    merge=merger.merge_into(path,list(dict.fromkeys(temporary)),canonical_id,title)
    store=KnowledgeStore(path)
    canonical_images={i['id']:i for i in store.source_images(canonical_id,True)}
    for r,entry in zip(records,saved):
        image=canonical_images[entry['image_id']]
        assert image['data']==r['_bytes'] and sha(image['data'])==entry['image_sha256']
        item=store.memory_detail(entry['memory_id'])['memory']
        assert item['source_ids']==[canonical_id] and item['learning']['status']=='ready'
        assert item['learning']['body']==understanding(r,entry['image_id'])
    with closing(merger.connect(path,True)) as db:
        assert protected_old_memories(db,old_ids)==old_hash,'Prior canonical memory payload changed'
        assert db.execute('PRAGMA foreign_key_check').fetchall()==[]
        assert db.execute('PRAGMA quick_check').fetchone()[0]=='ok'
    diagnostics=[]
    if verify_retrieval:
        selected={}
        for r,s in zip(records,saved):selected.setdefault(r['key'],(r,s))
        for r,s in selected.values():
            query=r.get('query',r.get('ticker',r['key'])+' '+r['title'])
            context=build_knowledge_context(store,[canonical_id],query)
            retrieved=[m['memory_id'] for m in context['memories']]
            payload=load_knowledge_images(store,context)
            image_ids=[i['id'] for i in payload]
            for image in payload:assert sha(image['data'])==image['sha256']
            news=NewsKnowledgeBridge(store,[canonical_id]).retrieve(query)
            news_ids=[m['memory_id'] for m in news['methods']]
            diagnostics.append(dict(report_key=r['key'],query=query,expected_memory_id=s['memory_id'],chat_rank=retrieved.index(s['memory_id'])+1 if s['memory_id'] in retrieved else None,
                image_payload_delivered=s['image_id'] in image_ids,loaded_images=len(payload),news_rank=news_ids.index(s['memory_id'])+1 if s['memory_id'] in news_ids else None))
    return dict(canonical_source_id=canonical_id,title=title,database=str(Path(path).resolve()),records=saved,
        added_count=sum(not s['reused'] for s in saved),reused_count=sum(s['reused'] for s in saved),images_verified=len(saved),understandings_ready=len(saved),
        old_canonical_memory_ids=old_ids,old_canonical_payloads_unchanged=True,memory_count=merge['memory_count'],image_count=merge['image_count'],
        diagnostics=diagnostics,model_api_calls=0,network_calls=0,registry='knowledge_visual_imports',summary_needs_refresh=merge['summary_needs_refresh'])

def protected_old_memories(db,ids):
    if not ids:return {}
    ph=','.join('?' for _ in ids);ans={}
    for table,key in [('notes','id'),('knowledge_memory_state','note_id'),('knowledge_memory_learning','note_id'),('knowledge_original_sections','note_id'),('knowledge_memories','note_id'),('knowledge_evidence','note_id')]:
        rows=[tuple(r) for r in db.execute(f'SELECT * FROM {table} WHERE {key} IN ({ph}) ORDER BY rowid',ids)]
        ans[table]=merger.digest(rows)
    return ans

def main():
    policy_path=merger.REPO/'memory_training/private/research_book_manifest.json'
    if not policy_path.is_file():raise RuntimeError('Canonical book manifest not installed; do not create another source.')
    assert read(policy_path)['canonical_source_id']==merger.CANONICAL
    (ROOT/'work').mkdir(parents=True,exist_ok=True);(ROOT/'outputs').mkdir(exist_ok=True)
    p=argparse.ArgumentParser();p.add_argument('phase',choices=['stage','apply']);p.add_argument('--manifest',action='append',required=True);p.add_argument('--db',type=Path);p.add_argument('--skip-retrieval',action='store_true');args=p.parse_args()
    state=ROOT/'work/visual_import_stage.json'
    manifests=[Path(x).resolve() for x in args.manifest]
    input_hashes={str(x):sha(x.read_bytes()) for x in manifests}
    if args.phase=='stage':
        base=args.db or merger.LIVE_DB
        stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        staged=ROOT/f'work/knowledge_visual_stage_{stamp}.db';merger.backup(base,staged)
        report=import_visual_records(staged,manifests,verify_retrieval=not args.skip_retrieval)
        registry_before=merger.whole_fingerprint(staged)
        repeated=import_visual_records(staged,manifests,verify_retrieval=False)
        assert repeated['added_count']==0 and repeated['reused_count']==len(report['records'])
        assert registry_before==merger.whole_fingerprint(staged),'Rerun changed stored records'
        report.update(phase='staged',base_database=str(base),base_fingerprint=merger.whole_fingerprint(base),input_manifest_hashes=input_hashes,idempotent=True)
        dump(state,report)
    else:
        assert args.db is not None,'Apply requires explicit --db target; it never defaults to live'
        staged=read(state)
        assert str(args.db.resolve())==str(Path(staged['base_database']).resolve()) and merger.whole_fingerprint(args.db)==staged['base_fingerprint'],'Target changed since staging'
        assert input_hashes==staged['input_manifest_hashes'],'Inputs differ from verified stage'
        stamp=datetime.now(timezone.utc).strftime('%Y%m%dT%H%M%SZ')
        backup=ROOT/f'work/knowledge_before_visual_apply_{stamp}.db';merger.backup(args.db,backup)
        report=import_visual_records(args.db,manifests,verify_retrieval=not args.skip_retrieval)
        report.update(phase='applied',backup=str(backup),input_manifest_hashes=input_hashes)
        dump(ROOT/'outputs/visual_import_receipt.json',report)
    print(json.dumps({k:report[k] for k in ['phase','canonical_source_id','memory_count','image_count','added_count','reused_count','understandings_ready','diagnostics']},ensure_ascii=False))

if __name__=='__main__':main()
