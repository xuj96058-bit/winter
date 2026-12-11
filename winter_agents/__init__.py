"""Winter research and quantitative strategy services."""
import os
import runtime

if os.environ.get("WINTER_SKIP_AUTO_CONFIGURE") != "1":
    runtime.configure(preserve_test_env=True)
