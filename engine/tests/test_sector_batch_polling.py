"""An unchanged intake batch must not look new because context hid some rows."""
from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT=Path(__file__).resolve().parents[1]
sys.path[:0]=[str(ROOT/'src'),str(ROOT/'tests')]
from test_sector_opportunities import source
from early_winter.sector_opportunities import OpportunityStore
from early_winter.sector_service import dispatch_investment_inbox


class IntakeBatchPollingTests(unittest.TestCase):
    def test_processed_and_legacy_batches_skip_unchanged_but_accept_new_sources(self):
        for explicit in (True,False):
            with self.subTest(explicit_processed_ids=explicit),tempfile.TemporaryDirectory() as directory:
                folder=Path(directory)
                archive=folder/'archive'
                archive.mkdir()
                stamp=(datetime.now(timezone.utc)-timedelta(seconds=10)).isoformat()
                rows=[source(s,published_at=stamp,available_at=stamp) for s in ('S1','S2')]
                path=archive/'batch.json'
                path.write_text(json.dumps({'sources':rows}),encoding='utf-8')
                with OpportunityStore(folder/'ledger.sqlite3') as store:
                    completed={'status':'completed','research_profile':'investment_v2','as_of':stamp,
                        'initial_source_ids':['S1','S2'],'model_visible_source_ids':['S1'],
                        'sector_reviews':[{} for _ in range(11)]}
                    if explicit:
                        completed['processed_source_ids']=['S1','S2']
                    store._reserve('batch',stamp,{'profile':'investment_v2'})
                    store._finish('batch',completed,[],{}, {})
                    options=dict(news_db=folder/'missing.db',knowledge_db='fixture.db',store=store,
                        model=lambda **kwargs:self.fail('Unchanged batch must not call model'),
                        as_of=datetime.now(timezone.utc).isoformat(),pricing={},research_archive=archive)
                    with patch('early_winter.sector_knowledge.build_method_context',side_effect=AssertionError('No new model preparation')):
                        result=dispatch_investment_inbox(**options)
                    self.assertEqual(result['status'],'no_new_evidence')
                    self.assertEqual(result['model_calls'],0)
                    rows.append(source('S3',published_at=stamp,available_at=stamp))
                    path.write_text(json.dumps({'sources':rows}),encoding='utf-8')
                    with patch('early_winter.sector_knowledge.build_method_context',return_value={}), \
                         patch('early_winter.sector_advice.run_investment_cycle',return_value={'status':'dispatched'}) as cycle:
                        self.assertEqual(dispatch_investment_inbox(**options)['status'],'dispatched')
                        cycle.assert_called_once()
                        self.assertIn('S3',{r['id'] for r in cycle.call_args.args[0]})


if __name__=='__main__':
    unittest.main()
