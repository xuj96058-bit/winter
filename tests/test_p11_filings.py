"""Synthetic, local-only disclosure clocks and historical issue mapping tests."""
from __future__ import annotations

from datetime import date
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np
import pandas as pd

from winter_agents.alpha_lab.hub_io import Snapshot
from winter_agents.phase11 import filings
from winter_agents.phase11 import filings_base as fb
from winter_agents.phase11 import filings_cusip as ids
from winter_agents.phase11 import filings_finance as facts
from winter_agents.phase11 import filings_holdings as pos
from winter_agents.phase11 import filings_pack as pack

from tests.test_alpha_data import Archive


T = pd.Timestamp
AAA = "037833100"
BBB = "594918104"
CIK = "0000000011"
Q = "2022-12-31"
DAYS = ["2023-03-02", "2023-03-03", "2023-03-06", "2023-03-07"]
RECEIPT = dict(repository="public", revision="1" * 40, quarter="2023q1",
               files={"test": {"sha256": "f" * 64}})
SOURCE = fb.digest(RECEIPT)


def acc(number):
    return f"0000000123-23-{number:06d}"


def aliases():
    return pd.DataFrame([dict(symbol="AAA", ticker="AAA", since=T("2022-01-01"), through_day=T("2024-01-01"))])


def anchor(n, public, **changes):
    row = dict(cik=CIK, ticker="AAA", form="4", accession=acc(n),
               day=T(public) - pd.Timedelta(days=1), available_on=T(public))
    return {**row, **changes}


def statement(n=60, end=Q, public="2023-03-03", **changes):
    row = dict(cik=CIK, accession=acc(n), form="10-K", report_period=T(end),
               filed_at=T(public) - pd.Timedelta(days=1), accepted_et=T(public) - pd.Timedelta(hours=2),
               available_on=T(public), fp="FY", sic="3571", part="2023q1")
    row.update(dict.fromkeys(pack.TAGS, 2.0))
    return {**row, **changes}


def nport(n, filed="2023-02-28", **changes):
    row = dict(accession_number=acc(200 + n), filing_date=filed, report_date=Q, sub_type="NPORT-P",
               cik=f"{n:010d}", series_id=f"S{n:09d}", source_sha256=SOURCE)
    return {**row, **changes}


def security(report, **changes):
    row = dict(holding_id="1", issuer_title="Common Stock", issuer_cusip=AAA, asset_cat="EC",
               currency_code="USD", identifier_ticker="AAA", identifier_isin="US0378331005", issuer_type="CORP")
    return {**report, **row, **changes}


def report(n, public="2023-02-15", **changes):
    row = dict(cik=f"{n:010d}", accession=acc(300 + n), filed_at=T(public) - pd.Timedelta(days=1),
               day=T(Q), form="13F-HR", available_on=T(public), period_end=T(Q), amendment_type="",
               amendment="N", report_type="13F HOLDINGS REPORT", confidential_omitted="N", submitted_lines=15,
               submitted_value=1200, value_unit_usd=1, n=15, total=1200, missing=0, agrees=True,
               scale_check="consistent")
    return {**row, **changes}


def holding(r, **changes):
    row = {k: r[k] for k in pos.ID}
    row.update(entry_id="1", share_class="COM", cusip=AAA, shares=10., share_unit="SH", option_side="",
               discretion="SOLE", other_manager="", reported_value=99, usd=99 * r["value_unit_usd"])
    return {**row, **changes}


def grid(days=DAYS):
    return pd.DataFrame(dict(day=pd.DatetimeIndex(days), symbol="AAA", ticker="AAA", cik=CIK))


def valid():
    return grid(DAYS[1:]).assign(cusip=AAA, period=T(Q), confirmations=2)


def match(reports, lines, *, history=None, posted=None):
    votes = ids.observations(pd.DataFrame(reports), pd.DataFrame(lines))
    if history is None:
        history = grid([Q, *DAYS])
    return ids.match(grid(), history, votes, {"2023q1"} if posted is None else posted)


class IssuerAndFacts(unittest.TestCase):
    def test_no_duplicate_owner_or_amendment_votes(self):
        a = anchor(1, DAYS[0])
        anchors = [a, a, anchor(2, DAYS[1], form="4/A"), anchor(3, DAYS[2]), anchor(4, DAYS[3], cik="0000000012")]
        out, _ = facts.identity(aliases(), pd.DataFrame(anchors), ["AAA"], pd.DatetimeIndex(DAYS))
        self.assertEqual(out.cik.tolist(), ["", "", CIK, ""])

    def test_reused_ticker_ambiguous_interval_and_stale_confirmations(self):
        a = aliases()
        old = [anchor(1, "2022-01-03"), anchor(2, "2022-01-04")]
        recent = [anchor(3, "2023-02-01"), anchor(4, "2023-02-02")]
        dates = pd.DatetimeIndex(DAYS)
        out, _ = facts.identity(a, pd.DataFrame(old), ["AAA"], dates)
        self.assertFalse(out.cik.ne("").any())
        reuse = a.assign(since=T("2023-02-01"))
        out, _ = facts.identity(reuse, pd.DataFrame(recent), ["AAA"], dates)
        self.assertFalse(out.cik.ne("").any())
        clash = pd.concat([a, a.assign(symbol="AAA~202211")])
        out, conflicts = facts.identity(clash, pd.DataFrame(recent), ["AAA", "AAA~202211"], dates)
        self.assertEqual(conflicts, 8)
        self.assertFalse(out.cik.ne("").any())

    def test_sic_alphabet(self):
        self.assertEqual([fb.sic_division(v) for v in (111, 1000, 1500, 2000, 4000, 5000, 5200, 6000, 7000, 9100)],
                         list("ABCDEFGHIJ"))
        self.assertTrue(all(fb.sic_division(n) is None for n in ("0000", "9999", "1800", "9.00", None)))

    def test_annual_as_of_fiscal_end_comparable_year_and_quarantine(self):
        prior = statement(1, "2021-12-31", "2022-04-01", cash=0, net_income=-1, sic="6020")
        current = statement(2, net_income=2)
        amendment = statement(3, public=DAYS[-1], form="10-K/A", cash=999)
        out = facts.finance(grid(), pd.DataFrame([amendment, prior, current]))
        self.assertEqual(out.sector.iloc[:3].tolist(), ["H", "D", "D"])
        self.assertEqual(out.report_end.iloc[0], T("2021-12-31"))
        self.assertEqual(out.f_net_income_change.iloc[1], 3)
        self.assertEqual(out.f_net_income_yoy.iloc[1], 3)
        self.assertTrue(pd.isna(out.f_cash_yoy.iloc[1]))
        self.assertTrue(pd.isna(out.f_cash.iloc[-1]))
        self.assertTrue(pd.isna(out.report_end.iloc[-1]))
        self.assertTrue(pd.isna(out.sector.iloc[-1]))
        clean = facts.finance(grid(), pd.DataFrame([prior, current]))
        pd.testing.assert_frame_equal(out.iloc[:-1], clean.iloc[:-1])
        transition = statement(4, "2022-06-30", "2022-08-31")
        out = facts.finance(grid(), pd.DataFrame([prior, current, transition]))
        self.assertTrue(out.f_net_income_change.isna().all())

    def test_quarter_only_margins_and_expiration(self):
        rep = statement(1, end="2022-09-30", public="2022-11-02", form="10-Q", fp="Q3", net_income=4)
        out = facts.finance(grid(["2022-11-01", "2022-11-02", "2023-05-01", "2024-05-15"]), pd.DataFrame([rep]))
        self.assertTrue(out.report_end.isna().all())
        self.assertEqual(out.f_q_net_margin.iloc[1], 2)
        self.assertTrue(out.f_q_net_margin.iloc[[0, 2, 3]].isna().all())
        self.assertTrue(pd.isna(out.sector.iloc[-1]))
        no_early = statement(2, public=DAYS[0], accepted_et=T(DAYS[2]))
        self.assertTrue(facts.finance(grid(), pd.DataFrame([no_early])).f_cash.isna().all())

    def test_units_comparatives_and_conflicting_aliases(self):
        a, q = statement(), statement(61, form="10-Q")
        reports = pd.DataFrame([a, q])
        def fact(key, value, **kwargs):
            base = dict(accession=a["accession"], tag=pack.TAGS[key][0], version="us-gaap/2022",
                        uom="USD", segments="", coreg="", ddate="20221231", qtrs=4, value=value)
            return {**base, **kwargs}
        numbers = [fact("revenue", 90), fact("revenue", 91, tag="Revenues"), fact("cfo", 100),
                   fact("cfo", 700, ddate="20211231"), fact("cfo", 600, coreg="Subsidiary"),
                   fact("cfo", 500, segments="Asia"), fact("cfo", 800, version="company/2022"),
                   fact("total_assets", 20, qtrs=0), fact("cash", 30, qtrs=0, uom="CAD"),
                   fact("shares_diluted", 4, uom="shares"), fact("shares_diluted", 10),
                   fact("net_income", 3, accession=q["accession"], qtrs=1),
                   fact("net_income", 12, accession=q["accession"], qtrs=3)]
        out = pack.extract_metrics(pd.DataFrame(numbers), reports).set_index("accession")
        y = out.loc[a["accession"]]
        self.assertTrue(np.isnan(y.revenue) and np.isnan(y.cash))
        self.assertEqual((y.total_assets, y.cfo, y.shares_diluted), (20, 100, 4))
        self.assertEqual(out.loc[q["accession"]].net_income, 3)

    def test_empty_fiscal_source(self):
        out = facts.finance(grid(), pd.DataFrame([statement()]).iloc[:0])
        self.assertTrue(out[[*facts.FEATURES, "sector", "report_end"]].isna().all().all())


class HistoricalIssues(unittest.TestCase):
    def test_checksums_and_no_blind_class_inference(self):
        self.assertTrue(ids.cusip_ok(AAA) and ids.cusip_ok(BBB))
        self.assertFalse(any(ids.cusip_ok(x) for x in ["000000000", "037833101", None, "0378331O0"]))
        self.assertTrue(ids._isin_ok("US0378331005", AAA))
        self.assertFalse(ids._isin_ok("US0378331005", BBB))
        self.assertFalse(ids._isin_ok("US0378331004", AAA))
        self.assertEqual(fb.ticker("ABC-B"), "ABC.B")
        self.assertNotEqual(fb.ticker("ABC-B"), fb.ticker("ABCB"))
        self.assertFalse(fb.ticker("ABC~202105"))

    def test_two_registrants_public_delay_and_exact_quarter(self):
        a, b = nport(1), nport(2)
        rows, _ = match([a, b], [security(a), security(b)])
        self.assertEqual(rows.day.tolist(), pd.DatetimeIndex(DAYS[1:]).tolist())
        self.assertTrue(rows.confirmations.eq(2).all())
        delayed = nport(2, filed=DAYS[1])
        rows, _ = match([a, delayed], [security(a), security(delayed)])
        self.assertEqual(rows.day.tolist(), pd.DatetimeIndex(DAYS[2:]).tolist())
        same = nport(3, cik=a["cik"])
        rows, _ = match([a, same], [security(a), security(same)])
        self.assertTrue(rows.empty)
        rows, _ = match([a, b], [security(a), security(b)], posted=set())
        self.assertTrue(rows.empty)
        rows, _ = match([a, b], [security(a), security(b)], history=grid([Q]).assign(cik="0000000012"))
        self.assertTrue(rows.empty)

    def test_conflicts_in_both_directions_never_apply_early(self):
        a, b, c = nport(1), nport(2), nport(3, filed=DAYS[1])
        for threat in [security(c, identifier_ticker="XXX"),
                       security(c, issuer_cusip=BBB, identifier_isin="")]:
            rows, meta = match([a, b, c], [security(a), security(b), threat])
            self.assertEqual(rows.day.tolist(), [T(DAYS[1])])
            self.assertGreater(meta["conflict_pair_days"], 0)

    def test_amendment_even_if_position_dropped_and_ambiguous_records(self):
        a, b = nport(1), nport(2)
        amendment = nport(3, cik=a["cik"], series_id=a["series_id"], filed=DAYS[2], sub_type="NPORT-P/A")
        rows, _ = match([a, b, amendment], [security(a), security(b)])
        self.assertEqual(rows.day.tolist(), [T(DAYS[1]), T(DAYS[2])])
        for damaged in [dict(asset_cat="DBT"), dict(currency_code="CAD"), dict(issuer_type="FUND"),
                        dict(identifier_isin="US0378331009"), dict(issuer_cusip="000000000")]:
            rows, _ = match([a, b], [security(a), security(b, **damaged)])
            self.assertTrue(rows.empty)
        rows, _ = match([a, b], [security(a), security(b), security(b)])
        self.assertTrue(rows.empty)
        with self.assertRaises(ValueError):
            match([a, b, nport(2, filed=DAYS[1])], [security(a), security(b)])

    def test_unknown_series_retires_entire_registrant_from_public_date(self):
        a, b = nport(1), nport(2)
        amended = nport(3, cik=a["cik"], filed=DAYS[1], sub_type="NPORT-P/A", series_id=None)
        rows, _ = match([a, b, amended], [security(a), security(b)])
        self.assertEqual(rows.day.tolist(), [T(DAYS[1])])
        unrelated = {**amended, "cik": "0000000100"}
        rows, _ = match([a, b, unrelated], [security(a), security(b)])
        self.assertEqual(len(rows), 3)


class ManagerPositions(unittest.TestCase):
    def test_report_integrity_and_value_unit(self):
        r = report(1)
        accepted = pos.reports(pd.DataFrame([r]))
        self.assertEqual(len(accepted), 1)
        for flaw in [dict(n=0), dict(total=1100), dict(missing=1), dict(agrees=False), dict(confidential_omitted=""),
                     dict(confidential_omitted="Y"), dict(amendment="Y"), dict(report_type="13F COMBINATION REPORT"),
                     dict(scale_check="ambiguous"), dict(scale_check="check_unit"), dict(value_unit_usd=1000),
                     dict(filed_at=r["available_on"]), dict(period_end=T("2022-09-30")), dict(accession="BAD")]:
            self.assertTrue(pos.reports(pd.DataFrame([{**r, **flaw}])).empty, flaw)
        old = report(2, "2022-11-14", day=T("2022-09-30"), period_end=T("2022-09-30"), value_unit_usd=1000)
        approved = pos.reports(pd.DataFrame([old]))
        self.assertEqual(pos.entries(pd.DataFrame([holding(old)]), approved).usd.iloc[0], 99000)
        self.assertTrue(pos.entries(pd.DataFrame([holding(old, usd=99)]), approved).empty)

    def test_sole_long_shares_and_suppression_of_competing_rows(self):
        r = report(1)
        accepted = pos.reports(pd.DataFrame([r]))
        for flaw in [dict(share_unit="PRN"), dict(option_side="Put"), dict(option_side="Call"),
                     dict(discretion="OTR"), dict(other_manager="1"), dict(share_class="PREFERRED STOCK"),
                     dict(shares=0), dict(shares=-1), dict(usd=0), dict(shares=np.inf), dict(entry_id="x"),
                     dict(cusip="000000000"), dict(accession=acc(99))]:
            self.assertTrue(pos.entries(pd.DataFrame([holding(r, **flaw)]), accepted).empty, flaw)
        raw = [holding(r), holding(r, entry_id="2")]
        rows = pos.entries(pd.DataFrame(raw), accepted)
        self.assertEqual(len(rows), 2)
        self.assertTrue(pos.unique(rows).empty)
        with self.assertRaises(ValueError):
            pos.aggregate(valid(), rows)

    def test_manager_aggregate_late_filing_and_void_after_missing_line(self):
        a, b, c = report(1), report(2), report(3, public=DAYS[2])
        correction = report(4, public=DAYS[3], cik=a["cik"], form="13F-HR/A", amendment="Y", agrees=False)
        checks = pos.reports(pd.DataFrame([correction, a, b, c]))
        raw = pd.DataFrame([holding(a), holding(b, shares=20), holding(c, shares=40)])
        rows = pos.entries(raw, checks)
        self.assertEqual(rows.loc[rows.cik == a["cik"], "replaced_by"].iloc[0], correction["accession"])
        results, _ = pos.aggregate(valid(), rows)
        self.assertEqual(results.f_13f_managers.tolist(), [2, 3, 2])
        self.assertEqual(results.f_13f_shares.tolist(), [30, 70, 60])
        self.assertEqual(results.f_13f_reported_usd.tolist(), [198, 297, 198])
        self.assertAlmostEqual(results.f_13f_concentration.iloc[0], 5 / 9)
        self.assertEqual(results.f_13f_age_days.iloc[0], 62)
        initial = pos.entries(raw, pos.reports(pd.DataFrame([a, b])))
        prefix, _ = pos.aggregate(valid(), initial)
        pd.testing.assert_frame_equal(results.iloc[:1], prefix.iloc[:1])

    def test_conflicting_class_only_when_public_and_same_day_restatement(self):
        a, b = report(1), report(2)
        c = report(3, public=DAYS[2])
        rows = pos.entries(pd.DataFrame([holding(a, share_class="CLASS A"), holding(b), holding(c, share_class="CL B")]),
                           pos.reports(pd.DataFrame([a, b, c])))
        out, detail = pos.aggregate(valid(), rows)
        self.assertEqual(out.day.tolist(), [T(DAYS[1])])
        self.assertEqual(detail["class_conflict_days"], 2)
        self.assertTrue(pos.aggregate(valid().assign(ticker="AAA.B"), rows)[0].empty)
        self.assertTrue(pos.reports(pd.DataFrame([a, report(4, cik=a["cik"], form="13F-HR/A")])).empty)
        with self.assertRaises(ValueError):
            pos.aggregate(valid(), rows.assign(filed_at=rows.known))

    def test_only_one_reporter_is_unknown_and_quarter_is_exact(self):
        a, b = report(1), report(2)
        rows = pos.entries(pd.DataFrame([holding(a), holding(b)]), pos.reports(pd.DataFrame([a, b])))
        self.assertTrue(pos.aggregate(valid(), rows.iloc[:1])[0].empty)
        stale = valid().assign(period=T("2022-09-30"))
        self.assertTrue(pos.aggregate(stale, rows)[0].empty)
        with self.assertRaises(ValueError):
            pos.aggregate(valid().assign(day=T(DAYS[0])), rows)


def _to_dates(row):
    return {name: v.date() if isinstance(v, pd.Timestamp) else v for name, v in row.items()}


def synthetic_pack(target, archive):
    a, b, c = report(1), report(2), report(3, public=DAYS[-1])
    archive.write("checks13f", [_to_dates(x) for x in (a, b, c)])
    archive.write("holdings13f", [_to_dates(holding(x)) for x in (a, b, c)])
    for name in ("sec_reports", "form4_owners", "us_identifiers"):
        archive.write(name, [dict(day=date.fromisoformat(Q), name=name)])
    src = Snapshot(archive.root)
    for name in ("sec_reports", "form4_owners", "us_identifiers"):
        src.path(name)
    key = fb.scope(["AAA"], DAYS[0], DAYS[-1])
    data = dict(aliases=aliases(), anchors=pd.DataFrame([anchor(1, "2022-11-01"), anchor(2, "2022-11-22")]),
                reports=pd.DataFrame([statement()]))
    files = {}
    for name, values in data.items():
        path = target / f"filings-{key[:16]}-{name}.parquet"
        values.to_parquet(path, index=False)
        files[name] = dict(rows=len(values), sha256=fb.file_sha(path))
    m = dict(schema=1, snapshot=src.version, tables=src.used, inputs={"2023q1": {"sub": "1" * 64, "num": "2" * 64}},
             scopes={key: files})
    (target / pack.MANIFEST).write_text(json.dumps(m), encoding="utf-8")
    r = [nport(1), nport(2)]
    evidence = {"nport_reports": r, "nport": [security(x) for x in r]}
    info = {}
    for name, values in evidence.items():
        path = target / (name + ".parquet")
        pd.DataFrame(values).to_parquet(path, index=False)
        info[name] = dict(rows=len(values), sha256=fb.file_sha(path))
    meta = dict(files=info, quarters=[dict(**RECEIPT, source_sha256=SOURCE)])
    (target / "nport_manifest.json").write_text(json.dumps(meta), encoding="utf-8")


class PortableArchive(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.target = self.root / "input"
        self.target.mkdir()
        self.window = dict(names=["AAA"], days=DAYS)
        synthetic_pack(self.target, Archive(self.root))

    def build(self):
        return filings.build(self.root, pack=self.target, **self.window)

    def seal(self):
        return filings.prepare_positions(self.root, {"one": self.window}, pack=self.target)

    def test_portable_roundtrip_no_borrowed_positions_or_price(self):
        before, _ = self.build()
        receipt = self.seal()
        self.assertEqual(set(receipt["tables"]), {"checks13f", "holdings13f"})
        after, meta = self.build()
        pd.testing.assert_frame_equal(before, after)
        self.assertEqual(set(before.columns), {"day", "symbol", "sector", "report_end", *filings.FEATURES})
        self.assertTrue(pd.isna(after.f_13f_shares.iloc[0]))
        self.assertEqual(after.f_13f_shares.iloc[1:].tolist(), [20, 20, 30])
        self.assertEqual(meta["availability"]["holding_rows"], 3)
        self.assertEqual(meta["non_null"]["f_net_income"], 3)
        self.assertEqual(meta["links"]["unique_issues"], 1)
        json.dumps(meta, allow_nan=False)
        for day in DAYS:
            receipt = filings.trace(self.root, "AAA", day, pack=self.target, **self.window)
            json.dumps(receipt, allow_nan=False)
            actual = after.loc[after.day.eq(T(day))].iloc[0]
            for f in filings.FEATURES:
                if pd.isna(actual[f]):
                    self.assertIsNone(receipt["features"][f])
                else:
                    self.assertAlmostEqual(receipt["features"][f], actual[f])
            for manager in receipt["managers"]["records"]:
                self.assertLess(manager["filed_at"], day)
                self.assertLessEqual(manager["known"], day)
            for item in receipt["statements"]:
                self.assertLessEqual(item["available_on"], day)
                self.assertTrue(item["source_sha256"]["sub"])
            if day == DAYS[0]:
                self.assertFalse(receipt["statements"])
            if day == DAYS[1]:
                self.assertEqual(receipt["managers"]["total"], 2)
                self.assertEqual(receipt["nport"]["total"], 2)

    def test_deny_unsigned_scope_and_trace(self):
        self.seal()
        with self.assertRaises(ValueError):
            filings.build(self.root, ["BBB"], DAYS, pack=self.target)
        with self.assertRaises(ValueError):
            filings.trace(self.root, "BBB", DAYS[0], pack=self.target, **self.window)
        with self.assertRaises(ValueError):
            filings.trace(self.root, "AAA", "2023-03-05", pack=self.target, **self.window)
        with self.assertRaises(ValueError):
            filings.build(self.root, ["AAA"], DAYS[::-1], pack=self.target)
        with self.assertRaises(ValueError):
            filings.build(self.root, ["AAA"], [*DAYS, DAYS[-1]], pack=self.target)

    def test_corrupted_data_never_fall_back_to_unverified_projection(self):
        self.seal()
        for pattern in ["*-aliases.parquet", "*-reports.parquet", "nport.parquet",
                        "nport_reports.parquet", "*-13f.parquet"]:
            path = next(self.target.glob(pattern))
            original = path.read_bytes()
            path.write_bytes(original + b"wrong")
            with self.assertRaises(ValueError, msg=pattern):
                self.build()
            path.write_bytes(original)

    def test_missing_identifier_pack_leaves_values_unknown(self):
        (self.target / "nport_manifest.json").rename(self.target / "unavailable.json")
        frame, meta = self.build()
        self.assertTrue(frame[list(filings.HOLDING_FIELDS)].isna().all().all())
        self.assertEqual(meta["holdings"]["status"], "no_verified_identifiers")
        self.assertTrue(frame.f_total_assets.notna().any())

    def test_mismatched_publication_quarter_and_upstream_receipts(self):
        path = self.target / pack.MANIFEST
        original = path.read_bytes()
        broken = json.loads(original)
        broken["tables"]["sec_reports"]["sha256"] = "0" * 64
        path.write_text(json.dumps(broken), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.build()
        path.write_bytes(original)
        p = self.target / "nport_reports.parquet"
        table = pd.read_parquet(p)
        table["filing_date"] = "2022-12-31"
        table.to_parquet(p, index=False)
        path = self.target / "nport_manifest.json"
        m = json.loads(path.read_bytes())
        m["files"]["nport_reports"]["sha256"] = fb.file_sha(p)
        path.write_text(json.dumps(m), encoding="utf-8")
        with self.assertRaises(ValueError):
            self.build()
