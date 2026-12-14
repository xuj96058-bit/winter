"""Exercise the manager, delegated role, source boundaries and final delivery together."""
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from early_winter import analyst_finance as finance
from early_winter.analyst_roster import ANALYST_PROFILES
from early_winter.investment_agent import (InvestmentResearchTools,run_investment_research,
                                           load_public_result,ConclusionFieldError)
from early_winter.workbench.task_model import _definitions

STAMP = "2025-07-01T00:00:00+00:00"


class Provider:
    def call(self,tool,args):
        return dict(status="ok",data=dict(symbol=args["symbol"],quoteType="EQUITY",currency="USD",
                    trailingPE=20,forwardPE=17,priceToBook=3),captured_at=STAMP)


def memory(*a,**kwargs):
    return {"status":"ok","memories":[],"receipts":[]}


def calc(eid="E1"):
    return dict(kind="multiples",spec_json=json.dumps({"symbol":"ABC","profile":eid}))


def call(name,args):
    return {"calls":[dict(name=name,arguments=args,call_id="c-"+name)]}


def assignment(role="damodaran",q="請計算市盈率"):
    return dict(analyst_id=role,scope="company",subject="ABC",question=q,evidence_ids=["E1"])


def final():
    return dict(summary="ABC P/E was 20 [E1].",scope="ABC only",horizon="as of today",
                evidence_ids=["E1"],recommendations=[],no_opportunity_reason="Multiples comparison only.",
                applied_skills=[],memory_application=dict(memory_ids=[],finding=""))


class Analyst:
    supports_analyst_tools=True
    def __init__(self,eid="E1"):
        self.eid=eid
        self.requests=[]
        self.remaining=9

    def request_budget(self,**request):
        return {"affordable":True,"requests_left":self.remaining}

    def __call__(self,*,messages,tools,tool_choice):
        self.requests.append((messages.copy(),tools))
        if tools:
            return call(finance.TOOL,calc(self.eid))
        return {"text":json.dumps(dict(signal="neutral",confidence=60,reasoning="P/E is 20 [E1].",
                                      evidence_ids=["E1"]))}


class Team(unittest.TestCase):
    def setUp(self):
        self.tmp=Path(self.enterContext(TemporaryDirectory()))
        self.agent=Analyst()
        self.r=InvestmentResearchTools(yahoo=Provider(),knowledge_db=None,model=self.agent,as_of=STAMP,
                                       records_dir=self.tmp,memory_search=memory)
        self.r.execute("query_yahoo",{"tool":"get_company_info","arguments_json":'{"symbol":"ABC"}'})

    def test_thirteen_roles_can_call_and_return_to_their_manager(self):
        for role in ANALYST_PROFILES:
            with self.subTest(role=role):
                self.r.finance_records.clear()
                self.r.review_tool_budget=2
                result=self.r.execute("consult_analyst",assignment(role))
                self.assertEqual(result["status"],"reviewed",result)
                row=self.r.finance_records[result["calculation_ids"][0]]
                self.assertEqual(row["actor"],role)
                self.assertEqual(row["values"]["multiples"]["trailingPE"],20)
                self.assertEqual([t["name"] for t in self.agent.requests[-2][1]],["calculate_finance"])
                self.assertFalse(self.agent.requests[-1][1])
                self.assertTrue(any(m.get("type")=="function_call_output" for m in self.agent.requests[-1][0]))
                self.assertTrue(self.r.execute("consult_analyst",assignment(role))["cached"])
        self.assertEqual(len(self.agent.requests),2*len(ANALYST_PROFILES))

    def test_review_cannot_reach_another_real_evidence_id_or_recursively_dispatch(self):
        self.r.execute("query_yahoo",{"tool":"get_company_info","arguments_json":'{"symbol":"DEF"}'})
        self.agent.eid="E2"
        result=self.r.execute("consult_analyst",assignment())
        self.assertEqual(result["reason"],"calculation_unavailable")
        self.assertFalse(self.r.finance_records)
        self.assertFalse(any("DEF" in str(m) for m,_ in self.agent.requests))

    def test_deny_missing_quota_and_missing_financial_data(self):
        self.agent.remaining=3
        result=self.r.execute("consult_analyst",assignment())
        self.assertEqual(result["reason"],"insufficient_review_budget")
        result=self.r.execute("consult_analyst",assignment(q="請計算DCF"))
        self.assertEqual(result["reason"],"calculation_unavailable")
        self.assertEqual(self.agent.requests,[])

    def test_no_progress_on_repeated_computation_or_spec_preview(self):
        args=calc()
        before=self.r.progress_fingerprint()
        self.assertEqual(self.r.execute(finance.TOOL,dict(args,spec_json="{}"))["status"],"schema")
        self.assertEqual(self.r.progress_fingerprint(),before)
        self.r.execute(finance.TOOL,args)
        after=self.r.progress_fingerprint()
        self.assertNotEqual(before,after)
        self.assertTrue(self.r.execute(finance.TOOL,args)["cached"])
        self.assertEqual(self.r.progress_fingerprint(),after)
        self.r.evidence["E1"]["data"]["trailingPE"]=99
        self.assertEqual(self.r.execute(finance.TOOL,args)["status"],"tool_error")

    def test_provider_limit_with_reassessment_and_saved_news(self):
        self.r.execute("consult_analyst",assignment())
        self.r.execute("query_yahoo",{"tool":"get_company_info","arguments_json":'{"symbol":"DEF"}'})
        self.r.daily_source_reader=True
        self.r.daily_source_versions={"E1":{}}
        tools,names=_definitions(self.r.definitions(include_conclusion=True))
        self.assertLessEqual(len(tools),24)
        self.assertTrue({"consult_analyst","reassess_analyst","calculate_finance","submit_conclusion"}<=names)

    def test_unavailable_or_wrong_metric_never_substitutes(self):
        self.assertEqual(finance.requirements("請計算 ETF 組合的99% VaR"),["portfolio"])
        self.assertEqual(finance.requirements("請計算WACC及DCF"),["dcf","wacc"])
        self.assertEqual(finance.requirements("Calculate correlation and stress test"),["portfolio"])
        self.assertEqual(finance.requirements("計算 ES"),["portfolio"])
        self.assertFalse(finance.satisfies("portfolio","計算VaR",dict(kind="portfolio",values={"risk":None})))
        self.assertFalse(finance.satisfies("multiples","請計算 P/E",
                         dict(kind="multiples",values={"multiples":{"priceToBook":2}})))
        self.r.question="請計算DCF"
        self.r.execute("prepare_conclusion",dict(memory_query="firm",skill_ids=[]))
        with self.assertRaisesRegex(ConclusionFieldError,"missing_verified_finance_result"):
            self.r.execute("submit_conclusion",final())

    def test_no_nonfinite_duplicate_or_unknown_fields_in_scenarios(self):
        for text in ('{"weights_pct":[NaN],"daily_multiples":[1],"returns_pct":[1]}',
                     '{"weights_pct":[1],"weights_pct":[2],"daily_multiples":[1],"returns_pct":[1]}',
                     '{"weights_pct":[1],"daily_multiples":[2],"returns_pct":[1],"price":10}'):
            self.assertEqual(self.r.execute(finance.TOOL,dict(kind="etf",spec_json=text))["status"],"tool_error")
        self.assertFalse(self.r.finance_records)

    def test_active_manager_shared_context_and_read_only_saved_output(self):
        steps=iter([("query_yahoo",dict(tool="get_company_info",arguments_json='{"symbol":"ABC"}')),
                    (finance.TOOL,calc()),("consult_analyst",assignment()),
                    ("prepare_conclusion",dict(memory_query="company",skill_ids=[])),("submit_conclusion",final())])
        def model(*,messages,tools,tool_choice):
            if not tools or len(tools)==1 and tools[0]["name"]==finance.TOOL:
                return self.agent(messages=messages,tools=tools,tool_choice=tool_choice)
            name,args=next(steps)
            return call(name,args)
        model.supports_analyst_tools=True
        path=self.tmp/"manager"
        result=run_investment_research("Calculate ABC P/E",model=model,yahoo=Provider(),
                     knowledge_db=None,records_dir=path,as_of=STAMP,memory_search=memory)
        saved=json.loads((path/"result.json").read_text(encoding="utf8"))
        self.assertEqual(result["status"],"completed",saved.get("events"))
        self.assertEqual(saved["tool_calls"],6)
        self.assertEqual(saved["analyst_finance_calls"][0]["kind"],"multiples")
        self.assertEqual([r["actor"] for r in result["finance_records"]],["A1","damodaran"])
        self.assertIn("A1 calculations",str(self.agent.requests[0]))
        self.assertEqual(load_public_result(path/"result.json"),result)
        entries=saved["finance_records"]
        self.assertFalse(finance.public_rows(entries,[]))
        entries[0]["values"]["multiples"]["trailingPE"]=777
        self.assertEqual(len(finance.public_rows(entries,result["sources"])),1)
