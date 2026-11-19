"""Compatibility entry point; install vendor/ndxbots before using this CLI."""
from ndxbots.order import main

if __name__ == "__main__":
    raise SystemExit(main())
