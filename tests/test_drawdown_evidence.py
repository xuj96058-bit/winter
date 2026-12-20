"""Only the contiguous, common, verified prefix can prove a historical risk breach."""
import unittest
from winter_agents import settlement_risk as risk


class RiskBounds(unittest.TestCase):
    def setUp(self):
        self.days = ["2022-01-0"+str(i) for i in range(3,8)]
        self.rows = [dict(day=d, nav=v, cash=.1, exposure=v-.1, audit_error=0.)
                     for d,v in zip(self.days,(1.,1.2,1.,.2,1.5))]
        self.book = dict(scenario="base", matched=False, missing_prices=1, missing_liquidity=0,
                         quality_issues=0, stale_marks=2, unresolved=1, net=None, drawdown=None)
        self.audit = dict(missing_marks=[dict(first=self.days[3],last=self.days[4],count=2)],unclosed=1,
                          stale_marks=2, orders=[dict(day=self.days[4],reasons=["missing_exit"])],earliest=self.days[3])

    def test_ignore_after_gap_and_today(self):
        first=risk._first_gap(self.book,self.audit,self.days)
        self.assertEqual(first,self.days[3])
        self.rows[3]["nav"]=float("nan")
        d=risk._measure(self.rows,self.days,self.days.index(first),.15)
        self.assertEqual(d["first_above"],self.days[2])
        self.assertEqual(d["peak"],self.days[1])
        self.assertEqual(d["trough"],self.days[2])
        self.assertTrue(d["only_before_gap"])
        self.assertAlmostEqual(d["drawdown"],1/6)
        self.assertNotIn("net",d)
        self.assertEqual(len(d["values"]),3)

    def test_first_order_gap_even_if_stale_begins_later(self):
        self.audit.update(earliest=self.days[1],orders=[dict(day=self.days[1],reasons=["missing_entry"])])
        self.assertEqual(risk._first_gap(self.book,self.audit,self.days),self.days[1])

    def test_zero_valid_days_do_not_imply_zero_risk(self):
        with self.assertRaises(ValueError):risk._measure(self.rows,self.days,0,.15)

    def test_reject_non_contiguous_wrong_order_or_unbalanced_nav(self):
        for bad in [dict(day=self.days[1]), dict(nav=1.3), dict(nav=float("nan")), dict(cash=-1.),
                    dict(exposure=float("inf")), dict(audit_error=1.e-5)]:
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                risk._measure([dict(self.rows[0],**bad)]+self.rows[1:],self.days,2,.15)

    def test_close_only_cutoff_cannot_erase_known_failed_order(self):
        for bad in [dict(orders=[]),dict(stale_marks=1),dict(unclosed=2),dict(earliest=self.days[4]),dict(missing_marks=[])]:
            with self.subTest(bad=bad),self.assertRaises(ValueError):
                risk._first_gap(self.book,dict(self.audit,**bad),self.days)

    def test_equal_to_limit_is_not_a_failure(self):
        rows=[dict(day=d,nav=n,cash=n,exposure=0,audit_error=0.) for d,n in zip(self.days,[1.,.85,.94,1.,1.])]
        d=risk._measure(rows,self.days,5,.15)
        self.assertIsNone(d['first_above'])
        self.assertFalse(d["only_before_gap"])

    def test_beginning_balance_and_recovery(self):
        rows=[dict(day=d,nav=n,cash=n,exposure=0,audit_error=0.) for d,n in zip(self.days,[.84,1.5,1.2,1.3,2.])]
        d=risk._measure(rows,self.days,5,.15)
        self.assertEqual(d["first_above"],self.days[0])
        self.assertEqual(d["peak"],self.days[1])
        self.assertAlmostEqual(.20,d["drawdown"])

    def test_deny_risk_proof_if_clean_flag_conflicts(self):
        with self.assertRaises(ValueError):risk._first_gap(dict(self.book,matched=True),self.audit,self.days)
        with self.assertRaises(ValueError):risk._first_gap(dict(self.book,quality_issues=1),self.audit,self.days)
