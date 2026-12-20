"""A worker may disappear at any checkpoint. Isolate all writes under a disposable data tree."""
import unittest
from unittest.mock import patch
from contextlib import closing
from pathlib import Path
import os, sqlite3, tempfile, json, hashlib
from winter_agents.strategy_rsi import sources
from winter_agents.continuous import store, evidence_quality as quality
from winter_agents.fusion_research import mission as m, station
from scripts import research_snapshot as snap

class Durable(unittest.TestCase):
    def setUp(self):
        td=tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.base=Path(td.name).resolve()
        self.startpatch(patch.dict(os.environ,{'WINTER_ISOLATED_TEST':'1','WINTER_TEST_ROOT':str(self.base)}))
        self.startpatch(patch.object(sources,'root',return_value=self.base/'research'))
        self.t=1735652800
        self.startpatch(patch.object(store,'now',side_effect=lambda:self.t))
        self.startpatch(patch.object(station,'pulse'))
        self.r=m.start(m.DEFAULT,self.t+86400,'a'*64)
        self.plan=dict(project=self.r,branch='pair',window='legacy',question='固定風險的配對',release='a'*64,parent=None,why='反例')
    def startpatch(self,x):
        self.addCleanup(x.stop)
        return x.start()
    def issue(self):
        with m.connect(True) as db:
            return m.assign(db,m.get(db,self.r),self.plan)['id']
    def dispatch(self,tid):
        with m.connect(True) as db:
            return m.reserve(db,m.get(db,self.r),m.topic(db,tid),'b'*64)
    def test_unique_release(self):
        with self.assertRaises(ValueError):m.start('另一個主題',self.t+100,'a'*64)
        self.assertEqual(m.status()['project']['id'],self.r)
    def test_no_route(self):
        for name,value in [('topic',3),('usd_day',1),('paid',True),('online',True),('independent',True),
                           ('trading',True),('monthly',True),('total',19),('foo','bad'),('seconds_per_trial',800)]:
            with self.subTest(name=name),self.assertRaises(ValueError):
                m.start(m.DEFAULT,self.t+86400,'a'*64,{name:value})
        with self.assertRaises(ValueError):station.child_args('other')
        with patch.dict(os.environ,{'SAMPLE_TEST_SECRET':'dummy','PYTHONPATH':'invalid'}):
            self.assertTrue({'SAMPLE_TEST_SECRET','PYTHONPATH','USERPROFILE','HOME'}.isdisjoint(station.clean_env()))
        with self.assertRaises(ValueError):station.worker(self.r,{})
        with self.assertRaises(ValueError):station.supervise(self.r)
    def test_pause_and_reopen(self):
        tid=self.issue()
        self.assertEqual(m.command(self.r,'pause',expected=1),'pause')
        with self.assertRaises(ValueError):m.command(self.r,'resume',expected=1)
        self.assertEqual(station.step(self.r),'paused')
        with self.assertRaises(ValueError):self.dispatch(tid)
        self.assertEqual(m.command(self.r,'resume',expected=2),'run')
        self.assertEqual(self.dispatch(tid),1)
        self.assertEqual(m.status()['project']['operator_count'],2)
    def test_orphan_recovery_and_cap(self):
        tid=self.issue()
        self.assertEqual(self.dispatch(tid),1)
        self.assertEqual(station.step(self.r),'failed')
        self.assertEqual(station.step(self.r),'waiting')
        self.assertEqual(m.status()['topics'][0]['state'],'retry')
        self.t+=31
        self.assertEqual(self.dispatch(tid),2)
        self.assertEqual(station.step(self.r),'failed')
        state=m.status()
        self.assertEqual((state['topics'][0]['state'],state['usage']['total'],state['usage']['spent']),('failed',2,0))
        with self.assertRaises(ValueError):self.dispatch(tid)
        self.assertIsNone(state['project']['current'])
    def test_busy_recovery(self):
        tid=self.issue()
        self.dispatch(tid)
        with patch.object(station,'retrieve',return_value='busy'):
            self.assertEqual(station.step(self.r),'busy')
        self.assertEqual(m.status()['usage']['total'],1)
        self.assertEqual(m.status()['topics'][0]['state'],'running')
    def test_recover_committed_once(self):
        tid=self.issue()
        self.dispatch(tid)
        result=dict(signature='a'*64,commit='b'*64,pairs=dict(average_delta=.001,stress_delta=0,neutral=dict(increment=.001),
                 pairs=15,interval=[-.1,.1]),cash=dict(strict=dict(net=.01,first_gap=None),double=dict(net=.001)))
        with patch.object(station,'retrieve',return_value=result),patch.object(station.review,'fusion_lesson',return_value={'classification':'cost'}):
            self.assertEqual(station.reconcile(self.r,tid),'completed')
            self.assertEqual(station.reconcile(self.r,tid),'changed')
        state=m.status()
        self.assertEqual(state['usage']['total'],1)
        self.assertEqual(state['topics'][0]['lesson']['classification'],'cost')
        self.assertEqual(sum(x['kind']=='completed' for x in state['events']),1)
    def test_cancel_wins_race(self):
        tid=self.issue()
        self.dispatch(tid)
        m.command(self.r,'cancel')
        with patch.object(station,'retrieve',return_value={'committed':True}):
            self.assertEqual(station.step(self.r),'cancelled')
        self.assertEqual(m.status()['project']['state'],'run')
        self.assertIsNone(m.status()['topics'][0]['lesson'])
        self.assertEqual(m.status()['usage']['total'],1)
    def test_stop(self):
        tid=self.issue()
        self.dispatch(tid)
        self.assertEqual(m.command(self.r,'stop'),'stopping')
        self.assertEqual(station.step(self.r),'cancelled')
        self.assertEqual(station.step(self.r),'closed')
        self.assertEqual(m.status()['project']['state'],'stopped')
    def test_revoke(self):
        tid=self.issue()
        self.dispatch(tid)
        self.assertEqual(m.command(self.r,'revoke'),'revoked')
        self.assertEqual(station.step(self.r),'cancelled')
        self.assertEqual(station.step(self.r),'closed')
        with self.assertRaises(ValueError):m.command(self.r,'resume')
        self.assertEqual(m.status()['project']['state'],'revoked')
    def test_expire_while_paused(self):
        self.issue()
        m.command(self.r,'pause')
        self.t+=86500
        self.assertEqual(station.step(self.r),'closed')
        self.assertEqual(m.status()['topics'][0]['state'],'cancelled')
        self.assertEqual(m.status()['usage']['total'],0)
    def test_data_wait(self):
        with patch.object(station,'resource_check',return_value=None),patch.object(station,'db_file',side_effect=OSError):
            self.assertEqual(station.step(self.r),'data')
            self.assertEqual(station.step(self.r),'waiting')
        state=m.status()
        self.assertEqual(state['project']['phase'],'data')
        self.assertEqual(state['usage']['total'],0)
        self.t+=200
        self.assertTrue(m.status()['stale'])
        m.heartbeat(self.r)
        self.assertFalse(m.status()['stale'])
    def test_clock_rollover(self):
        tid=self.issue()
        self.dispatch(tid)
        with m.connect() as db:
            p=m.get(db,self.r)
            p['config'].update(daily=1,monthly=1)
            self.assertFalse(m.budget(db,p)['allowed'])
            self.assertTrue(m.budget(db,p,store.next_day(month=True))['allowed'])
            self.assertEqual(m.budget(db,p,store.next_day(month=True))['total'],1)
        self.assertEqual(m.status()['usage']['total'],1)
    def test_budget_global_and_daily_cap(self):
        self.dispatch(self.issue())
        m.command(self.r,'revoke')
        rid=m.start(m.DEFAULT,self.t+5000,'d'*64,dict(daily=1))
        self.assertEqual(station.step(rid),'waiting')
        state=m.status(rid)
        self.assertEqual(state['project']['phase'],'budget')
        self.assertEqual((state['usage']['total'],state['usage']['today']),(0,1))
    def test_plan_tamper(self):
        tid=self.issue()
        with m.connect(True) as db:
            db.execute('update cr_fusion_topics set branch=? where id=?',('invalid',tid))
        with self.assertRaises(ValueError):m.status(self.r)
    def test_debit_and_double_dispatch(self):
        tid=self.issue()
        self.dispatch(tid)
        with self.assertRaises(ValueError):self.dispatch(tid)
        with self.assertRaises(sqlite3.IntegrityError),m.connect(True) as db:
            db.execute('update cr_fusion_attempts set cost=1')
        self.assertEqual(m.status()['usage']['total'],1)
    def test_wait_resource(self):
        with patch.object(station,'resource_check',return_value='容量不足'):
            self.assertEqual(station.step(self.r),'busy')
            self.assertEqual(m.status()['usage']['total'],0)
    def test_volatile_storage_rolls_back(self):
        with self.assertRaises(OSError),m.connect(True) as db:
            m.assign(db,m.get(db),self.plan)
            raise OSError('interrupted')
        self.assertFalse(m.status()['topics'])
        self.assertIsNone(m.status()['project']['current'])

class Quality(unittest.TestCase):
    def test_nine_failures(self):
        doc=dict(outcome='shortlist',behavior='A',train=dict(trades=320,return_pct=1,positive_blocks=99))
        losing=dict(outcome='rejected',train=dict(trades=320,return_pct=-1,positive_blocks=99))
        weak=quality.direction([losing]*9+[doc])
        self.assertFalse(weak['credible_development'])
        self.assertEqual(weak['supported'],1)
        self.assertFalse(quality.direction([doc,doc])['credible_development'])
        self.assertTrue(quality.direction([doc,dict(doc,behavior='B')])['credible_development'])
        self.assertEqual(quality.direction([dict(doc,validation='passed'),losing]),quality.direction([doc,losing]))
    def test_fail_types(self):
        self.assertEqual(quality.diagnose({'outcome':'invalid'}),'implementation')
        self.assertEqual(quality.diagnose({'duplicate':True}),'duplicate')
        self.assertEqual(quality.diagnose({}),'data_gap')
        d=dict(trades=200,gross_pct=1,return_pct=-2)
        self.assertEqual(quality.diagnose(dict(train=d)),'cost')
        self.assertEqual(quality.diagnose(dict(train=dict(d,missing_held=1))),'data_gap')
        self.assertEqual(quality.diagnose(dict(train=dict(d,return_pct=1,largest_symbol_share=1))),'concentration')
        self.assertEqual(quality.diagnose(dict(train=dict(d,return_pct=1))),'conditional')
    def test_no_legacy_positive_reset(self):
        lookup={k:{'anchor':'A'} for k in 'abcd'}
        memory=[{'run':'a','positive':1},{'run':'b','positive':2},
                {'run':'c','development':dict(credible_development=True,unique_supported=2)},{'run':'d'}]
        self.assertEqual(quality.consecutive(memory,lookup,set(lookup))['A'],2)

class Backups(unittest.TestCase):
    def setUp(self):
        td=tempfile.TemporaryDirectory()
        self.addCleanup(td.cleanup)
        self.tree=Path(td.name).resolve()
        self.root=self.tree/'app'
        self.backup=self.tree/'backup'
        for rel,name in zip(snap.CORE,('tasks','jobs')):
            src=self.root/rel
            src.parent.mkdir(parents=True,exist_ok=True)
            with closing(sqlite3.connect(src)) as db,db:
                db.execute('create table '+name+'(id integer primary key)')
                db.execute('insert into '+name+' values(1)')
        m=self.root/snap.FUSION
        m.mkdir(parents=True)
        d=m/'Winter-US-A.duckdb'
        d.write_bytes(b'disposable test data')
        link='data/market_hub/tables/'
        h=hashlib.sha256(b'test').hexdigest()
        rel=link+h+'.parquet'
        self.parquet=self.root/rel
        self.parquet.parent.mkdir()
        self.parquet.write_bytes(b'test')
        (m/'manifest.json').write_text(json.dumps(dict(sha256=snap.sha(d),linked_files={'test':dict(relative_path=rel,sha256=h)})))
        (m.parent/'catalog.json').write_text(json.dumps(dict(tables={'test':dict(sha256=h)},batches={})))
    def test_roundtrip(self):
        m=snap.store_snapshot(self.root,self.backup)
        count=len(list((m.parent/'objects').iterdir()))
        again=snap.store_snapshot(self.root,self.backup)
        self.assertEqual(count,len(list((m.parent/'objects').iterdir())))
        target=self.tree/'isolated'
        self.assertEqual(snap.verify(again,target)['files'],6)
        self.assertEqual(snap.inspect_db(target/snap.CORE[0]),{'tasks':1})
        with self.assertRaises(FileExistsError):snap.verify(m,target)
        self.assertEqual(self.parquet.read_bytes(),b'test')
    def test_digest_mismatch(self):
        m=snap.store_snapshot(self.root,self.backup)
        m.write_bytes(m.read_bytes()+b' ')
        with self.assertRaises(ValueError):snap.verify(m)
    def test_broken_dependency(self):
        self.parquet.write_bytes(b'bad')
        with self.assertRaises(ValueError):snap.store_snapshot(self.root,self.backup)
    def test_object_damaged(self):
        m=snap.store_snapshot(self.root,self.backup)
        (self.backup/'objects'/snap.sha(self.parquet)).write_bytes(b'bad')
        with self.assertRaises(ValueError):snap.verify(m)
    def test_escape(self):
        for bad in ('../outside','data/../outside','x:y','/outside',''):
            with self.subTest(path=bad),self.assertRaises(ValueError):snap.safe(self.root,bad)
        self.assertFalse(snap.allowed('.env'))
        with self.assertRaises(ValueError):snap.store_snapshot(self.root,self.root/'data'/'oops')
