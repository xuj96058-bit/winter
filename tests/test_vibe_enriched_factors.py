import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
import pandas as pd
from winter_agents import vibe_enriched_factors as ext
from winter_agents import vibe_factors as zoo


class ExtendedInputs(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.meta={x['id']:x for x in zoo.catalog()}
        cls.raw,_=ext.bundled('cn')
        cls.cn=ext.parse(cls.raw)

    def test_csv_dates_and_headers(self):
        for sample in (
            "date,symbol,available_on,source,close\n2025-02-01,A,2025-03-01,x,8",
            "date,symbol,available_on,source,close,close\n2025-02-01,A,2025-01-01,x,8,9",
            "date,symbol,available_on,source,close\n2025-02-01,A,2025-01-01,x,inf",
        ):
            with self.assertRaises(ValueError): ext.parse(sample.encode())

    def test_benchmark_uses_reported_index_and_no_future(self):
        data=self.cn[self.cn.symbol.isin(['600036','600519','000858'])]
        day='2025-12-22'; target=ext.compute(data,self.meta['gtja191_075'],[day]).iloc[0]
        history=data[data.date<=day].pivot(index='date',columns='symbol',values=['open','close','benchmark_close'])
        down=history.benchmark_close.diff()<0
        expected=((history.close>history.open)&down).tail(50).sum()/down.tail(50).sum()
        for s in target.index:self.assertAlmostEqual(target[s],expected[s])
        changed=data.copy();changed.loc[changed.date>day,'close']=123456.
        pd.testing.assert_series_equal(target,ext.compute(changed,self.meta['gtja191_075'],[day]).iloc[0])

    def test_financials_have_dated_scope(self):
        us=ext.parse(ext.bundled('us')[0])
        f=ext.compute(us,self.meta['fund_roe'],['2026-02-27','2026-03-02'])
        self.assertTrue(f.iloc[0].isna().all());self.assertGreater(f.iloc[1].nunique(),1)

    def test_historical_overflow_preserves_subsequent_finite_scores(self):
        example = ext.observed_example('gtja191_017')
        self.assertEqual(example['panel'], 'cn')
        row = ext.compute(self.cn, self.meta['gtja191_017'], [example['date']]).iloc[0]
        self.assertGreaterEqual(row.nunique(), 2)

    def test_cn_turnover_and_shares_give_observed_vwap(self):
        day = "2025-12-31"
        bars = self.cn[self.cn.date == day].set_index("symbol")
        vwap = bars.amount / bars.volume
        spread = (vwap - bars.close).rank(pct=True)
        level = (vwap + bars.close).rank(pct=True)
        result = ext.compute(self.cn, self.meta["gtja191_120"], [day]).iloc[0]
        for symbol in bars.index:
            self.assertAlmostEqual(result[symbol], spread[symbol] / level[symbol])

    def test_multi_factor_study_reloads_its_own_source(self):
        data=self.cn[self.cn.symbol.isin(['600036','600519','000858','601398'])]
        report=ext.study(data,[('gtja191_075','high',1.),('qlib158_roc20','low',1.)],'2025-12-22','2025-12-30',2,10)
        self.assertTrue(report['days']); self.assertTrue(all(len(r['symbols'])==2 and r['signal']<r['date'] for r in report['days']))
        with tempfile.TemporaryDirectory() as tmp,patch.object(ext.a1,'PRIVATE',Path(tmp)):
            key=ext.save_result(self.raw,report)
            self.assertEqual(ext.save_result(self.raw,report),key)
            record=ext.history()[key]
            self.assertEqual(ext.input_for(record['dataset_sha256']),self.raw)

