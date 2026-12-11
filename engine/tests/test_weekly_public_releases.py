"""Dated release snapshots, publication checks and independent source failures."""
from datetime import date
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
from early_winter import weekly_public_releases as rel


class WeeklyPublicReleasesTest(unittest.TestCase):
    def test_date_checked_official_bls_release_and_content(self):
        page = """<pre>Transmission embargoed until 8:30 a.m. (ET) Friday, November 13, 2026
        PRODUCER PRICE INDEXES - OCTOBER 2026
        The Producer Price Index for final demand rose 0.3 percent in October.</pre>"""
        url = rel.BLS + "/news.release/archives/ppi_11132026.htm"
        with patch.object(rel, "_read", return_value=page):
            row = rel._article((date(2026, 11, 13), "ppi", url))
            self.assertEqual(row["published_at"], "2026-11-13T08:30:00-05:00")
            self.assertIn("0.3 percent", row["summary"])
            with self.assertRaises(ValueError):
                rel._article((date(2026, 11, 12), "ppi", url))

    def test_partial_source_failure_preserves_other_source_and_replay(self):
        fed_url = rel.FED + "/newsevents/pressreleases/monetary20261112a.htm"
        requests = []
        def read(url):
            requests.append(url)
            if "bls.gov" in url:
                raise TimeoutError()
            if url.endswith("2026-press.htm"):
                return '<a href="/newsevents/pressreleases/monetary20261112a.htm">Latest</a><a href="/newsevents/pressreleases/monetary20261116a.htm">Later</a>'
            self.assertEqual(url, fed_url)
            return '<p class="article__time">November 12, 2026</p><h3 class="title">Verified notice</h3><p class="releaseTime">For release at 12:45 p.m. EST</p><p>The Board announced the following decision in its official notice.</p>'
        with tempfile.TemporaryDirectory() as tmp, patch.object(rel, "_read", side_effect=read):
            rows, gaps = rel.collect_releases("2026-11-13", cache_dir=tmp)
            self.assertEqual([r["url"] for r in rows], [fed_url])
            self.assertTrue(any("BLS" in g for g in gaps))
            self.assertEqual(rows[0]["published_at"], "2026-11-12T12:45:00-05:00")
            requests.clear()
            replay, gaps = rel.collect_releases("2026-11-13", allow_network=False, cache_dir=tmp)
            self.assertEqual(replay, rows)
            self.assertEqual(requests, [])
            self.assertTrue(gaps)

    def test_only_expected_release_types_in_calendar_week(self):
        cal = '<table><tr><td>Tuesday, November 10, 2026</td><td>08:30 AM</td><td>Consumer Price Index for October 2026</td></tr><tr><td>Friday, November 6, 2026</td><td>08:30 AM</td><td>Employment Situation for October 2026</td></tr></table>'
        with patch.object(rel, "_read", return_value=cal):
            entries = rel._archive_links("BLS", date(2026,11,7), date(2026,11,13))
        self.assertEqual(len(entries), 1)
        self.assertTrue(entries[0][2].endswith("cpi_11102026.htm"))


if __name__ == "__main__":
    unittest.main()
