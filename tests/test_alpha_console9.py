"""Synthetic AppTest cases. No live registry, prices, account, external calls or worker."""
from __future__ import annotations

from copy import deepcopy
import json
import unittest
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest

from tests.test_alpha_ui import PRIVATE, RUN, study
from winter_agents.alpha_lab import insights, protocol, ui


def comparison(key, **extra):
    values = dict(key=key, net=.024, turnover=1.78, cost=.002, trades=35, drawdown=.03,
                  stress_net=.022, matched=True, stress_matched=True, control_net=.012,
                  control_trades=34, control_matched=True, control_stress_matched=True,
                  control_stress_net=.01, control_cost=.001, control_turnover=1.32, control_drawdown=.04)
    return {**values, **extra}


def phase9():
    report = study()
    cfg = protocol.checked(dict(mode="breakout", hypothesis="momentum", model="xgboost",
                                policy="combined", buffer_bps=24, fresh_only=True,
                                extras=["factors", "minute_audit"]))
    report.update(config=cfg, agenda=insights.agenda(cfg))
    report["portfolio"].update({
        key: dict(report["portfolio"]["lightgbm"], net=net, matched=True, unresolved=0,
                  rejected={}, stale_marks=0)
        for key, net in (("xgboost", .048), ("xgb_basic", .013), ("xgb_filtered", .024),
                         ("xgb_shuffled", -.01), ("xgb_filtered_shuffled", -.013))
    })
    report["portfolio"]["formula"].update(matched=True, unresolved=0, rejected={}, stale_marks=0)
    for name, bp in (("filtered_", -1.1), ("xgb_", 9.9), ("xgb_filtered_", -5.4)):
        report["learning"][name+"effects"] = [dict(feature="f_ret", importance=.8, folds=2)]
        report["learning"][name+"interactions"] = [dict(left="f_ret", right="f_range", interaction_bp=bp, folds=2)]
    report["diagnostics"] = dict(
        policy="combined", buffer_bps=24, regime_definition="使用入場前已知狀態。", trials=13,
        buffer_definition="設定正回報門檻及冷卻期。", ensemble_definition="只用已知的開發樣本。",
        regimes=[dict(state="up_calm", days=88, candidates=2950, labels=2830, trades=34, control_trades=33,
                      net=.024, control_net=.011, mean_bps=13.1, win_rate=.6, matched=True),
                 dict(state="unknown", days=5, matched=False, net=44.0, control_net=22.0)],
        policies=[comparison("standard"), comparison("regime", matched=False, net=77.),
                  comparison("buffer", stress_matched=False, stress_net=55.), comparison("combined")],
        ensemble=[comparison("equal"), comparison("dynamic", control_matched=False, control_net=88.)],
        fills=[comparison("open1m", control_stress_matched=False, control_stress_net=66.),
               comparison("vwap1m"), comparison(PRIVATE)])
    report["coverage"].update(
        factor_catalog=[dict(key="f_kalman", name="趨勢示例", source="kalman")],
        minute_audit=dict(status="partial", eligible=50, verified=43, unverified=7,
                          quarantined=6, delay_verified=39, vwap_verified=35,
                          missing_paths=4, recovered_paths=1, open1m_verified=44,
                          missing_legs={"entry": dict(missing=2, first_minute=1, complete_path=1),
                                        "exit": dict(missing=3, first_minute=2, complete_path=0)},
                          missing_5m=dict(complete=110, missing_one=8, missing_many=1, missing_all=3)))
    return report


class PhaseNine(unittest.TestCase):
    def setUp(self):
        tables = {k: dict(start="2016-01-04", end="2025-01-10", rows=1000)
                  for k in ("us_history", "us_universe", "us_sip_5m", "us_intraday_checks", "us_sip_1m")}
        self.state = dict(ready=True, state="idle", history=[], inventory=dict(tables=tables),
                          available_models=["lightgbm", "xgboost", "ridge", "elastic"])
        self.api = Mock()
        self.api.status.side_effect = lambda: deepcopy(self.state)
        self.api.start.return_value = RUN
        self.enterContext(patch.object(ui, "_api", return_value=self.api))

    def open(self, report=None):
        if report:
            self.state.update(state="completed", history=[dict(id=RUN, title="合成研究", state="completed")])
            self.api.report.return_value = report
        app = AppTest.from_string("from winter_agents.alpha_lab.ui import render\nrender()", default_timeout=25).run()
        self.good(app)
        return app

    def good(self, app):
        self.assertFalse(app.exception, [e.value for e in app.exception])
        self.assertFalse(app.error, [e.value for e in app.error])

    def test_default_and_configured_launch_have_no_implicit_actions(self):
        app = self.open()
        self.assertEqual(app.segmented_control(key="alpha_model").value, "lightgbm")
        self.assertEqual(app.pills(key="alpha_policy").value, "standard")
        self.assertFalse(app.checkbox(key="alpha_fresh").value)
        self.assertNotIn("alpha_buffer", {w.key for w in app.number_input})
        self.assertNotIn(ui.EXTRAS["minute_audit"], app.pills(key="alpha_extras").options)
        app.segmented_control(key="alpha_mode").set_value("breakout").run()
        app.segmented_control(key="alpha_model").set_value("xgboost")
        app.pills(key="alpha_theory").set_value("momentum")
        app.pills(key="alpha_policy").set_value("combined").run()
        self.assertEqual(app.number_input(key="alpha_buffer").value, 10)
        app.number_input(key="alpha_buffer").set_value(24)
        app.pills(key="alpha_extras").set_value(["factors", "minute_audit"])
        app.checkbox(key="alpha_fresh").check().run()
        self.good(app)
        self.assertTrue(any("不能視為獨立驗證" in c.value for c in app.caption))
        self.api.start.assert_not_called()
        app.button(key="alpha_run").click().run()
        self.good(app)
        self.api.start.assert_called_once_with(phase9()["config"])

    def test_switch_to_daily_drops_intraday_audit_and_inactive_threshold(self):
        app = self.open()
        app.segmented_control(key="alpha_mode").set_value("breakout").run()
        app.pills(key="alpha_policy").set_value("buffer").run()
        app.number_input(key="alpha_buffer").set_value(100)
        app.pills(key="alpha_extras").set_value(["minute_audit"]).run()
        app.pills(key="alpha_policy").set_value("regime")
        app.segmented_control(key="alpha_mode").set_value("daily").run()
        self.good(app)
        self.assertNotIn("alpha_buffer", {w.key for w in app.number_input})
        app.button(key="alpha_run").click().run()
        self.good(app)
        self.api.start.assert_called_once_with(protocol.checked(dict(policy="regime")))

    def test_xgboost_controls_and_training_probes_do_not_cross_families(self):
        report = phase9()
        app = self.open(report)
        versions = app.dataframe[0].value["版本"].tolist()
        self.assertEqual(versions[:3], [insights.MODELS[k] for k in
                         ("xgb_filtered", "formula", "xgb_filtered_shuffled")])
        self.assertEqual(app.metric[2].value, "+2.40%")
        app.segmented_control(key="alpha_report").set_value("signals").run()
        self.good(app)
        self.assertTrue(any("XGBoost" in m.value and "通過公式" in m.value for m in app.markdown))
        self.assertEqual(app.dataframe[0].value["預測交互差（基點）"].iloc[0], -5.4)
        report["config"]["hypothesis"] = "discovery"
        report["agenda"] = insights.agenda(report["config"])
        app.run()
        self.good(app)
        self.assertEqual(app.dataframe[0].value["預測交互差（基點）"].iloc[0], 9.9)
        del report["learning"]["xgb_effects"], report["learning"]["xgb_interactions"]
        app.run()
        self.good(app)
        self.assertTrue(any("沒有可核對的 XGBoost" in c.value for c in app.caption))
        self.assertFalse(any("預測交互差（基點）" in t.value.columns for t in app.dataframe))
        self.api.start.assert_not_called()

    def test_diagnostics_and_input_audits_are_read_only_and_skip_unverified_values(self):
        report = phase9()
        app = self.open(report)
        app.segmented_control(key="alpha_report").set_value("experiments").run()
        self.good(app)
        states, methods, ensemble, fills = [t.value for t in app.dataframe]
        self.assertEqual(states["主要貢獻 %"].iloc[0], 2.4)
        self.assertEqual(states["盈利交易 %"].iloc[0], 60.)
        self.assertTrue(states["主要貢獻 %"].isna().iloc[1])
        self.assertEqual(methods["總成交額／本金"].iloc[0], 1.78)
        self.assertTrue(methods["淨回報 %"].isna().iloc[1])
        self.assertTrue(methods["雙倍成本淨回報 %"].isna().iloc[2])
        self.assertIn("已登記", methods["方法"].iloc[3])
        self.assertTrue(ensemble["對照淨回報 %"].isna().iloc[1])
        self.assertEqual(len(fills), 2)
        self.assertTrue(fills["對照雙倍成本淨回報 %"].isna().iloc[0])
        self.assertEqual(fills["未完成核對"].iloc[0], "對照雙倍成本")
        self.assertNotIn(PRIVATE, str(fills.to_dict()))
        app.segmented_control(key="alpha_report").set_value("usage").run()
        self.good(app)
        tables = [t.value for t in app.dataframe]
        self.assertEqual(next(t for t in tables if "已核對" in t)["新增隔離標籤"].iloc[0], 6)
        self.assertEqual(next(t for t in tables if "路徑完整" in t)["路徑完整"].tolist(), [1, 0])
        self.assertTrue(any("4 筆候選事件" in c.value and "1 筆可完整核對" in c.value for c in app.text))
        self.assertEqual(next(t for t in tables if "擴展因子" in t)["資料來源"].iloc[0], "Kalman 局部趨勢")
        self.assertTrue(any("缺 2–4 分鐘 1 格" in c.value for c in app.caption))
        app.segmented_control(key="alpha_report").set_value("experiments").run()
        report["kind"] = "validation"
        app.run()
        self.good(app)
        self.assertNotIn("市場與交易", app.segmented_control(key="alpha_report").options)
        self.assertEqual(app.segmented_control(key="alpha_report").value, "compare")
        self.api.start.assert_not_called()
        self.api.validate.assert_not_called()

    def test_real_replay_and_diagnostics_render_from_a_synthetic_daily_panel(self):
        import numpy as np
        import pandas as pd
        from winter_agents.alpha_lab import diagnostics, events, replay
        days = pd.bdate_range("2020-02-03", periods=160)
        cfg = protocol.checked(dict(hypothesis="momentum", model="xgboost", policy="buffer",
                                    start=days[0].date().isoformat(), end=days[-1].date().isoformat(),
                                    horizon=1, limit=8, train_days=80, folds=2, cost_bps=10))
        d = np.repeat(np.arange(len(days)), 8)
        s = np.tile(np.arange(8), len(days))
        prices = 10 + .012 * d + .13 * s
        panel = pd.DataFrame(dict(day=days[d], symbol=s.astype(str), member=True, volume=100.,
                                  open=prices, close=prices + .01, f_mom20=np.where(d % 4 < 2, .03, -.02),
                                  f_vol20=np.where(d == 88, np.nan, .01 + .02 * (d % 7 == 1))))
        frame = events.daily(panel, cfg, ["f_mom20", "f_vol20"])
        scores = pd.DataFrame(dict(fold=np.where(d < 80, 0, np.where(d < 120, 1, 2)),
                                   xgb_filtered=.01, filtered=.012, formula=frame.formula, raw=1.))
        plan = insights.agenda(cfg)
        books, _ = replay.compare(frame, panel, scores, (), cfg, plan)
        audit = diagnostics.summarize(frame, panel, scores, (), cfg, plan, books)
        doc = study()
        doc.update(config=cfg, agenda=plan, portfolio=books, diagnostics=audit)
        doc["coverage"].update(selected_symbols=8, sessions=160, requested_symbols=8, witness_symbols=0)
        app = self.open(json.loads(protocol.encode(doc)))
        app.segmented_control(key="alpha_report").set_value("experiments").run()
        self.good(app)
        states, policies, ensembles, execution = [table.value for table in app.dataframe]
        self.assertEqual(states["日數"].sum(), 80)
        self.assertEqual(states["已平倉"].sum(), books["xgb_filtered"]["trades"])
        self.assertEqual(len(policies), 4)
        self.assertEqual(len(ensembles), 2)
        self.assertEqual(policies["淨回報 %"].iloc[1], round(books["xgb_filtered"]["net"] * 100, 2))
        self.assertEqual(policies["對照總成交額／本金"].iloc[1], round(books["formula"]["turnover"], 2))
        self.assertEqual(execution["冷卻期間跳過"].iloc[1], books["xgb_filtered"]["cooldown_skips"])
        self.assertEqual(len(execution), 6)
        self.api.start.assert_not_called()

    def test_linkage_shows_only_counts_and_reused_cohort_is_not_labeled_fresh(self):
        doc = phase9()
        doc["coverage"].update(cohort_source=PRIVATE, linkage={
            "form4_verified_symbols": 13, "cusip_ambiguous_symbols": 2, "xbrl_mismatch_rows": 30,
            "linked_13f_filings": 6, PRIVATE: 99, "xbrl_conflict_accessions": PRIVATE})
        app = self.open(doc)
        app.segmented_control(key="alpha_report").set_value("usage").run()
        self.good(app)
        self.assertTrue(any("沿用來源研究" in c.value for c in app.caption))
        self.assertFalse(any("首次選股排除" in c.value for c in app.caption))
        linkage = next(t.value for t in app.dataframe if "核對項目" in t.value)
        self.assertEqual(linkage["數量"].sum(), 51)
        self.assertNotIn(PRIVATE, str(linkage.to_dict()) + str([c.value for c in app.caption]))
        self.api.start.assert_not_called()

    def test_partial_minute_audit_blocks_offline_actions_even_if_books_settle(self):
        doc = phase9()
        doc.update(version=protocol.VERSION, research_only=True, engine="f"*64, protocol_hash="a"*64,
                   signature="b"*64, cloud=False, execution_authorized=False)
        self.enterContext(patch.object(protocol, "engine_hash", return_value=doc["engine"]))
        app = self.open(doc)
        self.assertFalse(app.text_area)
        self.assertFalse(any((b.key or "").startswith("alpha_try_") for b in app.button))
        self.api.start.assert_not_called()

    def test_validation_and_offline_previews_describe_the_current_model_and_rule(self):
        from winter_agents.continuous import alpha_exchange
        doc = phase9()
        doc.update(version=protocol.VERSION, research_only=True, engine="f" * 64, protocol_hash="a" * 64,
                   signature="b" * 64, cloud=False, execution_authorized=False)
        doc["coverage"]["minute_audit"].update(status="available",verified=50,unverified=0,
                  quarantined=0,delay_verified=50,vwap_verified=50,open1m_verified=50,
                  missing_paths=0,recovered_paths=0,missing_legs={})
        doc["gate"].update(passed=True, reasons=[])
        self.enterContext(patch.object(protocol, "engine_hash", return_value=doc["engine"]))
        submit = self.enterContext(patch.object(alpha_exchange, "submit"))
        app = self.open(doc)
        self.assertTrue(app.button(key="alpha_validate_" + RUN).disabled)
        self.assertTrue(any("XGBoost" in t.value and "24 基點" in t.value for t in app.text))
        for code, label in (("switch_lightgbm", "只把主要模型改成 LightGBM"),
                            ("test_policy_standard", "只改用原規則")):
            reply = json.dumps(dict(source=doc["protocol_hash"], action=code))
            app.text_area(key="alpha_reply_" + RUN).input(reply).run()
            self.good(app)
            self.assertTrue(any(label in t.value for t in app.text))
            self.assertIn("alpha_try_" + RUN, {b.key for b in app.button})
        self.api.validate.assert_not_called()
        self.api.start.assert_not_called()
        submit.assert_not_called()

    def test_old_versions_keep_the_original_result_with_no_new_research_actions(self):
        report = study()
        report["config"] = {k:v for k,v in report["config"].items()
                            if k not in ("policy", "buffer_bps", "model", "fresh_only")}
        report["gate"]["passed"] = True
        report.update(insights=dict(findings=["舊版樣本的原始判斷"], warnings=[]))
        with patch.object(insights, "summarize", side_effect=AssertionError("unexpected reinterpretation")), \
                patch.object(ui, "_exchange") as exchange:
            for version in ("alpha-8.1", "alpha-8.2"):
                report["version"] = version
                app = self.open(report)
                self.assertTrue(any("舊版樣本" in t.value for t in app.text))
                self.assertNotIn("alpha_validate_" + RUN, {b.key for b in app.button})
                app.segmented_control(key="alpha_report").set_value("next").run()
                self.good(app)
                self.assertNotIn("alpha_follow", {b.key for b in app.button})
            exchange.assert_not_called()
        self.api.start.assert_not_called()
        self.api.validate.assert_not_called()

    def test_follow_up_only_prefills_model_and_policy(self):
        doc = study()
        lesson = insights.summarize(doc)
        lesson["next"] = dict(model="xgboost", policy="buffer")
        with patch.object(insights, "summarize", return_value=lesson):
            app = self.open(doc)
            app.segmented_control(key="alpha_report").set_value("next").run()
            app.button(key="alpha_follow").click().run()
            self.good(app)
        self.assertEqual(app.segmented_control(key="alpha_model").value, "xgboost")
        self.assertEqual(app.pills(key="alpha_policy").value, "buffer")
        self.assertEqual(app.number_input(key="alpha_rounds").value, 1)
        self.api.start.assert_not_called()
