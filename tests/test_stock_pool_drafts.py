"""Offline tests of Invesco membership and per-version consent under a stock roster."""
from pathlib import Path
import json
import tempfile
import unittest
from unittest.mock import patch
from winter_agents import qqq_holdings as h, factor_idea_drafts as d, custom_pool_data as c

class StockDraftTests(unittest.TestCase):
    def setUp(self):
        root=Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.object(h,"ROOT",root/"roster"))
        self.enterContext(patch.object(d,"_db",return_value=root/"drafts"))
        rows=[dict(issuerName=f"Company {i}",ticker="A"+chr(65+i//26)+chr(65+i%26),
                   securityTypeName="Common Stock",units=1,currency="USD") for i in range(101)]
        rows[0]["securityTypeName"]="American Depository Receipt"
        rows.extend([dict(securityTypeName="Index Future"),dict(securityTypeName="Currency")])
        self.holdings=dict(cusip="QQQ",totalNumberOfHoldings=len(rows),holdings=rows,effectiveBusinessDate="2026-11-30")
        self.roster=h._install(json.dumps(self.holdings).encode())
        self.market=dict(id="b"*64, start="2026-10-19", end="2026-11-13",sessions=20,
                warmup_sessions=48, missing_count=1,zero_volume_bars=0,symbols=self.roster['symbols'],
                blocked_entries={"09:30":[],"09:35":[["AAA","2026-11-02"]],"10:00":[]},
                files={s:dict(type="EQUITY") for s in self.roster["symbols"]})
        self.enterContext(patch.object(c,"prepare",return_value=self.market))
        self.enterContext(patch.object(c,"load_verified",return_value=({}, {}, self.market)))

    def test_issuer_refresh_keeps_saved_drafts_and_version_checks(self):
        self.assertEqual((len(self.roster["symbols"]),self.roster["excluded"]),(101,2))
        draft=d.propose("從 QQQ 成分股中每天選 15 隻，10:00 入場",pool_kind="qqq_holdings")
        self.assertEqual(draft["state"],"draft",draft["questions"])
        self.assertEqual((draft["spec"]["top_k"],draft["spec"]["entry"]),(15,"open_plus_30m"))
        self.assertIsNone(d.confirmation(draft["id"]))
        self.holdings["holdings"][1]["ticker"]="ZZZ"
        self.holdings["effectiveBusinessDate"]="2026-12-01"
        new=h._install(json.dumps(self.holdings).encode())
        self.assertNotEqual(new['sha256'],self.roster['sha256'])
        d._check_current(draft)
        p=h.ROOT/(self.roster['sha256']+".json")
        p.write_bytes(p.read_bytes()+b" ")
        with self.assertRaises(ValueError): d.confirm(draft["id"],acknowledged=True)

    def test_gaps_and_unavailable_lookbacks_must_not_be_overridden(self):
        for phrase in ("09:35 入場","每週調倉","60 日動能","選 102 隻","盤中突破才買","選 3 隻 ETF"):
            with self.subTest(phrase=phrase):
                draft=d.propose("日內交易，"+phrase,pool_kind="qqq_holdings")
                self.assertEqual(draft["state"],"needs_clarification")
                with self.assertRaises(ValueError): d.confirm(draft["id"],acknowledged=True)

    def test_duplicate_or_unreviewed_security_fails_refresh(self):
        rows=self.holdings["holdings"]
        rows[0]["ticker"]=rows[1]["ticker"]
        with self.assertRaises(ValueError):h._install(json.dumps(self.holdings).encode())
        rows[0]["securityTypeName"]="Unknown"
        with self.assertRaises(ValueError):h._install(json.dumps(self.holdings).encode())
        self.assertEqual(h.load_current(),self.roster)
