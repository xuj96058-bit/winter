"""Synthetic Market Hub tests. No installed data, paid services or sealed returns."""
from __future__ import annotations

from datetime import date
from hashlib import sha256
import json
from pathlib import Path
import tempfile
import unittest

import numpy as np
import pandas as pd
import pyarrow as pa
import pyarrow.parquet as pq

from winter_agents.alpha_lab import hub
from winter_agents.alpha_lab.intraday import edges
from winter_agents.quant_science import estimators


class Archive:
    """Small immutable table batches with production-format receipts."""
    def __init__(self, root):
        self.root = Path(root)
        for name in ("tables", "receipts"):
            (self.root / name).mkdir()
        self.data = {"schema": 1, "tables": {}, "batches": {}}

    def write(self, name, rows, *, types=None, deps=None):
        arr = pa.Table.from_pylist(rows)
        for col, tp in (types or {}).items():
            arr = arr.set_column(arr.column_names.index(col), col, arr[col].cast(tp))
        buf = pa.BufferOutputStream()
        pq.write_table(arr, buf, row_group_size=70)
        raw = buf.getvalue().to_pybytes()
        uid = sha256(raw).hexdigest()
        (self.root / "tables" / (uid + ".parquet")).write_bytes(raw)
        dates = [row["day"] for row in rows]
        item = dict(bytes=len(raw), rows=len(rows), sha256=uid, provider="synthetic", group=name,
                    start=str(min(dates)), end=str(max(dates)))
        receipt = dict(schema=1, group=name, tables={name: item}, dependencies=deps or {})
        content = json.dumps(receipt).encode()
        version = sha256(content).hexdigest()
        (self.root / "receipts" / (version + ".json")).write_bytes(content)
        self.data["tables"][name] = dict(item, version=version)
        self.data["batches"][name] = version
        self.save()
        return self.root / "tables" / (uid + ".parquet")

    def save(self):
        (self.root / "catalog.json").write_text(json.dumps(self.data), encoding="utf-8")


def synthetic(day, i, name="AAA"):
    close = 51 + np.sin(i / 4) + np.cos(i / 5) + i * .012
    return dict(day=day, available_on=day, symbol=name, aopen=close - .4,
                ahigh=close + .6, alow=close - .6, aclose=close,
                volume=3000 + 17 * (i % 11), close=2 * close, valid=True)


def member(day, name="AAA"):
    return dict(day=day, symbol=name, sp500=True, ndx100=False, available_on=day)


class Base(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.db = Archive(self.root)
        self.days = list(hub.exchange_sessions("XNYS", date(2022, 1, 1), date(2024, 7, 8)))
        self.prices = [synthetic(d, i) for i, d in enumerate(self.days)]
        self.members = [member(d) for d in self.days[32:]]
        self.db.write("us_history", self.prices)
        self.db.write("us_universe", self.members)

    def panel(self, left=210, right=-1, names=("AAA",), **options):
        return hub.panel(self.root, list(names), str(self.days[left]), str(self.days[right]), **options)


class Daily(Base):
    def test_vintage_membership_no_backfill_no_late_admission(self):
        dates = self.days
        self.db.write("us_universe", [
            member(d, sym) for i, d in enumerate(dates)
            for sym in (("AAA", "ZZZ~202010") if i < 230 else ("BBB",))
        ] + [dict(member(dates[220], "SUS"), available_on=dates[222])])
        end = str(dates[231])
        own = hub.admissions(self.root, str(dates[210]), end)
        self.assertEqual(own, {"AAA": str(dates[210]), "BBB": str(dates[230]), "ZZZ~202010": str(dates[210])})
        self.assertEqual(hub.universe(self.root, str(dates[210]), str(dates[215])), ["AAA", "ZZZ~202010"])
        x, meta = self.panel(210, 231, names=("BBB", "AAA"))
        self.assertEqual(x.duplicated(["day", "symbol"]).sum(), 0)
        self.assertEqual(x.shape[0], 44)
        self.assertEqual(meta["member_rows"], 22)
        self.assertEqual(meta["missing_member_prices"], 2)
        self.assertEqual(meta["priced_member_rows"], 20)
        self.assertTrue(x.loc[x.symbol.eq("BBB"), "close"].isna().all())
        aaa = x.loc[x.symbol.eq("AAA")]
        self.assertTrue(aaa.close.notna().all())
        self.assertEqual(aaa.member.sum(), 20)
        self.assertTrue(x.day.is_monotonic_increasing)
        self.assertIsNone(x.day.dt.tz)
        self.assertEqual(meta["version"], hub.inventory(self.root)["version"])
        json.dumps(meta, allow_nan=False)

    def test_warmup_and_frozen_feature_prefix(self):
        self.assertEqual(hub.sessions(self.root)[0], str(self.days[32]))
        self.assertEqual(hub.warmup_start(self.root, str(self.days[210]), 127), str(self.days[83]))
        x, info = self.panel(210, 300, warmup=127)
        y, _ = self.panel(210, 271, warmup=127)
        pd.testing.assert_frame_equal(y, x.iloc[:len(y)])
        self.assertEqual(info["warmup_start"], str(self.days[83]))
        self.assertEqual(info["feature_rows"]["f_dfa"], len(x))
        self.assertEqual(x.day.iloc[0], pd.Timestamp(self.days[210]))
        prices = pd.DataFrame(self.prices).iloc[:211]
        expected = estimators.scaling(np.diff(np.log(prices.aclose.to_numpy())))[1][-1]
        self.assertAlmostEqual(expected, x.f_dfa.iloc[0], places=10)
        proxy = (prices.aclose.pct_change().abs() / (prices.volume * prices.close / 1e6)).tail(20).mean()
        self.assertAlmostEqual(x.f_amihud.iloc[0], proxy, places=11)
        z, _ = self.panel(210, 340, warmup=0)
        self.assertTrue(z.f_dfa[:126].isna().all())
        self.assertTrue(z.f_dfa[126:].notna().all())

    def test_missing_or_late_prices_are_not_compressed(self):
        self.prices[225]["available_on"] = self.days[226]
        self.prices[228]["volume"] = 0
        self.prices[235]["ahigh"] = 1.
        self.prices[240]["valid"] = False
        self.db.write("us_history", self.prices)
        x, info = self.panel(220, 400)
        self.assertEqual(info["missing_member_prices"], 4)
        self.assertTrue(x.iloc[[5, 8, 15, 20]].close.isna().all())
        self.assertTrue(x.f_dfa.iloc[5:147].isna().all())
        self.assertTrue(x.f_dfa.iloc[147:].notna().all())
        self.assertTrue(x.f_ret.iloc[6:7].isna().all())
        self.assertTrue(x.member.all())

    def test_guard_keeps_warmup_and_excluded_records_separate(self):
        self.db.write("us_history", self.prices + [
            self.prices[9], self.prices[300], synthetic(self.days[220], 220, "OTHER")] * 2)
        x, _ = self.panel(210, 250, warmup=127)
        self.assertEqual(x.shape[0], 41)
        with self.assertRaisesRegex(ValueError, "重複"):
            self.panel(210, 251, names=("AAA", "OTHER"))
        with self.assertRaises(ValueError):
            self.panel(210, 400, names=[])
        for symbol in ("../ABC", "", "BRK.B~bbb", "TSLA / XOM", "AAPL,MSFT"):
            with self.assertRaises(ValueError):
                self.panel(names=(symbol,))
        with self.assertRaises(ValueError):
            self.panel(extras=["new"])
        with self.assertRaises(ValueError):
            self.panel(warmup=-1)

    def test_new_names_do_not_change_earlier_univariate_features(self):
        self.db.write("us_history", self.prices + [
            dict(synthetic(d, 9 * i + 5, "BBB"), volume=1e8)
            for i, d in enumerate(self.days)
        ])
        self.db.write("us_universe", self.members + [member(d, "BBB") for d in self.days[240:]])
        alone, audit = self.panel(210, 275)
        together, _ = self.panel(210, 275, names=["AAA", "BBB"])
        pd.testing.assert_frame_equal(alone, together.loc[together.symbol.eq("AAA")].reset_index(drop=True))
        self.assertEqual(set(audit["definitions"]), set(audit["features"]))
        self.assertFalse(together.loc[together.symbol.eq("BBB") & (together.day < self.days[240].isoformat()),
                                      "member"].any())

    def test_beyond_32_stocks_and_2000_sessions(self):
        ids = [f"T{i}" for i in range(37)]
        d = list(hub.exchange_sessions("XNYS", date(2013, 1, 1), date(2021, 12, 31)))
        sampled = [synthetic(day, i, name) for name in ids for i, day in enumerate(d[:130])]
        self.db.write("us_history", [*sampled, synthetic(d[-1], len(d), ids[-1])])
        self.db.write("us_universe", [member(d[0], ids[0]), member(d[-1], ids[-1])])
        x, audit = hub.panel(self.root, ids, str(d[0]), str(d[-1]))
        self.assertGreater(audit["sessions"], 2000)
        self.assertEqual(len(x), len(d) * len(ids))
        self.assertEqual(x.f_dfa.notna().sum(), 4 * len(ids))
        self.assertEqual(audit["member_rows"], 2)

    def test_snapshot_integrity_and_dependencies(self):
        self.db.data["tables"]["us_history"]["rows"] += 1
        self.db.save()
        with self.assertRaisesRegex(ValueError, "收據"):
            self.panel()
        path = self.db.write("us_history", self.prices)
        raw = path.read_bytes()
        path.write_bytes(raw[:-1] + bytes([raw[-1] ^ 1]))
        with self.assertRaisesRegex(ValueError, "指紋"):
            self.panel()
        self.db.write("us_history", self.prices, deps={"us_universe": "0" * 64})
        with self.assertRaisesRegex(ValueError, "上游"):
            self.panel()


def _minutes(d, n, shift=0):
    a, b = edges(pd.DatetimeIndex([d]))
    starts = list(range(int(a[0]), int(b[0]), 60_000 * n))
    rows = []
    for i, t in enumerate(starts):
        row = dict(symbol="AAA", day=d, available_on=d,
                   open=100., high=102., low=99., close=101. if i == len(starts) - 1 else 100., volume=20)
        if n == 5:
            row["end_ms"] = t + n * 60_000 + shift
        else:
            row.update(start_ms=t + shift, session="rth", valid=True)
        rows.append(row)
    return rows


class Intraday(Base):
    def setUp(self):
        super().setUp()
        for name in ("us_30m_checks", "us_intraday_checks"):
            self.db.write(name, [dict(symbol="AAA", day=d, available_on=d, complete=True,
                                      upstream_flag=False, close_gap_bps=(11 if i == 1 else 0))
                                 for i, d in enumerate(self.days[-5:])])
        for width in (1, 5, 30):
            rows = []
            for i, d in enumerate(self.days[-5:]):
                session = _minutes(d, width)
                if i == 0:
                    session[3] = session[1]  # slot duplicated even though count is correct
                if i == 3:
                    session.pop()
                rows.extend(reversed(session))
            self.db.write(f"us_sip_{width}m", rows)

    def test_streamed_regular_session_completeness_and_half_day(self):
        x, audit = self.panel(-5, -1, extras=["1m", "5m", "30m"])
        self.assertEqual(x.day[2], pd.Timestamp("2024-07-03"))
        self.assertEqual(audit["extras"]["1m"]["rows"], 2)
        for cadence in ["1m", "5m", "30m"]:
            v = x["f_rv" + cadence]
            self.assertEqual(v.notna().tolist(), [False, False, True, False, True])
            self.assertAlmostEqual(v.iloc[2], np.log(1.01))
            self.assertAlmostEqual(x["f_last" + cadence].iloc[2], np.log(1.01))
            self.assertAlmostEqual(x["f_late_volume" + cadence].iloc[2], 30 / 210)
            self.assertAlmostEqual(x["f_late_volume" + cadence].iloc[-1], 30 / 390)
        self.assertEqual(audit["priced_member_rows"], 5)

    def test_completed_bars_are_not_conditioned_on_later_quality(self):
        days = self.days
        bars = hub.bars(self.root, ["AAA"], str(days[-4]), str(days[-2]))
        self.assertEqual(bars.shape[0], 78 + 42 + 77)
        self.assertTrue(bars.end_ms.is_monotonic_increasing)
        self.assertListEqual(list(bars.columns), ["symbol", "day", *hub.BAR, "end_ms"])
        self.assertTrue(hub.bars(self.root, ["BBB"], str(days[-4]), str(days[-2])).empty)
        with self.assertRaisesRegex(ValueError, "重複"):
            hub.bars(self.root, ["AAA"], str(days[-5]), str(days[-1]))
        self.db.write("us_sip_5m", _minutes(days[-1], 5, 60_000))
        with self.assertRaisesRegex(ValueError, "時段"):
            hub.bars(self.root, ["AAA"], str(days[-1]), str(days[-1]))

    def test_missing_optional_tables_leave_explicit_nan(self):
        self.db.data["tables"].pop("us_30m_checks")
        self.db.save()
        x, info = self.panel(-5, -1, extras=["30m", "xbrl", "form4", "13f"])
        self.assertTrue(all(v["status"] == "unavailable" for v in info["extras"].values()))
        self.assertTrue(x[["f_rv30m", "f_cash_assets", "f_insider_flow20", "f_13f_activity"]].isna().all().all())
        self.assertTrue(x.f_dfa.notna().all())
