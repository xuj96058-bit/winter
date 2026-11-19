"""Run the diagnosed, half-centred research iteration with unchanged scoring."""
from pathlib import Path
import sys
sys.dont_write_bytecode = True
ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "vendor/ndxbots/src")]
from early_winter.training_v4 import main
if __name__ == "__main__":
    raise SystemExit(main(ROOT))
