"""Fixed projection from the signed DuckDB. Separate interpreter, read-only and no network."""
import hashlib, json, os, sys
from pathlib import Path
from datetime import date
import duckdb

def stop_remote(event,args):
    if event in ('socket.connect','socket.bind','socket.sendto','socket.getaddrinfo'):raise PermissionError('Offline')
def digest(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def run():
    sys.addaudithook(stop_remote)
    root=Path(__file__).resolve().parents[2]
    if os.environ.get('WINTER_ISOLATED_TEST')=='1':raise ValueError('No live data under test')
    db=root/'data/market_hub/fusion/Winter-US-A.duckdb'
    plan_path=root/'data/strategy_rsi/phase11/plan.json'
    request=json.loads(sys.stdin.buffer.read(32768))
    key,names=request['key'],request['names']
    if (key not in ('primary','legacy','daily') or request['plan']!=digest(plan_path)
            or request['db']!=digest(db) or db.resolve()!=db or not names or len(names)!=154):
        raise ValueError('Invalid local release')
    win=json.loads(plan_path.read_bytes())['windows'][key]
    if (names!=sorted(set(names)) or hashlib.sha256(json.dumps(names,separators=(',',':')).encode()).hexdigest()!=win['names_hash']):
        raise ValueError('Only registered development securities')
    lo,hi=map(date.fromisoformat,(win['start'],win['end']))
    with duckdb.connect(str(db),read_only=True,config={'threads':2,'memory_limit':'1200MB','autoinstall_known_extensions':False,
        'autoload_known_extensions':False,'allow_unsigned_extensions':False}) as c:
        c.execute("SET TimeZone='UTC'")
        c.execute("set enable_external_access=false")
        c.execute("create temp table eligible as select unnest(?::varchar[]) as symbol",[names])
        def export(name,sql,args):
            table=c.execute(sql,args).to_arrow_table()
            import pyarrow.parquet as pq
            with Path(name+'.parquet').open('xb') as f:pq.write_table(table,f,compression='zstd')
        for name,source,order in [('market','event_market','day'),('risk','event_beta','day,symbol'),('rights','event_repairs','day,symbol')]:
            join='' if name=='market' else ' semi join eligible using(symbol) '
            export(name,'select * from '+source+join+' where cohort=? and day between ? and ? order by '+order,[key,lo,hi])
        # No company observations outside this window's allow-list. Quarantine release dates and unverified revisions.
        for name,tab,cols,cond in [
            ('earnings','earnings','day,symbol,eps_surprise,analysts,eps,eps_consensus','and not review'),
            ('industry','extra_industry','day,symbol,through_day,available_on,sic_division','and available_on<=day'),
            ('shorts','off_exchange_baseline','day,symbol,short_shares,shares','and shares>0')]:
            export(name,'select '+cols+' from '+tab+' semi join eligible using(symbol) where day between ? and ? '+cond+' order by day,symbol',
                   [lo,hi]+([hi] if '?' in cond else []))
        for name,tab,cols in [('vol','extra_volatility','day,index_code,close,available_on'),
            ('macro','p1_macro','day,series,period,value,source_asof_utc,period_after_asof,subsequent_update'),
            ('rates','treasury','day,tenor,yield_percent,source_asof_utc')]:
            export(name,'select '+cols+' from '+tab+' where day between ? and ? order by 1,2',[lo,hi])
if __name__=='__main__':run()
