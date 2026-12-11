"""Method/case organization preserves grounding, visibility and source fences."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT/'src')]
from memory_training.knowledge_store import KnowledgeStore
from memory_training.knowledge_graph import KnowledgeGraph
from early_winter.workbench.knowledge_hierarchy import publish_hierarchy
from early_winter.workbench.knowledge_constellation import build_constellation
from early_winter.workbench.knowledge_chat import build_knowledge_context, validate_source_snapshot


class HierarchyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='hierarchy-', dir=ROOT/'tests')
        self.addCleanup(self.temp.cleanup)
        self.store = KnowledgeStore(Path(self.temp.name)/'knowledge.db')
        self.graph = KnowledgeGraph(self.store)
        self.source = self.store.import_source('one.txt', '原始單價測量 SolarToken；不代表總收入。'.encode(), '分析師')
        self.other = self.store.import_source('two.txt', '獨立資料 UniquePrivateCandle。'.encode(), '蠟燭圖')
        self.raw = self.store.source_detail(self.source['id'])['memories'][0]['id']
        self.raw2 = self.store.source_detail(self.other['id'])['memories'][0]['id']
        self.m1 = self.derive('單位經濟方法：分開價格、用量與總收入。', [self.raw])
        self.m2 = self.derive('證據口徑方法：核對單位與時間窗。', [self.raw])
        self.case = self.derive('完整案例：企業降價後需再核對用量。', [self.raw])
        self.m3 = self.derive('價格確認方法：需要獨立資料。', [self.raw2])
        self.entries = [dict(note_id=ident,role=role,key=f'fixture-{ident}',position=i)
            for i,(ident,role) in enumerate([(self.raw,'evidence'),(self.raw2,'evidence'),
                                            (self.m1,'method'),(self.m2,'method'),(self.case,'case'),(self.m3,'method')])]
        self.links = [dict(method_id=ident,case_id=self.case,reason='同一案例的不同研究問題。',position=i)
                      for i,ident in enumerate([self.m1,self.m2])]
        for row in self.entries:
            ticket = self.store.begin_memory_learning(row['note_id'])
            self.store.complete_memory_learning(ticket,dict(summary='已閱讀的研究材料。',conditions='資料口徑可比。',
                limitations='未驗證獲利。',research_use='形成待檢驗問題。',source_quote=ticket['text']))

    def derive(self,text,parents):
        return self.store.add_derived_memory(text,parent_memory_ids=parents,kind='summary')['id']

    def publish(self):
        with closing(self.store._open()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            publish_hierarchy(db,self.entries,self.links)

    def ids(self,payload):
        return {n['id'] for n in payload['nodes']}

    def test_unconfigured_falls_back_without_migration(self):
        data = build_constellation(self.store,view='methods')
        self.assertEqual(data['view'],'all')
        self.assertEqual(len(data['nodes']),6)
        with closing(self.store._open()) as db:
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='knowledge_hierarchy'").fetchone())

    def test_collapsed_only_methods_and_expand_shared_case_once(self):
        self.publish()
        base=build_constellation(self.store,view='methods')
        opened=build_constellation(self.store,view='methods',expanded_method_id=self.m1)
        self.assertEqual(self.ids(base),{self.m1,self.m2,self.m3})
        self.assertEqual(self.ids(opened),self.ids(base)|{self.case})
        case=next(n for n in opened['nodes'] if n['id']==self.case)
        self.assertEqual(case['parent_method_id'],self.m1)
        self.assertEqual(set(case['method_ids']),{self.m1,self.m2})
        self.assertFalse(any(e['kind']=='supports' for e in opened['edges']))
        base_positions={n['id']:(n['orbit_radius'],n['orbit_angle']) for n in base['nodes']}
        self.assertEqual(base_positions,{n['id']:(n['orbit_radius'],n['orbit_angle']) for n in opened['nodes'] if n['id']!=self.case})
        switched=build_constellation(self.store,view='methods',expanded_method_id=self.m2)
        self.assertEqual(next(n for n in switched['nodes'] if n['id']==self.case)['parent_method_id'],self.m2)

    def test_search_original_evidence_finds_method_and_case_without_raw_planet(self):
        self.publish()
        data=build_constellation(self.store,view='methods',query='SolarToken')
        self.assertEqual(self.ids(data),{self.m1,self.m2,self.case})
        self.assertNotIn(self.raw,self.ids(data))

    def test_search_method_then_expand_keeps_its_cases(self):
        self.publish()
        data=build_constellation(self.store,view='methods',query='單位經濟',expanded_method_id=self.m1)
        self.assertEqual(self.ids(data),{self.m1,self.case})
        self.assertEqual(data['hierarchy']['visible_cases'],1)

    def test_source_boundary_and_cross_system_links_preserved(self):
        self.publish()
        self.graph.add_relation(self.m1,self.m3,'related','共同檢查資料。')
        data=build_constellation(self.store,view='methods')
        self.assertEqual(data['cross_system_edges'],1)
        scoped=build_constellation(self.store,view='methods',source_ids=[self.source['id']],expanded_method_id=self.m1)
        self.assertNotIn(self.m3,self.ids(scoped))
        self.assertEqual(scoped['cross_system_edges'],0)
        self.assertEqual(build_constellation(self.store,view='methods',source_ids=[])['nodes'],[])

    def test_cross_project_case_display_follows_parent_but_keeps_source_scope(self):
        self.links.append(dict(method_id=self.m3,case_id=self.case,reason='跨專案共用案例。',position=2))
        self.publish()
        self.graph.add_relation(self.m1,self.case,'related','資料口徑的關聯。')
        data=build_constellation(self.store,view='methods',expanded_method_id=self.m3)
        nodes={n['id']:n for n in data['nodes']}
        self.assertEqual(nodes[self.case]['project_id'],nodes[self.m3]['project_id'])
        self.assertEqual(nodes[self.case]['source_ids'],[self.source['id']])
        self.assertEqual(data['cross_system_edges'],1)
        only_other=build_constellation(self.store,view='methods',expanded_method_id=self.m3,source_ids=[self.other['id']])
        self.assertNotIn(self.case,self.ids(only_other))

    def test_caps_never_leave_orphan_satellite(self):
        self.publish()
        for cap in range(1,5):
            data=build_constellation(self.store,view='methods',expanded_method_id=self.m1,max_nodes=cap,max_edges=0)
            for node in data['nodes']:
                if node.get('parent_method_id'):
                    self.assertIn(node['parent_method_id'],self.ids(data))

    def test_invalid_publication_is_atomic(self):
        bad=self.links+[dict(method_id=self.case,case_id=self.m1,reason='錯誤角色。',position=3)]
        with self.assertRaises(ValueError), closing(self.store._open()) as db, db:
            db.execute('BEGIN IMMEDIATE')
            publish_hierarchy(db,self.entries,bad)
        with closing(self.store._open()) as db:
            self.assertIsNone(db.execute("SELECT name FROM sqlite_master WHERE name='knowledge_hierarchy'").fetchone())

    def test_chat_prefers_method_case_original_bundle_and_keeps_revocation(self):
        self.publish()
        data=build_knowledge_context(self.store,[self.source['id']],'單位經濟核心方法總覽',max_memories=6,max_chars=24000)
        ids=[row['memory_id'] for row in data['memories']]
        self.assertEqual(ids[:3],[self.m1,self.case,self.raw])
        self.assertTrue(validate_source_snapshot(self.store,data['snapshot']))
        self.assertNotIn('UniquePrivateCandle',str(data))
        self.assertEqual(data['memories'][0]['hierarchy_role'],'method')

    def test_explicit_original_request_retains_original_first(self):
        self.publish()
        data=build_knowledge_context(self.store,[self.source['id']],'SolarToken原文',max_memories=4)
        self.assertEqual(data['memories'][0]['memory_id'],self.raw)

    def test_counterevidence_keeps_anchor_even_with_three_memory_budget(self):
        self.publish()
        counter=self.derive('反例：單價測量也受到組合改變影響。',[self.raw])
        self.graph.add_relation(self.raw,counter,'qualifies','單價不能直接外推總收入。')
        for limit in [2,3,4]:
            data=build_knowledge_context(self.store,[self.source['id']],'單位經濟核心方法總覽',max_memories=limit,max_chars=24000)
            ids={r['memory_id'] for r in data['memories']}
            self.assertTrue({self.raw,counter}.issubset(ids))
            self.assertTrue(any(e['kind']=='qualifies' and {e['from_id'],e['to_id']}=={self.raw,counter} for e in data['relations']))

    def test_explicit_chart_requests_do_not_enter_curated_ranking(self):
        self.publish()
        with patch('early_winter.workbench.knowledge_chat.ranked_hierarchy',side_effect=AssertionError('Should use original evidence path')):
            for query in ['Explain this chart','查看原始圖表','分析这张图表']:
                build_knowledge_context(self.store,[self.source['id']],query,max_memories=1)

    def test_future_hierarchy_does_not_leak_at_earlier_cutoff(self):
        with patch('memory_training.memory_agent.utc_now',return_value='2099-01-01T00:00:00+00:00'):
            self.publish()
        data=build_constellation(self.store,view='methods',as_of='2098-01-01T00:00:00+00:00')
        self.assertFalse(data['hierarchy']['configured'])
        self.assertEqual(data['view'],'all')

    def test_edited_method_does_not_reuse_prior_case_membership(self):
        self.publish()
        self.store.update_memory(self.m1,'修訂方法，原案例歸屬需重審。',expected_revision=1)
        data=build_constellation(self.store,view='methods',expanded_method_id=self.m1)
        self.assertNotIn(self.case,self.ids(data))
        other=build_constellation(self.store,view='methods',expanded_method_id=self.m2)
        self.assertIn(self.case,self.ids(other))

    def test_source_deletion_scrubs_membership_explanations(self):
        self.publish()
        self.store.delete_source(self.source['id'])
        with closing(self.store._open()) as db:
            self.assertEqual(db.execute('SELECT COUNT(*) FROM knowledge_method_cases').fetchone()[0],0)
            self.assertEqual({r[0] for r in db.execute('SELECT note_id FROM knowledge_hierarchy')},{self.raw2,self.m3})


if __name__=='__main__':
    unittest.main()
