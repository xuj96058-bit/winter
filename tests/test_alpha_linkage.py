"""Issuer and security identity clocks on entirely in-memory disclosure tables."""
from datetime import date, timedelta
from unittest import TestCase

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.dataset as ds

from winter_agents.alpha_lab.fundamentals import disclosures


DAYS = pd.bdate_range("2020-01-02","2020-12-31")
DATES = list(DAYS.date)
QUARTER = date(2020,9,30)
RELEASE = DATES.index(QUARTER) + 12
CODE = "000AAAB12"
ISSUER = "0000000123"
OTHER = "0000000321"


class Memory:
    """Mimic only the Arrow metadata and filing filters. No price table exists."""
    def __init__(self, tables):
        self.tables = tables
        self.opened = []

    def tick(self):
        pass

    def missing(self,*names):
        return set(names)-self.tables.keys()

    def dataset(self,name,cols,lo,hi,*,clock,ids=None,key="symbol",extra=None):
        assert clock=="available_on" and hi<=DAYS[-1].date()
        self.opened.append(name)
        table = pa.Table.from_pylist(self.tables[name])
        when = ds.field(clock)
        take = (when >= lo) & (when <= hi)
        if ids is not None:
            take &= ds.field(key).isin(list(ids))
        if extra is not None:
            take &= extra
        return ds.dataset(table).scanner(columns=cols,filter=take,use_threads=False,batch_size=2)


def reference(day, symbol="AAA", cusip=CODE, **overrides):
    return dict(dict(symbol=symbol,cusip=cusip,day=day,available_on=day,alternatives=1),**overrides)


def institutions(links):
    events = [(date(2020,3,31),80),(date(2020,6,30),146),(QUARTER,RELEASE)]
    reports = [dict(cik="0000000777",accession=f"manager{i}",day=q,period_end=q,
                    filed_at=DATES[i-1],available_on=DATES[i],form="13F-HR",agrees=True,
                    amendment="N",confidential_omitted="N") for q,i in events]
    line = dict(reports[-1],cusip=CODE,shares=100,share_unit="SH",option_side="")
    return Memory(dict(checks13f=reports,cusip_reference=links,holdings13f=[line,line]))


def form(i, *, cik=ISSUER, symbol="AAA", accession=None):
    return dict(cik=cik,symbol=symbol,day=DATES[i-2],filing_day=DATES[i-1],available_on=DATES[i],
                accession=accession or f"form{i}",entry_id=f"{i}{symbol}{cik}",form="4",code="P",direction="A",
                security="Common Stock",shares=100,price=5.,derivative=False)


def facts(i, *, cik=ISSUER, accession="filing"):
    return [dict(cik=cik,symbol="AAA",day=DATES[20],available_on=DATES[i],filed_at=DATES[i-1],
                 accepted_utc=str(DATES[i-1])+"T18:00Z",accession=accession,metric=metric,
                 amount=value,quarters=0,unit="USD",period_start=None,form="10-Q")
            for metric,value in (("assets",100),("cash",30))]


def read(source, selected=("13f",), ids=("AAA",), *, end=len(DAYS)):
    audit, out = {}, {}
    data = disclosures(source,selected,DAYS[:end],ids,0,linkage=audit)
    for values,_ in data.values():
        out.update(values)
    assert all(type(v) is int for v in audit.values())
    return out,audit


class CUSIPHistory(TestCase):
    def test_shared_code_outside_selected_names_blocks_only_stock_breadth(self):
        source = institutions([reference(DATES[6]),reference(DATES[10],"NOTHELD")])
        data,audit = read(source)
        self.assertEqual(audit["cusip_candidate_symbols"],1)
        self.assertEqual(audit["cusip_shared_codes"],1)
        self.assertEqual(audit["cusip_ambiguous_symbols"],1)
        self.assertEqual(audit["cusip_quarter_links"],0)
        self.assertEqual(audit["linked_13f_filings"],0)
        self.assertNotIn("holdings13f",source.opened)
        self.assertTrue(np.isnan(data["f_13f_breadth"]).all())
        self.assertGreater(data["f_13f_activity"][RELEASE,0],0)

    def test_multiple_historical_codes_conflict_even_before_the_filing_window(self):
        for old in (reference(date(2019,1,1),cusip="NEWAAAA00"),
                    reference(date(2019,1,1),symbol="FORMER"),
                    reference(date(2019,1,1),alternatives=2)):
            data,audit = read(institutions([old,reference(DATES[2])]))
            self.assertTrue(np.isnan(data["f_13f_breadth"]).all())
            self.assertEqual(audit["cusip_ambiguous_symbols"],1)

    def test_repeat_of_same_pair_is_not_an_alias_or_an_extra_holding(self):
        source = institutions([reference(DATES[1]),reference(DATES[2]),reference(DATES[3])])
        data,audit = read(source)
        self.assertEqual(audit["cusip_ambiguous_symbols"],0)
        self.assertEqual(audit["cusip_quarter_links"],3)
        self.assertEqual(audit["linked_13f_filings"],1)
        self.assertTrue(np.isnan(data["f_13f_breadth"][:RELEASE]).all())
        self.assertEqual(data["f_13f_breadth"][RELEASE,0],1.)

    def test_late_or_2026_directory_cannot_supply_an_earlier_holding(self):
        for late in (reference(date(2026,1,1)),
                     reference(DATES[1],available_on=date(2026,1,1)),
                     reference(date(2026,1,1),available_on=DATES[1]),
                     reference(DATES[1],available_on=QUARTER+timedelta(days=1))):
            source = institutions([late])
            data,audit = read(source)
            self.assertEqual(audit["linked_13f_filings"],0)
            self.assertTrue(np.isnan(data["f_13f_breadth"]).all())
            self.assertNotIn("holdings13f",source.opened)

    def test_conflict_in_active_rolling_window_only_invalidates_that_day_and_later(self):
        at = RELEASE+4
        for later in (reference(DATES[at],"OTHER"),reference(DATES[at],cusip="NEWAAAA00"),
                      reference(DATES[at],alternatives=2)):
            source = institutions([reference(QUARTER),later])
            old,_ = read(source,end=at)
            data,audit = read(source)
            for key in data:
                np.testing.assert_array_equal(old[key],data[key][:at])
            self.assertEqual(data["f_13f_breadth"][at-1,0],1.)
            self.assertTrue(np.isnan(data["f_13f_breadth"][at:]).all())
            self.assertEqual(audit["cusip_ambiguous_symbols"],1)
            self.assertEqual(audit["linked_13f_filings"],1)

    def test_conflict_between_quarter_and_publication_never_contributes(self):
        source = institutions([reference(QUARTER),reference(DATES[RELEASE-1],"OTHER")])
        data,audit = read(source)
        self.assertEqual(audit["cusip_quarter_links"],1)
        self.assertEqual(audit["linked_13f_filings"],0)
        self.assertTrue(np.isnan(data["f_13f_breadth"]).all())


class IssuerHistory(TestCase):
    def test_fresh_form4_issuer_conflict_suspends_both_features_at_publication(self):
        source = Memory(dict(form4=[form(30),form(44,cik=OTHER)],xbrl_metrics=facts(35)))
        data,audit = read(source,("form4","xbrl"))
        self.assertEqual(audit["form4_conflict_symbols"],1)
        self.assertEqual(audit["form4_verified_symbols"],1)
        self.assertEqual(data["f_cash_assets"][43,0],.30)
        self.assertEqual(data["f_insider_flow20"][43,0],1.)
        self.assertTrue(np.isnan(data["f_cash_assets"][44:]).all())
        self.assertTrue(np.isnan(data["f_insider_flow20"][44:]).all())

    def test_same_accession_with_two_issuers_is_not_a_verified_financial_statement(self):
        source = Memory(dict(form4=[form(30)],xbrl_metrics=facts(35)+facts(35,cik=OTHER)))
        data,audit = read(source,("xbrl",))
        self.assertEqual(audit["xbrl_mismatch_rows"],2)
        self.assertEqual(audit["xbrl_conflict_accessions"],1)
        self.assertTrue(np.isnan(data["f_cash_assets"]).all())

    def test_later_conflicting_accession_cannot_rewrite_or_leak_into_earlier_decisions(self):
        source = Memory(dict(form4=[form(30)],xbrl_metrics=facts(35)+facts(41,cik=OTHER)))
        earlier,_ = read(source,("xbrl",),end=41)
        data,audit = read(source,("xbrl",))
        np.testing.assert_array_equal(data["f_cash_assets"][:41],earlier["f_cash_assets"])
        self.assertEqual(data["f_cash_assets"][40,0],.30)
        self.assertTrue(np.isnan(data["f_cash_assets"][41:]).all())
        self.assertEqual(audit["xbrl_conflict_accessions"],1)

    def test_duplicate_form4_accession_cannot_confirm_two_different_issuers(self):
        source = Memory(dict(form4=[form(35,accession="clash"),
                                    form(36,symbol="BBB",cik=OTHER,accession="clash")]))
        data,audit = read(source,("form4",),ids=("AAA","BBB"))
        self.assertEqual(audit["form4_conflict_symbols"],2)
        self.assertEqual(data["f_insider_flow20"][35,0],1.)
        self.assertTrue(np.isnan(data["f_insider_flow20"][36:]).all())
