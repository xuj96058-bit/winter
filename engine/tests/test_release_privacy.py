"""Release checks inspect staged content and never echo matched values."""
import importlib.util
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest

MODULE_PATH = Path(__file__).resolve().parents[1] / "scripts" / "check_release_privacy.py"
SPEC = importlib.util.spec_from_file_location("release_privacy", MODULE_PATH)
privacy = importlib.util.module_from_spec(SPEC)
sys.modules[SPEC.name] = privacy
SPEC.loader.exec_module(privacy)


class ReleasePrivacyTests(unittest.TestCase):
    def test_provider_token_detected_without_retaining_value(self):
        token = "sk-proj-" + "aB7cD9eF2gH4jK6mN8pQ3rS5tU1vW0xY"
        findings = privacy.scan_bytes("settings.py", ("key = '" + token + "'").encode())
        self.assertEqual(findings[0].category, "provider credential")
        self.assertNotIn(token, repr(findings))

    def test_home_path_detects_json_escaping_and_unix(self):
        for path in ("C:" + "\\\\" + "Users" + "\\\\" + "private-person", "/" + "home/private-person/project"):
            self.assertIn("personal absolute path", [f.category for f in privacy.scan_bytes("report.json", path.encode())])

    def test_documented_placeholders_and_public_url_allowed(self):
        content = b'key="sk-proj-example-placeholder-token"\nhttps://github.com/owner/repo\nuser@example.com\nC:/Users/username/app\n'
        self.assertEqual(privacy.scan_bytes(".env.example", content), [])

    def test_no_blanket_test_file_exemption(self):
        token = "ghp_" + "A1b2C3d4E5f6G7h8I9j0K1l2M3n4O5p6"
        self.assertTrue(privacy.scan_bytes("tests/fixture.py", token.encode()))

    def test_binary_and_runtime_file_detection(self):
        self.assertEqual(privacy.scan_bytes("OpenD.exe", b"MZ\x00")[0].category, "executable binary")
        self.assertEqual(privacy.scan_bytes("data/news.sqlite3", b"SQLite format 3\x00")[0].category, "runtime database")
        self.assertEqual(privacy.scan_bytes(".env", b"KEY=")[0].category, "private configuration file")

    def test_email_locations_without_values(self):
        value = "private.person" + "@" + "personalmail.net"
        findings = privacy.scan_bytes("config.txt", value.encode())
        self.assertEqual(findings[0].category, "email address requiring review")
        self.assertNotIn(value, repr(findings))

    def test_url_userinfo_is_not_email_but_query_email_is(self):
        self.assertEqual(privacy.scan_bytes("url.py", b"https://user:password@api.provider.com/v1"), [])
        value = "https://provider.com/?email=private.person" + "@" + "personalmail.net"
        self.assertEqual(privacy.scan_bytes("url.py", value.encode())[0].category, "email address requiring review")

    def test_staged_scan_uses_index_not_working_tree(self):
        with tempfile.TemporaryDirectory(dir=MODULE_PATH.parents[2]) as temp:
            root = Path(temp)
            def git(*args):
                subprocess.run(["git", "-C", str(root), *args], check=True, stdout=subprocess.PIPE, stderr=subprocess.PIPE)
            git("init", "-q")
            target = root / "config.txt"
            target.write_text("/" + "Users/private-person/project", encoding="utf-8")
            git("add", "config.txt")
            target.write_text("safe working tree", encoding="utf-8")
            count, findings = privacy.scan_repository(root)
            self.assertEqual(count, 1)
            self.assertEqual(findings[0].category, "personal absolute path")
            self.assertEqual(privacy.scan_repository(root, all_tracked=True)[1], [])


if __name__ == "__main__":
    unittest.main()
