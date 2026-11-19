"""Portable entry point. Does not connect to a broker or read an API key."""
from pathlib import Path
import sys

ROOT = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path[:0] = [str(ROOT / "src"), str(ROOT / "vendor" / "ndxbots" / "src")]

if __name__ == "__main__":
    from early_winter.runner import main
    raise SystemExit(main(ROOT))
