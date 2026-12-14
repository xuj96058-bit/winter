import json,tempfile,unittest
from pathlib import Path
from winter_agents import evidence_six_report as report
from winter_agents import evidence_six as six, evidence_eval as ev

def fixture():
    cases=[dict(id=k,category="abstain" if a is None else "strategy",question="sample",unit="USD",
            scope=["a","b"],gold=["a"] if a is not None else [],answer=a,tolerance=.01) for k,a in [("x",7),("y",None)]]
    public=dict(tag="validation",inputs={"x":{},"y":{}})
    secret=dict(cases=cases,packet=ev.digest(public))
    receipt=dict(packet=secret["packet"],commitment=ev.digest(secret))
    runs={k:dict(packet=secret["packet"],answers={"x":{"refs":["1"],"value":"8-1"},"y":dict(six.ZERO)}) for k in ev.ARMS}
    return public,secret,receipt,runs

class SixReport(unittest.TestCase):
    def test_null_never_earns_abstention(self):
        p,s,r,runs=fixture()
        runs["winter"]["answers"]["y"]=None
        runs["qwen"]["answers"]["x"]={"refs":["2"],"value":"7"}
        scores,rows=report.grade_all(p,s,r,runs)
        d={x["arm"]:x for x in scores}
        self.assertEqual(d["winter"]["invalid_or_missing"],1)
        self.assertEqual(d["winter"]["correct_abstention"],0)
        self.assertEqual(d["winter"]["answered"],1)
        self.assertEqual(d["qwen"]["strict"],1)
        self.assertEqual(d["qwen"]["correct"],2)
        self.assertEqual(d["qwen"]["losses_against_gpt"],1)
        self.assertEqual(len(rows),2)
        self.assertEqual(d["gpt"]["strict"],2)
        runs["winter"]["answers"].pop("y")
        with self.assertRaises(ValueError):report.grade_all(p,s,r,runs)

    def test_only_exact_resubmission_is_idempotent(self):
        p,s,r,runs=fixture()
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            for suffix,data in [("",p),(".answers",s),(".receipt",r)]:
                (root/("validation"+suffix+".json")).write_text(json.dumps(data),encoding="utf8")
            for _ in range(2):ev.submit(root,root,"validation",runs)
            self.assertEqual(len(ev.history(root)),6)
            runs["winter"]["answers"]["x"]=dict(six.ZERO)
            ev.submit(root,root,"validation",runs)
            self.assertEqual(len(ev.history(root)),12)

    def test_calculator_citations_and_timing(self):
        q=dict(evidence=[dict(ref="1",text="2.45",available_at="2025-01-01T00:00:00Z"),
                         dict(ref="2",text="0.35",available_at="2025-01-01T00:00:00Z")],
               as_of="2025-01-02T00:00:00Z")
        a=dict(value="2.45/0.35",refs=["1"])
        self.assertEqual(six.tool(q,a),dict(value="7",refs=["1","2"]))
        self.assertIsNone(six.tool(q,dict(value="0/0",refs=["1"])))
        self.assertIsNone(six.tool(q,dict(value="xyz",refs=[])))
        self.assertFalse(six._same(None,None))
        q["as_of"]="2024-01-02T00:00:00Z"
        with self.assertRaises(ValueError):six.tool(q,a)

    def test_packet_is_pinned(self):
        with tempfile.TemporaryDirectory() as tmp:
            root=Path(tmp)
            folder=six.spool(root)
            folder.mkdir(parents=True)
            (folder/"protocol.json").write_text("{}",encoding="utf8")
            with self.assertRaises(ValueError):report.protocol(root)
            with self.assertRaises(ValueError):report.local_hashes(root,{"missing":{}})
