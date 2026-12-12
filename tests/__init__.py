"""Configure Winter import paths in isolated mode before running tests."""
import os
import runtime

os.environ.setdefault("WINTER_ISOLATED_TEST", "1")
runtime.configure(preserve_test_env=True)
