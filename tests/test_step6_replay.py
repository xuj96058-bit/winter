"""Offline integration of dated inputs, real simulator output, and the forward journal."""
from datetime import datetime, timezone
import json
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

ENGINE = Path(__file__).resolve().parents[1] / "engine"
sys.path.insert(0, str(ENGINE / "scripts"))
import step6_compare_v04_bootstrap as compare
import step6_forward_ledger as ledger
import step6_rebuild_pit_inputs as pit
import step6_replay_pit as runner
import step6_audit_replay as audit


class TestStep6Integrity(unittest.TestCase):
    def test_prefix_audit_rejects_lookahead_and_wrong_trade_dates_or_fees(self):
        dates = pd.bdate_range("2025-05-02", periods=3)
        scores = pd.DataFrame(dict(date=dates, code="US.A", rank=[1, 2, 3]))
        first = scores.iloc[:2].copy()
        self.assertEqual(audit.compare_prefix(scores, first, dates[1]), 2)
        with self.assertRaises(AssertionError):
            audit.compare_prefix(scores.assign(rank=[2, 2, 3]), first, dates[1])
        with self.assertRaises(ValueError):
            audit.compare_prefix(scores, first.iloc[:1], dates[1])
        curve = pd.DataFrame(dict(date=dates, cost=[0., 1., 0.]))
        fills = pd.DataFrame(dict(signal_date=[dates[0]], date=[dates[1]], cost=[1.], signed_notional=[-1000.]))
        self.assertEqual(audit.check_fills(fills, curve), 1)
        for invalid in (fills.assign(date=dates[0]), fills.assign(date=dates[2]), fills.assign(cost=0)):
            with self.assertRaises(ValueError):
                audit.check_fills(invalid, curve)
        with self.assertRaises(ValueError):
            audit.check_fills(fills, curve.assign(cost=0))

    def test_treasury_alignment_preserves_strict_lag_across_datetime_units(self):
        with tempfile.TemporaryDirectory() as tmp:
            source = Path(tmp) / "DGS3MO.csv"
            source.write_text("date,DGS3MO\n2025-05-01,3.5\n2025-05-02,9.0\n2025-05-05,40.0\n")
            for unit in ("ns", "us", "ms"):
                with self.subTest(unit=unit):
                    dates = pd.DatetimeIndex(["2025-05-05", "2025-05-06"]).as_unit(unit)
                    _, alignment = runner.load_risk_free(source, dates)
                    self.assertEqual(alignment.annual_percent.tolist(), [3.5, 9.0])
                    self.assertTrue((alignment.available_date < alignment.date).all())

    def test_timestamp_cutoff_dst_early_close_and_invalid_release(self):
        raw = pd.DataFrame({"date": ["2026-07-01", "2026-07-01", "2026-01-02", "2026-01-02"],
                            "first_available_at": ["2026-07-01T20:01:00Z", "2026-07-01T20:00:00Z",
                                                   "2026-01-02T20:59:00Z", "2026-01-05T12:00:00Z"]})
        kept, _ = pit.filter_first_available_signals(raw)
        self.assertEqual(list(kept.index), [1, 2])
        early = raw.iloc[[1]].assign(decision_at="2026-07-01T13:00:00-04:00")
        self.assertTrue(pit.filter_first_available_signals(early)[0].empty)
        for bad in (None, "", "not_a_timestamp", "2026-07-01T10:00:00"):
            with self.assertRaises(ValueError):
                pit.filter_first_available_signals(early.assign(first_available_at=bad))

    def test_renames_halts_and_corrupted_membership(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            mem, renames, halt = t / "m.csv", t / "r.csv", t / "h.csv"
            mem.write_text("code,start,end\nOLD,2026-01-01,\n")
            renames.write_text("old_code,new_code,effective_date\nOLD,NEW,2026-01-02\n")
            halt.write_text("code,date\nOLD,2026-01-05\n")
            prices = pd.DataFrame({"date": ["2026-01-01", "2026-01-02", "2026-01-05"],
                                   "code": "OLD", "close": 10.0})
            out, _ = pit.build_daily_eligible_universe([mem], prices, renames_csv=renames, halts_csv=halt)
            self.assertEqual(out.code.tolist(), ["OLD", "NEW", "NEW"])
            self.assertEqual(out.eligible.tolist(), [True, True, False])
            mem.write_text("code,start,end\nOLD,2026-01-01,invalid\n")
            with self.assertRaises(ValueError):
                pit.build_daily_eligible_universe([mem], prices)

    def test_signal_gate_rechecks_half_day_and_blocks_late_data(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "pit_signals.csv"
            releases = pd.DataFrame({"date": ["2026-11-27"] * 2, "code": ["US.A", "US.B"],
                                     "first_available_at": ["2026-11-27T18:00:00Z", "2026-11-27T18:01:00Z"]})
            pit.filter_first_available_signals(releases)[0].to_csv(path, index=False)
            keys = runner._signal_keys(path, {pd.Timestamp("2026-11-27"): 780})
            self.assertEqual(keys.code.tolist(), ["US.A"])

    def test_native_notional_borrow_drawdown_and_dates(self):
        frame = pd.DataFrame({"date": ["2026-01-02", "2026-01-05"], "port_ret_gross": [0., 0.],
                              "abs_traded_notional": [50000., 0.], "turnover": [.25, 0.],
                              "equity": [99950., 99950.], "port_ret": [-.0005, 0.],
                              "gross_exp": [.8, .8], "net_exp": [.2, .2]})
        result, meta = compare.apply_cost_model(frame)
        self.assertAlmostEqual(result.commission_cost[0] + result.slippage_cost[0], .0005)
        self.assertAlmostEqual(result.borrow_cost[0], .3 * .005 / 252.)
        self.assertAlmostEqual(meta["initial_cash"], 100000.)
        with self.assertRaises(ValueError):
            compare.apply_cost_model(frame.drop(columns="net_exp"))
        metrics = compare.compute_curve_metrics(np.array([-.1, 0.]))
        self.assertAlmostEqual(metrics["max_drawdown"], -.1)
        self.assertEqual(metrics["max_underwater_sessions"], 2)
        for invalid in (frame.iloc[:1], pd.concat([frame, frame]), frame.assign(port_ret_gross=np.nan)):
            with self.assertRaises(ValueError):
                compare.compare_cost_scenarios(frame, invalid, n_boot=2)
        with self.assertRaisesRegex(ValueError, "recorded costs"):
            compare.apply_cost_model(frame.assign(cost=0))

    def test_compare_cli_rates_and_no_replacement_of_archives(self):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            curve, rates, output = t / "curve.csv", t / "rates.csv", t / "comparison.json"
            curve.write_text("date,gross_ret,turnover\n2026-01-02,-0.01,0\n2026-01-05,0.02,0.2\n")
            rates.write_text("observation_date,DGS3MO\n2025-12-29,4.5\n2026-01-02,5.0\n")
            args = ["--v04-csv", str(curve), "--fixed-half-csv", str(curve), "--n-boot", "2",
                    "--risk-free", str(rates), "--out", str(output)]
            self.assertEqual(compare.main(args), 0)
            self.assertEqual(json.loads(output.read_text())["risk_free"], "supplied_aligned_daily")
            with self.assertRaises(FileExistsError):
                compare.main(args)

    @patch.object(ledger, "_now", return_value=datetime(2026, 12, 11, 20, tzinfo=timezone.utc))
    def test_ledger_cli_and_external_head_detect_tail_loss(self, clock):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            spec, decision, path = t / "spec.json", t / "decision.json", t / "ledger.jsonl"
            spec.write_text(json.dumps(dict(version_id="v1", strategy_spec={"name": "test"},
                                            cost_spec={"bps": 10}, benchmark_spec={"name": "QQQ"},
                                            eval_criteria={"months": 6}, git_commit="a" * 40)))
            self.assertEqual(ledger.main(["freeze", "--directory", tmp, "--spec", str(spec)]), 0)
            args = dict(version_id="v1", trading_date="2026-12-11", input_sha256="1" * 64, signal={"target": .5})
            with self.assertRaises(ValueError):
                ledger.append_forward_decision(path, **args, simulated_fills=[{}])
            decision.write_text(json.dumps({**args, "no_trade_reason": "hold"}))
            self.assertEqual(ledger.main(["append", "--ledger", str(path), "--decision", str(decision)]), 0)
            original = path.read_text()
            first = ledger.read_forward_ledger(path)[0]
            last = ledger.append_forward_decision(path, **args, no_trade_reason="no change",
                                                  supersedes_record_id=first["record_id"])
            verify = ["verify", "--ledger", str(path), "--expected-head", last["record_sha256"]]
            self.assertEqual(ledger.main(verify), 0)
            path.write_text(original)
            with self.assertRaisesRegex(ValueError, "external digest"):
                ledger.main(verify)

    @patch.object(ledger, "_now", return_value=datetime(2026, 12, 11, 20, tzinfo=timezone.utc))
    def test_reject_unfrozen_backfilled_duplicate_and_modified_ledger(self, clock):
        with tempfile.TemporaryDirectory() as tmp:
            t = Path(tmp)
            path = t / "records.jsonl"
            args = dict(version_id="v1", trading_date="2026-12-11", input_sha256="0" * 64,
                        signal={"target": 0.5}, no_trade_reason="no change")
            with self.assertRaises(ValueError):
                ledger.append_forward_decision(path, **args)
            fp = ledger.freeze_strategy_version(t, version_id="v1", strategy_spec={"policy": "half"},
                                                cost_spec={"bps": 10}, benchmark_spec={"name": "QQQ"},
                                                eval_criteria={"months": 6}, git_commit="a" * 40)
            for date in ("2026-12-10", "2026-12-14"):
                with self.assertRaises(ValueError):
                    ledger.append_forward_decision(path, **{**args, "trading_date": date})
            ledger.append_forward_decision(path, **args)
            with self.assertRaises(ValueError):
                ledger.append_forward_decision(path, **args)
            with self.assertRaises(ValueError):
                ledger.append_forward_decision(path, **args, supersedes_record_id="absent")
            original = path.read_text()
            path.write_text(original.replace("no change", "changed"))
            with self.assertRaises(ValueError):
                ledger.read_forward_ledger(path)
            path.write_text(original)
            fp.write_text(fp.read_text().replace("half", "full"))
            with self.assertRaises(ValueError):
                ledger.read_forward_ledger(path)

    def test_offline_rebuild_native_replay_and_tamper_detection(self):
        with tempfile.TemporaryDirectory() as tmp, patch("socket.socket.connect", side_effect=AssertionError("offline")):
            t = Path(tmp)
            dates = pd.bdate_range("2024-01-02", periods=360)
            sessions = dates[-45:]
            config_dir = t / "config"
            config_dir.mkdir()
            agent = json.loads((ENGINE / "config/agent.json").read_text(encoding="utf-8-sig"))
            agent.update(start=str(sessions[0].date()), end=str(sessions[-1].date()))
            (config_dir / "agent.json").write_text(json.dumps(agent))
            settings = json.loads((ENGINE / "config/baseline_settings.json").read_text(encoding="utf-8-sig"))
            settings.update(regime_min_names=1, regime_min_coverage=.5, regime_top_amount=1,
                            regime_window=20, regime_min_periods=20)
            (config_dir / "baseline_settings.json").write_text(json.dumps(settings))
            frozen, intraday = t / "policy", t / "intraday"
            frozen.mkdir()
            (intraday / "kline").mkdir(parents=True)
            pd.DataFrame({"date": sessions, "close_minute": 960}).to_parquet(intraday / "calendar.parquet")
            fold = {"fold_id": "sample", "train_start": str(sessions[0].date()),
                    "train_end": str(sessions[9].date()), "train_sessions": 10, "validation_sessions": 35,
                    "validation_start": str(sessions[10].date()), "validation_end": str(sessions[-1].date())}
            _, frozen_settings = runner.load_configuration(t, config_dir / "agent.json")
            protocol = {"candidates": runner.candidates_v4(), "folds": [fold], "version": "0.4",
                        "frozen_before_any_new_candidate_replay": True,
                        "settings": runner.clean_json(runner.asdict(frozen_settings))}
            (frozen / "protocol.json").write_text(json.dumps(protocol))
            selections = {"primary": [{**fold, "procedure": "primary", "candidate_id": "f100",
                                       "parameters": {"multiplier": 1.}}]}
            (frozen / "selected_parameters.json").write_text(json.dumps(selections))
            summary = {**fold, "version": "0.4", "protocol_sha256": pit.sha256_file(frozen / "protocol.json"),
                       "folds": [fold], "selections": selections}
            (frozen / "summary.json").write_text(json.dumps(summary))
            panel = []
            x = np.arange(len(dates))
            for code, slope in (("US.QQQ", 0.01), ("US.A", -.18), ("US.B", .01), ("US.OUT", .20)):
                price = 150 + x * slope + 3 * np.sin(x / 3)
                panel.append(pd.DataFrame({"code": code, "date": dates, "open": price, "close": price,
                                           "high": price + 1, "low": price - 1, "volume": 10000}))
            pd.concat(panel).to_csv(t / "prices.csv", index=False)
            bars = pd.DatetimeIndex([day + pd.Timedelta(minutes=m) for day in sessions for m in range(575, 961, 5)])
            for code in ("US.A", "US.B"):
                frame = pd.DataFrame({"code": code, "bar_end": bars, "open": 100., "close": 100., "low": 99.,
                                      "high": 101., "volume": 1000., "turnover": 100000.})
                frame.to_parquet(intraday / "kline" / f"{code.replace('.', '_')}.parquet")
            (t / "membership.csv").write_text("code,start,end\nUS.A,2024-01-02,\nUS.B,2024-01-02,\n")
            (t / "halts.csv").write_text("code,date\nUS.A,2024-01-04\n")
            (t / "renames.csv").write_text("old_code,new_code,effective_date\n")
            (t / "signals.csv").write_text("date,code,first_available_at\n2024-01-02,US.A,2024-01-05T19:30:00Z\n")
            snapshot = t / "snapshot"
            pit.main(["--membership", str(t / "membership.csv"), "--prices", str(t / "prices.csv"),
                      "--signals", str(t / "signals.csv"), "--halts", str(t / "halts.csv"),
                      "--renames", str(t / "renames.csv"), "--out-dir", str(snapshot)])
            manifest = runner._snapshot(snapshot)
            self.assertEqual(len(manifest["inputs"]), 5)
            self.assertEqual(manifest["stats"]["signals_after_cutoff"], 1)
            output = t / "new-replay"
            rates = t / "rates.csv"
            pd.DataFrame({"date": dates, "DGS3MO": 3.0}).to_csv(rates, index=False)
            report = runner.replay(snapshot, frozen, intraday, output, config_root=t, risk_free=rates, n_boot=5)
            self.assertTrue(report["common_bootstrap"]["passed"])
            self.assertEqual(report["comparison"]["aligned_sessions"], 35)
            self.assertEqual(len(pd.read_csv(output / "fixed_half/validation_curve.csv")), 35)
            aligned = pd.read_csv(output / "risk_free_aligned.csv")
            self.assertTrue((aligned.available_date < aligned.date).all())
            self.assertEqual(report["comparison"]["risk_free"], "supplied_aligned_daily")
            scores = pd.read_parquet(output / "data/strategy/scored.parquet")
            self.assertEqual(set(scores.code), {"US.A", "US.B"})
            self.assertFalse((scores.code.eq("US.A") & scores.date.eq(pd.Timestamp("2024-01-04"))).any())
            self.assertGreater(len(pd.read_csv(output / "primary/fills.csv")), 0)
            self.assertIn("data/factors/daily.parquet", report["outputs_sha256"])
            self.assertTrue((output / "pit_replay_report.json").exists())
            first_execution = pd.read_csv(output / "baseline/fills.csv").iloc[0]
            (t / "halts.csv").write_text(f"code,date\n{first_execution.code},{first_execution.date}\n")
            suspended = t / "suspended"
            pit.main(["--membership", str(t / "membership.csv"), "--prices", str(t / "prices.csv"),
                      "--halts", str(t / "halts.csv"), "--out-dir", str(suspended)])
            with self.assertRaisesRegex(ValueError, "Execution on a halted session"):
                runner.replay(suspended, frozen, intraday, t / "invalid-fill", config_root=t, n_boot=1)
            selections["primary"][0]["candidate_id"] = "f050"
            (frozen / "selected_parameters.json").write_text(json.dumps(selections))
            with self.assertRaisesRegex(ValueError, "primary selections differ"):
                runner.replay(snapshot, frozen, intraday, t / "changed-policy", config_root=t, n_boot=1)
            (snapshot / "pit_prices.csv").write_text("altered")
            with self.assertRaisesRegex(ValueError, "snapshot changed"):
                runner.replay(snapshot, frozen, intraday, t / "other", config_root=t, n_boot=1)
