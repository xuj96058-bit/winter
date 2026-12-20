"""Application-side regression tests. No downloads, credentials or production storage."""

from __future__ import annotations

import json
import os
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import Mock, patch

from winter_agents import department_tools, lab_data, lab_data_sources, lab_request
from winter_agents.market_hub import client, questions


class MarketHubApplicationTests(unittest.TestCase):
    def setUp(self):
        self.root = Path(self.enterContext(TemporaryDirectory()))
        self.enterContext(patch.object(lab_data_sources, "cache", return_value=self.root))
        self.enterContext(patch.object(client, "data_dir", return_value=self.root))
        self.spawn = Mock(side_effect=AssertionError("Unexpected worker"))
        shell = SimpleNamespace(run=self.spawn, TimeoutExpired=client.subprocess.TimeoutExpired)
        self.enterContext(patch.object(client, "subprocess", shell))
        self.enterContext(
            patch.object(lab_data_sources, "public", side_effect=AssertionError("No download authorized"))
        )

    def test_hong_kong_and_unsupported_minutes(self):
        for text, expected in [
            ("0700.HK 新浪比較", "hk_review"),
            ("0700.HK 雙源覆核", "hk_review"),
            ("HK.00700 覆蓋", "hk_coverage"),
            ("700.HK 最新報價", "price_sources"),
            ("AAPL 5 min", "us_sip_5m"),
            ("AAPL 30 分鐘", "us_sip_30m"),
        ]:
            with self.subTest(text=text):
                self.assertEqual(questions.parse("數據中心 " + text)["table"], expected)
        for text in [
            "0700.HK Form 4",
            "0388.HK 財報",
            "9988.HK 5分鐘",
            "AAPL 15分鐘",
            "AAPL 60m",
            "601318.SH 日線",
        ]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                questions.parse("數據中心 " + text)

    def test_question_filters(self):
        for text, table, symbol in [
            ("數據中心 0700.HK", "hk_prices", "0700.HK"),
            ("market hub latest quote US.AAPL", "price_sources", "US.AAPL"),
            ("數據中心 9988.HK 最新報價", "price_sources", "9988.HK"),
            ("數據中心 SNDK~201605 退市", "former_issuers", "SNDK~201605"),
            ("數據中心 13F 0001067983 變化", "manager_changes", "0001067983"),
            ("數據中心 NVDA Form 4", "insiders", "NVDA"),
            ("數據中心 AAPL 新浪比較", "us_sina_checks", "AAPL"),
        ]:
            with self.subTest(text=text):
                params = questions.parse(text)
                self.assertEqual((params["table"], params["symbol"]), (table, symbol))
        self.assertEqual(questions.parse("數據中心 AAPL 季度營收")["quarters"], 1)
        self.assertEqual(questions.parse("數據中心 2025-07-16 NDX 成分")["end"], "2025-07-16")
        with self.assertRaises(ValueError):
            questions.parse("數據中心 AAPL MSFT")
        with self.assertRaises(ValueError):
            questions.parse("數據中心 600519 日線")
        from winter_agents.market_hub.ak_reader import code_for

        with self.assertRaises(ValueError):
            code_for("600519")

    def test_department_evidence(self):
        q = "金融數據中心 AAPL 季度營收"
        opts = {"autonomous_research": True}
        route = department_tools.dispatch(q, options=opts)
        self.assertEqual(route["action"], "market_hub")
        detail = dict(
            id="a" * 64,
            inputs={"sec_metrics": {}},
            cutoff="2025-01-02",
            rows=[{"amount": 12}],
            truncated=False,
            execution_approved=False,
        )
        with patch.object(client, "query", return_value=detail) as get:
            output = department_tools.run(
                route, dict(question=q, as_of="2025-01-02", options=opts), lambda *_: None
            )
        self.assertEqual(output["status"], "completed")
        self.assertEqual(output["detail"], detail)
        self.assertEqual(get.call_args.kwargs["cutoff"], "2025-01-02")
        self.assertFalse(output["detail"]["execution_approved"])

    def test_reject_oversized_or_future_before_reader(self):
        job = dict(as_of="2025-01-02", options={})
        for params in (
            dict(end="2025-01-03"),
            dict(cutoff="2025-01-03"),
            dict(limit=101),
            dict(limit=True),
        ):
            with self.subTest(params=params), self.assertRaises(ValueError):
                questions.calculate("", dict(table="us_current", **params), job, lambda a, b: a)
        self.spawn.assert_not_called()

    def test_membership_cutoff_is_inclusive(self):
        receipt = dict(
            truncated=False,
            rows=[dict(symbol="QQQ", day="2020-03-01", valid_to="2020-03-31")],
            inputs={"index_intervals": {"version": "fixture"}},
        )
        with patch.object(client, "query", return_value=receipt):
            csv, v = client.membership_csv(["QQQ"], "auto:SPX", "2020-03-02", "2020-03-31")
            self.assertIn("QQQ,2020-03-02,2020-04-01", csv)
            self.assertEqual(v, "fixture")
            with self.assertRaises(ValueError):
                client.membership_csv(["QQQ", "MSFT"], "auto:SPX", "2020-03-02", "2020-03-31")
            with self.assertRaises(ValueError):
                client.membership_csv(["QQQ"], "th:NDX", "2026-05-10", "2026-07-01")

    def test_lab_explicit_historical_identity(self):
        text = "研究實驗室 數據中心行情 歷史成分 auto:SPX 多空動能 SNDK~201605 MSFT 從 2016-02-01 至 2016-05-11"
        params = lab_request.parse(text)[1]
        self.assertEqual(params["hub_ids"], {"SNDK": "SNDK~201605"})
        self.assertEqual(params["hub_members"], "auto:SPX")
        self.assertFalse(params["allow_download"])
        with self.assertRaises(ValueError):
            lab_request.parse(text.replace("MSFT", "SNDK"))
        with self.assertRaises(ValueError):
            client.lab_panel(["SNDK"], "1d", "2016-05-10", "2016-05-11", {"SNDK": "MSFT~201605"})

    def test_delisting_does_not_roll_into_new_company(self):
        old = "SNDK~201605"
        fixture = {
            "raw": {old: [dict(date="2016-05-11", open=11, high=13, low=10, close=11.5, volume=42)]},
            "sources": {old: dict(provider="fixture", symbol=old, sha256="0" * 64)},
        }
        spec = dict(
            market_hub=True,
            symbols=["SNDK"],
            hub_ids={"SNDK": old},
            start_date="2016-05-11",
            end_date="2016-05-11",
        )
        with patch.object(client, "_call", return_value=fixture) as worker:
            panel, meta = lab_data.load(spec)
            self.assertEqual(worker.call_args.args[1]["symbols"], [old])
            self.assertEqual(meta["sources"]["SNDK"]["issue_id"], old)
            self.assertFalse(meta["execution_approved"])
            self.assertEqual(lab_data.load(dict(dataset_id=meta["dataset_id"]))[0], panel)
            with self.assertRaisesRegex(ValueError, "超出共同資料範圍"):
                lab_data.load(dict(spec, end_date="2016-05-12"))
        with self.assertRaises(ValueError):
            lab_data.load(dict(spec, market_hub=False))

    def test_explicit_research_cannot_mix_sources(self):
        base = dict(market_hub=True, symbols=["AAPL"], start_date="2025-01-02", end_date="2025-01-03")
        for x in (
            dict(allow_download=True),
            dict(csv_text="a,b"),
            dict(market_hub="true"),
            dict(end_date=None),
        ):
            with self.subTest(x=x), self.assertRaises(ValueError):
                lab_data.load(dict(base, **x))
        self.spawn.assert_not_called()

    def test_read_only_subprocess_does_not_inherit_provider_secrets(self):
        self.spawn.side_effect = None
        self.spawn.return_value = SimpleNamespace(
            stdout=json.dumps({"ok": True, "result": {}}).encode(), returncode=0
        )
        with (
            patch.object(client, "PYTHON", Path(__file__)),
            patch.object(client, "WORKER", Path(__file__)),
            patch.dict(
                os.environ,
                dict(
                    APCA_API_KEY_ID="fake",
                    APCA_API_SECRET_KEY="fake",
                    SEC_USER_AGENT="test only",
                    WINTER_ISOLATED_TEST="1",
                    OTHER_TOKEN="fake",
                ),
            ),
        ):
            self.assertEqual(client.query("price_sources", symbol="AAPL"), {})
            self.assertFalse(
                set(self.spawn.call_args.kwargs["env"])
                & {"APCA_API_KEY_ID", "APCA_API_SECRET_KEY", "SEC_USER_AGENT", "OTHER_TOKEN"}
            )
            with self.assertRaises(ValueError):
                client.refresh("sina_us", symbols=["AAPL"])
            with self.assertRaises(ValueError):
                client.refresh("download")
        self.assertEqual(self.spawn.call_count, 1)
