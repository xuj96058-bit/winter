"""Asset semantics: preserve units, scope and point-in-time catalogue gates."""
from copy import deepcopy
from datetime import datetime, timezone
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / 'src'))
from early_winter.investment_data import eligible_instruments, instrument_price_context, price_observations
from early_winter.sector_exposure import assess_exposure


class MultiAssetTests(unittest.TestCase):
    def catalogue(self):
        base = dict(name='Research instrument', sector='multi_asset', theme='test',
            source_url='https://example.org/instrument', verified_at='2026-11-15T00:00:00Z',
            available_at='2026-11-15T00:00:00Z', exposure_description='Explicit research scope.', currency='USD')
        return [{**base, 'symbol':symbol,'asset_type':asset,'scope':scope,'quote_unit':unit}
            for symbol,asset,scope,unit in [('NVDA','stock','company','USD'),
                ('^GSPC','index','index','points'),('CL=F','future','future','USD/barrel')]]

    def test_types_units_and_execution_meaning_survive(self):
        catalog = self.catalogue()
        rows = {r['symbol']:[{'date':'2026-11-13','close':50,'available_at':'2026-11-13T23:00:00Z'}] for r in catalog}
        packets = instrument_price_context(rows,'2026-11-15T01:00:00Z',catalog)
        obs = price_observations(rows,'2026-11-15T01:00:00Z',catalog)
        self.assertEqual({o['subject']:o['unit'] for o in obs}, {'NVDA':'USD','^GSPC':'points','CL=F':'USD/barrel'})
        self.assertEqual(packets['^GSPC']['instrument']['execution_kind'],'directional_reference')
        self.assertEqual(packets['CL=F']['instrument']['execution_kind'],'continuous_reference')
        self.assertIn('roll effects',packets['CL=F']['price_context']['basis'])

    def test_catalogue_does_not_backdate_or_allow_path_symbols(self):
        self.assertEqual(eligible_instruments('2026-11-14T00:00:00Z',self.catalogue()),[])
        for symbol in ('../NVDA','NVDA?x=1','^GSPC/../../','CL=F&secret=x'):
            bad = self.catalogue(); bad[0]['symbol']=symbol
            with self.assertRaises(ValueError):
                eligible_instruments('2026-11-15T01:00:00Z',bad)

    def test_distinct_real_acquisitions_do_not_reuse_a_source_identity(self):
        catalog=self.catalogue(); catalog[0]['quote_snapshot_identity']=2
        rows={'NVDA':[{'date':'2026-11-13','close':50,'captured_at':'2026-11-15T00:01:00Z'}]}
        first=instrument_price_context(rows,'2026-11-15T01:00:00Z',catalog)['NVDA']['id']
        self.assertEqual(first,instrument_price_context(rows,'2026-11-15T01:00:00Z',catalog)['NVDA']['id'])
        rows['NVDA'][0]['captured_at']='2026-11-15T00:02:00Z'
        self.assertNotEqual(first,instrument_price_context(rows,'2026-11-15T01:00:00Z',catalog)['NVDA']['id'])

    def test_fresh_capture_does_not_refresh_an_old_index_measurement(self):
        rows={'^GSPC':[{'date':'2026-10-01','close':5000,'available_at':'2026-11-15T00:01:00Z'}]}
        observation=price_observations(rows,'2026-11-15T01:00:00Z',self.catalogue())[0]
        self.assertEqual(observation['as_of'],'2026-10-01T00:00:00+00:00')
        self.assertEqual(observation['available_at'],'2026-11-15T00:01:00+00:00')

    def test_issuer_evidence_does_not_require_two_other_companies(self):
        source = dict(id='E1', url='https://finance.yahoo.com/quote/NVDA/analysis/', text='NVDA next-year earnings estimates from the provider.',kind='estimates',
            provenance_status='market_data',entities=['NVDA'],scope='company',sectors=['information_technology'])
        item = dict(sector='information_technology',scope='company',theme='semiconductors',proxy='NVDA',
            breadth={'evidence_ids':['E1'],'coverage':[]})
        receipt=assess_exposure(item,{'E1':source},{'E1':'yahoo'})
        self.assertTrue(receipt['established'])
        wrong=deepcopy(source);wrong['entities']=['AVGO']
        self.assertFalse(assess_exposure(item,{'E1':wrong},{'E1':'yahoo'})['established'])
        feed=deepcopy(source);feed['entities_basis']='queried_symbol_not_verified_article_mentions'
        self.assertFalse(assess_exposure(item,{'E1':feed},{'E1':'yahoo'})['established'])


if __name__=='__main__': unittest.main()
