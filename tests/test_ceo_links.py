"""Exercise dashboard navigation with in-memory Streamlit state and real page mappings."""
from unittest import TestCase
from unittest.mock import patch

from winter_agents import ceo_links as links


class CEOJumpTests(TestCase):
    def setUp(self):
        self.state = {"workspace": "營運總覽", "sim_venue": "Futu", "sim_agent_action": "stale",
                      "vp_target_candidate": "old", "sim_start_request": ("old", 3), "auto-section": "agents"}
        self.query = {"view": "dashboard", "comparison": "old", "edition": "old"}
        self.enterContext(patch.object(links.st, "session_state", self.state))
        self.enterContext(patch.object(links.st, "query_params", self.query))
        self.enterContext(patch.object(links.st, "rerun", side_effect=AssertionError("Unexpected rerun")))

    def test_destinations_and_specific_department_views(self):
        for target in ("news", "strategy", "research", "risk", "execution", "auto-run", "results", "settings"):
            with self.subTest(target=target):
                links.go(target)
                view = target if target in ("auto-run","results","settings") else "department-" + target
                self.assertEqual(self.query, {"view": view})
                self.assertEqual(self.state["workspace"], links.MAIN_VIEWS[view])
        self.assertEqual(self.state["winter_settings_category"], "model")
        self.state["vp_target_candidate"] = "stale"
        links.go("reviews")
        self.assertEqual(self.state["risk_department_section"], "reviews")
        self.assertEqual(self.state["vp_review_group"], "pending")
        self.assertNotIn("vp_target_candidate", self.state)

    def test_automation_and_account_selection_do_not_change_permissions(self):
        for target, section in (("automation","status"), ("cloud","cloud"),
                                ("strategy_review","strategy"), ("ledger","ledger")):
            links.go(target)
            self.assertEqual(self.state["auto-section"], section)
            self.assertTrue(self.state["sim_unattended_control"])
            self.assertEqual(self.state["sim_venue"], "realtime")
        for kind in ("news", "strategy", "ndxbots", "vibe_factor", "macro"):
            links.go("account", {"kind":kind, "id":"x"})
            self.assertNotIn("sim_agent_action", self.state)
            self.assertNotIn("sim_start_request", self.state)
            self.assertNotIn("sim_run_x", self.state)
            if kind in ("news","strategy"):
                self.assertEqual(self.state["auto-section"], "ledger")
            else:
                self.assertFalse(self.state["sim_unattended_control"])
                self.assertEqual(self.state["vp_target_candidate"], "x")
        self.assertEqual(self.state["macro_view_x"], "ledger")
        links.go("result", {"kind":"macro", "account_id":"x"})
        self.assertEqual(self.state["macro_view_x"], "research")

    def test_saved_edition_brief_and_completed_or_unfinished_job(self):
        links.go("result", {"kind":"weekly", "id":"edition-1"})
        self.assertEqual(self.query, {"view":"weekly", "edition":"edition-1"})
        self.assertEqual(self.state["weekly_next_edition"], "edition-1")
        links.go("result", {"kind":"daily","id":"brief-1"})
        self.assertEqual(self.query, {"view":"department-news"})
        self.assertEqual(self.state["vibe_daily_requested_id"], "brief-1")
        self.assertEqual(self.state["news_department_section"], "briefs")
        job = dict(kind="job", conversation_id="chat", job_id="task")
        links.go("result", job)
        self.assertEqual(self.query, {"view":"results"})
        self.assertEqual((self.state["winter_result_topic"], self.state["winter_result_job"]), ("chat","task"))
        links.go("result", dict(job, status="running"))
        self.assertEqual(self.query, {"view":"assistant", "conversation":"chat"})

    def test_invalid_targets_leave_navigation_unchanged(self):
        before = self.state.copy(), self.query.copy()
        for target, item in [("other",None), ("account", {"id":"bad","kind":"live"}),
                             ("result", {"kind":"daily"}), ("result", {"kind":"job","id":"no-thread"})]:
            with self.assertRaises(ValueError):
                links.go(target, item)
            self.assertEqual((self.state, self.query), before)
