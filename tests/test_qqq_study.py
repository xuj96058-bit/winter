"""The published six-month evidence belongs to exactly one historical strategy."""
import gzip
from hashlib import sha256
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from winter_agents import blend_backtest as b, qqq_study as q

def source():
    w=dict(sessions=126,omitted_dates=["2026-06-17"],omitted_count=1695,start="2026-06-03",end="2026-12-02",
           scenarios={"base":{"books":{"blend":{}}},"double":{"books":{"blend":{}}}})
    return dict(windows=[w,dict(sessions=100),dict(sessions=89)],notes=["conditional"],bounds={},checks={})

class QQQStudyTests(unittest.TestCase):
    def test_other_rules_have_no_supplement_and_no_source_read(self):
        with patch.object(Path,"read_bytes",side_effect=AssertionError):
            self.assertIsNone(q.load_for(dict(id="BR-"+"3"*64)))
            with self.assertRaises(ValueError): q.load_for(dict(id="../file"))

    def test_source_is_sealed_and_returns_controls_separately(self):
        obj=dict(spec={},draft_id=q.DRAFT,confirmation_id=q.CONFIRMATION,source=q.SOURCES,research_only=True)
        obj["id"]="BR-"+b._digest(obj)
        payload=b._raw(source());blob=gzip.compress(payload,mtime=0)
        with TemporaryDirectory() as td,patch.object(q,"FILE",Path(td)/"test.gz"),patch.object(q,"FILE_SHA",sha256(blob).hexdigest()),patch.object(q,"RAW_SHA",sha256(payload).hexdigest()),patch.object(q,"SPEC_SHA",b._digest({})),patch.object(q,"RESULT",obj["id"]):
            with self.assertRaises(ValueError): q.load_for(obj)
            q.FILE.write_bytes(blob)
            a=q.load_for(obj)
            self.assertEqual(q.load_for(obj)["id"],a["id"])
            self.assertEqual([w["sessions"] for w in a["windows"]],[126])
            self.assertEqual([w["sessions"] for w in a["control_windows"]],[100,89])
            self.assertFalse(a["trading_authorization"])
            for key,val in (("draft_id","bad"),("confirmation_id","bad"),("source",{}),("research_only",False),("spec",{"x":1}),("extra",1)):
                with self.subTest(key=key),self.assertRaises(ValueError): q.load_for(dict(obj,**{key:val}))
            q.FILE.write_bytes(blob+b"x")
            with self.assertRaises(ValueError): q.load_for(obj)

    def test_installed_published_evidence_has_the_pinned_digest(self):
        self.assertEqual(sha256(q.FILE.read_bytes()).hexdigest(),q.FILE_SHA)
        source=json.loads(gzip.decompress(q.FILE.read_bytes()))
        main=source["windows"][0]
        self.assertEqual(main["omitted_dates"],["2026-06-17"])
        self.assertAlmostEqual(main["scenarios"]["base"]["books"]["blend"]["metrics"]["max_drawdown_pct"],32.25029437)
        self.assertLess(source["bounds"]["blend"]["base"][1],-31.6)


if __name__=="__main__": unittest.main()

