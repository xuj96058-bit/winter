"""Filing clocks, revisions and cross-issuer isolation on fabricated releases."""
from datetime import date, timedelta
import json

import numpy as np
import pandas as pd
import pyarrow as pa

from tests.test_alpha_data import Base


ISSUER = "0000000123"


class Disclosures(Base):
    def event(self, i, **kwargs):
        return dict(dict(symbol="AAA", cik=ISSUER, day=self.days[i-4], available_on=self.days[i],
                         filing_day=self.days[i-1], accession=f"acc{i}", form="4", entry_id=f"id{i}",
                         code="P", direction="A", derivative=False, security="Common Stock", shares=20., price=12.),
                    **kwargs)

    def facts(self, i, quarter, values, *, age=180, form="10-Q", **kwargs):
        t = self.days[age]
        return [dict(dict(symbol="AAA", cik=ISSUER, day=t, available_on=self.days[i], quarters=quarter,
                          accession=f"acc{i}", form=form, unit="USD", metric=metric, amount=float(value),
                          period_start=t - timedelta(days=89) if quarter else None,
                          filed_at=self.days[i-1], accepted_utc=str(self.days[i-1]) + "T23:50:00Z"), **kwargs)
                for metric, value in values.items()]

    def report(self, i, period, **kwargs):
        return dict(dict(day=period, period_end=period, filing_symbol="manager", cik="0000099900",
                         accession=f"inst{i}", available_on=self.days[i], filed_at=self.days[i-1],
                         form="13F-HR", amendment="N", confidential_omitted="N", agrees=True), **kwargs)

    def test_form4_lag_codes_aggregation_ambiguity_amendment(self):
        self.db.write("form4", [self.event(212), self.event(214, code="S", direction="D", shares=60.),
                                self.event(216, code="A"), self.event(217, derivative=True),
                                self.event(218, price=-12., shares=-35.),
                                self.event(219, form="4/A"), self.event(242),
                                self.event(243, cik="0000000321")])
        x, meta = self.panel(210, 245, extras=["form4"])
        v = x.f_insider_flow20
        self.assertTrue(v.iloc[:2].isna().all())
        self.assertEqual(v.iloc[2], 1.)
        self.assertTrue((v.iloc[4:9] == -.5).all())
        self.assertTrue(v.iloc[9:32].isna().all())
        self.assertEqual(v.iloc[32], 1.)
        self.assertTrue(v.iloc[33:].isna().all())
        self.assertEqual(meta["extras"]["form4"]["rows"], 8)
        self.assertEqual(meta["extras"]["form4"]["status"], "partial")
        earlier, _ = self.panel(210, 218, extras=["form4"])
        pd.testing.assert_frame_equal(earlier, x.iloc[:9])

    def test_financial_lag_latest_period_and_issuers(self):
        self.db.write("form4", [self.event(190), self.event(234, cik="0000987654")])
        rows = (self.facts(212, 0, dict(cash=30, assets=100, long_term_debt=50))
                + self.facts(212, 1, dict(net_income=2, revenue=10))
                + self.facts(215, 0, dict(cash=10, assets=100), form="10-Q/A")
                + self.facts(216, 0, dict(cash=99, assets=100), age=100)
                + self.facts(217, 0, dict(cash=94, assets=100), unit="HKD")
                + self.facts(218, 0, dict(cash=91, assets=100), cik="0000987654")
                + self.facts(219, 0, dict(cash=90, assets=100), filed_at=self.days[220])
                + self.facts(220, 0, dict(cash=87, assets=100), accepted_utc=str(self.days[221])+"T08:52Z")
                + self.facts(222, 4, dict(net_income=55, revenue=80)))
        self.db.write("xbrl_metrics", rows)
        x, meta = self.panel(210, 240, extras=["xbrl"])
        self.assertTrue(x.f_cash_assets.iloc[:2].isna().all())
        self.assertTrue((x.f_cash_assets.iloc[2:5] == .3).all())
        self.assertTrue((x.f_debt_assets.iloc[2:5] == .5).all())
        self.assertTrue(x.f_debt_assets.iloc[5:].isna().all())
        self.assertTrue((x.f_cash_assets.iloc[5:24] == .1).all())
        self.assertTrue((x.f_net_margin.iloc[2:24] == .2).all())
        self.assertTrue(x.f_cash_assets.iloc[24:].isna().all())
        json.dumps(meta, allow_nan=False)
        earlier, _ = self.panel(210, 214, extras=["xbrl"])
        pd.testing.assert_frame_equal(earlier, x.iloc[:5])

    def test_current_issuer_directory_alone_cannot_backfill(self):
        self.db.write("xbrl_metrics", self.facts(212, 0, dict(cash=30, assets=100)),
                      types={"period_start": pa.date32()})
        x, meta = self.panel(210, 219, extras=["xbrl"])
        self.assertTrue(x.f_cash_assets.isna().all())
        self.assertEqual(meta["extras"]["xbrl"]["status"], "unavailable")
        self.db.write("form4", [self.event(218)])
        y, _ = self.panel(210, 219, extras=["xbrl"])
        self.assertTrue(y.f_cash_assets.iloc[:8].isna().all())
        self.assertTrue((y.f_cash_assets.iloc[8:] == .3).all())

    def setup_13f(self, map_index=50, alternatives=1):
        q = date(2022, 9, 30)
        orig = self.report(212, q)
        rows = [self.report(46, date(2021, 12, 31)), self.report(152, date(2022, 6, 30)),
                orig, self.report(213, q, form="13F-HR/A", amendment="Y"),
                self.report(214, q), self.report(215, q, cik="0000000180", agrees=False),
                self.report(216, q, cik="0000000181", confidential_omitted="Y"),
                self.report(217, q, cik="0000000182")]
        self.db.write("checks13f", rows)
        self.db.write("cusip_reference", [
            dict(cusip="ABC123XYZ", day=self.days[map_index], available_on=self.days[map_index],
                 symbol="AAA", alternatives=alternatives)
        ])
        self.db.write("holdings13f", [
            dict(row, cusip="ABC123XYZ", shares=1000., share_unit="SH", option_side=("PUT" if i == 7 else ""))
            for i, row in enumerate([*rows, orig])
        ])

    def test_retroactive_cusip_map_blocks_stock_feature_only(self):
        self.setup_13f(235)
        frame, audit = self.panel(210, 236, extras=["13f"])
        self.assertIn("CUSIP", audit["extras"]["13f"]["reason"])
        self.assertNotIn("holdings13f", audit["tables"])
        self.assertTrue(frame.f_13f_breadth.isna().all())
        self.assertTrue((frame.f_13f_activity.iloc[:2] == 0).all())
        self.assertTrue((frame.f_13f_activity.iloc[2:7] == .5).all())
        self.assertAlmostEqual(frame.f_13f_activity.iloc[7], 2/3)
        self.setup_13f(50, 2)
        frame, audit = self.panel(210, 236, extras=["13f"])
        self.assertTrue(frame.f_13f_breadth.isna().all())

    def test_dated_reference_counts_manager_once_without_options_or_amendments(self):
        self.setup_13f()
        frame, audit = self.panel(210, 236, extras=["13f"])
        self.assertIn("holdings13f", audit["tables"])
        self.assertTrue(frame.f_13f_breadth.iloc[:2].isna().all())
        np.testing.assert_allclose(frame.f_13f_breadth.iloc[2:7], 1.)
        np.testing.assert_allclose(frame.f_13f_breadth.iloc[7:22], .5)
        self.assertTrue(frame.f_13f_breadth.iloc[22:].isna().all())
        before, _ = self.panel(210, 213, extras=["13f"])
        pd.testing.assert_frame_equal(before, frame.iloc[:4])
