"""Independent checks of statistical admission and sample isolation. No real data."""

from unittest import TestCase
from unittest.mock import patch
import sqlite3
import copy
import json

import numpy as np

from winter_agents.alpha_lab import checks, protocol, insights, hub, independent
from winter_agents.continuous import samples
from winter_agents.strategy_rsi import journal


def experiment(n=384, hypothesis="discovery", *, xgb=False):
    """A hypothetical strong fixed signal, not the result of a backtest."""
    names = ("raw", "formula", "simple", "ridge", "elastic", "lightgbm", "filtered",
             "basic", "xgboost", "shuffled", "turnover", "filtered_shuffled",
             "xgb_basic", "xgb_filtered", "xgb_shuffled", "xgb_filtered_shuffled")
    cfg = protocol.checked({"hypothesis":hypothesis})
    plan = insights.agenda(cfg)
    if xgb:
        plan.update(primary="xgboost" if hypothesis=="discovery" else "xgb_filtered",
                    control="xgb_basic" if hypothesis=="discovery" else "formula")
    primary = plan["primary"]
    returns, books = {}, {}
    rng = np.random.default_rng(472)
    for j,key in enumerate(names):
        noise = rng.standard_normal(n)
        signal = .55 if key==primary else .04 + j*.003
        r = .004*((noise-noise.mean())/noise.std()+signal)
        returns[key] = r
        wealth = np.cumprod(1+r)
        dd = float(np.max(1-wealth/np.maximum.accumulate(np.r_[1.,wealth])[1:]))
        net = float(wealth[-1]-1.)
        books[key] = dict(net=net, gross=net+.03, drawdown=dd, active_names=6,
                          concentration=.35, matched=True, positive_folds=3,
                          rejected={}, trades=100, intents=100, turnover=12.,
                          unresolved=0, stale_marks=0,
                          delayed_net=net-.05, delayed_matched=True, delayed_trades=94,
                          higher_cost_net=net-.01, stress_net=net-.02, stress_matched=True,
                          stress_trades=100, stress_rejected={}, delayed_rejected={})
    def fit(name, number):
        return dict(predictions=15,rows=200,seed=number,
                    backend="xgboost" if name.startswith("xgb") else "lightgbm",
                    view="filtered" if "filtered" in name else "basic" if "basic" in name else "all",
                    ordinary_rows_sha256="9"*64, design_sha256="0"*64,
                    target_sha256=("1" if "shuffled" in name else "2")*64)
    learn = dict(trials=145, complete=True, effects=[dict(feature="f_gap",importance=.35)],
                 filtered_effects=[dict(feature="f_vol20",importance=.88)],
                 xgb_effects=[dict(feature="f_mom20",importance=.58)],
                 xgb_filtered_effects=[dict(feature="f_dfa",importance=.80)],
                 ordinary_score_sha256={primary:"a"*64},
                 folds=[dict(fold=i+1, status="ok", fitted=list(names), formula_pass=20,
                             fits={k:fit(k,i+1) for k in names})
                        for i in range(cfg["folds"])])
    sensitivity = [dict(matched=True, net=.03, control_net=.02, trades=72, control_trades=68,
                        changed=True, ordinary_score_sha256={primary:"b"*64},
                        trials=8, kind=key) for key in ("stock","feature")]
    sensitivity[0]["omit_symbol"] = "ABC"
    sensitivity[1]["omit_feature"] = {"filtered":"f_vol20","lightgbm":"f_gap","xgboost":"f_mom20",
                                      "xgb_filtered":"f_dfa"}[primary]
    return dict(state="completed", portfolio=books, config=cfg, agenda=plan,
                learning=learn, sensitivity=sensitivity, decay=[{}, {}, {}, {}]), returns


class StatisticalAdmission(TestCase):
    def test_synthetic_success_only_accepts_the_registered_research_contrast(self):
        report, returns = experiment()
        result = checks.gate(report, returns, 13)
        self.assertTrue(result["passed"], result["reasons"])
        self.assertFalse(result["execution_authorized"])
        self.assertTrue(result["research_only"])
        self.assertEqual(result["trials"], result["new_trials"] + 13)
        self.assertEqual(result["dsr"]["trial_count"], result["trials"])
        self.assertEqual(result["pbo"]["splits"], 70)
        self.assertGreaterEqual(result["dsr"]["probability"], .95)
        self.assertLess(result["pbo"]["probability"], .50)
        self.assertEqual(result, checks.gate(report, returns, 13))
        json.dumps(result, allow_nan=False)
        # Moving the report's declared primary below a control cannot pick the best of the others.
        report["portfolio"]["lightgbm"]["net"] = -.01
        report["portfolio"]["xgboost"]["net"] = 1.0
        self.assertFalse(checks.gate(report, returns, 13)["passed"])

    def test_trades_stress_concentration_and_retrain_conditions_are_binding(self):
        report, returns = experiment()
        for name,changes in [
            ("lightgbm", dict(trades=29)), ("lightgbm",dict(active_names=2)),
            ("lightgbm",dict(positive_folds=1)), ("lightgbm",dict(delayed_matched=False)),
            ("lightgbm",dict(delayed_net=0)), ("lightgbm",dict(stress_net=0)),
            ("lightgbm",dict(stress_matched=False)), ("lightgbm",dict(concentration=.66)),
            ("lightgbm",dict(rejected={"no_fill":1})), ("basic",dict(matched=False)),
            ("turnover",dict(matched=False)), ("shuffled",dict(trades=0)),
            ("turnover",dict(trades=0)), ("shuffled",dict(matched=False)),
            ("turnover",dict(rejected={"no_fill":1}))
        ]:
            altered = copy.deepcopy(report)
            altered["portfolio"][name].update(changes)
            with self.subTest(name=name, changes=changes):
                result = checks.gate(altered, returns, 0)
                self.assertFalse(result["passed"])
                self.assertTrue(result["reasons"])
        for key in ("matched","net"):
            altered = copy.deepcopy(report)
            altered["sensitivity"][0][key] = False if key == "matched" else -.01
            self.assertFalse(checks.gate(altered, returns, 0)["passed"])
        report["learning"]["folds"][1]["fitted"].remove("basic")
        self.assertFalse(checks.gate(report, returns, 0)["passed"])

    def test_filtered_gate_requires_a_complete_matched_placebo_from_the_same_population(self):
        report, returns = experiment(hypothesis="momentum")
        # The all-candidates model loses to its own placebo. This contrast is unrelated.
        self.assertLess(report["portfolio"]["lightgbm"]["net"],report["portfolio"]["shuffled"]["net"])
        result = checks.gate(report,returns,0)
        self.assertTrue(result["passed"],result["reasons"])
        report["portfolio"]["lightgbm"]["net"] = 2.
        for changes in (dict(trades=0),dict(matched=False),dict(rejected={"no_fill":1}),
                        dict(net=report["portfolio"]["filtered"]["net"])):
            altered = copy.deepcopy(report)
            altered["portfolio"]["filtered_shuffled"].update(changes)
            with self.subTest(changes=changes):
                result = checks.gate(altered,returns,0)
                self.assertFalse(result["passed"])
                self.assertTrue(any("打亂" in r for r in result["reasons"]))
        missing = copy.deepcopy(report)
        del missing["portfolio"]["filtered_shuffled"]
        self.assertFalse(checks.gate(missing,returns,0)["passed"])
        report["learning"]["folds"][1]["fits"]["filtered_shuffled"]["predictions"] -= 1
        self.assertFalse(checks.gate(report,returns,0)["passed"])

    def test_feature_ablation_is_bound_to_primary_gain_and_ordinary_score_change(self):
        for theory in ("discovery","reversion"):
            report, returns = experiment(hypothesis=theory)
            primary = report["agenda"]["primary"]
            other = "f_gap" if primary=="filtered" else "f_vol20"
            report["learning"]["score_sha256"] = {primary:"1"*64}
            report["sensitivity"][1]["score_sha256"] = {primary:"2"*64}
            for changes in (dict(changed=False), dict(omit_feature=other),
                            dict(ordinary_score_sha256={primary:"a"*64}),
                            dict(ordinary_score_sha256={"formula":"b"*64}),
                            dict(ordinary_score_sha256={})):
                altered = copy.deepcopy(report)
                altered["sensitivity"][1].update(changes)
                with self.subTest(primary=primary,changes=changes):
                    result = checks.gate(altered,returns,0)
                    self.assertFalse(result["passed"])
                    self.assertTrue(any("正增益" in r for r in result["reasons"]))
            key = "filtered_effects" if primary=="filtered" else "effects"
            report["learning"][key][0]["importance"] = 0.
            self.assertFalse(checks.gate(report,returns,0)["passed"])
            del report["learning"][key]
            self.assertFalse(checks.gate(report,returns,0)["passed"])

    def test_missing_or_scorable_only_outside_ordinary_group_cannot_admit_a_fold(self):
        report, returns = experiment()
        empty = copy.deepcopy(report)
        empty["learning"]["folds"] = []
        self.assertFalse(checks.gate(empty,returns,0)["passed"])
        for key in ("lightgbm", "basic"):
            altered = copy.deepcopy(report)
            altered["learning"]["folds"][1]["fits"][key].update(predictions=0,witness_predictions=100)
            self.assertFalse(checks.gate(altered,returns,0)["passed"])

    def test_identical_economic_paths_count_as_one_cscv_column_but_all_searches_count(self):
        report, returns = experiment()
        returns["simple"] = returns["lightgbm"].copy()
        result = checks.gate(report, returns, 0)
        self.assertIn("simple",result["omitted"])
        self.assertIn("lightgbm",result["candidates"])
        self.assertEqual(result["pbo"]["candidate_count"],len(returns)-1)
        self.assertEqual(result["dsr"]["trial_count"],result["trials"])
        self.assertGreater(result["trials"],report["learning"]["trials"])

    def test_incomplete_alternate_fills_do_not_enter_the_dispersion_estimate(self):
        report, returns = experiment()
        attempted = checks.gate(report, returns, 0)["trials"]
        report["portfolio"]["elastic"]["rejected"] = {"no_fill":1}
        actual = checks.gate(report, returns, 0)
        self.assertIn("elastic",actual["omitted"])
        self.assertEqual(actual["trials"],attempted)
        self.assertEqual(actual["pbo"]["candidate_count"],len(returns)-1)

    def test_circular_bootstrap_agrees_with_direct_sampling_including_partial_tail(self):
        x = np.random.default_rng(113).normal(.00025,.007,53)
        width, trials = 5, 7
        actual = checks.paired(x,trials,width)
        draws = actual["samples"]
        rng = np.random.default_rng(protocol.SEED)
        # Explicit list of trial returns, not the implementation's difference of prefix sums.
        results = []
        for start in range(0,draws,256):
            m = min(256,draws-start)
            a = rng.integers(len(x),size=(m,len(x)//width))
            b = rng.integers(len(x), size=m)
            full = x[(a[:,:,None]+np.arange(width)) % len(x)].reshape(m,-1)
            tail = x[(b[:,None]+np.arange(len(x)%width)) % len(x)]
            results.extend(np.hstack([full,tail]).mean(axis=1))
        one_sided = (1+np.count_nonzero(np.asarray(results)-x.mean() >= x.mean()))/(draws+1)
        self.assertAlmostEqual(actual["lower_excess"],float(np.quantile(results,.05)),places=13)
        self.assertAlmostEqual(actual["p_value"],one_sided)
        self.assertAlmostEqual(actual["p_adjusted"],min(1.,one_sided*trials))

    def test_resolution_cap_never_relaxes_the_multiple_testing_limit(self):
        # 100k simulated tail draws cannot demonstrate p < 0.05/5000.
        x = np.linspace(.025,.03,38)
        a = checks.paired(x,5_000,5)
        self.assertGreaterEqual(a["p_adjusted"],.05)
        self.assertGreater(a["p_value"],0.)

    def test_equal_sharpes_make_trial_dispersion_undefined_and_ties_are_not_wins(self):
        books = experiment()[0]["portfolio"]
        x = np.arange(160)*1e-5
        # Distinct paths, exactly equal Sharpe. DSR is undefined; CSCV consistently ties.
        s = checks.statistical({"lightgbm":x,"basic":2*x},books,"lightgbm",200,"basic",5)
        self.assertIsNone(s["dsr"])
        self.assertIn("undefined_trial_dispersion",s["errors"])
        self.assertEqual(s["pbo"]["probability"],1.)
        self.assertEqual(s["pbo"]["training_wins"],{"lightgbm":35.,"basic":35.})

    def test_rank_reversal_in_complementary_blocks_exposes_backtest_overfitting(self):
        books = experiment()[0]["portfolio"]
        x = np.r_[np.ones(80),-np.ones(80)]*.005+np.sin(np.arange(160))*.001
        s = checks.statistical({"lightgbm":x,"basic":-x},books,"lightgbm",200,"basic",5)
        self.assertGreaterEqual(s["pbo"]["probability"],.5)
        self.assertLess(s["dsr"]["probability"],.95)
        self.assertEqual(s["pbo"]["candidate_count"],2)
        self.assertGreaterEqual(s["p_adjusted"],.05)

    def test_short_constant_and_empty_returns_fail_closed(self):
        for r in (np.zeros(256),np.full(180,np.nan),np.arange(79)*.0001):
            report, returns = experiment(len(r))
            result = checks.gate(report,{k:(j+1)*r for j,k in enumerate(returns)},0)
            self.assertIsNone(result["dsr"])
            self.assertIsNone(result["pbo"])
            self.assertTrue(result["errors"])
            self.assertFalse(result["passed"])
            self.assertFalse(result["execution_authorized"])

    def test_missing_variation_in_four_of_eight_blocks_is_not_a_zero_pbo(self):
        report,_ = experiment()
        x = .001*np.sin(np.arange(160))
        y = np.zeros(160)
        y[:5] = .003
        s = checks.statistical({"lightgbm":x,"basic":y},report["portfolio"],"lightgbm",200,"basic",5)
        self.assertIsNone(s["pbo"])
        self.assertTrue(s["errors"])

    def test_witness_and_candidate_level_results_are_not_fed_into_next_ideas(self):
        report,_ = experiment()
        proposal = insights.proposals(report)
        summary = insights.summarize(report)
        for key in ("metrics","witness_metrics"):
            report["learning"][key] = {name:dict(rank_ic=1.,positive_net_bp=100)
                                       for name in report["portfolio"]}
        for box in report["portfolio"].values():
            box.update(witness_net=30.,witness_trades=99)
        self.assertEqual(summary,insights.summarize(report))
        self.assertEqual(proposal,insights.proposals(report))


class AdmissionAndOwnership(TestCase):
    names = {name:"2016-01-04" for name in
             ("AA","BB","CC","DD","EE","FF","GG","HH","II","JJ","KK","LL")}

    def test_warmup_blocks_reserved_final_unknown_and_old_ticker_vintages(self):
        names = {**self.names,"QQ-A":"2016-01-04","QQ.A~201001":"2016-01-04"}
        for role in ("reserved_train","reserved_validation","forward","final","old_final",
                     "lab_final","witness","unknown","validation","old_validation"):
            history = [dict(symbol="QQ.A", role=role,lo="2014-01-01",hi="2015-05-01"),
                       dict(symbol="QQ-A", role="train",lo="2015-05-01",hi="2017-01-01")]
            chosen,witness,details = protocol.choose(names,"2015-05-01","2017-01-01",history,48)
            self.assertEqual(set(chosen),set(self.names))
            self.assertTrue(set(witness).issubset(chosen))
            self.assertEqual(details["exclusions"]["protected"],2)
        # A disjoint prior date permits reuse, but aliases cannot enter twice.
        chosen,_,details = protocol.choose(names,"2015-05-02","2017-01-01",history,48)
        self.assertEqual(len(chosen),len(self.names)+1)
        self.assertEqual(details["exclusions"]["ambiguous_ticker"],1)

    def test_later_members_do_not_change_existing_witness_or_displace_admissions(self):
        args = ("2015-05-01","2017-01-01",[])
        mixed = dict(reversed(list(self.names.items())))
        more = {**mixed, "XXX":"2016-11-01", "YYY":"2016-11-01"}
        old = protocol.choose(self.names,*args,9)
        new = protocol.choose(more,*args,9)
        self.assertEqual(old[:2],new[:2])
        self.assertEqual(old[2]["selection"],new[2]["selection"])
        open_old = protocol.choose(self.names,*args,48)
        open_new = protocol.choose(more,*args,48)
        self.assertEqual(set(open_new[1]) & set(open_old[0]),set(open_old[1]))

    def setUp(self):
        db = sqlite3.connect(":memory:")
        self.db = db
        self.addCleanup(db.close)
        db.row_factory = sqlite3.Row
        for table in ("seen","a3_external","a3_holds"):
            db.execute(f"CREATE TABLE {table} (run TEXT, symbol TEXT, lo TEXT, hi TEXT, role TEXT)")
        with db:
            db.execute("INSERT INTO a3_holds VALUES ('one','AA','2015-02-01','2015-05-01','final')")
            db.execute("INSERT INTO seen VALUES ('two','BB','2016-02-01','2017-05-01','witness')")
            db.execute("INSERT INTO a3_external VALUES ('old','CC','2015-03-01','2016-05-01','train')")
        self.enterContext(patch.object(journal,"connection",return_value=db))
        self.enterContext(patch.object(samples,"sync",return_value=None))
        self.enterContext(patch.object(hub,"admissions",return_value=self.names))
        self.enterContext(patch.object(hub,"warmup_start",return_value="2015-05-01"))
        self.enterContext(patch.object(protocol.identity,"aliases",return_value={}))
        self.enterContext(patch.object(hub,"panel",side_effect=AssertionError("unexpected price access")))

    def test_atomic_use_registration_precedes_feature_read_and_blocks_overlapping_final(self):
        selected,witness,info = protocol.cohort(None, protocol.checked({}), "fresh",["2016-01-04","2017-01-01"])
        self.assertEqual(set(selected),set(self.names)-{"AA","BB"})
        self.assertTrue(set(witness).issubset(selected))
        self.assertEqual(info["reused_symbols"],1)
        records = [r for r in samples.rows(self.db) if r["run"]=="fresh"]
        self.assertEqual({r["symbol"] for r in records},set(selected))
        self.assertTrue(all(r["lo"]=="2015-05-01" and r["role"]=="alpha_dev" for r in records))
        issue = samples.check(self.db,"new","CC",dict(start="2016-05-02",end="2017-01-01"),"final")
        self.assertTrue(issue)

    def test_short_writes_roll_back_whole_admission(self):
        original = samples._append
        def incomplete(db,run,symbol,lo,hi,role):
            if symbol != "DD":
                original(db,run,symbol,lo,hi,role)
        with patch.object(samples,"_append",side_effect=incomplete), self.assertRaises(ValueError):
            protocol.cohort(None,protocol.checked({}),"incomplete",["2016-01-04","2017-01-01"])
        self.assertFalse(any(r["run"]=="incomplete" for r in samples.rows(self.db)))

    def test_dev_and_final_guard_conflicts_through_dated_aliases(self):
        same=frozenset({"AA","CC"})
        chosen,_,_=protocol.choose(self.names,"2015-05-01","2017-01-01",
                                    samples.rows(self.db),48,aliases=dict(AA=same,CC=same))
        self.assertNotIn("CC",chosen)
        args=self._blind_input()
        with self.db:
            self.db.execute("INSERT INTO a3_holds VALUES ('later','OLD','2017-04-03','2017-04-04','train')")
        with self.assertRaises(ValueError):
            independent._guard(*args,final_map={"CC":frozenset({"OLD","CC"})},consume=True)
        self.assertTrue(independent._guard(*args)["temporal_overlap"])
        with self.assertRaises(ValueError):
            independent._guard({"id":"dev","config":{"extras":["13f"]}},*args[1:],consume=True)
        self.assertFalse(any(r["run"]=="blind" for r in samples.rows(self.db)))

    def _blind_input(self):
        picked,_,_ = protocol.cohort(None,protocol.checked({}),"dev",["2016-01-04","2017-01-01"])
        return ({"id":"dev"},picked,"2015-05-01","2017-01-01",["2017-01-02","2017-06-30"],"blind")

    def test_blind_mark_is_once_only_and_legacy_research_cannot_reopen_it(self):
        args = self._blind_input()
        independent._guard(*args)
        self.assertFalse(any(r["run"]=="blind" for r in samples.rows(self.db)))
        independent._guard(*args,consume=True)
        rows = [r for r in samples.rows(self.db) if r["run"]=="blind"]
        self.assertEqual({r["symbol"] for r in rows},set(args[1]))
        self.assertTrue(all(r["role"]=="final" for r in rows))
        with self.assertRaises(ValueError):
            independent._guard(*args,consume=True)
        with self.assertRaises(ValueError):
            samples.legacy("other",args[1],{"train":("2017-01-03","2017-01-05")},replay=True)

    def test_reservation_race_between_preflight_and_final_mark_cannot_burn_other_symbols(self):
        args = self._blind_input()
        independent._guard(*args)
        with self.db:
            self.db.execute("INSERT INTO a3_holds VALUES ('later','DD','2017-04-03','2017-04-04','train')")
        with self.assertRaises(ValueError):
            independent._guard(*args,consume=True)
        self.assertFalse(any(r["run"]=="blind" for r in samples.rows(self.db)))
