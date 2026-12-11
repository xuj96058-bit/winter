from copy import deepcopy
import json
from pathlib import Path
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parents[1]
sys.path[:0] = [str(ROOT), str(ROOT / "src")]
from early_winter.sector_service import SectorModel, ArchiveEvidenceSearch, _tabular_rows
from early_winter.sector_pricing import normalise_prices, price_context
from early_winter.workbench.research_api import Budget, BudgetExceeded


class SectorServiceTests(unittest.TestCase):
    def test_provider_tables_reconstruct_every_field_value_and_missing_field(self):
        rows=[{'metric':'forward_pe','subject':'NVDA','unit':'multiple','value':30+i,
            'as_of':'2022-03-01T00:00:00Z','available_at':'2022-03-02T00:00:00Z','source_id':'F-actual'} for i in range(20)]
        rows.insert(5,{'metric':'event','subject':'NVDA','value':None})
        before=deepcopy(rows);packed=_tabular_rows(rows)
        self.assertEqual(packed['encoding'],'columns_and_rows')
        restored=[None]*len(rows)
        for group in packed['groups']:
            for index,values in zip(group['row_indices'],group['rows']):
                restored[index]=dict(zip(group['columns'],values))
        self.assertEqual(restored,rows)
        self.assertEqual(before,rows)
        self.assertNotIn('unit',restored[5])

    def test_proven_budget_deferral_is_cached_per_scope_but_next_scope_can_submit(self):
        seen=[]
        def transport(*args):
            seen.append(1)
            return {'status':'completed','id':'fixture','usage':{'input_tokens':10,'output_tokens':2},
                'output':[{'type':'function_call','name':'submit_sector_research','arguments':'{"ok":true}'}]}
        with tempfile.TemporaryDirectory() as folder:
            folder=Path(folder);records=folder/'calls'
            first=SectorModel('fake-test-credential',Budget(folder/'day1.json',max_usd=.000001),records,transport=transport)
            args={'stage':'discover','payload':{},'schema':{'type':'object','properties':{'ok':{'type':'boolean'}},'required':['ok'],'additionalProperties':False}}
            for _ in range(2):
                with self.assertRaises(BudgetExceeded) as caught:
                    first(**args)
                self.assertFalse(caught.exception.request_submitted)
                self.assertEqual(caught.exception.budget_scope,str(first.budget.path))
            self.assertEqual(seen,[])
            self.assertEqual(first.budget.summary()['requests'],0)
            later=SectorModel('fake-test-credential',Budget(folder/'day2.json',max_usd=1),records,transport=transport)
            self.assertEqual(later(**args),{'ok':True})
            self.assertEqual(later(**args),{'ok':True})
            self.assertEqual(len(seen),1)
            receipts=[json.loads(p.read_text(encoding='utf-8')) for p in records.glob('*.json')]
            self.assertEqual({r['status'] for r in receipts},{'not_submitted','completed'})

    def test_paid_call_is_forced_budgeted_and_durably_cached(self):
        seen = []
        def transport(url, payload, headers):
            seen.append(deepcopy(payload))
            self.assertEqual(payload["tool_choice"]["name"], "submit_sector_research")
            return {"status": "completed", "id": "response-test", "usage": {"input_tokens": 100, "output_tokens": 10},
                    "output": [{"type": "function_call", "name": "submit_sector_research", "arguments": '{"ok":true}'}]}
        with tempfile.TemporaryDirectory() as folder:
            budget = Budget(Path(folder) / "budget.json", max_usd=1)
            model = SectorModel("fake-test-credential", budget, Path(folder) / "calls", transport=transport)
            args = dict(stage="discover", payload={"news": []}, schema={"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"], "additionalProperties": False})
            self.assertEqual(model(**args), {"ok": True})
            self.assertEqual(model(**args), {"ok": True})
            self.assertEqual(len(seen), 1)
            self.assertEqual(budget.summary()["requests"], 1)
            self.assertNotIn("fake-test-credential", str(seen))

    def test_unknown_request_is_not_retried(self):
        seen = []
        def failed(*args):
            seen.append(1)
            raise TimeoutError("private diagnostic")
        with tempfile.TemporaryDirectory() as folder:
            budget = Budget(Path(folder) / "budget.json", max_usd=1)
            model = SectorModel("fake-test-credential", budget, Path(folder) / "calls", transport=failed)
            args = dict(stage="discover", payload={}, schema={"type": "object", "properties": {}, "required": [], "additionalProperties": False})
            for _ in range(2):
                with self.assertRaises(RuntimeError):
                    model(**args)
            self.assertEqual(len(seen), 1)
            self.assertEqual(budget.summary()["unknown_requests"], 1)

    def test_archive_never_returns_later_evidence(self):
        news = [{"id": str(i), "sector": "energy", "title": "oil demand", "text": "supply oil",
                 "published_at": f"2022-0{i}-01T00:00:00Z", "available_at": f"2022-0{i}-02T00:00:00Z"} for i in (1, 3)]
        found = ArchiveEvidenceSearch(news)("oil", "2022-02-01T00:00:00Z", "energy")
        self.assertEqual([r["id"] for r in found], ["1"])

    def test_price_context_does_not_expose_later_values_or_hashes(self):
        series = normalise_prices({"XLE": [{"date": "2022-01-03", "close": 50}, {"date": "2022-03-01", "close": 999}]})
        first = price_context(series, "2022-01-04T00:00:00Z")
        changed = deepcopy(series)
        changed["XLE"][1]["close"] = 100000
        self.assertEqual(first, price_context(changed, "2022-01-04T00:00:00Z"))
        self.assertEqual(first["energy"]["price_context"]["close"], 50)
        self.assertFalse(price_context(series, "2022-01-03T19:00:00Z"))


if __name__ == "__main__":
    unittest.main()
