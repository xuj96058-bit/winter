import json
import unittest
from tempfile import TemporaryDirectory

from early_winter import analyst_checks as checks, analyst_finance as finance
from early_winter.investment_agent import InvestmentResearchTools,ConclusionFieldError
from early_winter.workbench.task_model import _definitions


def row(kind,**values):
    return dict(kind=kind,values=values,calculation_id="C1")


class QualityTests(unittest.TestCase):
    def setUp(self):
        self.ms=row("multiples",symbol="MSFT",currency="USD",multiples={"trailingPE":22.96,"forwardPE":18.18,"priceToBook":6.94})
        self.other=row("multiples",symbol="AAPL",currency="USD",multiples={"trailingPE":11})
        self.discounts=[row("dcf",symbol="MSFT",currency="USD",wacc=r,per_share=p,assumptions={"terminal_growth":.02})
                        for r,p in ((.08,33.435),(.12,18.339))]

    def test_company_and_units(self):
        q="請計算 MSFT、AAPL 的 P/E"
        self.assertTrue(checks.evaluate(q,[self.ms],"MSFT P/E 22.96")["errors"])
        for bad in ("MSFT P/E 11x，AAPL P/E 22.96x","MSFT P/E 22.96 美元","MSFT 市盈率高達 90 倍",
                    "MSFT P/E 22.96，EPS 3640 美元","MSFT P/E 22.96，WACC 365%","MSFT P/E 22.96，EV/EBITDA 8x"):
            self.assertTrue(checks.evaluate(q,[self.ms,self.other],bad)["errors"],bad)
        self.assertTrue(checks.evaluate("請計算 MSFT P/E",[self.ms],"AAPL P/E 22.96x")["errors"])
        ok=checks.evaluate(q,[self.ms,self.other],"MSFT P/E 23 倍，預期市盈率 (Forward PE) 18.18 倍。AAPL P/E 11x")
        self.assertEqual((ok["checked"],ok["errors"]),(3,[]))
        raw="歷史市盈率（trailingPE）22.96 倍、預期市盈率（forwardPE）18.18 倍、市賬率（priceToBook）6.94 倍"
        self.assertEqual(checks.evaluate("計算 MSFT 市盈率",[self.ms],raw)["checked"],3)

    def test_cannot_cross_two_scenarios_or_change_currency(self):
        q="試算 MSFT DCF，WACC 8% 和 WACC 12%"
        for bad in ("WACC 12%，DCF 每股 33.435 美元","WACC 8%，DCF 每股 33.435 港元",
                    "WACC 8%，DCF 每股 33.435 億美元","WACC 8%，DCF 估值每股 999 美元"):
            self.assertTrue(checks.evaluate(q,self.discounts,bad)["errors"],bad)
        self.assertTrue(checks.evaluate(q,self.discounts[:1],"WACC 8%")["errors"])
        self.assertFalse(checks.evaluate(q,self.discounts,"WACC 8%，DCF 每股 USD 33.435；WACC 12%，DCF 每股 18.34 美元")["errors"])

    def test_numeric_inputs_must_survive_tool_selection(self):
        for q in ("計算 WACC，稅率 22%","指定 WACC 9%","無風險利率 4%，ERP 5%",
                  "前5年FCFF每年增長1%","前2年FCFF每年增長1%"):
            with self.assertRaises(ValueError,msg=q):
                checks.input_check("dcf",{"assumptions":{"wacc":.08,"tax":.21,"growth":[.05,.03]}},q)
        with self.assertRaises(ValueError):
            checks.validate_result("dcf",{"wacc":.08},"指定 WACC 9%")
        spec=dict(weights_pct=[20],daily_multiples=[2],returns_pct=[10])
        q="ETF，基金權重20%，每日2倍，指數+10%"
        checks.input_check("etf",spec,q)
        for k in spec:
            with self.assertRaises(ValueError,msg=k):
                checks.input_check("etf",{**spec,k:[7]},q)
        with self.assertRaises(ValueError):
            checks.input_check("etf",{**spec,"weights_pct":[8]},json.dumps(spec))

    def test_no_false_accuracy_in_tail_risk(self):
        v=row("portfolio",risk={"historical_95":{"var_pct":2.91,"es_pct":3.14}},
              positions=[{"evidence_id":"E1","weight_pct":100}],symbols={"E1":"MSFT"},limitations=[],
              correlations=[],window={"returns":65})
        self.assertFalse(checks.evaluate("請計算 MSFT 95% VaR",[v],"95% VaR 2.91%，並非最大可能損失")["errors"])
        for level in (80,90,97.5,99):
            self.assertFalse(finance.satisfies("portfolio",f"計算 {level}% VaR",v))
        for bad in ("VaR 2.91% 是最大可能損失","VaR 29.1%","VaR 2.91 倍","ES 2.91%"):
            self.assertTrue(checks.evaluate("計算95% VaR",[v],bad)["errors"],bad)

    def test_reconciliation_and_eps_year(self):
        data=[dict(period=f"{2026+i}-06-30",eps=n,balance_error=0,cash_error=0,assets=1e6,funding_gap=0)
              for i,n in enumerate((10,12))]
        r=row("statements",years=data,currency="USD",symbol="MSFT")
        self.assertFalse(checks.evaluate("預測盈利",[r],"2026 EPS 10，2027 EPS 12")["errors"])
        self.assertTrue(checks.evaluate("預測盈利",[r],"2026 EPS 12")["errors"])
        for k in ("cash_error","balance_error"):
            with self.assertRaises(ValueError):
                checks.validate_result("statements",dict(years=[dict(data[0],**{k:200})]))
        with self.assertRaises(ValueError):
            checks.validate_result("reverse_dcf",dict(implied_growth=.05,relative_error=.02))
        with self.assertRaises(ValueError):
            checks.validate_result("sotp",dict(enterprise_value=200,net_debt=100,equity_value=300))

    def test_real_role_tool_routing_and_request_size(self):
        rows=[{"tool":"get_company_info","arguments":{"symbol":s}} for s in ("A","B","C")]
        for s in ("A","B","C"):
            rows.extend(dict(tool="get_financials",arguments=dict(symbol=s,statement=kind,freq="annual")) for kind in ("balance","income","cashflow"))
        allowed=finance.eligible(rows,"請試算")
        self.assertTrue(set(finance.MODELS)<=set(allowed))
        _definitions([finance.definition(finance.KINDS,detailed=True)])
        for q,k in [("計算 Reverse DCF，WACC 9%","reverse_dcf"),("預測未來三年盈利，三表聯動","statements"),
                   ("請進行可比公司估值","peers"),("計算分部估值 SOTP","sotp")]:
            self.assertEqual(finance.requirements(q),[k])
        self.assertFalse(finance.satisfies("reverse_dcf","reverse DCF",row("reverse_dcf",implied_growth=None)))

    def test_a1_cannot_publish_a_wrong_figure(self):
        self.assertEqual(checks.missing_reviewers("請安排 Damodaran 和 Burry 計算市盈率",
            [{"analyst":"damodaran","status":"reviewed"},{"analyst":"burry","status":"skipped"}]),["burry"])
        self.assertEqual(checks.missing_reviewers("用 Damodaran 方法計算市盈率",[]),[])
        abstention=dict(analyst="damodaran",status="abstained",reason="analyst_abstained",signal=None,
                        confidence=None,evidence_ids=["E1"],reasoning="No peers supplied [E1].")
        self.assertEqual(checks.missing_reviewers("請安排 Damodaran 計算市盈率",[abstention]),[])
        abstention["reasoning"]="No peer evidence."
        self.assertEqual(checks.missing_reviewers("請安排 Damodaran 計算市盈率",[abstention]),["damodaran"])
        self.assertIn("peer_evidence_needed",checks.evaluate("計算 P/E",[self.ms],"遠超科技業歷史平均")["warnings"])
        from test_analyst_finance import Provider,memory,STAMP,calc,final
        r=InvestmentResearchTools(yahoo=Provider(),knowledge_db=None,records_dir=self.enterContext(TemporaryDirectory()),
                                  memory_search=memory,as_of=STAMP)
        r.question="計算 ABC P/E"
        r.execute("query_yahoo",dict(tool="get_company_info",arguments_json='{"symbol":"ABC"}'))
        r.execute(finance.TOOL,calc())
        r.execute("prepare_conclusion",dict(memory_query="firm",skill_ids=[]))
        with self.assertRaisesRegex(ConclusionFieldError,"finance_claim_mismatch"):
            r.execute("submit_conclusion",dict(final(),summary="ABC P/E 987x [E1]."))
        self.assertEqual(r.execute("submit_conclusion",final())["status"],"completed")
        self.assertEqual(r.quality_checks["A1"]["checked"],1)

    def test_free_text_without_submission_cannot_drain_the_shared_budget(self):
        from test_analyst_finance import Provider,memory,STAMP
        from early_winter.investment_agent import run_investment_research
        turns=[]
        def model(*,messages,tools,tool_choice):
            turns.append(tool_choice)
            return {"text":"Free prose without a submitted result","calls":[]}
        result=run_investment_research("Check ABC",model=model,yahoo=Provider(),knowledge_db=None,
                records_dir=self.enterContext(TemporaryDirectory()),as_of=STAMP,memory_search=memory)
        self.assertEqual(turns,["auto","required"])
        self.assertEqual(result["status"],"incomplete")
