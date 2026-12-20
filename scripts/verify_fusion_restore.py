"""Exercise a second physical copy in a fresh directory. Never rebind the active DuckDB."""
from pathlib import Path
from contextlib import closing
import argparse,json,re,sys,shutil,sqlite3,tempfile,hashlib
from datetime import datetime,timezone
import duckdb
sys.path.insert(0,str(Path(__file__).resolve().parent))
import research_snapshot as snapshot

EXPECTED='43820c27e4b7e903949e53dac23b39d2fc3659df58000bc3bc83108e057d03b8'
def probe(copy,manifest):
    root=copy.resolve()
    if root==snapshot.ROOT or root.is_relative_to(snapshot.ROOT/'data'):raise ValueError('Isolated test only')
    source=snapshot.safe(root,snapshot.FUSION+'/Winter-US-A.duckdb')
    meta=json.loads(snapshot.safe(root,snapshot.FUSION+'/manifest.json').read_bytes())
    if meta['sha256']!=EXPECTED or snapshot.sha(source)!=EXPECTED:raise ValueError('Unpinned release')
    db=root/'relinked-test.duckdb'
    if db.exists():raise ValueError('Use an empty test folder')
    shutil.copyfile(source,db)
    refs=meta['linked_files']
    with duckdb.connect(str(db),config=dict(threads=2,memory_limit='650MB',autoinstall_known_extensions=False,
                autoload_known_extensions=False,allow_unsigned_extensions=False)) as c:
        c.execute("set allowed_directories = ?",[[root.as_posix()+'/']])
        c.execute("set enable_external_access=false")
        tables=set(k[0] for k in c.execute("select view_name from duckdb_views() where schema_name='local_src' and not internal and contains(sql,'read_parquet')").fetchall())
        if tables!=set(refs) or len(tables)!=19:raise ValueError('Incomplete dependency graph')
        for name,ref in refs.items():
            if not re.fullmatch('[a-z][a-z_0-9]*',name):raise ValueError('Unknown relation')
            path=snapshot.safe(root,ref['relative_path'])
            if manifest['files'][ref['relative_path']]['sha256']!=ref['sha256']:raise ValueError('Link mismatch')
            escaped=path.as_posix().replace("'","''")
            c.execute('create or replace view local_src."'+name+'" as select * from read_parquet(\''+escaped+'\')')
        for name in tables:
            c.execute('select * from local_src."'+name+'" limit 0').fetchall()
        c.execute('select * from research_daily limit 0')
        metrics=c.execute("select count(*),countif(original_regime='unknown'),countif(regime='unknown') from market where cohort='primary'").fetchone()
        if tuple(metrics)!=(1003,594,83):raise ValueError('Restored market is inconsistent')
        paths=c.execute("select sql from duckdb_views() where not internal and contains(sql,'read_parquet')").fetchall()
        if len(paths)!=19 or any(root.as_posix().replace("'","''") not in sql for (sql,) in paths):
            raise ValueError('Non-isolated link')
    cat=json.loads(snapshot.safe(root,'data/market_hub/catalog.json').read_bytes())
    for name,v in cat['tables'].items():
        entry=manifest['files']['data/market_hub/tables/'+v['sha256']+'.parquet']
        rel='data/market_hub/receipts/'+v['version']+'.json'
        receipt=json.loads(snapshot.safe(root,rel).read_bytes())
        if (entry['sha256']!=v['sha256'] or receipt['tables'][name]!={k:x for k,x in v.items() if k!='version'}
             or receipt['group']!=v['group'] or cat['batches'][v['group']]!=v['version']):raise ValueError('Incomplete receipt')
    if snapshot.sha(source)!=EXPECTED:raise ValueError('Archive was modified')
    return dict(tables=len(cat['tables']),links=len(paths),counts=metrics,isolated=True,
                sqlite={k:snapshot.inspect_db(snapshot.safe(root,k)) for k in snapshot.CORE+snapshot.OPT if k in manifest['files']})
def test(manifest,where):
    data=json.loads(manifest.read_bytes())
    needed=sum(x['bytes'] for x in data['files'].values())
    if shutil.disk_usage(where).free<needed+3*1024**3:raise OSError('Insufficient working space')
    with tempfile.TemporaryDirectory(dir=where,prefix='recover-') as tmp:
        target=Path(tmp).resolve()/'restore'
        status=snapshot.verify(manifest,target)
        result=probe(target,data)
        return dict(at=datetime.now(timezone.utc).isoformat(),manifest=manifest.name,archive=status,restore=result)
if __name__=='__main__':
    cli=argparse.ArgumentParser()
    cli.add_argument('manifest',type=Path)
    cli.add_argument('temporary',type=Path)
    cli.add_argument('report',type=Path)
    args=cli.parse_args()
    output=test(args.manifest.resolve(),args.temporary.resolve())
    with args.report.open('x',encoding='utf-8') as f:json.dump(output,f,indent=2)
    print(json.dumps(output))
