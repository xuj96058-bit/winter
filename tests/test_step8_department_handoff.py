"""Offline department handoffs across the chat draft and the separately enabled proposal desk."""
import runtime as _winter_runtime
_winter_runtime.configure(preserve_test_env=True)

from contextlib import closing
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock, patch

from early_winter_news.feeds import Source, parse_feed
from early_winter_news.journal import Journal
from winter_agents import (a1, custom_pool_data, news_model_context, news_signal_auto as auto,
                           news_signal_channels as channels, news_signal_replay as ledger,
                           news_signal_risk, vibe_feed_refresh)
from winter_agents.coordinator import Coordinator
from winter_agents.local_trading_desk import LocalTradingDesk


OBSERVED = datetime(2026, 11, 5, 3, 42, 41, tzinfo=timezone.utc)
PUBLISHED = "2026-11-04T21:30:00Z"
# Both interfaces see the same synthetic issuer releases. Dates and figures are fictitious.
RELEASES = {
    "apple": ("AAPL", "Apple reports fourth quarter results",
              "https://www.apple.com/newsroom/2026/11/apple-reports-fourth-quarter-results/",
              "Apple today announced financial results for its fiscal 2026 fourth quarter ended September 26. "
              "The Company posted quarterly revenue of $114 billion, up 12 percent from the year-ago quarter. "
              "公司預計下一季營收較本季增長 8%，以相同合併口徑計算。"),
    "nvidia": ("NVDA", "NVIDIA Announces Financial Results for Third Quarter Fiscal 2027",
               "https://nvidianews.nvidia.com/news/nvidia-announces-financial-results-for-third-quarter-fiscal-2027",
               "NVIDIA reported quarterly revenue of $30 billion, up 4 percent from the year-ago quarter. "
               "公司預計下一季營收較本季增長 12%，以相同合併口徑計算。"),
}


class Clock(datetime):
    @classmethod
    def now(cls, tz=None):
        return OBSERVED.astimezone(tz) if tz else OBSERVED.replace(tzinfo=None)


class OfflineModel:
    MODEL_NAME = "synthetic-test-model"
    MODEL_SHA = None
    last_receipt = {"synthetic": True}
    allocation = "25"
    stop = "1.0"
    tools = {"News": "refresh_public_news", "A1": "analyze_asof_evidence", "A3": "run_news_strategy",
             "Risk": "size_news_and_set_stop", "Execution": "save_proposal_only"}

    def choose_fields(self, request, instruction, fields):
        return dict(status="completed", choices={"tool": self.tools[request[0]["department"]]},
                    provider_receipt=self.last_receipt)

    def route(self, evidence):
        return dict(status="completed", provider_receipt=self.last_receipt,
                    labels=[dict(evidence_id=row["id"], route="verify_increase") for row in evidence])

    def status(self):
        return {"available": True}

    def _constrained(self, messages, prompt, rules, *, field_choices):
        return dict(capacity_pct=self.allocation, stop_atr_multiple=self.stop, main_reason="direct_evidence")


def feed(source, **kwargs):
    _, title, url, body = RELEASES[source.id]
    xml = f"""<feed xmlns="http://www.w3.org/2005/Atom"><title>{source.name}</title>
    <entry><title>{title}</title><link href="{url}"/>
    <published>{PUBLISHED}</published><updated>{PUBLISHED}</updated><summary>{body}</summary></entry>
    <entry><title>{title}</title><link href="{url}future/"/>
    <published>2026-11-05T22:00:00Z</published><summary>{body}</summary></entry></feed>"""
    return parse_feed(source, xml.encode())


class DepartmentHandoffTests(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(TemporaryDirectory()))
        self.path = root / "ledger.sqlite3"
        self.news = root / "modules/news/data/news.sqlite3"
        self.at = OBSERVED.replace(hour=4, minute=0, second=0)
        self.model = OfflineModel()
        self.enterContext(news_model_context.using(self.model))
        forbidden = Mock(side_effect=AssertionError("unauthorized external call or execution"))
        self.addCleanup(forbidden.assert_not_called)
        for target in ("socket.socket.connect", "requests.sessions.Session.request",
                       "winter_agents.vibe_local_model._complete_prompt", "winter_agents.vibe_local_model._gpu_device",
                       "winter_agents.coordinator._environment_connection", "winter_agents.paid_calls.attempt_hooks",
                       "winter_agents.department_paper.PaperExecution.submit"):
            self.enterContext(patch(target, forbidden))
        self.enterContext(patch.object(a1, "ENGINE", root))
        self.enterContext(patch.object(a1, "PRIVATE", root / "private"))
        self.enterContext(patch("early_winter_news.journal.datetime", Clock))
        self.enterContext(patch("early_winter_news.news_store._now", return_value=OBSERVED.isoformat()))
        self.enterContext(patch.object(channels, "datetime", Clock))
        self.enterContext(patch.object(channels, "catalog", return_value=[
            Source(s, name, url, kind, "us") for s, name, url, kind in vibe_feed_refresh.FEEDS if s in RELEASES]))
        self.fetch = self.enterContext(patch.object(channels, "fetch_source", side_effect=feed))
        self.enterContext(patch.object(auto, "_now", side_effect=lambda: self.at))
        self.enterContext(patch.object(auto, "_daily_brief", return_value="unrelated-brief"))
        self.enterContext(patch("winter_agents.news_signal_market.weekly_entry_open",
                                return_value=datetime(2026, 11, 2, 14, 30, tzinfo=timezone.utc)))
        self.enterContext(patch("winter_agents.news_signal_market.refresh_market",
                                return_value={"status": "ready", "latest_session": "2026-11-04"}))
        self.bars = {day: dict(date=day, low=99, high=101, close=100)
                     for day in custom_pool_data._calendar()[0] if "2026-10-01" <= day <= "2026-11-04"}
        self.bars["2026-11-05"] = dict(low=998, high=1000, close=999)
        self.history = self.enterContext(patch.object(news_signal_risk, "load_price_history",
                                                      return_value=(self.bars, {"synthetic": True})))
        self.journal = Journal(":memory:")
        self.addCleanup(self.journal.close)
        self.co = Coordinator(root / "chat", news_journal=self.journal, intent_classifier=forbidden,
                              a3_runner=forbidden, start_worker=False)
        self.addCleanup(self.co.close)
        self.cid = self.co.create_conversation()["id"]

    def publish(self, issuer):
        symbol, title, url, body = RELEASES[issuer]
        self.journal.publish(dict(title=title, url=url, publisher=issuer, ticker=symbol, body=body,
                                  summary=body, kind="primary", event_key=issuer, published_at=PUBLISHED))

    def turn(self, question):
        job = self.co.submit(self.cid, question, options={"allow_paid": False}, as_of=self.at.isoformat())
        self.assertTrue(self.co.run_once())
        result = self.co.get_job(job["id"])
        self.assertEqual(result["status"], "completed", result.get("error"))
        return result

    def tick(self):
        return auto.tick(self.path, desk_factory=lambda: LocalTradingDesk(
            "news", mode="proposals", coordinator=self.co))

    def run_cycle(self, expected="completed"):
        state = self.tick()
        self.assertEqual(state["state"], expected, state)
        return ledger.get_run(state["last_cycle"]["run_id"], self.path)

    def test_question_stops_at_draft_and_explicit_news_run_stops_at_proposal(self):
        self.publish("apple")
        first = self.turn("比較 AAPL 和 NVDA 的最新業績公告，如果有可測假設就交給策略部寫草稿，缺資料就問我。")
        self.assertEqual(first["result"]["clarification"]["gap"], "sources")
        self.assertNotIn("a1", first["result"])
        self.publish("nvidia")
        job = self.turn("已新增")
        self.assertEqual(job["routing"]["comparison_parent"], first["id"])
        self.assertEqual(job["departments"], ["news", "research", "strategy"])
        news, report, draft = (job["result"][step] for step in ("news", "a1", "strategy_draft"))
        context = draft["report_context"]
        self.assertEqual(context["job_id"], job["id"])
        self.assertEqual(context["revision_id"], report["revision_id"])
        self.assertEqual(set(news["evidence_ids"]), set(report["evidence_ids"]))
        self.assertEqual(set(news["evidence_ids"]), {row["id"] for row in context["evidence"]})
        self.assertEqual({row["url"] for row in context["evidence"]}, {r[2] for r in RELEASES.values()})
        self.assertEqual(draft["report_basis"], "event_study")
        self.assertFalse(draft["spec"])
        self.assertEqual(self.turn("請風控部審查這個策略版本")["result"]["risk"]["versions"], [])
        self.assertEqual(self.turn("把獲批版本交給模擬交易執行部")["result"]["execution"]["versions"], [])
        self.assertFalse(self.tick()["enabled"])
        self.assertFalse(self.path.exists())
        self.fetch.assert_not_called()

        auto.set_enabled(True, self.path)
        run = self.run_cycle()
        self.assertEqual(run["counts"]["intents"], 1, run["records"])
        self.assertEqual({r["event"]["url"] for r in run["records"]}, {r[2] for r in RELEASES.values()})
        row, = [r for r in run["records"] if r["intent"]]
        event, strategy, risk, intent = (row[k] for k in ("event", "strategy", "risk", "intent"))
        self.assertEqual((event["symbol"], event["url"], event["observed_pct"]), ("AAPL", RELEASES["apple"][2], 12))
        self.assertEqual(datetime.fromisoformat(event["published_at"]), datetime.fromisoformat(PUBLISHED))
        self.assertEqual(datetime.fromisoformat(event["available_at"]), OBSERVED)
        self.assertEqual(intent["as_of"], self.at.isoformat())
        with closing(sqlite3.connect(self.news)) as db:
            hashes = dict(db.execute("SELECT source_id,version_sha256 FROM winter_vibe_public_news_versions"))
        self.assertEqual(event["source_sha256"], hashes["apple"])
        self.assertEqual(intent["evidence_id"], event["evidence_id"])
        manager = risk["manager"]
        self.assertIn(event["evidence_id"], manager["evidence_ids"])
        self.assertEqual(manager["inputs"]["side"], strategy["action"])
        self.assertEqual((intent["status"], intent["side"], strategy["action"]), ("proposed", "buy", "buy"))
        self.assertEqual((risk["last_session"], intent["entry_price"]), ("2026-11-04", 100))
        self.assertEqual((intent["take_profit"], manager["inputs"]["strategy_take_profit"]), (106, 106))
        self.assertEqual((intent["stop_loss"], manager["stop_loss"]), (98, 98))
        self.assertEqual(intent["quantity"], max(1, manager["capacity_shares"] // 4))
        self.history.assert_called_once_with("AAPL", as_of=self.at.isoformat(), require_observed=True)

        messages = self.co.get_trace(run["trace_id"])["messages"]
        requests = [m for m in messages if m["type"] == "request"]
        self.assertEqual([r["recipient"] for r in requests], ["News", "A1", "A3", "A3", "Risk", "Execution"])
        self.assertEqual([r["method"] for r in requests], [
            "news.collect_public_sources", "research.review_public_evidence", "strategy.weekly_sector_news",
            "strategy.evaluate_news_signals", "risk.size_news_position", "execution.persist_proposals"])
        self.assertEqual(requests[-2]["payload"]["evidence_id"], intent["evidence_id"])
        for req in requests:
            self.assertEqual(req["payload"]["execution_mode"], "proposals")
            reply, = [m for m in messages if m["correlation_id"] == req["msg_id"]]
            self.assertEqual((reply["type"], reply["status"], reply["sender"]), ("response", "ok", req["recipient"]))
            self.assertEqual(reply["payload"]["selected_tool"]["tool"], self.model.tools[req["recipient"]])
        auto.request_run(self.path)
        self.assertEqual(self.run_cycle()["counts"]["events"], 0)
        with closing(ledger._read(self.path)) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT intent_id FROM auto_proposals")], [intent["id"]])
        snapshot = self.co.workflow.snapshot()
        self.assertEqual((snapshot["executors"], snapshot["paper_cycles"]), ([], []))

    def test_execution_cannot_switch_to_price_matching_or_write_partial_results(self):
        auto.set_enabled(True, self.path)
        self.model.tools = dict(self.model.tools, Execution="match_historical_prices")
        with self.assertLogs(level="ERROR"):
            state = self.tick()
        self.assertEqual(state["state"], "failed")
        self.assertIn("Execution tool selection failed", state["last_error"])
        trace = self.co.get_trace(state["progress"]["trace_id"])["messages"]
        failure, = [m for m in trace if m["type"] == "error"]
        self.assertEqual((failure["sender"], failure["status"]), ("Execution", "failed"))
        self.assertEqual(ledger.list_runs(self.path), [])
        with closing(ledger._read(self.path)) as db:
            for table in ("auto_seen", "auto_proposals", "execution_intents"):
                self.assertEqual(db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0)
        self.model.tools["Execution"] = "save_proposal_only"
        self.at += timedelta(minutes=15)
        self.assertEqual(self.run_cycle()["counts"]["intents"], 1)

    def test_invalid_risk_verdict_leaves_no_order_then_retries(self):
        auto.set_enabled(True, self.path)
        self.model.allocation = "0"
        run = self.run_cycle("partial")
        self.assertEqual(run["counts"]["intents"], 0)
        row, = [r for r in run["records"] if r["event"]["symbol"] == "AAPL"]
        self.assertEqual(row["risk"]["reason"], "risk_manager_unavailable")
        self.assertIsNone(row["intent"])
        self.model.allocation, self.model.stop = "50", "2.0"
        self.at += timedelta(minutes=31)
        retry, = self.run_cycle()["records"]
        intent = retry["intent"]
        self.assertEqual(intent["evidence_id"], row["event"]["evidence_id"])
        self.assertEqual((intent["side"], intent["take_profit"], intent["stop_loss"]), ("buy", 106, 96))
        self.assertEqual(intent["quantity"], max(1, retry["risk"]["manager"]["capacity_shares"] // 2))

    def test_incomplete_series_retries_even_when_market_summary_is_ready(self):
        auto.set_enabled(True, self.path)
        latest = self.bars.pop("2026-11-04")
        run = self.run_cycle("partial")
        self.assertEqual(run["counts"]["intents"], 0)
        self.assertIn("missing_session", {row["risk"]["reason"] for row in run["records"]})
        self.assertEqual(auto.status(self.path)["next_due_at"], (self.at + timedelta(minutes=30)).isoformat())
        self.bars["2026-11-04"] = latest
        self.at += timedelta(minutes=29)
        self.assertEqual(self.run_cycle("partial")["id"], run["id"])
        self.at += timedelta(minutes=1)
        self.assertEqual(self.run_cycle()["counts"]["intents"], 1)
