"""Verified incremental research snapshots. Restore only to a fresh, non-live path."""
from pathlib import Path
import os, sys, sqlite3, json, hashlib, shutil, tempfile, time, uuid, argparse
from contextlib import closing
from datetime import datetime, timezone

ROOT=Path(__file__).resolve().parents[1]
CORE=('data/strategy_rsi/research.sqlite3','data/strategy_rsi/alpha_lab/jobs.sqlite3')
OPT=('data/strategy_rsi/fusion/research.sqlite3',)
FUSION='data/market_hub/fusion'
AREAS=('phase11','phase11_report','regime_review','position_review','runs','alpha_lab/selection','academic','fusion/evidence','fusion/protocols')
def sha(p):
    with p.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def safe(root,rel):
    base=Path(root).resolve()
    name=Path(rel)
    p=base/name
    if (name.anchor or not name.parts or '..' in name.parts or ':' in str(rel)
        or p.resolve()!=p or not p.is_relative_to(base)):
        raise ValueError('Unsafe archive path')
    return p
def allowed(rel):
    name=Path(rel).as_posix()
    return (name in CORE+OPT or name in ('data/market_hub/catalog.json',FUSION+'/manifest.json',FUSION+'/Winter-US-A.duckdb')
            or (name.startswith(('data/market_hub/tables/','data/ndxbots_market/')) and name.endswith('.parquet'))
            or (name.startswith('data/market_hub/receipts/') and name.endswith('.json'))
            or (name.startswith(tuple('data/strategy_rsi/'+s+'/' for s in AREAS))
                and name.endswith(('.parquet','.json','.jsonl','.gz','.npz','.csv','.md','.html','.py'))))
def inspect_db(path, *, extended=True):
    with closing(sqlite3.connect(path.as_uri()+'?mode=ro&immutable=1',uri=True)) as db:
        if db.execute('pragma integrity_check').fetchall()!=[('ok',)]:raise ValueError('Database integrity failure')
        tables={x[0] for x in db.execute("select name from sqlite_master where type='table'")}
        names=('jobs','tasks','stages','cr_topics','results','campaigns','experiments','seen','a3_external')
        if extended:
            names+=('cr_fusion_projects','cr_fusion_topics','cr_fusion_events','cr_fusion_requests',
                    'cr_fusion_checks','cr_fusion_attempts','cr_fusion_spend','cr_forward','cr_reviews',
                    'cr_fusion_decisions','cr_fusion_lessons','cr_fusion_observations')
        return {k:db.execute('select count(*) from '+k).fetchone()[0] for k in names if k in tables}
def store_snapshot(root,destination,include_links=True,*,sqlite_copies=None):
    root,destination=root.resolve(),destination.resolve()
    if destination.is_relative_to(root/'data'):raise ValueError('Use separate backup directory')
    dest=destination/'objects'
    dest.mkdir(parents=True,exist_ok=True)
    snapshot={'version':2,'created':datetime.now(timezone.utc).isoformat(),'files':{},'links':include_links}
    def put(rel,src,expect=None):
        if not allowed(rel):raise ValueError('Unexpected backup input')
        if rel in snapshot['files']:
            if expect!=snapshot['files'][rel]['sha256']:raise ValueError('Inconsistent input references')
            return
        checksum=sha(src)
        if expect and checksum!=expect:raise ValueError('Live source changed '+rel)
        path=safe(dest,checksum)
        if not path.exists():
            if shutil.disk_usage(dest).free<src.stat().st_size+2*1024**3:raise OSError('Backup capacity')
            part=dest/(uuid.uuid4().hex+'.part')
            with src.open('rb') as f, part.open('xb') as g:
                shutil.copyfileobj(f,g,2**20)
                g.flush()
                os.fsync(g.fileno())
            if sha(part)!=checksum:raise ValueError('Source changed during copy')
            part.rename(path)
        elif sha(path)!=checksum:raise ValueError('Corrupt existing object')
        entry={'sha256':checksum,'bytes':path.stat().st_size}
        if rel in CORE+OPT:entry['counts']=inspect_db(path)
        snapshot['files'][rel]=entry
    with tempfile.TemporaryDirectory(dir=dest) as tmp:
        for n,rel in enumerate(CORE+OPT):
            src=safe(root,rel)
            if not src.is_file() and rel in OPT:continue
            if sqlite_copies is not None:
                put(rel,safe(sqlite_copies,rel))
                continue
            copy=Path(tmp)/str(n)
            with closing(sqlite3.connect(src.as_uri()+'?mode=ro',uri=True,timeout=8)) as a,closing(sqlite3.connect(copy)) as b:
                a.backup(b)
            put(rel,copy)
    for area in AREAS:
        sub=safe(root,'data/strategy_rsi/'+area)
        if sub.exists():
            for p in sorted(sub.rglob('*')):
                rel=p.relative_to(root).as_posix()
                if area=='fusion/evidence' and not (p.parent/'receipt.json').is_file():continue
                if allowed(rel) and p.is_file():put(rel,safe(root,rel))
    m=safe(root,FUSION+'/manifest.json')
    if m.exists():
        meta=json.loads(m.read_bytes())
        put(FUSION+'/manifest.json',m)
        put(FUSION+'/Winter-US-A.duckdb',safe(root,FUSION+'/Winter-US-A.duckdb'),meta['sha256'])
        cat='data/market_hub/catalog.json'
        put(cat,safe(root,cat))
        if include_links:
            for item in meta['linked_files'].values():
                rel=item['relative_path']
                put(rel,safe(root,rel),item['sha256'])
            catalog=json.loads(safe(root,cat).read_bytes())
            for key in catalog['batches'].values():
                rel='data/market_hub/receipts/'+key+'.json'
                put(rel,safe(root,rel),key)
            for item in catalog['tables'].values():
                rel='data/market_hub/tables/'+item['sha256']+'.parquet'
                put(rel,safe(root,rel),item['sha256'])
            if sha(safe(root,cat))!=snapshot['files'][cat]['sha256']:raise ValueError('Catalog changed')
            snapshot.update(tables=len(catalog['tables']),batches=len(catalog['batches']))
    raw=json.dumps(snapshot,sort_keys=True,indent=2).encode('utf-8')
    filename=destination/(time.strftime('%Y%m%d-%H%M%S')+'-'+hashlib.sha256(raw).hexdigest()+'.json')
    with filename.open('xb') as f:f.write(raw)
    return filename
def verify(manifest,restore=None,*,existing_sqlite=False):
    raw=manifest.read_bytes()
    if manifest.stem.split('-')[-1]!=hashlib.sha256(raw).hexdigest():raise ValueError('Manifest digest')
    doc=json.loads(raw)
    if doc.get('version') not in (1,2) or not set(CORE)<=set(doc['files']):raise ValueError('Incomplete manifest')
    if restore is not None:
        if restore.absolute()!=restore.resolve():raise ValueError('Use fresh destination')
        if existing_sqlite:
            if not restore.is_dir() or any(safe(restore,r).exists() for r in doc['files'] if r not in CORE+OPT):
                raise ValueError('Use fresh verified SQLite copy')
        else:
            restore.mkdir(parents=True,exist_ok=False)
    size=0
    for rel,entry in doc['files'].items():
        if not allowed(rel):raise ValueError('Unexpected item')
        h=entry['sha256']
        if len(h)!=64 or any(ch not in '0123456789abcdef' for ch in h):raise ValueError('Bad object name')
        source=safe(manifest.parent/'objects',h)
        if source.stat().st_size!=entry['bytes'] or sha(source)!=h:raise ValueError('Damaged object '+rel)
        if restore is not None:
            target=safe(restore,rel)
            target.parent.mkdir(parents=True,exist_ok=True)
            if not existing_sqlite or rel not in CORE+OPT:
                with source.open('rb') as a,target.open('xb') as b:shutil.copyfileobj(a,b,2**20)
            if sha(target)!=h:raise ValueError('Restore mismatch')
            source=target
        if rel in CORE+OPT and inspect_db(source,extended=doc['version']>=2)!=entry['counts']:raise ValueError('Invalid restore')
        size+=entry['bytes']
    return {'files':len(doc['files']),'bytes':size,'linked_dependencies':doc['links'],'checked':True,
            'tables':doc.get('tables',0),'batches':doc.get('batches',0)}
if __name__=='__main__':
    ap=argparse.ArgumentParser()
    ap.add_argument('--verify',type=Path)
    ap.add_argument('--restore-to',type=Path)
    ap.add_argument('--output',type=Path,default=ROOT.parent/'winter-research-backup')
    args=ap.parse_args()
    m=args.verify or store_snapshot(ROOT,args.output)
    print(m,flush=True)
    print(verify(m,args.restore_to),flush=True)
