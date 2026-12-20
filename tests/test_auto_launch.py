"""Exercise the single-click control without a broker, model, network or real ledger."""
from unittest import TestCase
from unittest.mock import patch

from streamlit.testing.v1 import AppTest
from winter_agents import auto_launch as launch, auto_launch_ui as ui
from winter_agents import automation_book, macro_paper, vibe_paper_desk as desk

if __package__:
    from . import test_vibe_paper_desk as vibe, test_auto_run_ui as app
else:
    import test_vibe_paper_desk as vibe
    import test_auto_run_ui as app


class LaunchTests(TestCase):
    def setUp(self):
        self.tmp = vibe.DeskPaperOnly()
        self.front = app.AutoRunView()
        for case in (self.tmp, self.front):
            self.addCleanup(case.doCleanups)
            case.setUp()
        self.eren = desk.create_ndxbots_agent("eren")
        self.macro = macro_paper.create()
        self.cloud = {"state": "authorized", "until": "2026-12-15T10:00:00+00:00"}
        self.enterContext(patch.object(launch.background_mandate, "status", side_effect=lambda: dict(self.cloud)))
        self.create = self.enterContext(patch.object(automation_book, "configure_news"))
        self.grant = self.enterContext(patch.object(launch.background_mandate, "grant"))
        self.enterContext(patch.object(ui, "_connection", return_value=("test-model", "simulated")))
        self.api = ui.chat_ui._api

    def page(self):
        page = AppTest.from_string("from winter_agents.auto_launch_ui import show\nshow()", default_timeout=30).run()
        self.assertFalse(page.exception or page.error)
        self.assertEqual(self.front.writes, [])
        return page

    def tearDown(self):
        self.create.assert_not_called()
        self.assertFalse(any(path.startswith("/api/v1/auto-run") for path, _ in self.front.writes))

    def test_two_traders_one_click_and_no_second_grant(self):
        page = self.page()
        self.assertEqual(len(page.metric), 2)
        self.assertEqual(desk.get(self.eren["id"])["state"], "configured")
        page.number_input(key="batch_amount").set_value(750.)
        page.number_input(key="batch_days").set_value(3)
        page.button(key="auto_start_all").click().run()
        self.assertFalse(page.exception or page.error)
        self.assertEqual(self.front.writes, [(launch.DAILY, {"enabled": True})])
        roster = launch.trader_batch.preview()
        self.assertEqual(len(roster), 2)
        self.assertTrue(all(r["action"] == "active" for r in roster))
        eren = desk.get(self.eren["id"])
        self.assertEqual(eren["local_mandate"]["max_usd"], 750.)
        self.assertFalse(eren["local_mandate"]["allow_short"])
        self.assertEqual(desk.get(self.macro["id"])["state"], "active")
        page.button(key="auto_start_all").click().run()
        self.assertFalse(page.exception or page.error)
        self.assertEqual(len(self.front.writes), 1)
        self.assertEqual(eren, desk.get(self.eren["id"]))
        self.grant.assert_not_called()

    def test_missing_consent_is_visible_and_not_inferred(self):
        self.cloud = {"state": "off"}
        page = self.page()
        page.button(key="auto_start_all").click().run()
        self.assertFalse(page.exception or page.error)
        self.assertTrue(page.warning)
        self.grant.assert_not_called()
        self.assertEqual(desk.get(self.macro["id"])["state"], "configured")
        self.assertEqual(desk.get(self.eren["id"])["state"], "active")

    def test_new_cloud_consent_uses_the_shown_budget_and_hours_once(self):
        self.cloud = {"state": "off"}
        def authorize(model, key, hours, **kwargs):
            self.assertEqual((model, hours, kwargs["confirmed"]), ("test-model", 8, True))
            self.cloud = {"state": "authorized", "until": "2026-12-15T00:00:00+00:00"}
            return dict(self.cloud)
        self.grant.side_effect = authorize
        page = self.page()
        page.number_input(key="batch_hours").set_value(8)
        page.checkbox(key="batch_paid").check()
        page.button(key="auto_start_all").click().run()
        self.assertFalse(page.exception or page.error)
        self.grant.assert_called_once()
        self.assertEqual(desk.get(self.macro["id"])["state"], "active")
        page.button(key="auto_start_all").click().run()
        self.grant.assert_called_once()

    def test_permanent_grant_needs_consent_and_is_not_reissued_by_start(self):
        self.cloud = {"state": "off"}
        def authorize(model, key, hours, **kwargs):
            self.assertEqual(hours, launch.background_mandate.UNTIL_REVOKED)
            self.assertTrue(kwargs["confirmed"])
            self.cloud = dict(state="authorized", permanent=True, until=None, model=model)
            return dict(self.cloud)
        self.grant.side_effect = authorize
        page = self.page()
        page.checkbox(key="batch_permanent").check()
        page.checkbox(key="batch_paid").check()
        page.button(key="auto_start_all").click().run()
        self.assertFalse(page.exception or page.error)
        self.assertTrue(any("永久" in x.value or "until revoked" in x.value for x in page.caption))
        page.button(key="auto_start_all").click().run()
        self.grant.assert_called_once()

    def test_changed_budget_or_deliberate_pause_is_respected(self):
        self.cloud = {"state": "off"}
        self.front.daily["enabled"] = True
        plan = launch.preview(self.api)
        self.front.daily["enabled"] = False
        with patch.object(launch, "_research_options", return_value={"task":77., "daily":100.}):
            outcome = launch.launch(self.api, plan, confirmed=True, cloud_consent=True, grant_cloud=self.grant)
        self.assertEqual(outcome["services"], {"collection":"changed", "cloud":"changed"})
        self.assertFalse(self.front.writes)
        self.grant.assert_not_called()

    def test_view_is_read_only_and_limit_warning_is_not_hidden(self):
        plan = launch.preview(self.api)
        with self.assertRaises(ValueError):
            launch.launch(self.api, plan)
        self.assertFalse(self.front.writes)
        launch.trader_batch.start_all(plan["rows"], confirmed=True, grant=True, max_usd=1000)
        rows = launch.trader_batch.preview()
        target = next(r for r in rows if r["id"] == self.eren["id"])
        target["largest_leg"] = 7000
        with patch.object(launch.trader_batch, "preview", return_value=rows):
            page = self.page()
        self.assertTrue(any("7,000" in note.value for note in page.warning))
        self.assertTrue(any("1,000" in note.value for note in page.caption))
        self.grant.assert_not_called()
