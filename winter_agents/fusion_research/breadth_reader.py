"""Narrow offline projections. Metadata first, features only after an Alpha Lab debit."""
from __future__ import annotations
import hashlib, json, os, sys, re, sqlite3
from datetime import date
from pathlib import Path
from contextlib import closing
from urllib.parse import quote

LO,HI='2017-01-03','2025-12-31'
EXPECTED='43820c27e4b7e903949e53dac23b39d2fc3659df58000bc3bc83108e057d03b8'
def disallow(event,args):
    if event in ('socket.connect','socket.bind','socket.sendto','socket.getaddrinfo'):raise PermissionError('Offline')
def check(ok):
    if not ok:raise ValueError('Invalid development projection')
def digest(path):
    with path.open('rb') as f:return hashlib.file_digest(f,'sha256').hexdigest()
def allow(root,rid):
    check(re.fullmatch(r'al-[a-f0-9]{32}',rid))
    research=root/'data/strategy_rsi'
    with closing(sqlite3.connect((research/'alpha_lab/jobs.sqlite3').as_uri()+'?mode=ro',uri=True)) as a:
        row=a.execute("""select p.signature,p.body from protocols p join jobs j using(id)
                         where p.id=? and p.n=1 and j.state='running'""",(rid,)).fetchone()
    check(row and row[0]==hashlib.sha256(row[1].encode()).hexdigest())
    d=json.loads(row[1])
    check(d['id']==rid and d['kind']=='fusion_breadth' and d['config']['start']==LO and d['config']['end']==HI and
          d['fusion']==EXPECTED and d['allow_witness'] is False and d['execution_authorized'] is False)
    cad=d['design']['admissions']
    names=cad['symbols']
    check(names and names==sorted(set(names)) and len(names)<=1024)
    with closing(sqlite3.connect((research/'research.sqlite3').as_uri()+'?mode=ro',uri=True)) as a:
        rows=[r[0] for r in a.execute("""select symbol from a3_external where run=? and lo=? and hi=?
                  and role='alpha_dev' order by symbol""",(rid,LO,HI))]
    check(rows and rows==cad['debits'])
    return names
def main():
    import duckdb
    import pyarrow.parquet as pq
    sys.addaudithook(disallow)
    check(os.environ.get('WINTER_ISOLATED_TEST')!='1')
    rid=sys.argv[1]
    root=Path(__file__).resolve().parents[2]
    db=root/'data/market_hub/fusion/Winter-US-A.duckdb'
    check(db.resolve()==db and digest(db)==EXPECTED)
    with duckdb.connect(str(db),read_only=True,config={'threads':2,'memory_limit':'700MB','autoinstall_known_extensions':False,
            'autoload_known_extensions':False,'allow_unsigned_extensions':False}) as c:
        c.execute("set timezone='UTC'")
        c.execute("set enable_external_access=false")
        def dump(name,sql,args):
            data=c.execute(sql,args).to_arrow_table()
            with Path(name+'.parquet').open('xb') as f:pq.write_table(data,f,compression='zstd')
        a,b=date.fromisoformat(LO),date.fromisoformat(HI)
        if rid=='conflicts':
            dump('aliases','''select distinct symbol,ap_symbol from security_map where start_day<=?
                 and (end_day>=? or end_day is null) order by 1,2''',[b,a])
            return
        names=allow(root,rid)
        c.execute('create temp table eligible as select unnest(?::varchar[]) as symbol',[names])
        dump('industry','''select day,symbol,through_day,available_on,sic_division from extra_industry
            semi join eligible using(symbol) where day between ? and ? and available_on<=day order by 1,2''',[a,b])
        dump('vol','select day,index_code,close,available_on from extra_volatility where day between ? and ? order by 1,2',[a,b])
        dump('rates','select day,tenor,yield_percent,source_asof_utc from treasury where day between ? and ? order by 1,2',[a,b])
        dump('extra','''select day,symbol from quote_additions semi join eligible using(symbol)
                    where day between ? and ? order by 1,2''',[a,b])
if __name__=='__main__':main()
