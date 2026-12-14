"""Offline prospective registration and one-shot settlement on a temporary clock and DB."""
from concurrent.futures import ThreadPoolExecutor
from copy import deepcopy
import csv
from datetime import datetime, timedelta, timezone
from hashlib import sha256
from io import StringIO
import math
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from winter_agents import quant_committee as committee
from winter_agents import quant_forward as forward


def review(kind="vrp"):
    rules = committee.protocol()
    item = dict(kind=kind, rule=deepcopy(committee.RULES[kind]),
                data_sha256=rules["sources"][int(kind == "vrp")],
                symbols=["SPY", "^VIX"] if kind == "vrp" else sorted(forward.replay.archive.SYMBOLS),
                base=dict(audit_error=0.), stress=dict(flags=["negative_net"]),
                statistics=dict(status="ok", failure_flags=[], reason_codes=[], passes=False))
    item.update(committee.decide(item, item["statistics"]))
    return dict(protocol=rules, execution_authorized=False, research_only=True, strategies={kind: item})


def encoded(rows):
    output = StringIO(newline="")
    csv.writer(output).writerows(rows)
    return output.getvalue().encode("utf-8")


def read_template(key, path, stamp):
    data = forward.template(key, db_path=path)
    rows = list(csv.reader(StringIO(data.decode("utf-8-sig"))))
    count = {}
    for row in rows[1:]:
        symbol = row[1]
        t = count.get(symbol, 0)
        count[symbol] = t+1
        close = 20. if symbol == "^VIX" else 100 + .02*t + math.sin(t/3 + len(count))
        row[2:] = [str(close-.10), str(close), str(close), "0", "https://example.org/quotes/data.csv",
                   stamp.isoformat()]
    return rows


class Prospective(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "research.sqlite3"
        self.clock = datetime(2026, 11, 25, 22, tzinfo=timezone.utc)
        self.timer = patch.object(forward, "_now", side_effect=lambda: self.clock)
        self.timer.start()
        self.addCleanup(self.timer.stop)

    def _register(self, kind="vrp"):
        return forward.register(review(kind), kind, db_path=self.path)

    def _rows(self):
        return forward.history(db_path=self.path)

    def _ready(self, kind="vrp"):
        key = self._register(kind)
        self.clock = datetime.fromisoformat(self._rows()[0]["due_at"]) + timedelta(minutes=1)
        return key, read_template(key, self.path, self.clock)

    def test_real_calendar_and_maturity_gate(self):
        self.assertEqual(self._rows(), [])
        self.assertFalse(self.path.exists())
        key = self._register()
        plan, = self._rows()
        self.assertEqual(plan["start"], "2026-11-27")  # Skip Thanksgiving.
        self.assertEqual(plan["sessions"], 63)
        self.assertEqual(plan["evidence"], "registered_only")
        self.assertEqual(plan["decision"], "reject")
        self.assertFalse(plan["promotion_authorized"])
        self.assertEqual(plan["status"], "pending")
        rows = read_template(key, self.path, self.clock)
        self.assertEqual(len(rows), 1 + 2*(300+63))
        self.assertEqual(rows[1][0], plan["warmup_start"])
        self.assertEqual(rows[-1][0], plan["end"])
        self.assertEqual(rows[1 + 2*300][0], plan["start"])
        self.assertNotIn("2026-12-25", [r[0] for r in rows])
        due = datetime.fromisoformat(plan["due_at"])
        self.clock = due - timedelta(microseconds=1)
        with self.assertRaisesRegex(ValueError, "尚未到期"):
            forward.settle(key, b"dummy", db_path=self.path)
        self.clock = due
        self.assertEqual(self._rows()[0]["status"], "ready")

    def test_no_relabeling_retries_or_forged_approval(self):
        key = self._register()
        self.clock += timedelta(days=15)
        doc = review()
        with self.assertRaisesRegex(ValueError, "重疊"):
            forward.register(dict(doc, run_id="different"), "vrp", db_path=self.path)
        for field, value in [("decision", "eligible_for_holdout"), ("kind", "rotation"),
                             ("execution_authorized", True), ("symbols", ["SPY"])]:
            changed = deepcopy(doc)
            changed["strategies"]["vrp"][field] = value
            with self.assertRaisesRegex(ValueError, "不符"):
                forward.register(changed, "vrp", db_path=self.path)
        bad = deepcopy(doc)
        bad["protocol"]["code"]["quant_papers.py"] = "changed"
        with self.assertRaisesRegex(ValueError, "指紋"):
            forward.register(bad, "vrp", db_path=self.path)
        bad = deepcopy(doc)
        bad["strategies"]["vrp"]["rule"]["title"] = "renamed"
        with self.assertRaisesRegex(ValueError, "不符"):
            forward.register(bad, "vrp", db_path=self.path)
        another = self._register("bab")
        self.assertEqual([row["id"] for row in self._rows()], [another, key])

    def test_replay_once_no_upgrade_and_receipt_binding(self):
        key, rows = self._ready()
        raw = encoded(rows)
        report = forward.settle(key, raw, db_path=self.path)
        self.assertEqual(report["evidence"], "uploaded_unverified")
        self.assertEqual(report["decision"], "reject")
        self.assertFalse(report["execution_authorized"] or report["promotion_authorized"])
        self.assertEqual(report["source_sha256"], sha256(raw).hexdigest())
        self.assertGreater(report["base"]["return_pct"], report["double"]["return_pct"])
        self.assertEqual(report["base"]["borrow_pct"], 0)
        for scenario in ("base", "double", "high_borrow", "delay"):
            self.assertLess(report[scenario]["audit_error"], 1e-9)
        with self.assertRaisesRegex(ValueError, "不可重試"):
            forward.settle(key, raw, db_path=self.path)
        row, = self._rows()
        self.assertEqual(row["status"], "settled")
        self.assertEqual(row["report"], report)
        self.assertNotIn("example.org", str(row))
        with sqlite3.connect(self.path) as db:
            db.execute("UPDATE forward_result SET upload=?", (b"modified",))
        db.close()
        with self.assertRaisesRegex(ValueError, "指紋"):
            self._rows()

    def test_one_invalid_or_missing_observation_blocks_all_results(self):
        key, rows = self._ready()
        last = datetime.fromisoformat(self._rows()[0]["end"])
        cases = [(1, 0, "2026-12-25"), (-1, 0, (last + timedelta(days=1)).date().isoformat()),
                 (1, 1, "OTHER"), (11, 2, "NaN"), (11, 3, ""), (11, 3, "1e109"),
                 (11, 2, "0"), (11, 2, "48"), (11, 4, "123.45"), (11, 5, "-1"),
                 (11, 5, "0.50"), (12, 5, "1"), (12, 4, "21"), (1, 6, "http://example.org"),
                 (1, 6, "https://example.org/feed?user=abc"), (1, 6, "https://example.org/changed"),
                 (1, 7, self.clock.replace(tzinfo=None).isoformat()),
                 (1, 7, (self.clock + timedelta(seconds=1)).isoformat()),
                 (1, 7, (self.clock - timedelta(minutes=2)).isoformat())]
        for i, col, bad in cases:
            old, rows[i][col] = rows[i][col], bad
            with self.subTest(i=i, col=col, bad=bad), self.assertRaises(ValueError):
                forward.settle(key, encoded(rows), db_path=self.path)
            rows[i][col] = old
        for raw in (b"", b"\xff\xaa", encoded(rows[:-1]), encoded([rows[0]] + rows[3:]),
                    encoded(rows + [rows[-1]]), encoded(rows[1:])):
            with self.assertRaises(ValueError):
                forward.settle(key, raw, db_path=self.path)
        self.assertEqual(self._rows()[0]["status"], "ready")
        # Correctly adjusted dividend. Raw quotes and cash distribution enter
        # the book once. Adjusted closes serve only to verify the factors.
        rows[3][5] = "1"
        rows[1][4] = str(float(rows[1][3]) - 1)
        self.assertEqual(forward.settle(key, encoded(rows), db_path=self.path)["sessions"], 63)

    def test_observation_rule_or_calendar_change_requires_frozen_version(self):
        key, rows = self._ready("stat_arb")
        with patch.object(forward, "_code", return_value="other"):
            with self.assertRaisesRegex(ValueError, "變更"):
                forward.settle(key, encoded(rows), db_path=self.path)
        result = forward.settle(key, encoded(rows), db_path=self.path)
        self.assertEqual(len(result["sources"]), 11)
        self.assertEqual(result["kind"], "stat_arb")
        self.assertEqual(self._rows()[0]["status"], "settled")
        self.assertNotEqual(key, self._register("stat_arb"))
        self.clock = datetime(2028, 12, 31, tzinfo=timezone.utc)
        with self.assertRaisesRegex(ValueError, "日曆"):
            self._register("rotation")

    def test_concurrent_register_and_settle_have_one_winner(self):
        def attempt(call):
            try:
                return call()
            except ValueError:
                return None

        with ThreadPoolExecutor(max_workers=2) as pool:
            keys = list(filter(None, pool.map(attempt, [self._register]*2)))
            self.assertEqual(len(keys), 1)
            self.clock = datetime.fromisoformat(self._rows()[0]["due_at"]) + timedelta(seconds=1)
            data = encoded(read_template(keys[0], self.path, self.clock))
            calls = [lambda: forward.settle(keys[0], data, db_path=self.path)]*2
            self.assertEqual(sum(x is not None for x in pool.map(attempt, calls)), 1)
        self.assertEqual(len(self._rows()), 1)

    def test_deleting_settlement_does_not_reopen_upload(self):
        key, rows = self._ready()
        raw = encoded(rows)
        forward.settle(key, raw, db_path=self.path)
        with sqlite3.connect(self.path) as db:
            db.execute("DELETE FROM forward_result WHERE id=?", (key,))
        db.close()
        with self.assertRaisesRegex(ValueError, "不完整"):
            forward.settle(key, raw, db_path=self.path)
        with self.assertRaisesRegex(ValueError, "不完整"):
            self._rows()

    def test_extra_history_cannot_change_model_initialization(self):
        key, rows = self._ready("stat_arb")
        with sqlite3.connect(self.path) as db:
            plan = forward._plan(db, key)
        db.close()
        original, _ = forward._market(plan, encoded(rows), self.clock)
        days = [d.isoformat() for d in forward._DAYS]
        previous = days[days.index(plan["warmup_start"])-1]
        extra = [[previous, *r[1:]] for r in rows[1:12]]
        extended, _ = forward._market(plan, encoded([rows[0], *extra, *rows[1:]]), self.clock)
        self.assertEqual(len(extended.close), 363)
        self.assertTrue(original.signals().equals(extended.signals()))
