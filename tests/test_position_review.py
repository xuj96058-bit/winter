"""Independent invariants for the two frozen engineering studies."""
from __future__ import annotations
import copy
import json
import math
import tempfile
from pathlib import Path
from unittest import TestCase
from unittest.mock import patch
from winter_agents.phase11 import portfolio, clearing_history, clearing_actions, experiments as ex
from winter_agents.alpha_lab import protocol
from winter_agents.position_review import design, records, replay, rules, run, study


def market(n=20,vol=.15,beta=1.):
    stocks={f"S{i:02}":dict(vol=vol,beta=beta) for i in range(n)}
    sectors={s:"A" if i%2 else "B" for i,s in enumerate(stocks)}
    return dict(stocks=stocks,day="2022-01-03",regime="up_calm"),sectors


class Reservation(TestCase):
    def setUp(self):
        self.state,self.groups=market()
        self.names=list(self.state["stocks"])[:10]
        self.plan={s:.1 for s in self.names}

    def test_single_vol_constraint(self):
        result=rules.tighten(self.state,self.groups,self.plan,False)
        self.assertEqual(len(result),10)
        for w in result.values():self.assertAlmostEqual(w*.15,.0096)
        self.assertAlmostEqual(sum(result.values()),.64)

    def test_absolute_beta_sums_both_signs(self):
        for i,s in enumerate(self.names):
            self.state["stocks"][s].update(beta=2. if i%2 else -2.,vol=.05)
        result=rules.tighten(self.state,self.groups,self.plan,False)
        self.assertAlmostEqual(sum(result.values()),.4)

    def test_single_name_and_small_instructions(self):
        for s in self.names:self.state["stocks"][s]["vol"]=.02
        plan={"S00":.2,"S01":.013}
        w=rules.tighten(self.state,self.groups,plan,False)
        self.assertAlmostEqual(w["S00"],.16)
        self.assertEqual(w["S01"],.013)
        self.assertEqual(plan["S00"],.2)

    def test_reject_unknown_invalid_and_excess(self):
        for p in ({"MISSING":.01},{"S00":float("nan")},{"S00":-.01},{"S00":2.},
                  {s:.01 for s in self.state["stocks"]}):
            with self.assertRaises(ValueError):rules.tighten(self.state,self.groups,p,False)

    def test_infeasible_group_keeps_cash(self):
        w={s:.1 for s in self.names[::2]}
        self.assertFalse(rules.tighten(self.state,self.groups,w,True))

    def test_inner_beta_infeasible(self):
        for s in self.names:self.state["stocks"][s]["beta"]=3.
        self.assertEqual(rules.tighten(self.state,self.groups,self.plan,True),{})

    def test_maximal_scale_hits_sector_wall(self):
        w=rules.tighten(self.state,self.groups,{"S00":.04,"S01":.01},True)
        self.assertAlmostEqual(sum(w.values()),.01/.46,places=8)
        report=portfolio.audit(self.state,w,self.groups)
        self.assertTrue(report["neutral"])
        self.assertAlmostEqual(report["sector_gap"],.04,places=8)

    def test_beta_interpolation_preserves_sectors_and_caps(self):
        for s,r in self.state["stocks"].items():r["beta"]=1.6 if int(s[1:])%4<2 else .4
        w=rules.tighten(self.state,self.groups,self.plan,True)
        self.assertTrue(w)
        self.assertTrue(all(w[s]<=self.plan[s]+1e-10 for s in w))
        report=portfolio.audit(self.state,w,self.groups)
        self.assertLessEqual(abs(report["beta_gap"]),.080000001)
        self.assertLessEqual(report["sector_gap"],.040000001)
        self.assertEqual(w,rules.tighten(self.state,self.groups,dict(reversed(list(self.plan.items()))),True))

    def test_only_recheck_at_reset_or_real_breach(self):
        a={"targets":None,"gross_cap":1.}
        v={"weights":{"S00":.07},"cash":90.,"nav":100.}
        self.assertIsNone(rules.target(a,v,self.state,self.groups,False))
        self.assertEqual(rules.target(a,v,self.state,self.groups,True),{})
        a["targets"]={}
        self.assertEqual(rules.target(a,v,self.state,self.groups,False),{})

    def test_overdraw_and_gross_denied(self):
        v={"weights":{},"cash":.1,"nav":100.}
        for cap,cash in ((1.,.1),(.25,100.)):
            v["cash"]=cash
            with self.assertRaises(ArithmeticError):
                rules.target({"targets":self.plan,"gross_cap":cap},v,self.state,self.groups,False)

    def test_cash_and_missing_do_not_create_success(self):
        d=self.state["day"]
        def audit(w,valid):
            return rules.attribute({"daily":[dict(day=d,weights=w,valid=valid)]},{d:self.state},{d:self.groups},False)
        self.assertIsNone(audit({},True)["risk_share"])
        self.assertIsNone(audit(self.plan,False)["risk_share"])
        self.assertEqual(audit({"NO":.1},True)["causes"],{"risk_unknown":1})
        self.assertEqual(audit({"NO":.1},True)["risk_share"],0.)

    def test_intersecting_failures(self):
        issues,high=rules.deviations(self.state,self.plan,self.groups,False)
        self.assertEqual(set(issues),{"single_vol","total_vol"})
        self.assertAlmostEqual(high,.003)

    def test_no_extra_arm(self):
        for arm in ("Y/fixed","X/adjusted","A/fixed","X/neutral"):
            with self.assertRaises(ValueError):replay.guarded(arm,"base",())

    def test_no_account_performance_for_cash(self):
        days=["2022-01-03","2022-01-04","2022-01-05","2022-01-06"]
        states={d:{**self.state,"day":d,"regime":"unknown"} for d in days}
        sectors={d:self.groups for d in days}
        data=days,states,sectors,{"X":{d:self.plan for d in days}},{d:{} for d in days},{}
        book,notes=replay.guarded("X/regime","base",data)
        self.assertTrue(notes["no_exposure"])
        self.assertIsNone(notes["net"])
        self.assertFalse(book["orders"])
        self.assertIsNone(study.check_actual(book,notes,states,sectors,"X/regime")["risk_share"])


class Clock(TestCase):
    def setUp(self):
        self.days=["2017-08-24","2017-08-25","2017-08-28","2017-08-29","2017-08-30","2017-08-31",
                   "2017-09-01","2017-09-05","2017-09-06"]
        self.sym="WFM~201708"
        self.prev={k:clearing_history.calendar([self.sym],self.days,conditional=k=="conditional")
                   for k in ("strict","conditional")}
        row=self.prev["strict"]["2017-08-29"][0]
        self.evidence=dict(id=row["id"],old_hash=protocol.digest(row),legal_effective=self.days[2],
            symbol=self.sym,known_on=self.days[2],effective=self.days[2],published_et="06:02:19",
            accession="0001193125-17-269093",cash=42.,references=["index","receipt",row["source"]])

    def test_announcement_is_not_cash(self):
        original=copy.deepcopy(self.prev)
        new,test=replay.rights(self.prev,self.days,self.evidence)
        self.assertEqual(self.prev,original)
        self.assertEqual(new,test)
        strict=new["strict"][self.days[2]][0]
        self.assertTrue(clearing_actions.known_at_open(strict,self.days[2]))
        self.assertIsNone(strict["available_on"])
        self.assertEqual(strict["last_trade"],"2017-08-25")
        self.assertEqual(new["conditional"][self.days[2]][0]["available_on"],"2017-09-05")

    def test_no_future_receipt_or_repricing(self):
        for key,val in (("old_hash","a"),("published_et","09:30:00"),("effective","2017-08-25"),
                        ("cash",42.5),("symbol","WFM"),("accession","")):
            with self.assertRaises(ValueError):replay.rights(self.prev,self.days,{**self.evidence,key:val})

    def test_duplicate_record_denied(self):
        self.prev["conditional"][self.days[3]]*=2
        with self.assertRaises(ValueError):replay.rights(self.prev,self.days,self.evidence)

    def test_preserve_other_events(self):
        for cal in self.prev.values():
            cal[self.days[2]]=[dict(id="other")]
            cal[self.days[3]].append(dict(id="different"))
        changed,fixtures=replay.rights(self.prev,self.days,self.evidence)
        for k,v in changed.items():
            self.assertEqual(v[self.days[2]][0],{"id":"other"})
            self.assertEqual(v[self.days[3]],[{"id":"different"}])
            self.assertEqual(len(fixtures[k][self.days[2]]),1)

    def test_probe_uses_last_real_quote_and_no_synthetic_fill(self):
        q=dict(open=41.9,close=41.95,unit_factor=1.,sigma=.02,spread_bps=8.,dollar_adv=2e7,history_day=self.days[0])
        prices={d:({self.sym:q} if i<2 else {}) for i,d in enumerate(self.days)}
        _,subset=replay.rights(self.prev,self.days,self.evidence)
        first,second=ex.event_probes(prices,subset,self.days)
        self.assertTrue(first["purchased"])
        self.assertFalse(first["verified"])
        self.assertEqual(first["issues"],{"payment_date_unknown":1})
        self.assertTrue(second["verified"])
        self.assertFalse(second["included_in_performance"])
        self.assertEqual(second["purchase_date"],self.days[1])


class Integrity(TestCase):
    def setUp(self):
        root=tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.enterContext(patch.object(design,"folder",return_value=Path(root.name).resolve()))
        self.doc=dict(kind=design.RISK,id="al-"+"9"*32,registration={},state="completed",
            protocol_hash=protocol.digest({}),version=design.VERSIONS[design.RISK],plan_hash=design.PLANS[design.RISK],
            **design.LIMITS)
        self.book={"summary":{"execution_authorized":False}}
        self.arm="X/regime"
        self.case="strict"

    def store(self):
        note=records.write(self.doc["id"],self.case,self.arm,self.doc["protocol_hash"],self.book)
        self.doc["attachments"]={self.case:{self.arm:note}}
        return records.path(self.doc["id"],self.case,self.arm)

    def test_backread_then_refuse_duplicate_and_corruption(self):
        p=self.store()
        self.assertEqual(records.read(self.doc,self.case,self.arm),self.book)
        with self.assertRaises(ValueError):self.store()
        body=p.read_bytes()
        p.write_bytes(body[:-1]+bytes([body[-1]^1]))
        with self.assertRaises(ValueError):records.read(self.doc,self.case,self.arm)

    def test_mismatched_scope_or_order_access_refused(self):
        self.store()
        for k,v in (("execution_authorized",True),("paper_orders",True),("allow_witness",True),("fit_authorized",True),
                    ("state","running"),("kind","other"),("plan_hash","a"),("registration",{"changed":True})):
            with self.assertRaises(ValueError):records.read({**self.doc,k:v},self.case,self.arm)

    def test_reject_cross_directory(self):
        for row in (("../other",self.case,self.arm),(self.doc["id"],"..",self.arm),(self.doc["id"],self.case,"../test")):
            with self.assertRaises(ValueError):records.path(*row)

    def test_sealed_plans_not_default_access(self):
        for k in design.BOTH:
            with self.assertRaises(ValueError):design.spec(k)
            with self.assertRaises(ValueError):run.submit(k,"primary","fake")
            (design.folder()/(k+".json")).write_text(json.dumps({"kind":k}),encoding="utf-8")
            with self.assertRaises(ValueError):design.spec(k)
        with self.assertRaises(ValueError):run.submit("unknown","legacy","fake")

    def test_no_execution_or_selection(self):
        for field in ("allow_witness","cloud","paper_orders","fit_authorized","promotion_allowed",
                      "independent_release","execution_authorized","change_parent"):
            self.assertIs(design.LIMITS[field],False)
        self.assertEqual(len(design.ARMS),3)
        self.assertEqual(len(set(design.PLANS.values())),2)
        self.assertEqual(set(design.TRIALS.values()),{61,171})
        with self.assertRaises(ValueError):design.verify(self.doc)


if __name__=="__main__":
    import unittest
    unittest.main()
