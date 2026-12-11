import copy
from pathlib import Path
import sys
import unittest
sys.path.insert(0, str(Path(__file__).resolve().parents[1]/'src'))
from early_winter.research_peers import compare_peers

ASOF = '2026-01-05T12:00:00Z'

def fixture():
    sources, rows = [], []
    for ticker, multiple in [('A', 30), ('B', 20)]:
        text = f'Price USD 100 per share. PE {multiple}. EV/Sales 5. EV/EBIT 15.'
        sources.append({'id': ticker, 'url': 'https://example.org/'+ticker, 'text': text,
                        'published_at': '2026-01-03T12:00:00Z'})
        facts = {}
        for name, value, unit, quote in [('close_price', 100, 'USD/share', 'Price USD 100 per share.'),
            ('trailing_pe', multiple, 'multiple', f'PE {multiple}.'), ('ev_sales', 5, 'multiple', 'EV/Sales 5.'),
            ('ev_ebit', 15, 'multiple', 'EV/EBIT 15.')]:
            facts[name] = {'value': value, 'unit': unit, 'period': '2026-01-02 close' if name == 'close_price' else 'TTM ending 2025-12',
                           'source_ids': [ticker], 'evidence_quote': quote}
        rows.append({'ticker': ticker, 'observed_at': '2026-01-02T21:00:00Z', 'metrics': facts,
                     'ttm_period_end_month': '2025-12',
                     'accounting_basis': 'vendor TTM', 'peer_rationale': 'Comparable business with different mix.'})
    return {'target': 'A', 'classification': 'vendor_reported', 'rows': rows}, sources

class PeerComparisonTests(unittest.TestCase):
    def test_recomputes_relative_premium_without_claiming_fair_value(self):
        spec, sources = fixture()
        result = compare_peers(spec, sources, ASOF)
        self.assertEqual(result['relative_premiums'][0]['relative_premium'], .5)
        self.assertEqual(result['classification'], 'vendor_reported')
        self.assertNotIn('target_price', result)

    def test_rejects_future_sources_and_mismatched_price_times(self):
        spec, sources = fixture()
        sources[0]['published_at'] = '2026-01-06T12:00:00Z'
        with self.assertRaises(ValueError): compare_peers(spec, sources, ASOF)
        spec, sources = fixture()
        spec['rows'][1]['observed_at'] = '2026-01-01T21:00:00Z'
        with self.assertRaises(ValueError): compare_peers(spec, sources, ASOF)

    def test_rejects_unsupported_numbers_and_assumed_vendor_facts(self):
        for change in ({'value': 99}, {'assumption': True}, {'evidence_quote': 'Unknown'}, {'period': 'TTM ending 2025-01'}, {'company': 'OTHER'}):
            spec, sources = fixture()
            spec['rows'][0]['metrics']['trailing_pe'].update(change)
            with self.assertRaises(ValueError): compare_peers(spec, sources, ASOF)
