"""Analyst UI integration with synthetic disclosures and network disabled."""
from pathlib import Path
import sys
import copy
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT/'ui_tests'), str(ROOT/'tests')]
import test_cross_research_ui as base_ui
from test_research_valuation import inputs, ASOF
from early_winter.research_store import ResearchStore


class AnalystResearchUITests(unittest.TestCase):
    setUp = base_ui.CrossResearchUITests.setUp
    app = base_ui.CrossResearchUITests.app
    text = staticmethod(base_ui.CrossResearchUITests.text)
    def seed_analyst(self):
        spec, sources = inputs()
        with ResearchStore(self.path) as store:
            for source in sources:
                store.add_source({**source, 'title': source['id'], 'sector': 'ai_infrastructure',
                                  'entities': ['XYZ'], 'drivers': ['demand', 'margin']})
        return {'title': 'Synthetic company valuation', 'sector': 'ai_infrastructure',
                'mode': 'historical_replay', 'as_of': ASOF, 'deadline': '2025-06-30',
                'source_ids': ['annual', 'price'], 'hypothesis': 'Demand converts into delivered revenue.',
                'counterargument': 'Competitive supply reduces margin.', 'invalidation': 'Revenue below 1100.',
                'metrics': [{'target': 'XYZ', 'metric': 'revenue', 'period': 'FY2025', 'unit': 'USD',
                             'operator': 'gte', 'value': 1100}],
                'analyst_profile': 'william_ape_v2', 'analyst_method_ids': [f'wk{i:02d}' for i in range(1, 12)],
                'company_model': {'spec': spec}, 'method_evidence': {}, 'research_brief': {'scope': 'Synthetic test'}}

    def test_all_method_catalog_is_visible(self):
        app = self.app()
        app.segmented_control(key='cr_view').set_value('分析師方法').run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.expander), 11)
        self.assertIn('原方法記憶 K575', self.text(app))

    def test_company_preview_save_and_revise_preserves_evidence(self):
        seed = self.seed_analyst()
        app = self.app(seed)
        app.button(key='cr_draft_new_ai_infrastructure_calculate').click().run()
        self.assertFalse(app.exception)
        self.assertFalse(app.error)
        self.assertTrue(any(m.label == '情境每股價值（美元）' for m in app.metric))
        self.assertTrue(any('待補證' in item.label for item in app.expander))
        app.button(key='cr_draft_new_ai_infrastructure_save').click().run()
        self.assertFalse(app.exception)
        self.assertFalse(app.error)
        with ResearchStore(self.path) as store:
            first = store.list_cases()[0]
        self.assertEqual(len(first['analyst_methods']['result']['results']), 11)
        original = copy.deepcopy(first['company_model']['spec'])
        app.segmented_control(key='cr_view').set_value('版本與覆盤').run()
        self.assertFalse(app.exception)
        app.segmented_control(key='cr_saved_action').set_value('追加版本').run()
        self.assertFalse(app.exception)
        key = 'cr_draft_' + first['id'] + '_ai_infrastructure_v1'
        app.number_input(key=key + '_wacc').set_value(.11)
        app.text_input(key=key + '_wacc_reason').set_value('Higher required return sensitivity.')
        app.button(key=key + '_save').click().run()
        self.assertFalse(app.exception)
        self.assertFalse(app.error)
        with ResearchStore(self.path) as store:
            latest = store.get_case(first['id'])
            previous = store.get_case(first['id'], 1)
        self.assertEqual(latest['version'], 2)
        self.assertEqual(previous['company_model']['spec'], original)
        self.assertEqual(latest['company_model']['spec']['valuation']['wacc']['value'], .11)
        self.assertEqual(latest['research_brief'], first['research_brief'])
        self.assertEqual(latest['analyst_method_ids'], first['analyst_method_ids'])

