import json,unittest
from winter_agents import blend_intraday_data as d

class IntradaySourceTests(unittest.TestCase):
    def setUp(self):
        self.raw=(d.SNAPSHOT/"XLK.json").read_bytes()
        self.calendar=d.verified_calendar()
    def test_all_5minute_times_and_no_extra_quotes(self):
        b,m=d.load_verified()
        self.assertEqual(set(b),set(d.SYMBOLS));self.assertEqual(m['sha256'],d.MANIFEST_SHA256)
        self.assertEqual(sum(len(x) for series in b.values() for x in series.values()),17160)
        self.assertTrue(all(r['excluded_outside_window']==1 for r in m['files'].values()))
        for s,v in b.items():
            self.assertEqual(list(v),list(self.calendar))
            self.assertTrue(all(len(rows)==78 and rows['09:35']['volume'] and rows['15:55']['volume'] for rows in v.values()))
    def test_gap_in_minutes_and_zero_execution_volume_rejected(self):
        item=json.loads(self.raw)
        q=item['chart']['result'][0]
        q['indicators']['quote'][0]['volume'][1]=0
        with self.assertRaisesRegex(ValueError,'volume'): d.decode(json.dumps(item).encode(),'XLK',self.calendar)
        item=json.loads(self.raw);q=item['chart']['result'][0]
        q['timestamp'].pop(30)
        for vv in q['indicators']['quote'][0].values(): vv.pop(30)
        with self.assertRaisesRegex(ValueError,'grid'): d.decode(json.dumps(item).encode(),'XLK',self.calendar)
    def test_out_of_window_quote_is_never_used(self):
        copy=json.loads(self.raw);q=copy['chart']['result'][0]
        for k in ('open','low','high','close'):q['indicators']['quote'][0][k][-1]=1e10
        self.assertEqual(d.decode(self.raw,'XLK',self.calendar),d.decode(json.dumps(copy).encode(),'XLK',self.calendar))
