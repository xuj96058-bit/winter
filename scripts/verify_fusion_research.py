"""Cross-check recorded runs, output files, installed code, and optional verified object snapshot."""
import sys, json, argparse
from pathlib import Path
from collections import Counter
from datetime import datetime,timezone
if __name__=='__main__':
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    import runtime
    runtime.configure()
from winter_agents.fusion_research import briefing,mission,agenda
from winter_agents.fusion_research import boundary as b
from winter_agents.fusion_research.boundary import require
from scripts import research_snapshot as backup
import runtime

def inspect(manifest=None):
    root=runtime.storage_root().resolve()
    snap=None
    if manifest:
        require(manifest.is_file() and manifest.stem.split('-')[-1]==backup.sha(manifest),'快照清單校驗失敗')
        snap=json.loads(manifest.read_bytes())
        require(snap['links'] is True,'快照必須包含資料依賴')
    def checkpath(p,h):
        if snap:
            rel=p.relative_to(root).as_posix()
            ref=snap['files'].get(rel)
            require(ref and ref['sha256']==h and ref['bytes']==p.stat().st_size,'缺少對應的備份檔案 '+rel)
    dbfile=b.db_file()
    checkpath(dbfile,b.EXPECTED)
    meta=json.loads(dbfile.with_name('manifest.json').read_bytes())
    require(meta['sha256']==b.EXPECTED and len(meta['linked_files'])==19,'融合版本不符')
    for link in meta['linked_files'].values():
        path=backup.safe(root,link['relative_path'])
        require(b.sha(path)==link['sha256'],'外部依賴內容已更動')
        checkpath(path,link['sha256'])
    with b.registry.db() as db:
        rows=db.execute("""select id,state,json_extract(seal,'$.kind') from jobs
             where json_extract(seal,'$.kind') like 'fusion_%' order by created,id""").fetchall()
    index={}
    engine=b.contract.engine_hash()
    files=0
    for rid,state,k in rows:
        if state!='completed':continue
        d=briefing.verified(b.registry.read(rid))
        plan=d['registration']
        require(d['id']==rid and plan['id']==rid and d['kind']==k and plan['kind']==k,'研究身分不符')
        require(d['code']==plan['code']==b.fingerprint(plan['modules']) and plan['engine']==engine,'研究程式版本已改變')
        require(not any(d.get(z,True) for z in ('cloud','paper_orders','allow_witness','promotion_allowed','selection_permitted','independent_release')) and d['paid_usd']==0,'權限超出範圍')
        stored=b.folder()/'evidence'/rid/'receipt.json'
        require(stored.resolve()==stored,'證據路徑錯誤')
        raw=json.loads(stored.read_bytes())
        require(raw=={key:v for key,v in d.items() if key not in {'validated_by','signature','registration'}},'結果與已存收據不符')
        checkpath(stored,b.sha(stored))
        for name,v in d['artifacts'].items():
            actual=b.artifact(d,name)
            require(actual.stat().st_size==v['bytes'],'研究附件長度不符')
            checkpath(actual,v['sha256'])
            files+=1
        index[rid]=dict(kind=k,window=d['window'],signature=d['signature'],code=d['code'],artifacts=len(d['artifacts']))
    require(bool(index),'尚無完成資料')
    live=mission.status()
    current=briefing.status(live) if live else {}
    if live:
        require(live['project']['release']==agenda.version(),'任務的資料版本落後')
        require(all(t['run'] in index for t in current['topics']),'自主任務缺少回測結果')
    return dict(at=datetime.now(timezone.utc).isoformat(),fusion=b.EXPECTED,engine=engine,
             references=len(meta['linked_files']),verified=len(index),artifacts=files,
             states=dict(Counter(r[1] for r in rows)),by_kind=dict(Counter(x['kind'] for x in index.values())),
             backup=manifest.name if manifest else None,current_tasks=len(current.get('topics',[])),
             paid_usd=0,independent_release=False,execution_authorized=False,receipts=index)
if __name__=='__main__':
    ap=argparse.ArgumentParser()
    ap.add_argument('--manifest',type=Path)
    ap.add_argument('--output',type=Path)
    args=ap.parse_args()
    result=inspect(args.manifest)
    if args.output:
        with args.output.open('x',encoding='utf8') as f:json.dump(result,f,ensure_ascii=False,allow_nan=False,indent=2)
    print(json.dumps({k:v for k,v in result.items() if k not in ('receipts','by_kind')},ensure_ascii=False))
