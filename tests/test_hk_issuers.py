import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from winter_agents import hk_issuers


class HongKongIssuerTests(unittest.TestCase):
    def setUp(self):
        # Exercise the matching logic independently of the optional HKEX download.
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        local = Path(temp.name) / "names.json"
        local.write_text(json.dumps({"issuers": {
            "06862": {"name": "海底撈", "simplified": "海底捞"},
            "00700": {"name": "騰訊控股", "simplified": "腾讯控股", "rmb_counter": "80700"},
            "80700": {"name": "騰訊控股－Ｒ", "currency": "RMB"},
            "01698": {"name": "騰訊音樂－ＳＷ"}, "01810": {"name": "小米集團－Ｗ"},
            "03690": {"name": "美團－Ｗ", "rmb_counter": "83690"},
            "83690": {"name": "美團－ＷＲ", "currency": "RMB"},
        }}), encoding="utf-8")
        self.enterContext(patch.object(hk_issuers, "_DIRECTORY", local))
        hk_issuers._directory.cache_clear()
        self.addCleanup(hk_issuers._directory.cache_clear)

    def test_official_names_aliases_and_qualified_codes(self):
        for question in ("海底撈", "海底捞值得买吗"):
            self.assertEqual(hk_issuers.lookup_names(question), [("6862.HK", "海底撈")])
        for question in ("騰訊", "腾讯控股"):
            self.assertEqual(hk_issuers.lookup_names(question), [("0700.HK", "騰訊控股")])
        self.assertEqual(hk_issuers.lookup_symbol("00700.HK"), "騰訊控股")
        self.assertEqual(hk_issuers.lookup_symbol("700.hk"), "騰訊控股")
        self.assertIsNone(hk_issuers.lookup_symbol("700"))
        self.assertIsNone(hk_issuers.lookup_symbol("688981.SH"))
        self.assertEqual(hk_issuers.lookup_names("688981.SH"), [])

    def test_longest_complete_names_keep_distinct_issuers_and_counters(self):
        self.assertEqual(hk_issuers.lookup_names("騰訊音樂跟騰訊哪家好？"), [
            ("1698.HK", "騰訊音樂－ＳＷ"), ("0700.HK", "騰訊控股")])
        self.assertEqual(hk_issuers.lookup_names("騰訊控股-R 和海底撈"), [
            ("80700.HK", "騰訊控股－Ｒ"), ("6862.HK", "海底撈")])
        self.assertEqual(hk_issuers.lookup_names("騰訊定係美團人民幣櫃台？"), [
            ("0700.HK", "騰訊控股"), ("83690.HK", "美團－ＷＲ")])
        self.assertEqual(hk_issuers.lookup_names("小米集團-W"), [("1810.HK", "小米集團－Ｗ")])

    def test_no_derivatives_guess_or_name_hidden_in_an_unrelated_phrase(self):
        for question in ("00981", "能源板塊", "營運成長和盈利", "騰訊認購證", "騰訊牛熊證"):
            self.assertEqual(hk_issuers.lookup_names(question), [])

    def test_duplicate_short_name_and_missing_directory(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "names.json"
            self.addCleanup(hk_issuers._directory.cache_clear)
            with patch.object(hk_issuers, "_DIRECTORY", path):
                hk_issuers._directory.cache_clear()
                self.assertEqual(hk_issuers.lookup_names("測試公司"), [])
                self.assertIsNone(hk_issuers.lookup_symbol("1111.HK"))
                path.write_text(json.dumps({"issuers": {
                    "01111": {"name": "測試公司"}, "02222": {"name": "測試公司"},
                }}), encoding="utf-8")
                hk_issuers._directory.cache_clear()
                self.assertEqual(hk_issuers.lookup_names("測試公司"), [
                    ("1111.HK", "測試公司"), ("2222.HK", "測試公司")])
