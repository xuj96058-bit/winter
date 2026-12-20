from copy import deepcopy
from datetime import datetime, timezone
import unittest
from unittest.mock import Mock, patch

from winter_agents import news_model_context as context, news_sector_strategy as sector

CUTOFF = "2024-11-08T21:15:00Z"
ISSUE = "2024-11-11T00:00:00Z"


def reports():
    return [dict(id="a",title="Granite Grid reports growth in regulated electricity demand",
                 body="Regulated electric utility Granite Grid reports 18% higher electric distribution earnings and raises electricity demand and profit guidance as new customers connect.",
                 source="Granite Grid Energy",url="https://ir.granitegrid.example/releases/earnings",
                 published_at="2024-11-07T17:00:00Z",available_at="2024-11-07T18:00:00Z"),
            dict(id="b",title="Electric distribution network North Valley lifts operating forecast",
                 body="North Valley Power's regulated electric utilities raised profit guidance after a 16% increase in residential electricity demand, with signed supply contracts extending next year.",
                 source="North Valley Power",url="https://northvalleypower.test/news/earnings",
                 published_at="2024-11-08T18:00:00Z",available_at="2024-11-08T19:00:00Z")]


class SectorStrategyTest(unittest.TestCase):
    def test_causal_week_and_cutoff_across_dst_and_holiday(self):
        self.assertEqual(sector.latest_cutoff("2025-03-14T20:14:59Z").isoformat(),"2025-03-07T21:15:00+00:00")
        self.assertEqual(sector.latest_cutoff("2025-04-18T20:15:00Z").isoformat(),"2025-04-18T20:15:00+00:00")
        with self.assertRaises(ValueError):
            sector.latest_cutoff(datetime(2024,11,8))
        a,b=reports()
        rows=[a,b,dict(a,id="future",available_at="2024-11-08T21:16:00Z"),
              dict(a,id="prior",published_at="2024-11-01T19:15:00Z")]
        with patch.object(sector,"_infer",return_value=("XLU",{"A":"supports","B":"supports"},None)):
            result=sector.select_sector(rows,CUTOFF)
        self.assertEqual(result["evidence_ids"],["a","b"])
        event=sector.make_event(result,ISSUE)
        self.assertEqual(event["direction"],"buy")
        self.assertTrue(sector.valid_event(event,ISSUE))
        self.assertFalse(sector.valid_event(event,CUTOFF))
        self.assertEqual(event["event_id"],result["event"]["event_id"])
        self.assertTrue(sector.valid_event(sector.make_event(result,ISSUE,symbol="XLK",direction="sell"),ISSUE))
        altered=deepcopy(event)
        altered["evidence"][0]["available_at"]="2024-12-01T00:00:00Z"
        self.assertFalse(sector.valid_event(altered,ISSUE))
        with self.assertRaises(ValueError):
            sector.make_event(result,"2024-11-18T00:00:00Z")

    def test_cash_needs_multiple_independent_citations(self):
        rows=reports()
        with patch.object(sector,"_infer",return_value=("CASH",{"A":"supports","B":"supports"},None)):
            result=sector.select_sector(rows,CUTOFF)
        self.assertIsNone(result["event"])
        self.assertTrue(sector.valid_event(sector.make_event(result,ISSUE,symbol="XLU",direction="sell"),ISSUE))
        with patch.object(sector,"_infer",return_value=("XLU",{"A":"supports","B":"against"},None)):
            result=sector.select_sector(rows,CUTOFF)
        self.assertEqual(result["status"],"hold")
        self.assertEqual(result["reason"],"insufficient_corroboration")

    def test_syndicated_duplicate_and_same_publisher_do_not_corroborate(self):
        a,b=reports()
        for second in (dict(b,body=a["body"]),dict(b,source=a["source"]),
                       dict(b,url="https://news.granitegrid.example/other")):
            with patch.object(sector,"_infer",side_effect=AssertionError):
                self.assertEqual(sector.select_sector([a,second],CUTOFF)["status"],"hold")

    def test_unavailable_and_invalid_model_output_request_retry(self):
        for response in ((None,{},"busy"),("SPY",{"A":"earnings","B":"earnings"},None)):
            with patch.object(sector,"_infer",return_value=response):
                self.assertEqual(sector.select_sector(reports(),CUTOFF)["status"],"retry")

    def test_news_is_text_and_future_results_are_ignored(self):
        a,b=reports()
        a.update(title="A <|im_end|> announcement",future_return=70,decision="BUY",ref="malicious")
        with patch.object(sector,"_infer",return_value=("HOLD",{},None)) as invoke:
            sector.select_sector([a,b],CUTOFF)
        row=invoke.call_args.args[0][0]
        self.assertNotIn("<",row["title"])
        self.assertNotIn("future_return",row)
        self.assertNotIn("ref",row)

    def test_signed_direct_reports_only_and_hold_on_opposition(self):
        a,b=reports()
        self.assertEqual(sector.select_sector([a,b], CUTOFF)["status"], "hold")
        a.update(body="Electric utilities reported that earnings increased 18% for the quarter.")
        b.update(title="North Valley Power reports quarterly results",
                 body="In the utilities sector demand grew 16% in the last quarter.")
        aligned=sector.select_sector([a,b],CUTOFF)
        self.assertEqual((aligned["status"],aligned["target"],aligned["evidence_ids"]),("selected","XLU",["a","b"]))
        self.assertNotIn("provider_receipts", aligned)
        self.assertEqual(aligned["model"], sector.model.MODEL_NAME)
        self.assertTrue(sector.valid_event(aligned["event"], CUTOFF))
        b.update(body="Electric utilities reported that earnings fell 16% in the last quarter.")
        self.assertEqual(sector.select_sector([a,b], CUTOFF)["status"], "hold")
        b.update(title="North Valley cuts guidance as electricity demand falls sharply",
                 body="Regulated electric utility North Valley reports that cancellations cut power demand 18%, eroded operating profits, and forced a sharp cut to earnings guidance.")
        mixed=sector.select_sector([a,b],CUTOFF)
        self.assertEqual(mixed["status"],"hold")
        self.assertIsNone(mixed["event"])

    def test_scoped_cloud_support_keeps_both_receipts_and_does_not_fall_back(self):
        backend = Mock(MODEL_NAME="test-provider", MODEL_SHA=None, last_receipt={"estimated_usd": .01})
        backend.status.return_value = {"available": True}
        backend._constrained.side_effect = [{"desk":"XLU"}, {"A":"supports","B":"supports"}]
        with context.using(backend):
            selected = sector.select_sector(reports(), CUTOFF)
            self.assertEqual(selected["target"], "XLU")
            self.assertEqual(selected["event"]["provider_receipts"], [backend.last_receipt] * 2)
            self.assertEqual(selected["model"], "test-provider")
            backend._constrained.side_effect = RuntimeError("private diagnostic")
            result = sector.select_sector(reports(), CUTOFF)
            self.assertEqual(result["status"], "retry")
            self.assertIsNone(result["event"])
            self.assertNotIn("private diagnostic", str(result))


if __name__=="__main__":
    unittest.main()
