"""Canary fixtures for the comparison, restored stores and offline visibility."""
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from unittest.mock import patch
from contextlib import closing
import sqlite3
from winter_agents.fusion_research import gates as g, risk_review as q
from winter_agents import vibe_paper_quotes as cal
from winter_agents import ops_supervisor_backup as archives
from scripts import research_snapshot as snapshot

class Timing(TestCase):
    def setUp(self):
        self.enterContext(patch.object(g.evaluator,'fingerprint',return_value='approved'))
        self.candidate=dict(id='x',decision={'status':'passed'},independent_test=True,engine_hash='a',
            attempts=[dict(model='v')],final=dict(index=0),plan={'version':1},
            assignment=dict(code_hash='approved',policy=dict(forward_days=63)),
            periods={'final':{'end':'2026-12-18'}})
        self.terms=dict(currency='USD',cash_flows='none',cost='gross-to-net',risk='no leverage',benchmark='price',
                  clock='NYSE',universe='development example',implementation='v1')
        self.stamp="2026-12-20T10:12:00+00:00"
        self.frozen=g.locked(self.candidate,self.terms,self.stamp)
        prev='2026-12-20'
        self.records,self.days=[],[]
        for i in range(63):
            day=cal.following(prev)
            prev=day
            self.days.append(day)
            legs={k:dict(net=.0001*(i%3-1),currency='USD',flows=0,verified=True,day=day,fee_included=True,outstanding=0)
                        for k in g.COLUMNS}
            self.records.append(dict(day=day,lock=self.frozen['sha256'],implementation='v1',
               terms_hash=g.digest(self.terms),known_at=day+'T22:00:00+00:00',macro_eligible=True,**legs))

    def run_case(self):
        return g.aligned(self.frozen,self.records,self.days,asof="2027-06-01T00:00:00+00:00",receipt=self.frozen['sha256'])
    def test_no_promotion(self):
        result=self.run_case()
        self.assertEqual(result["days"],63)
        self.assertEqual(result["first"],"2026-12-21")
        self.assertFalse(result["automatic_promotion"])
        self.assertFalse(result["execution_authorized"])
        self.assertAlmostEqual(result["accounts"]["macro"]["correlation"],1.)

    def test_prevent_ignore_retrospective_or_unsupported(self):
        for patch_ in [dict(research_only=True),dict(independent_test=False),dict(independent_test=None),
                       dict(decision={'status':'failed'}),dict(final=None)]:
            with self.subTest(patch_=patch_),self.assertRaises(ValueError):
                g.locked(self.candidate|patch_,self.terms,self.stamp)

    def test_required_daily_marks(self):
        for bad in [dict(day=self.days[1]),dict(macro_eligible=False),dict(implementation='v2'),
                    dict(known_at=self.days[0]+'T14:31:00+00:00'),dict(terms_hash='changed')]:
            with self.subTest(bad=bad),patch.dict(self.records[0],bad),self.assertRaises(ValueError):
                self.run_case()
        for patch_ in [dict(currency="HKD"),dict(net=float('nan')),dict(flows=500),dict(outstanding=1),
                       dict(verified=False),dict(fee_included=False)]:
            with self.subTest(patch_=patch_),patch.dict(self.records[33]['eren'],patch_),self.assertRaises(ValueError):
                self.run_case()

    def test_no_shortcut_for_high_returns(self):
        self.records.pop()
        with self.assertRaises(ValueError):
            self.run_case()
    def test_envelope_drift(self):
        self.frozen['document']['terms']['risk']='more'
        with self.assertRaises(ValueError):
            self.run_case()
    def test_uptime_excludes_breaks(self):
        proof=g.continuity([(0,1),(60,1),(90,0),(120,1),(180,1),(99999,1)])
        self.assertEqual(proof['longest'],60)
        self.assertFalse(any(proof['elapsed_only'].values()))
        self.assertEqual(proof['gaps'],2)
        with self.assertRaises(ValueError):
            g.continuity([(0,1),(0,1)])

class Capital(TestCase):
    def setUp(self):
        self.days=['2021-01-04','2021-01-05']
        self.x=dict(method='relative',policy="combined",case='base',cycle=10,offset=1,
               series=[[self.days[0],.1,110.,.1,1],[self.days[1],-.1,99.,0,0]],
               book=dict(matched=True,valid=True,net=-.01,capital=100.,unresolved=0,pending_rights=0,execution_authorized=False))
        self.y=self.x|dict(method='price',series=[[self.days[0],0.,100.,.1,1],[self.days[1],.1,110.,0,0]],book=self.x['book']|dict(net=.1))
    def test_equal_initial_cash(self):
        z=q.paired(self.x,self.y,self.days)
        self.assertAlmostEqual(z['initial_half'],.045)
        self.assertAlmostEqual(z['correlation'],-1.)
    def test_incomplete_omitted(self):
        for change in [dict(valid=False),dict(net=None),dict(pending_rights=1)]:
            with patch.dict(self.x['book'],change):
                self.assertIsNone(q.paired(self.x,self.y,self.days))
    def test_different_date_or_cost(self):
        with self.assertRaises(ValueError):q.paired(self.x,self.y|dict(case='thin'),self.days)
        with self.assertRaises(ValueError):q.paired(self.x,self.y,self.days[::-1])
        self.y['series'][-1][2]=101.
        with self.assertRaises(ValueError):q.paired(self.x,self.y,self.days)

class ResearchBackup(TestCase):
    def test_supervisor_companion_shares_exact_ledger(self):
        import json,hashlib
        with TemporaryDirectory() as tmp:
            root=Path(tmp).resolve()/'winter'
            for key,schema in [('strategy_rsi','create table tasks(id); create table cr_fusion_topics(id); insert into cr_fusion_topics values (1);'),
                               ('alpha_lab','create table jobs(id); create table stages(id);')]:
                path=root/archives.STORES[key]
                path.parent.mkdir(parents=True,exist_ok=True)
                with closing(sqlite3.connect(path)) as db:db.executescript(schema)
            base=root/snapshot.FUSION
            base.mkdir(parents=True,exist_ok=True)
            (base/'Winter-US-A.duckdb').write_bytes(b'fixture')
            (base/'manifest.json').write_text(json.dumps(dict(sha256=hashlib.sha256(b'fixture').hexdigest(),linked_files={})))
            (base.parent/'catalog.json').write_text('{"tables":{},"batches":{}}')
            receipt=archives.backup(root)
            self.assertEqual(receipt['stores'],2)
            check=receipt['research_snapshot']
            ref=root.parent/'winter-research-backup'/check['manifest']
            self.assertTrue(snapshot.verify(ref)['checked'])
            restored=Path(tmp).resolve()/'check'
            archives.restore(root/'data/ops/backups'/receipt['file'],restored)
            snapshot.verify(ref,restored,existing_sqlite=True)
            self.assertEqual(snapshot.inspect_db(restored/archives.STORES['strategy_rsi'])['cr_fusion_topics'],1)
