"""Project grouping must not create knowledge claims or lose cross-system edges."""
from contextlib import closing
from pathlib import Path
import sqlite3
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / 'src')]
from memory_training.knowledge_store import KnowledgeStore
from memory_training.knowledge_graph import KnowledgeGraph
from early_winter.workbench.knowledge_projects import KnowledgeProjects, PALETTE
from early_winter.workbench.knowledge_constellation import build_constellation


class ProjectTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory(prefix='star-project-', dir=ROOT / 'tests')
        self.addCleanup(self.temp.cleanup)
        self.store = KnowledgeStore(Path(self.temp.name) / 'knowledge.db')
        self.sources = [self.store.import_source(str(i)+'.txt', text.encode(), name)
                        for i, (text, name) in enumerate([('Candles original', '蠟燭圖'),
                            ('William original', 'William'), ('Ape original', 'Ape')])]
        self.notes = [self.store.source_detail(source['id'])['memories'][0] for source in self.sources]
        self.projects = KnowledgeProjects(self.store)

    def test_read_does_not_migrate_and_unassigned_sources_get_fallback_stars(self):
        before = self.store.path.read_bytes()
        self.assertEqual(len(self.projects.list_projects()), 3)
        self.assertTrue(all(not row['configured'] for row in self.projects.list_projects()))
        build_constellation(self.store)
        self.assertEqual(before, self.store.path.read_bytes())

    def test_multi_source_project_has_one_unique_shared_planet_and_no_fabricated_edge(self):
        ident = self.projects.save_project('致富分析師', [s['id'] for s in self.sources[1:]])
        shared = self.store.add_derived_memory('A unified method', parent_memory_ids=[n['id'] for n in self.notes[1:]])
        data = build_constellation(self.store)
        self.assertEqual(len(data['projects']), 2)
        planets = [node for node in data['nodes'] if node['project_id'] == ident]
        self.assertEqual(len(planets), 3)
        self.assertEqual(sum(node['id'] == shared['id'] for node in data['nodes']), 1)
        self.assertEqual({edge['kind'] for edge in data['edges']}, {'derived_from'})
        self.assertFalse(any(edge['cross_system'] for edge in data['edges']))
        self.assertEqual(KnowledgeProjects(self.store).list_projects()[0]['name'], '致富分析師')

    def test_cross_project_typed_relationship_keeps_both_endpoints_and_metadata(self):
        first = self.projects.save_project('蠟燭圖', [self.sources[0]['id']], color=PALETTE[1])
        second = self.projects.save_project('致富分析師', [s['id'] for s in self.sources[1:]])
        graph = KnowledgeGraph(self.store)
        graph.add_relation(self.notes[0]['id'], self.notes[1]['id'], 'qualifies', '不同方法之間的適用限制')
        data = build_constellation(self.store, focus_id=self.notes[0]['id'], hops=1)
        self.assertEqual({node['project_id'] for node in data['nodes']}, {first, second})
        self.assertEqual(len(data['edges']), 1)
        edge = data['edges'][0]
        self.assertTrue(edge['cross_system'])
        self.assertEqual((edge['kind'], edge['status'], edge['reason']), ('qualifies', 'confirmed', '不同方法之間的適用限制'))
        self.assertEqual({edge['from_id'], edge['to_id']}, {node['id'] for node in data['nodes']})
        self.assertEqual(build_constellation(self.store, kinds=['supports'])['edges'], [])

    def test_reassignment_rename_and_delete_preserve_memories_and_relationships(self):
        first = self.projects.save_project('A', [self.sources[0]['id']])
        second = self.projects.save_project('B', [self.sources[1]['id']])
        before = [(n['id'], n['text'], n['revision']) for n in self.store.list_memories()]
        self.projects.save_project('Renamed', [self.sources[0]['id'], self.sources[1]['id']], project_id=second)
        saved = {row['id']: row for row in self.projects.list_projects()}
        self.assertEqual(saved[first]['source_ids'], [])
        self.assertEqual(set(saved[second]['source_ids']), {s['id'] for s in self.sources[:2]})
        self.projects.delete_project(second)
        self.assertEqual(before, [(n['id'], n['text'], n['revision']) for n in self.store.list_memories()])
        self.assertEqual(len([p for p in self.projects.list_projects() if not p['configured']]), 3)

    def test_deleted_sources_and_partial_source_scope_do_not_leak_grouped_memories(self):
        ident = self.projects.save_project('共同專案', [s['id'] for s in self.sources[1:]])
        mixed = self.store.add_derived_memory('Mixed content', parent_memory_ids=[n['id'] for n in self.notes[1:]])
        data = build_constellation(self.store, source_ids=[self.sources[1]['id']])
        self.assertNotIn(mixed['id'], [n['id'] for n in data['nodes']])
        self.assertEqual(data['projects'][0]['source_titles'], ['William'])
        self.store.delete_source(self.sources[2]['id'])
        self.assertEqual(next(p for p in self.projects.list_projects() if p['id'] == ident)['source_titles'], ['William'])
        with self.assertRaises(ValueError):
            self.projects.save_project('Invalid', [self.sources[2]['id']])

    def test_cross_project_shared_memory_has_stable_primary_and_all_memberships(self):
        first = self.projects.save_project('A', [self.sources[0]['id']])
        second = self.projects.save_project('B', [self.sources[1]['id']])
        shared = self.store.add_derived_memory('Shared across projects', parent_memory_ids=[n['id'] for n in self.notes[:2]])
        data = build_constellation(self.store)
        node = next(n for n in data['nodes'] if n['id'] == shared['id'])
        self.assertEqual(node['project_id'], first)
        self.assertEqual(node['project_ids'], [first, second])
        again = next(n for n in build_constellation(self.store, query='Shared')['nodes'] if n['id'] == shared['id'])
        self.assertEqual((node['orbit_radius'], node['orbit_angle']), (again['orbit_radius'], again['orbit_angle']))

    def test_large_library_capacity_and_invalid_settings(self):
        # More than the old 500-node ceiling, without model calls.
        for i in range(501):
            self.store.add_memory(self.sources[0]['id'], f'Entry {i}')
        data = build_constellation(self.store, max_nodes=1000)
        self.assertEqual(len(data['nodes']), 504)
        self.assertFalse(data['truncated'])
        for name, ids, kwargs in [('', [], {}), ('Bad', ['missing'], {}), ('Bad', [], {'color':'red'}),
                                  ('Bad', [], {'project_id':'source:1'})]:
            with self.subTest(name=name, ids=ids, kwargs=kwargs), self.assertRaises(ValueError):
                self.projects.save_project(name, ids, **kwargs)


if __name__ == '__main__':
    unittest.main()
