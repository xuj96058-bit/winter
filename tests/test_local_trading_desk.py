import tempfile
import unittest
from unittest.mock import Mock

from winter_agents.coordinator import Coordinator
from winter_agents.local_trading_desk import LocalTradingDesk, dispatch


class LocalTradingDeskTest(unittest.TestCase):
    def setUp(self):
        folder = self.enterContext(tempfile.TemporaryDirectory())
        self.coordinator = Coordinator(folder, start_worker=False)
        self.addCleanup(self.coordinator.close)

    def desk(self, chosen):
        chooser = Mock(return_value={"status":"completed", "choices":{"tool":chosen}, "elapsed_ms":3})
        return LocalTradingDesk("ndxbots", mode="historical", coordinator=self.coordinator, chooser=chooser)

    def test_native_execution_preserves_result_and_prohibits_risk(self):
        desk = self.desk("match_historical_prices")
        callback = Mock(return_value={"id":"sim-fill", "quantity":3})
        with desk.activate():
            self.assertIs(dispatch("Execution", "execution.match", {}, callback), callback.return_value)
            with self.assertRaises(ValueError):
                dispatch("Risk", "risk.size", {}, callback)
        callback.assert_called_once()
        request, response = self.coordinator.get_trace(desk.trace_id)["messages"]
        self.assertEqual(response["correlation_id"], request["msg_id"])
        self.assertEqual(response["payload"]["result"]["quantity"], 3)
        summary, = self.coordinator.local_trading_traces()
        self.assertEqual((summary["requests"], summary["responses"], summary["errors"]), (1,1,0))

    def test_wrong_tool_does_not_run_or_advance_execution(self):
        desk = self.desk("save_proposal_only")
        callback = Mock()
        with self.assertRaisesRegex(ValueError, "tool selection failed"):
            desk.call("Execution", "execution.match", {}, callback)
        callback.assert_not_called()
        summary, = self.coordinator.local_trading_traces()
        self.assertEqual(summary["errors"], 1)

    def test_completed_account_recovers_from_interrupted_tool_retry(self):
        desk = self.desk("match_historical_prices")
        failed = Mock(side_effect=RuntimeError("interrupted"))
        with self.assertRaises(RuntimeError):
            desk.call("Execution", "execution.match", {"session": "2025-03-10"}, failed)
        with self.assertRaises(ValueError):
            self.coordinator.save_local_replay_result(desk.trace_id, "ndxbots", {"fills": 2})
        desk.call("Execution", "execution.match", {"session": "2025-03-10"}, lambda: {"count": 2})
        self.coordinator.save_local_replay_result(desk.trace_id, "ndxbots", {"fills": 2})
        self.coordinator.save_local_replay_result(desk.trace_id, "ndxbots", {"fills": 2})
        with self.assertRaises(ValueError):
            self.coordinator.save_local_replay_result(desk.trace_id, "news", {"fills": 2})
        with self.assertRaises(ValueError):
            self.coordinator.save_local_replay_result(desk.trace_id, "ndxbots", {"fills": 3})
        self.assertEqual(self.coordinator.local_trading_traces()[0]["account"]["fills"], 2)
