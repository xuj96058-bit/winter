import json
from contextlib import closing
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from winter_agents import sol_news_model as sol
from winter_agents import vibe_local_model as local


class TestSolNewsModel(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(TemporaryDirectory())
        self.key = "offline-dummy-credential"
        self.seen = []
        self.worker = sol.SolNewsModel(self.key, folder, transport=self.response)

    def response(self, endpoint, payload, headers):
        self.assertEqual(endpoint,"https://api.openai.com/v1/responses")
        self.assertEqual(headers["Authorization"],"Bearer "+self.key)
        self.assertNotIn(self.key, json.dumps(payload))
        self.assertNotIn("tools",payload)
        self.assertFalse(payload["store"])
        self.assertEqual(payload["model"],"gpt-6.2-sol")
        self.assertEqual(payload["reasoning"],{"effort":"low"})
        schema = payload["text"]["format"]["schema"]
        self.assertFalse(schema["additionalProperties"])
        choices = {key:spec["enum"][0] for key,spec in schema["properties"].items()}
        self.seen.append(payload)
        return {"id":"resp_offline_"+str(len(self.seen)),"model":"gpt-6.2-sol-2026-11-17","status":"completed",
                "service_tier":"default","output":[{"type":"reasoning"},{"type":"message","role":"assistant",
                "content":[{"type":"output_text","text":json.dumps(choices)}]}],"usage":{"input_tokens":1700,
                "input_tokens_details":{"cached_tokens":200,"cache_write_tokens":1000},"output_tokens":30,
                "output_tokens_details":{"reasoning_tokens":10}}}

    def test_nested_fields_whitelist_usage_and_resume(self):
        fields = {"reason":["margin","evidence"],"size":["1","30","100"]}
        messages = [{"ref":"reason","signal":"test"},{"ref":"size","choices":list(fields["size"])}]
        a = self.worker.choose_fields(messages,"Choose the permitted size and reason.",fields)
        self.assertEqual(a["choices"],{"reason":"margin","size":"1"})
        self.assertEqual(json.loads(self.seen[0]["input"])[1]["allowed_outputs"],fields["size"])
        self.assertEqual(a["provider_receipt"]["response_id"],"resp_offline_1")
        restored = sol.SolNewsModel(self.key,self.worker.directory,transport=self.response)
        b = restored.choose_fields(messages,"Choose the permitted size and reason.",fields)
        self.assertTrue(b["provider_receipt"]["cached_result"])
        restored.set_context("2025-01-14")
        restored.choose_fields(messages,"Choose the permitted size and reason.",fields)
        self.assertEqual(len(self.seen),2)
        s = json.loads((self.worker.directory/"api_usage.json").read_bytes())
        self.assertEqual(s["successful_requests"],2)
        self.assertAlmostEqual(s["estimated_usd"],2*(500*2+200*.1+1000*2.5+30*10)/1e6)
        with closing(sqlite3.connect(self.worker.path)) as db:
            self.assertEqual(db.execute("SELECT COUNT(*) FROM requests").fetchone()[0],2)
        self.assertNotIn(self.key.encode(), self.worker.path.read_bytes())

    def test_issuer_route_delivers_exact_local_evidence_and_instruction(self):
        evidence = [dict(id="s1",title="Actual growth",excerpt="– report",publisher="Issuer")]
        expected = []
        def inspect(messages, prompt, choices):
            expected.append((messages,prompt,list(choices)))
            return {"E1":"verify_increase"}
        _,qwen_messages = local._evidence(evidence,300)
        local._route(qwen_messages,constrain=inspect)
        actual = self.worker.route(evidence)
        sent = self.seen[0]
        self.assertEqual((json.loads(sent["input"]),sent["instructions"],
                          sent["text"]["format"]["schema"]["properties"]["E1"]["enum"]),expected[0])
        self.assertEqual(actual["labels"],[{"evidence_id":"s1","route":"verify_increase"}])

    def test_raw_risk_and_sector_inputs_are_not_rewritten(self):
        msgs = [{"ref":"capacity_pct","account":{"cash":100000}},{"ref":"stop","stops":["1.5"]}]
        self.worker.complete_fields(msgs,"Risk mandate",(),field_choices={"capacity_pct":["100"],"stop":["1.5"]})
        self.assertEqual(json.loads(self.seen[-1]["input"]),msgs)
        picks = self.worker._constrained([{"ref":"desk","reports":[{"source":"quoted"}]}],"Sector mandate",["SPY","HOLD"])
        self.assertEqual(picks,{"desk":"SPY"})

    def test_no_reuse_for_mismatched_identity_or_untrusted_output(self):
        def wrong_identity(*args):
            result=self.response(*args)
            return dict(result,model="gpt-6.2-astra")
        def wrong_choice(*args):
            result=self.response(*args)
            result["output"][1]["content"][0]["text"]='{"desk":"execute_live"}'
            return result
        for transport,error in [(wrong_identity,"response_model_mismatch"),(wrong_choice,"invalid_response_choices")]:
            self.worker.transport=transport
            with self.assertRaisesRegex(sol.NewsProviderError,error):
                self.worker._constrained([{"ref":"desk"}],"choose",("HOLD","CASH"))
        self.assertEqual(self.worker.summary()["failed_requests"],2)
        self.assertEqual(self.worker.summary()["requests_with_usage"],2)
        self.worker.transport=self.response
        self.assertEqual(self.worker._constrained([{"ref":"desk"}],"choose",("HOLD","CASH")),{"desk":"HOLD"})
        self.assertEqual(self.worker.summary()["requests"],3)

    def test_transient_error_retry_and_denied_requests(self):
        transient=sol.chat.ChatError("busy")
        transient.http_status=429
        attempts=[]
        def sometimes(*args):
            attempts.append(None)
            if len(attempts)==1:
                raise transient
            return self.response(*args)
        self.worker.transport=sometimes
        with patch.object(sol,"sleep"):
            self.worker._constrained([{"ref":"desk"}],"Ranking",("HOLD",))
        self.assertEqual(self.worker.summary()["failed_requests"],1)
        self.worker.transport=lambda *args: (_ for _ in ()).throw(transient)
        transient.provider_error_code="insufficient_quota"
        with self.assertRaisesRegex(sol.NewsProviderError,"http_429_insufficient_quota"):
            self.worker._constrained([{"ref":"desk"}],"Compare",("HOLD",))
        self.assertEqual(self.worker.summary()["requests"],3)


if __name__=="__main__":
    unittest.main()
