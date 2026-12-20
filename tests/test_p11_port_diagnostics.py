"""Synthetic diagnostics retain the exact 14 inventory identifiers."""
from copy import deepcopy
import json
import unittest
from unittest.mock import patch

import numpy as np
import pandas as pd

from tests.test_p11_portfolio import history
from winter_agents.phase11 import clearing
from winter_agents.phase11 import portfolio_diagnostics as q
from winter_agents.quant_science import audit, catalog, evidence


def book_sample(sessions=295):
    panel,calendar,names = history(len(q.FAMILY),sessions+63)
    panel["volume"] = np.random.default_rng(38).integers(2,3_000_000,len(panel))
    days = calendar[63:]
    tape = panel.close.to_numpy().reshape(-1,len(names))
    accounts = {}
    for j,k in enumerate(q.FAMILY):
        s = names[j]
        book = clearing.Account()
        for i,day in enumerate(days):
            price = float(tape[i+63,j])
            fixture = {s:dict(close=price,open=price,history_day=calendar[i+62],
                              spread_bps=2.,sigma=.01,dollar_adv=1.e8)}
            book.advance(day,fixture)
            if i==sessions-2 or i%8==5 and i<sessions-2:
                book.submit(day,{},"rebalance")
            elif i%8==0 and i<sessions-2:
                book.submit(day,{s:.20},"rebalance")
        accounts[k] = book.report()
        if not accounts[k]["summary"]["matched"]:
            raise AssertionError("fixture did not settle")
    return panel,days,accounts


class DiagnosticCards(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.panel,cls.days,cls.accounts = book_sample()
        cls.trials = len(cls.accounts)
        cls.data = q.diagnose(cls.accounts,cls.days,trials=cls.trials,panel=cls.panel)

    def test_contract_original_definitions_and_unavailable_inputs(self):
        result = self.data
        self.assertEqual(set(result),set(catalog.AUX))
        self.assertEqual(len(result),14)
        self.assertEqual({k for k,v in result.items() if not v["active"]},{"scenarios","shortfall"})
        for card in result.values():
            self.assertTrue(card["reason"])
            self.assertTrue(card["diagnostic_only"])
            self.assertFalse(card["selection_allowed"] or card["execution_authorized"])
            self.assertNotIn("passes",card)
        x = pd.Series([d["net"] for d in self.accounts[q.PRIMARY]["daily"]],index=pd.DatetimeIndex(self.days))
        self.assertEqual(result["hac"]["value"],audit.hac(x))
        self.assertEqual(result["lo"]["value"]["lo_t"],audit.hac(x)["lo_t"])
        self.assertEqual(result["underwater"]["value"],evidence.recovery(x))
        self.assertEqual(result["es"]["value"]["tail_days"],int((x<=x.quantile(.05)).sum()))
        self.assertEqual(result["dsr"]["value"]["trial_count"],self.trials)
        self.assertAlmostEqual(result["psr"]["value"]["adjusted"],result["dsr"]["value"]["probability"])
        self.assertEqual(result["pbo"]["value"]["splits"],70)
        self.assertEqual(result["bootstrap"]["value"]["joint"]["draws"],1000)
        self.assertEqual(result["bootstrap"]["value"]["paired"]["draws"],999)
        self.assertEqual(result["invvol"]["paths"],list(q.ALLOCATION))
        self.assertEqual(result["invvol"]["value"]["lookback"],63)
        self.assertLess(result["invvol"]["value"]["last"]["as_of"],result["invvol"]["value"]["last"]["date"])
        json.dumps(result,allow_nan=False)

    def test_deflation_never_claims_full_trial_history_from_visible_returns(self):
        result = q.diagnose(self.accounts,self.days,trials=8027)
        d = result["dsr"]
        self.assertFalse(d["active"] or d["full_history"])
        self.assertIsNone(d["value"])
        self.assertEqual(d["unobserved_trials"],8027-self.trials)
        self.assertEqual(d["conditional_estimate"]["trial_count"],8027)
        self.assertNotIn("adjusted",result["psr"]["value"])
        self.assertEqual(result["bootstrap"]["value"],self.data["bootstrap"]["value"])
        copied = {**self.accounts,"Y/fixed":self.accounts[q.PRIMARY]}
        result = q.diagnose(copied,self.days,trials=self.trials)
        self.assertFalse(result["dsr"]["active"])
        self.assertEqual(result["dsr"]["excluded"]["Y/fixed"],"duplicate")
        self.assertFalse(q.diagnose(self.accounts,self.days,trials=2)["dsr"]["active"])
        self.assertFalse(result["benford"]["active"])
        self.assertFalse(result["gmv"]["active"])

    def test_pre_gap_only_no_later_changes_to_prices_fills_or_volume(self):
        n = 104
        report = deepcopy(self.accounts[q.PRIMARY])
        report["daily"][n]["valid"] = False
        accounts = {**self.accounts,q.PRIMARY:report}
        expected = q.diagnose(accounts,self.days,trials=self.trials,panel=self.panel)
        for row in report["daily"][n+1:]:
            row["net"] = 1.
            row["nav"] *= 99
        for fill in report["closed"]:
            if fill["exit_day"]>=self.days[n]:
                fill["profit"] = 900000.
        panel = self.panel.copy()
        panel.loc[panel.day>=self.days[n],"volume"] = 1
        panel.loc[panel.day>=self.days[n],"close"] = np.nan
        found = q.diagnose(accounts,self.days,trials=self.trials,panel=panel)
        self.assertEqual(expected,found)
        self.assertTrue(all(not r["primary_complete"] and r["last"]==self.days[n-1]
                            and r["primary_first_gap"]==self.days[n] for r in found.values()))
        self.assertEqual(found["benford"]["value"]["n"],n*len(accounts))
        self.assertFalse(found["pbo"]["active"] or found["invvol"]["active"] or found["dsr"]["active"])
        self.assertFalse(found["kelly"]["active"])
        self.assertTrue(found["gmv"]["active"])

    def test_ledger_lots_not_sale_fragments_determine_kelly(self):
        report = deepcopy(self.accounts[q.PRIMARY])
        initial = self.data["kelly"]["value"]
        self.assertEqual(initial["closed_lots"],len(report["closed"]))
        part = report["closed"].pop()
        for fraction in (.25,.75):
            record = dict(part)
            for key in ("profit","paid","proceeds","income","sell_cost","units"):
                record[key] *= fraction
            report["closed"].append(record)
        self.assertEqual(initial,q._kelly(report,self.days))
        report["closed"][-1]["paid"] *= 2
        bad = q.diagnose({**self.accounts,q.PRIMARY:report},self.days,trials=self.trials)
        self.assertFalse(bad["kelly"]["active"])

    def test_volume_and_gmv_exclude_training_volume_not_point_in_time_members(self):
        panel = self.panel.copy()
        n = len(self.accounts)
        self.assertEqual(self.data["benford"]["value"]["n"],len(self.days)*n)
        self.assertEqual(self.data["gmv"]["value"]["blocks"],14)
        omit = panel.symbol.iloc[0]
        first = panel.day==self.days[0]
        panel.loc[first & (panel.symbol==omit),"member"] = False
        changed = q.diagnose(self.accounts,self.days,trials=self.trials,panel=panel)
        one = changed["gmv"]["value"]["rebalances"][0]
        self.assertEqual(one["date"],self.days[0])
        self.assertEqual(one["end"],self.days[21])
        self.assertEqual(one["stocks"],n-1)
        self.assertLessEqual(one["max_weight"],.400000001)
        self.assertEqual(changed["benford"]["value"]["n"],len(self.days)*n-1)
        bad = panel.copy()
        bad.loc[(bad.day==self.days[6]) & (bad.symbol==panel.symbol.iloc[1]),"close"] = np.nan
        changed = q.diagnose(self.accounts,self.days,trials=self.trials,panel=bad)
        self.assertEqual(changed["gmv"]["value"]["skipped"]["incomplete_followup"],1)
        self.assertEqual(changed["gmv"]["value"]["blocks"],13)

    def test_unavailable_conditions_preserve_all_fourteen_reasons(self):
        empty = q.diagnose({},self.days,trials=0)
        self.assertEqual(set(empty),set(q.KEYS))
        self.assertTrue(all(not v["active"] and v["reason"] for v in empty.values()))
        with patch.object(q,"_independent",return_value=False):
            failed = q.diagnose(self.accounts,self.days,trials=self.trials,panel=self.panel)
        self.assertFalse(failed["gmv"]["active"])
        self.assertEqual(failed["gmv"]["value"]["skipped"]["independent_mismatch"],14)
        stale = self.panel[self.panel.day!=self.days[9]]
        report = q.diagnose(self.accounts,self.days,trials=self.trials,panel=stale)
        self.assertFalse(report["gmv"]["active"] or report["benford"]["active"])
        self.assertTrue(report["hac"]["active"])

    def test_adjusted_shortfall_from_complete_six_bar_window_and_actual_fees(self):
        panel = self.panel.assign(open=self.panel.close,low=self.panel.close*.95,high=self.panel.close*1.05)
        raw = panel.pivot(index="day",columns="symbol",values="close")*2.
        opening = dict(bar_close=raw,window_open=raw,window_vwap=raw*1.01,window_twap=raw*.995)
        result = q.diagnose(self.accounts,self.days,trials=self.trials,panel=panel,opening=opening)
        d = result["shortfall"]
        self.assertTrue(d["active"] and d["value"]["complete"])
        self.assertEqual([k for k in result if not result[k]["active"]],["scenarios"])
        account = self.accounts[q.PRIMARY]
        prices = panel.pivot(index="day",columns="symbol",values="close")
        for side,sign in (("entry",1),("exit",-1)):
            table = d["value"][side]
            orders = [o for o in account["orders"] if o["filled"]*sign>0]
            self.assertEqual(table["window_matches"],len(orders))
            self.assertEqual(table["omitted"],0)
            self.assertAlmostEqual(table["matched_fees"],sum(o["cost"] for o in orders))
            amount = sum(o["notional"] for o in orders)
            cost = sum(o["cost"] for o in orders)
            close = sum(abs(o["filled"])*prices.at[pd.Timestamp(o["signal_day"]),o["symbol"]] for o in orders)
            self.assertAlmostEqual(table["shortfall_bp"],(sign*(amount-close)+cost)/close*1e4)
            self.assertAlmostEqual(table["vwap_bp"],(-sign*.01*amount+cost)/(1.01*amount)*1e4)
            self.assertAlmostEqual(table["twap_bp"],(sign*.005*amount+cost)/(.995*amount)*1e4)
        json.dumps(d,allow_nan=False)

    def test_mispriced_retry_converted_and_missing_windows_do_not_receive_marks(self):
        panel = self.panel.assign(open=self.panel.close)
        raw = panel.pivot(index="day",columns="symbol",values="close")*2.
        opening = {k:raw.copy() for k in q.OPEN_FIELDS}
        book = deepcopy(self.accounts[q.PRIMARY])
        for i,order in enumerate(o for o in book["orders"] if o["filled"]>0):
            d,s = pd.Timestamp(order["day"]),order["symbol"]
            if i==0:
                opening["window_open"].at[d,s] *= 1.01
            elif i==1:
                opening["window_twap"].at[d,s] = np.nan
            elif i==2:
                order["retry"] = True
            elif i==3:
                book["events"].append(dict(kind="exchange",day=order["day"],symbol=s))
        o = q.diagnose({**self.accounts,q.PRIMARY:book},self.days,trials=self.trials,
                       panel=panel,opening=opening)["shortfall"]
        self.assertTrue(o["active"])
        self.assertFalse(o["value"]["complete"])
        table = o["value"]["entry"]
        self.assertEqual(table["omitted"],4)
        self.assertEqual(table["skipped"],dict(opening_basis=1,incomplete_window=1,not_adjacent=1,corporate_event=1))
        self.assertGreater(table["omitted_notional"],0.)
        self.assertAlmostEqual(table["omitted_notional"]+table["matched_notional"],table["filled_notional"])
        opening["window_twap"] = opening["window_twap"].iloc[::-1]
        d = q.diagnose(self.accounts,self.days,trials=self.trials,panel=panel,opening=opening)
        self.assertFalse(d["shortfall"]["active"])
