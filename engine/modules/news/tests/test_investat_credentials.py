import ctypes
import unittest
from unittest.mock import patch

from early_winter_news import investat_credentials as credentials


class VaultTests(unittest.TestCase):
    def setUp(self):
        native = patch.object(credentials, "_api")
        self.api = native.start().return_value
        self.addCleanup(native.stop)

    def test_save_replaces_current_users_persistent_generic_credential(self):
        writes = []

        def write(pointer, flags):
            entry = ctypes.cast(pointer, ctypes.POINTER(credentials._Credential)).contents
            blob = ctypes.string_at(entry.CredentialBlob, entry.CredentialBlobSize)
            writes.append((entry.TargetName, entry.Type, entry.Persist, flags, blob.decode("utf-16-le")))
            return True

        self.api.CredWriteW.side_effect = write
        credentials.save_token("  first-test-token  ")
        credentials.save_token("second-test-token")
        self.assertEqual(writes, [(credentials._TARGET, 1, 2, 0, "first-test-token"),
                                  (credentials._TARGET, 1, 2, 0, "second-test-token")])

    def test_reads_value_and_frees_native_allocation_each_time(self):
        raw = "fake-test-token".encode("utf-16-le")
        buffer = (ctypes.c_ubyte * len(raw)).from_buffer_copy(raw)
        entry = credentials._Credential(CredentialBlobSize=len(raw), CredentialBlob=buffer)

        def read(target, kind, flags, out):
            self.assertEqual((target, kind, flags), (credentials._TARGET, 1, 0))
            ctypes.cast(out, ctypes.POINTER(ctypes.POINTER(credentials._Credential)))[0] = ctypes.pointer(entry)
            return True

        self.api.CredReadW.side_effect = read
        self.assertEqual(credentials.saved_token(), "fake-test-token")
        entry.CredentialBlobSize = 1  # invalid UTF-16
        self.assertEqual(credentials.saved_token(), "")
        self.assertEqual(self.api.CredFree.call_count, 2)

    def test_missing_or_unavailable_store_allows_fallback(self):
        self.api.CredReadW.return_value = False
        self.assertEqual(credentials.saved_token(), "")
        self.api.CredFree.assert_not_called()
        with patch.object(credentials, "_api", side_effect=OSError("unavailable")):
            self.assertEqual(credentials.saved_token(), "")
            with self.assertRaises(OSError):
                credentials.save_token("cannot-save-this-test-token")
            with self.assertRaises(OSError):
                credentials.forget_token()

    def test_invalid_values_never_reach_windows(self):
        for value in (None, "", " ", "test\ntoken", "test\rtoken", "test\0token", "x" * 1300):
            with self.assertRaises(ValueError):
                credentials.save_token(value)
        self.api.CredWriteW.assert_not_called()

    def test_writes_and_deletions_report_windows_errors(self):
        if not hasattr(ctypes, "WinError"):
            self.skipTest("Windows error handling")
        self.api.CredWriteW.return_value = False
        self.api.CredDeleteW.return_value = False
        with patch.object(ctypes, "get_last_error", return_value=5):
            with self.assertRaises(OSError):
                credentials.save_token("test-token")
            with self.assertRaises(OSError):
                credentials.forget_token()
        with patch.object(ctypes, "get_last_error", return_value=1168):
            credentials.forget_token()
        self.api.CredDeleteW.assert_called_with(credentials._TARGET, 1, 0)
