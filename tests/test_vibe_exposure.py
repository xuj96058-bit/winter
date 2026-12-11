from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase
from winter_agents import vibe_exposure as x


class ExposureCases(TestCase):
    def setUp(self):
        self.tmp=self.enterContext(TemporaryDirectory())
        self.db=Path(self.tmp)/"e.sqlite"
        self.header="etf,symbol,weight_pct,as_of,published_at,source\n"
        self.positions="kind,symbol,weight_pct\nequity,AAPL,10\nfund,QQQ,40\nfund,XLK,40\ncash,USD,10"

    def test_no_lookahead_chain_and_residual(self):
        text=self.header+"QQQ,AAPL,30,2025-01-01,2025-01-03,Issuer\nQQQ,XLK,10,2025-01-01,2025-01-03,Issuer\nXLK,AAPL,50,2025-01-01,2025-01-04,Issuer"
        x.import_csv(text,self.db)
        r=x.analyze(self.positions,"2025-01-02",db=self.db)
        self.assertEqual((r["unclassified_pct"],r["status"]),(80,"uncertain"))
        later=x.analyze(self.positions,"2025-01-04",db=self.db,save=True)
        self.assertEqual(later["rows"][0]["total_pct"],42.)
        self.assertEqual(later["unclassified_pct"],48.)
        self.assertEqual(later["status"],"exceeded")
        self.assertEqual(later["rows"][0]["by_fund"],{"XLK":20.,"QQQ":12.})
        self.assertEqual(x.analyze(self.positions,"2025-01-04",db=self.db,save=True)["id"],later["id"])
        self.assertEqual(len(x.history("EXP",self.db)),1)

    def test_revisions_and_errors(self):
        body="QQQ,AAPL,30,2025-01-01,2025-01-02,Issuer"
        x.import_csv(self.header+body,self.db)
        x.import_csv(self.header+body.replace("30","40").replace("01-02","01-04"),self.db)
        self.assertEqual(x.analyze(self.positions,"2025-01-03",db=self.db)["rows"][0]["total_pct"],22)
        self.assertEqual(x.analyze(self.positions,"2025-01-04",db=self.db)["rows"][0]["total_pct"],26)
        for text in (body+"\n"+body,body.replace("30","101"),body.replace("01-02","2020-01-02"),body.replace("AAPL","QQQ")):
            with self.assertRaises(ValueError):x.import_csv(self.header+text,self.db)
        with self.assertRaises(ValueError):x.analyze(self.positions.replace("fund,QQQ","equity,QQQ"),"2025-01-04",db=self.db)

    def test_actual_qqq_disclosure(self):
        disclosure=x.capture_qqq(db=self.db)
        self.assertEqual(len(disclosure["weights"]),101)
        self.assertEqual(disclosure["id"],x.capture_qqq(db=self.db)["id"])
        if disclosure["source_sha256"]=="e4f8faeb0a56b56984adf4ef40d9114825c65bf5edebe187c75e5845bd925a55":
            self.assertAlmostEqual(float(disclosure["weights"]["AAPL"]),8.590756)
