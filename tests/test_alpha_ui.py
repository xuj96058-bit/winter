"""Synthetic only. Exercise the existing console and the protected research bridge."""
from __future__ import annotations

from copy import deepcopy
from datetime import date
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import Mock, patch

from streamlit.testing.v1 import AppTest

from winter_agents.alpha_lab import insights, protocol, ui
from winter_agents.continuous import agenda as legacy, planner


RUN = "a8-example"
PRIVATE = "sk-nonexistent-key-do-not-display"


def study():
    portfolio = {}
    for name, net in (("raw", .015), ("simple", .011), ("formula", .018), ("lightgbm", .035),
                      ("filtered", .028), ("basic", .02), ("shuffled", -.005)):
        portfolio[name] = dict(net=net, gross=net + .003, cost=.003, stress_net=net - .003,
                               drawdown=.03, trades=50, concentration=.25, positive_folds=2,
                               witness_net=-.12)
    fold = dict(fold=1, status="ok", test_start="2017-02-02", test_end="2017-05-30",
                train_start="2016-01-04", label_end="2017-01-31", embargo="2017-02-01", train_rows=9000,
                test_rows=3000, purged_rows=5, train_symbols=38, formula_available=110, formula_pass=56,
                features=["f_vol20"], excluded={"f_volume": "sparse"}, fitted=["lightgbm"])
    coverage = dict(requested_symbols=48, selected_symbols=48, initial_universe=650, member_rows=24000,
                    train_symbols=38, witness_symbols=10, priced_member_rows=23000,
                    eligible_rows=19000, labels=17000, exclusions={"protected": 17, "limit": 585},
                    warmup_start="2015-04-01", warmup_sessions=180, sessions=630,
                    features=["f_vol20", "f_volume"], feature_rows={"f_vol20": 18705, "f_volume": 7},
                    extras={"13f": {"rows": 0, "status": "unavailable", "reason": "識別碼無法對應。"}})
    learning = dict(folds=[dict(fold, fold=i) for i in (1, 2, 3)],
                    effects=[dict(feature="f_vol20", importance=.7, folds=3)],
                    interactions=[dict(left="f_vol20", right="f_volume", interaction_bp=1.2, folds=1)],
                    regimes=[dict(fold=1, feature="f_vol20", state="high", rows=76, net_bp=3.)],
                    metrics={"lightgbm": {"scored": 110, "labeled": 105, "rank_ic": .02}},
                    witness_metrics={"lightgbm": {"scored": 30, "labeled": 28, "rank_ic": -.01}})
    return dict(id=RUN, title="測試研究", state="completed", kind="development",
                config=protocol.checked({}), coverage=coverage,
                learning=learning, portfolio=portfolio, warnings=[], origin="直接設定",
                gate=dict(passed=False, reasons=["區間尚未排除零。"], lower_excess=-.004,
                          p_adjusted=1., trials=107, dsr=dict(probability=.78), pbo=dict(probability=.6)),
                decay=[dict(horizon=1, rows=250, mean_net=.001)])


class ResearchBridge(unittest.TestCase):
    def test_paired_mechanisms_are_fixed_before_reading_any_performance(self):
        for theory in insights.THEORIES:
            item = study()
            cfg = item["config"]
            cfg["hypothesis"] = theory
            fixed = insights.agenda(cfg)
            pair = ("lightgbm", "basic") if theory == "discovery" else ("filtered", "formula")
            self.assertEqual((fixed["primary"], fixed["control"]), pair)
            self.assertEqual(insights.summarize(item)["outcome"], "supported")
            item["portfolio"][fixed["control"]]["drawdown"] = .01
            item["portfolio"]["ridge"] = dict(net=.99, trades=60, drawdown=0)
            self.assertEqual(insights.summarize(item)["outcome"], "rejected")
            item["portfolio"][fixed["control"]]["trades"] = 0
            self.assertEqual(insights.summarize(item)["outcome"], "insufficient")
            self.assertFalse(insights.proposals(item))
            self.assertEqual(insights.agenda(cfg), fixed)

    def test_training_probe_and_cost_diagnosis_cannot_change_controls_or_execute(self):
        report = study()
        lesson = insights.summarize(report)
        self.assertEqual(lesson["next"], {"hypothesis": "liquidity"})
        report["learning"]["effects"][0].update(feature="f_drawdown")
        self.assertEqual(insights.summarize(report)["next"], {"hypothesis": "reversion"})
        report["portfolio"]["lightgbm"]["stress_net"] = -.001
        self.assertEqual(insights.summarize(report)["next"], {"horizon": 10})
        report["config"]["mode"] = "breakout"
        self.assertNotIn("horizon", insights.summarize(report)["next"])
        self.assertEqual(insights.proposals(report)[0]["family"], "hold")
        report["portfolio"]["lightgbm"]["net"] = float("nan")
        self.assertFalse(insights.proposals(report))

    def test_external_strings_and_cross_symbol_outcomes_do_not_change_next_hypothesis(self):
        report = study()
        altered = deepcopy(report)
        altered.update(warnings=[PRIVATE], agenda=PRIVATE, title=PRIVATE, validation=PRIVATE, final=PRIVATE,
                       insights={"next": {"cloud": True, "cost_bps": 0}}, decay=[dict(mean_net=99)])
        altered["learning"]["effects"].append(dict(feature=PRIVATE, importance=1.))
        altered["learning"]["witness_metrics"] = {PRIVATE: "do not use"}
        altered["portfolio"]["lightgbm"]["witness_net"] = 9.
        altered["gate"]["passed"] = not altered["gate"]["passed"]
        for method in [insights.summarize, insights.proposals]:
            self.assertEqual(method(report), method(altered))
            self.assertNotIn(PRIVATE, str(method(altered)))
        [proposal] = insights.proposals(altered)
        for key, domain in legacy._FIELDS.items():
            self.assertIn(proposal[key], domain)
        self.assertNotEqual(proposal["anchor"], proposal["context"])
        self.assertTrue(planner.key(proposal))
        self.assertTrue(planner.prompt(proposal))
        self.assertEqual(proposal["generator"], "local")
        for state in ("stopped", "running", "queued", "failed"):
            self.assertFalse(insights.proposals(dict(report, state=state)))
        frozen = dict(report, kind="validation")
        self.assertFalse(insights.proposals(frozen))
        self.assertFalse(insights.summarize(frozen)["next"])


class AlphaConsole(unittest.TestCase):
    def setUp(self):
        self.data = dict(state="idle", message="", ready=True, history=[], progress=0.0, active_id=None,
                         available_models=["ridge", "elastic", "lightgbm", "xgboost"],
                         inventory=dict(tables={"us_history": dict(start="2004-01-02", end="2026-09-30", rows=1000)}))
        self.api = Mock()
        self.api.status.side_effect = lambda: deepcopy(self.data)
        self.api.report.return_value = study()
        self.enterContext(patch.object(ui, "_api", return_value=self.api))

    def open(self):
        app = AppTest.from_string("from winter_agents.continuous.ui import show\nshow(standalone=True)",
                                  default_timeout=25)
        app.session_state["cr_page"] = "alpha"
        return app.run()

    def good(self, app):
        self.assertFalse(app.exception, [x.value for x in app.exception])
        self.assertFalse(app.error, [x.value for x in app.error])

    def completed(self):
        row = dict(id=RUN, state="completed", title="多股研究", created=1720000000)
        self.data.update(state="completed", history=[row], progress=1.0, active_id=None)

    def test_open_and_view_sources_do_not_start_or_touch_reports(self):
        app = self.open()
        self.good(app)
        self.assertEqual(app.number_input(key="alpha_limit_daily").value, 48)
        self.assertIn("alpha_run", {b.key for b in app.button})
        app.segmented_control(key="alpha_view").set_value("資料來源").run()
        self.good(app)
        self.assertEqual(app.dataframe[0].value["原始筆數"].iloc[0], 1000)
        self.api.start.assert_not_called()
        self.api.report.assert_not_called()
        self.api.stop.assert_not_called()

    def test_start_stop_and_finish_in_a_later_session(self):
        def start(cfg):
            self.assertEqual(cfg, protocol.DEFAULTS)
            self.data.update(state="running", active_id=RUN, progress=.25)
            return RUN
        self.api.start.side_effect = start
        app = self.open()
        app.button(key="alpha_run").click().run()
        self.good(app)
        self.assertEqual(app.progress[0].value, 25)
        self.assertEqual(self.api.start.call_count, 1)
        self.assertNotIn("alpha_run", {b.key for b in app.button})
        self.api.stop.side_effect = lambda **kw: self.data.update(state="stopping")
        app.button(key="alpha_stop_" + RUN).click().run()
        self.good(app)
        self.api.stop.assert_called_once_with(expected_id=RUN)
        self.assertTrue(app.button(key="alpha_stop_" + RUN).disabled)
        self.completed()
        app.run()
        self.good(app)
        self.api.report.assert_called_with(RUN)
        self.assertEqual(app.metric[2].value, "+3.50%")
        self.assertEqual(self.api.start.call_count, 1)

    def test_breakout_bounds_custom_cost_and_no_retry_of_uncertain_action(self):
        app = self.open()
        app.segmented_control(key="alpha_mode").set_value("breakout").run()
        self.assertNotIn("alpha_run", {b.key for b in app.button})
        self.assertTrue(any("五分鐘" in t.value for t in app.warning))
        self.data["inventory"]["tables"].update(us_sip_5m={}, us_intraday_checks={})
        app.run()
        app.date_input(key="alpha_start_breakout").set_value(date(2017, 1, 3)).run()
        app.number_input(key="alpha_limit_breakout").set_value(80)
        app.number_input(key="alpha_rounds").set_value(4)
        app.number_input(key="alpha_cost").set_value(30)
        app.checkbox(key="alpha_agenda").check().run()
        app.pills(key="alpha_extras").set_value(["30m", "13f"]).run()
        self.api.start.side_effect = ValueError(PRIVATE)
        app.button(key="alpha_run").click().run()
        self.assertFalse(app.exception)
        self.assertTrue(app.error)
        self.assertNotIn(PRIVATE, app.error[0].value)
        cfg = self.api.start.call_args.args[0]
        self.assertEqual(cfg, protocol.checked(dict(mode="breakout", start="2017-01-03",
                                                   limit=80, rounds=4, cost_bps=30,
                                                   use_agenda=True, extras=["30m", "13f"])))
        app.run()
        self.api.start.assert_called_once()

    def test_closed_missing_data_can_read_reports_and_explanations(self):
        self.completed()
        self.data.update(ready=False, inventory={}, message="未安裝數據中心。")
        self.api.report.return_value["warnings"] = [PRIVATE]
        app = self.open()
        self.good(app)
        self.assertTrue(app.warning)
        self.assertEqual(len(app.get("download_button")), 1)
        for section in ("usage", "timing", "signals", "next"):
            app.segmented_control(key="alpha_report").set_value(section).run()
            self.good(app)
            self.assertNotIn(PRIVATE, [x.value for x in app.text])
            if section == "timing":
                app.pills(key="alpha_diagnostic").set_value("witness_metrics").run()
                self.good(app)
                self.assertEqual(app.dataframe[-1].value["已評分"].iloc[0], 30)
        self.assertNotIn("alpha_follow", {b.key for b in app.button})
        self.api.start.assert_not_called()

    def test_recorded_provenance_only_and_intraday_counts_use_events(self):
        self.completed()
        report = self.api.report.return_value
        report["config"]["mode"] = "breakout"
        report["coverage"].update(version="1" * 64, features=["f_vol20", "f_break"],
            tables={"us_sip_5m": {"sha256": "d" * 64, "version": "f" * 64, "provider": PRIVATE},
                    PRIVATE: {"sha256": PRIVATE}})
        for fold in report["learning"]["folds"]:
            fold["views"] = {
                "all": dict(features=["f_vol20"], available_rows=1000, fit_rows=880),
                "filtered": dict(features=["f_break"], available_rows=450, fit_rows=425),
                "basic": dict(error="樣本偏少", available_rows=7)}
        report.update(versions={"lightgbm": "4.6.0", "xgboost": PRIVATE}, engine=PRIVATE)
        app = self.open()
        app.segmented_control(key="alpha_report").set_value("usage").run()
        self.good(app)
        rows = [df.value for df in app.dataframe]
        self.assertTrue(any("有值的候選事件" in df.columns for df in rows))
        self.assertEqual(rows[-1]["資料指紋"].tolist(), ["d" * 12])
        self.assertEqual(rows[-3]["實際訓練筆數"].iloc[1], 425)
        self.assertEqual(rows[-2]["採用段數"].tolist(), [3, 0])
        app.pills(key="alpha_feature_set_" + RUN).set_value("filtered").run()
        self.good(app)
        self.assertEqual(app.dataframe[-2].value["採用段數"].tolist(), [0, 3])
        self.assertIn("LightGBM 4.6.0", str([item.value for item in app.caption]))
        self.assertNotIn(PRIVATE, str([df.to_dict() for df in rows] + [item.value for item in app.caption] +
                                      [item.value for item in app.text]))
        self.api.start.assert_not_called()

    def test_follow_up_fills_settings_never_starts_by_clicking(self):
        self.completed()
        self.api.report.return_value["rounds"] = [
            dict(hypothesis="discovery", net=.01, control_net=.05, trades=52, passed=False,
                 reason="固定對照", primary="lightgbm", control="basic", horizon=5),
            dict(hypothesis="liquidity", net=.04, control_net=.01, trades=70, passed=True,
                 reason="流動性", primary="filtered", control="formula", horizon=5)]
        app = self.open()
        app.segmented_control(key="alpha_report").set_value("next").run()
        self.assertEqual(len(app.dataframe[0].value), 2)
        app.button(key="alpha_follow").click().run()
        self.good(app)
        self.assertEqual(app.pills(key="alpha_theory").value, "liquidity")
        self.assertEqual(app.number_input(key="alpha_rounds").value, 1)
        self.assertFalse(app.checkbox(key="alpha_agenda").value)
        self.api.start.assert_not_called()

    def test_filtered_probes_and_label_shuffle_follow_the_primary_comparison(self):
        self.completed()
        self.enterContext(patch.dict(insights.MODELS, filtered_shuffled="公式內打亂標籤"))
        report = self.api.report.return_value
        report["config"].update(hypothesis="momentum")
        report["portfolio"]["filtered_shuffled"] = dict(net=.001, trades=13, matched=True)
        app = self.open()
        self.good(app)
        self.assertIn("公式內打亂標籤", app.dataframe[0].value["版本"].tolist())
        app.segmented_control(key="alpha_report").set_value("signals").run()
        self.good(app)
        self.assertTrue(any("沿用全樣本" in t.value for t in app.caption))
        self.assertEqual(app.dataframe[0].value["預測交互差（基點）"].iloc[0], 1.2)
        report["learning"].update(filtered_effects=[dict(feature="f_ret", importance=.8, folds=1)],
            filtered_interactions=[dict(left="f_ret", right="f_mom5", interaction_bp=-7.5, folds=1)])
        app.run()
        self.good(app)
        self.assertTrue(any("主要特徵" in t.value and "通過公式" in t.value for t in app.markdown))
        self.assertEqual(app.dataframe[0].value["預測交互差（基點）"].iloc[0], -7.5)
        report["config"].update(hypothesis="discovery")
        app.run()
        self.good(app)
        self.assertEqual(app.dataframe[0].value["預測交互差（基點）"].iloc[0], 1.2)
        self.api.start.assert_not_called()

    def test_validation_requires_passed_gate_explicit_confirmation_and_separate_click(self):
        self.completed()
        cfg = self.api.report.return_value
        app = self.open()
        self.assertNotIn("alpha_validate_" + RUN, {b.key for b in app.button})
        cfg["gate"].update(passed=True, reasons=[])
        app.run()
        self.good(app)
        self.assertTrue(app.button(key="alpha_validate_" + RUN).disabled)
        app.checkbox(key="alpha_confirm_" + RUN).check().run()
        self.api.validate.assert_not_called()
        self.api.validate.side_effect = ValueError("沒有未使用資料。")
        app.button(key="alpha_validate_" + RUN).click().run()
        self.api.validate.assert_called_once_with(RUN)
        self.assertIn("未使用", app.error[0].value)
        cfg["validated_by"] = "spent"
        app.run()
        self.good(app)
        self.assertNotIn("alpha_validate_" + RUN, {b.key for b in app.button})
        self.api.validate.assert_called_once()
        self.api.start.assert_not_called()

    def test_validation_report_never_offers_planner_or_repeat(self):
        self.completed()
        report = self.api.report.return_value
        report.update(kind="validation")
        report["config"]["folds"] = 1
        report["learning"].update(predictions={"lightgbm": 91, "basic": 89},
                                   witness_predictions={"lightgbm": 21, "basic": 18})
        report["portfolio"] = {k: v for k, v in report["portfolio"].items() if k in ("basic", "lightgbm")}
        report["gate"].update(passed=True, reasons=[])
        app = self.open()
        self.good(app)
        self.assertEqual(len(app.dataframe[0].value), 2)
        self.assertNotIn("復盤與下一題", app.segmented_control(key="alpha_report").options)
        self.assertNotIn("alpha_validate_" + RUN, {b.key for b in app.button})
        for section in ("usage", "timing"):
            app.segmented_control(key="alpha_report").set_value(section).run()
            self.good(app)
            self.assertNotIn("alpha_follow", {b.key for b in app.button})
        self.api.validate.assert_not_called()
        self.api.start.assert_not_called()
        self.assertEqual(app.dataframe[-1].value["原訓練組已評分"].tolist(), [91, 89])

    def test_bad_dates_hide_irreversible_actions_and_projection_is_bounded(self):
        app = self.open()
        app.date_input(key="alpha_end_daily").set_value(date(2016, 1, 8)).run()
        self.good(app)
        self.assertTrue(app.button(key="alpha_run").disabled)
        from winter_agents.alpha_lab.ui_report import _outcomes
        payload = study()
        payload["portfolio"]["filtered"]["log"] = PRIVATE
        payload["portfolio"]["filtered"]["trades"] = PRIVATE
        self.assertNotIn(PRIVATE, json.dumps(_outcomes(payload)))
        self.api.start.assert_not_called()

    def test_previous_round_of_partial_job_is_visible_but_cannot_progress(self):
        self.completed()
        self.data.update(state="stopped")
        self.data["history"][0].update(state="stopped", readable=True)
        self.api.report.return_value["gate"]["passed"] = True
        self.api.report.return_value["state"] = "stopped"
        app = self.open()
        self.good(app)
        self.assertTrue(app.dataframe)
        self.assertNotIn("alpha_validate_" + RUN, {b.key for b in app.button})
        app.segmented_control(key="alpha_report").set_value("next").run()
        self.good(app)
        self.assertNotIn("alpha_follow", {b.key for b in app.button})


class RegisteredConsole(unittest.TestCase):
    def setUp(self):
        from winter_agents.alpha_lab import registry, service
        root = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, WINTER_ISOLATED_TEST="1", WINTER_TEST_ROOT=str(root)))
        self.assertTrue(registry.path().resolve().is_relative_to(root.resolve()))
        self.launch = self.enterContext(patch.object(service, "_launch", side_effect=AssertionError("unexpected launch")))
        self.registry = registry
        self.api = Mock()
        self.api.report.side_effect = service.report

    def multi(self):
        registry = self.registry
        cfg = protocol.checked(dict(rounds=2))
        rid = registry.submit(cfg, "多輪測試", {})
        registry.claim(rid)
        summaries = []
        for i, hypothesis in enumerate(("discovery", "liquidity"), start=1):
            report = study()
            config = {**cfg, "hypothesis": hypothesis}
            plan = insights.agenda(config)
            report["gate"].update(passed=True, reasons=[])  # even a "passing" archival round stays locked
            books = report["portfolio"]
            for book in books.values():
                book.update(matched=True, unresolved=0)
            if i == 1:
                books["lightgbm"].update(matched=False, unresolved=1, net=.91, stress_matched=False)
                report["sensitivity"] = [dict(omit_feature="f_vol20", matched=False, net=.61, control_net=.11)]
            books["raw"].update(matched=False, unresolved=2)
            report["coverage"].update(selected_symbols=10 * i)
            a, b = plan["primary"], plan["control"]
            summaries.append(dict(hypothesis=hypothesis, horizon=config["horizon"], primary=a, control=b,
                                  net=books[a]["net"], control_net=books[b]["net"], trades=books[a]["trades"],
                                  passed=True, reason="測試", outcome="insufficient", trials=107))
            sig = registry.register(rid, i, dict(config=config, id=rid, agenda=plan, seal={}))
            curves = {k: [.001, .003, v["net"]] for k, v in books.items()}
            report.update(id=rid, config=config, agenda=plan, rounds=summaries, protocol_hash=sig,
                          trace=dict(days=["2017-02-02", "2017-02-03", "2017-02-06"], curves=curves))
            registry.save(rid, i, report, 107)
        registry.update(rid, "completed", "已完成。", 1.)
        self.api.status.return_value = dict(state="completed", ready=True, history=registry.summary())
        self.enterContext(patch.object(ui, "_api", return_value=self.api))
        return rid

    def test_select_signed_rounds_and_only_final_is_actionable(self):
        rid = self.multi()
        key = "alpha_round_" + rid
        app = AppTest.from_string("from winter_agents.alpha_lab.ui import render\nrender()", default_timeout=20).run()
        self.assertFalse(app.exception, [e.value for e in app.exception])
        self.assertFalse(app.error, [e.value for e in app.error])
        self.assertEqual(app.segmented_control(key=key).value, 2)
        self.assertEqual(app.metric[0].value, "20")
        self.assertTrue(app.button(key="alpha_validate_" + rid).disabled)
        app.selectbox(key="alpha_curve_" + rid).set_value("raw").run()
        self.assertTrue(any("圖中" in w.value and "原始對照" in w.value for w in app.warning))
        app.segmented_control(key=key).set_value(1).run()
        self.assertFalse(app.exception, [e.value for e in app.exception])
        self.assertTrue(any("原始紀錄" in i.value for i in app.info))
        self.assertEqual(app.metric[0].value, "10")
        self.assertEqual(app.metric[2].value, "不可評估")
        self.assertTrue(any("圖中" in w.value and "LightGBM" in w.value and "不能作為績效" in w.value
                            for w in app.warning))
        self.assertEqual(len(app.get("vega_lite_chart")), 1)
        table = app.dataframe[0].value.set_index("版本")
        self.assertIn("不能作為績效", table.loc["LightGBM", "估值及結算"])
        self.assertEqual(table.loc["LightGBM", "未平倉"], 1)
        self.assertIn("不能作為績效", app.dataframe[-1].value["估值及結算"].iloc[0])
        for section in ("usage", "timing", "signals", "next"):
            app.segmented_control(key="alpha_report").set_value(section).run()
            self.assertFalse(app.exception, [e.value for e in app.exception])
            self.assertFalse(app.error, [e.value for e in app.error])
            self.assertNotIn("alpha_follow", {b.key for b in app.button})
            self.assertNotIn("alpha_validate_" + rid, {b.key for b in app.button})
        self.assertEqual(len(app.dataframe[0].value), 1)
        app.segmented_control(key=key).set_value(2).run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.dataframe[0].value), 2)
        self.assertIn("不能作為績效", app.dataframe[0].value["估值及結算"].iloc[0])
        self.assertEqual(app.dataframe[0].value["估值及結算"].iloc[1], "完整")
        self.assertIn("alpha_follow", {b.key for b in app.button})
        self.assertTrue(app.button(key="alpha_validate_" + rid).disabled)
        self.assertEqual(len(self.registry.summary()), 1)
        self.api.start.assert_not_called()
        self.api.validate.assert_not_called()
        self.launch.assert_not_called()

    def test_archive_refuses_changed_content_after_service_verification(self):
        rid = self.multi()
        final = self.api.report(rid)
        self.api.report.side_effect = None
        self.api.report.return_value = final
        with self.registry.db(True) as con:
            con.execute("UPDATE stages SET body=? WHERE id=? AND n=1", (json.dumps({"id": rid}), rid))
        app = AppTest.from_string("from winter_agents.alpha_lab.ui import render\nrender()", default_timeout=20).run()
        self.assertFalse(app.exception)
        self.assertTrue(any("指紋" in e.value for e in app.error))
        self.assertFalse(app.metric)
        self.assertFalse(app.dataframe)
        self.api.validate.assert_not_called()
        self.launch.assert_not_called()

    def test_archive_rejects_misbound_job_protocol_round_and_config(self):
        rid = self.multi()
        with self.registry.db() as con:
            row = con.execute("SELECT s.body,p.body FROM stages s JOIN protocols p USING(id,n) "
                              "WHERE s.id=? AND s.n=1", (rid,)).fetchone()
        for defect in ("id", "config", "round_number", "prefix", "agenda"):
            with self.subTest(defect=defect):
                doc, plan = map(json.loads, row)
                if defect == "id":
                    plan["id"] = "al-" + "1" * 32
                elif defect == "config":
                    plan["config"]["cost_bps"] += 10
                elif defect == "agenda":
                    plan["agenda"]["primary"] = "raw"
                elif defect == "prefix":
                    doc["rounds"][0]["net"] = .9999
                n = 0 if defect == "round_number" else 1
                doc["protocol_hash"] = protocol.digest(plan)
                with self.registry.db(True) as con:
                    con.execute("UPDATE protocols SET n=?, signature=?, body=? WHERE id=? AND n<2",
                                (n, doc["protocol_hash"], protocol.encode(plan), rid))
                    con.execute("UPDATE stages SET n=?, signature=?, body=? WHERE id=? AND n<2",
                                (n, protocol.digest(doc), protocol.encode(doc), rid))
                final = self.api.report(rid)
                with self.assertRaisesRegex(ValueError, "指紋"):
                    ui._verified_rounds(final)
        self.launch.assert_not_called()

    def test_read_only_console_uses_real_registry_and_trace_but_no_market(self):
        registry = self.registry
        report = study()
        cfg = report["config"]
        rid = registry.submit(cfg, "多股測試", {})
        registry.claim(rid)
        sig = registry.register(rid, 1, {"config": cfg})
        curves = {k: [.001, .003, v["net"]] for k, v in report["portfolio"].items()}
        report.update(id=rid, protocol_hash=sig, trace=dict(days=["2017-02-02","2017-02-03","2017-02-06"], curves=curves),
                      sensitivity=[dict(omit_symbol=PRIVATE, control_net=.01, net=.02, matched=True, trades=10),
                                   dict(omit_feature="f_vol20", net=.02, control_net=.02, trades=15, matched=True)])
        registry.save(rid, 1, report, 107)
        registry.update(rid, "completed", "已完成。", 1.)
        app = AppTest.from_string("from winter_agents.alpha_lab.ui import render\nrender()", default_timeout=20).run()
        self.assertFalse(app.exception, [e.value for e in app.exception])
        self.assertFalse(app.error, [e.value for e in app.error])
        self.assertEqual(len(app.get("vega_lite_chart")), 1)
        app.selectbox(key="alpha_curve_" + rid).set_value("raw").run()
        self.assertFalse(app.exception)
        self.assertEqual(len(app.get("vega_lite_chart")), 1)
        self.assertNotIn(PRIVATE, str([df.value.to_dict() for df in app.dataframe]))
        self.assertTrue(any("78.0%" in t.value and "60.0%" in t.value for t in app.text))
        self.assertEqual(len(registry.summary()), 1)
        self.launch.assert_not_called()
