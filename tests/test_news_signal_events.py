import unittest
from unittest.mock import patch

from winter_agents import news_signal_events as events, vibe_local_model, vibe_news


def costco(title="Costco October 2026 monthly sales", excerpt=None, observed="2026-11-05T04:00:00Z"):
    body = excerpt or ("Retail October 2026: four weeks ended November 1. Net sales 24.50 billion USD "
                       "versus 21.75 billion USD; growth 12.6%. First nine weeks sales growth 12.8%.")
    return vibe_news._record("research_archive", "cost", title, body,
                             "https://investor.costco.com/news/news-details/2026/"
                             "Costco-Wholesale-Corporation-Reports-October-Sales-Results/default.aspx",
                             "investor.costco.com", "2026-11-04", "2026-11-04T23:59:59Z",
                             observed, observed, vibe_news._digest(body))


def nvidia(body="Revenue of $115.8 billion, up 103% from a year ago Data Center revenue of $107.6 billion, "
                "up 110% from a year ago"):
    return vibe_news._record(
        "public_feed", "nvidia", "NVIDIA Announces Financial Results for Third Quarter Fiscal 2027", body,
        "https://nvidianews.nvidia.com/news/nvidia-announces-financial-results-for-third-quarter-fiscal-2027",
        "NVIDIA Newsroom", "2026-11-17", "2026-11-17T21:20:00Z", "2026-11-17T22:00:00Z",
        "2026-11-17T22:00:00Z", vibe_news._digest(body))


class VerifiedNewsEvents(unittest.TestCase):
    def test_factual_monthly_trigger_and_source_fields(self):
        r = costco()
        e = events._extract(r)
        self.assertEqual((e["direction"], e["symbol"], e["period"], e["observed_pct"]),
                         ("buy", "COST", "2026-10", 12.6))
        self.assertEqual((e["evidence_id"], e["source_sha256"]), (r["id"], r["source_sha256"]))
        self.assertEqual(events._extract(dict(r, url=r["url"] + "?source=mail"))["event_id"], e["event_id"])
        self.assertEqual(events._extract(costco(observed="2026-11-10T00:00:00Z"))["reason"], "stale_when_observed")
        prefix = "Retail October 2026. Net sales 19.0 billion USD versus 22.0 billion USD; growth "
        self.assertEqual(events._extract(costco(excerpt=prefix + "-13.6%."))["direction"], "sell")
        self.assertEqual(events._extract(costco(excerpt=prefix + "13.6%."))["direction"], "hold")

    def test_sales_ignore_negation_other_metrics_and_spoofed_hosts(self):
        r = costco()
        replacements = [
            dict(excerpt="Not yet reported. " + r["excerpt"]),
            dict(excerpt=r["excerpt"].replace("Net sales", "Comparable sales")),
            dict(excerpt=r["excerpt"].replace("Retail October", "Retail September")),
            dict(title=r["title"].replace("2026", "2025")),
            dict(url=r["url"].replace("investor.costco.com", "investor.costco.com.example.org")),
        ]
        for change in replacements:
            with self.subTest(change=change):
                self.assertEqual(events._extract(dict(r, **change))["direction"], "hold")

    def test_quarterly_facts_require_issuer_period_and_consolidated_yoy(self):
        r = nvidia()
        e = events._extract(r)
        self.assertEqual((e["symbol"], e["period"], e["observed_pct"], e["direction"]), ("NVDA", "FY2027-Q3", 103, "buy"))
        self.assertEqual(e["current_revenue_usd_billion"], 115.8)
        self.assertEqual(events._extract(nvidia("Revenue of $21 billion, down 15% from a year ago"))["direction"], "sell")
        samples = ["Data Center revenue of $25 billion, up 30% from a year ago",
                   "Revenue of $115.8 billion, up 15% from the previous quarter",
                   "Apple reported quarterly revenue of $25 billion, up 30% from a year ago",
                   "Revenue of $115.8 billion, up 15% from a year ago according to its outlook",
                   "Full-year results. Revenue of $25 billion, up 30% from a year ago"]
        for body in samples:
            with self.subTest(body=body):
                self.assertEqual(events._extract(nvidia(body))["direction"], "hold")
        self.assertEqual(events._extract(dict(r, reference="other"))["direction"], "hold")
        self.assertEqual(events._extract(dict(r, available_at="2026-12-02T10:00:00Z"))["reason"], "stale_when_observed")

    def test_apple_quarter_and_year_must_match(self):
        body = ("Apple today announced financial results for its fiscal 2026 fourth quarter ended September 26. "
                "The Company posted quarterly revenue of $114 billion, up 12 percent from the year-ago quarter.")
        r = vibe_news._record("public_feed", "apple", "Apple reports fourth quarter results", body,
                              "https://www.apple.com/newsroom/2026/11/apple-reports-fourth-quarter-results/",
                              "Apple Newsroom", "2026-11-02", "2026-11-02T21:30:00Z", "2026-11-02T22:00:00Z",
                              "2026-11-02T22:00:00Z", vibe_news._digest(body))
        self.assertEqual(events._extract(r)["direction"], "buy")
        self.assertEqual(events._extract(dict(r, excerpt=body.replace("fourth", "second")))["direction"], "hold")

    def test_observation_order_first_seen_and_revisions(self):
        first = costco()
        changed = costco(excerpt="Retail October 2026. Net sales 21.75 billion USD versus 21.75 billion USD; growth 0%.",
                         observed="2026-11-06T04:00:00Z")
        repeated = dict(first, available_at="2026-11-07T04:00:00Z")
        with patch.object(vibe_news, "_sources", return_value=([repeated, changed, first], [], {})):
            got = events.collect_events("2026-11-05", "2026-11-06")
            self.assertEqual([e["direction"] for e in got], ["buy", "hold"])
            self.assertEqual(got[0]["event_id"], got[1]["event_id"])
            self.assertNotEqual(got[0]["evidence_id"], got[1]["evidence_id"])
            self.assertEqual(events.collect_events("2026-11-07", "2026-11-07"), [])
            self.assertEqual(events.collect_events("2026-11-04", "2026-11-04"), [])
            with self.assertRaises(ValueError):
                events.collect_events("2026-11-06", "2026-11-05")

    def test_local_model_output_is_audited_and_cannot_change_direction(self):
        r = costco()
        with patch.object(vibe_news, "_sources", return_value=([r], [], {})):
            with patch.object(vibe_local_model, "annotate") as model:
                model.return_value = dict(status="completed", model="test",
                                          labels=[dict(evidence_id=r["id"], topic="other")])
                e = events.collect_events("2026-11-05", "2026-11-05", use_model=True)[0]
                self.assertEqual((e["topic"], e["topic_origin"], e["direction"]), ("other", "offline_qwen_replay", "buy"))
                model.return_value = dict(status="unavailable", reason="weights_missing", labels=[])
                e = events.collect_events("2026-11-05", "2026-11-05", use_model=True)[0]
                self.assertEqual((e["model_status"], e["model_reason"], e["direction"]), ("unavailable", "weights_missing", "buy"))

    def test_exact_observation_bound_and_missing_coverage(self):
        r = costco()
        coverage = {}
        with patch.object(vibe_news, "_sources", return_value=([r], ["weekly_source_cache"], {"invalid": 2})):
            with patch.object(vibe_local_model, "annotate") as model:
                before = events.collect_events("2026-11-05", "2026-11-05", coverage=coverage, use_model=True,
                                               observed_until="2026-11-05T03:59:59Z")
                self.assertEqual(before, [])
                model.assert_not_called()
                self.assertEqual(coverage, dict(missing_stores=["weekly_source_cache"], rejected={"invalid": 2}, observations=0))
                exact = events.collect_events("2026-11-05", "2026-11-05", observed_from=r["available_at"],
                                              observed_until=r["available_at"], coverage=coverage)
                self.assertEqual(coverage["observations"], 1)
                self.assertEqual(exact[0]["direction"], "buy")
        missing = ["public_feed", "weekly_source_cache", "research_archive: unreadable"]
        with patch.object(vibe_news, "_sources", return_value=([], missing, {})):
            with self.assertRaisesRegex(ValueError, "missing or unreadable"):
                events.collect_events("2026-11-05", "2026-11-05", coverage=coverage)
        self.assertEqual(coverage["missing_stores"], missing)

    def test_model_cache_reuses_only_matching_successful_exact_evidence(self):
        rows = [costco(), nvidia()]
        metadata = vibe_local_model.annotate([])
        actual_batches = []

        def local_model(batch):
            if not batch:
                return metadata
            actual_batches.append([row["id"] for row in batch])
            return dict(metadata, status="completed", reason="ok",
                        labels=[dict(evidence_id=row["id"], topic="earnings") for row in batch])

        def run(cache=None):
            return events.collect_events("2026-11-01", "2026-11-30", use_model=True, known_topics=cache)

        with patch.object(vibe_news, "_sources", return_value=(rows, [], {})):
            with patch.object(vibe_local_model, "annotate", side_effect=local_model):
                first = run()
                cache = {e["evidence_id"]: e for e in first}
                self.assertEqual(run(cache), first)
                self.assertEqual(len(actual_batches), 1)
                key = first[0]["evidence_id"]
                for edit in ({"excerpt": "changed"}, {"source_sha256": "wrong"}, {"model_sha256": "old"},
                             {"label_policy": "old"}, {"model_status": "failed"}, {"topic": "invalid"}):
                    with self.subTest(edit=edit):
                        count = len(actual_batches)
                        self.assertEqual(run(dict(cache, **{key: dict(first[0], **edit)})), first)
                        self.assertEqual(actual_batches[count:], [[key]])

    def test_first_failed_batch_stops_inference_but_preserves_all_decisions(self):
        rows = [costco(), nvidia()]
        with patch.object(vibe_news, "_sources", return_value=(rows, [], {})), patch.object(vibe_local_model, "MAX_ITEMS", 1):
            baseline = events.collect_events("2026-11-01", "2026-11-30")
            for status, reason in (("failed", "busy"), ("failed", "timeout"), ("unavailable", "weights_missing")):
                with self.subTest(reason=reason):
                    with patch.object(vibe_local_model, "annotate", return_value=dict(
                            model=vibe_local_model.MODEL_NAME, status=status, reason=reason, labels=[])) as model:
                        got = events.collect_events("2026-11-01", "2026-11-30", use_model=True)
                    self.assertEqual(model.call_count, 1)
                    self.assertEqual([(g["model_status"], g["model_reason"]) for g in got],
                                     [(status, reason), ("skipped", "skipped_after_" + reason)])
                    self.assertEqual([(g["evidence_id"], g["direction"]) for g in got],
                                     [(e["evidence_id"], e["direction"]) for e in baseline])
