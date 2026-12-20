"""Reproducible offline front end for the same reviewed rules as the Streamlit panel."""
from __future__ import annotations

import argparse
import os
import json
from pathlib import Path
import re

from .intraday_program import validate
from .intraday_store import encode


def generate(spec, symbol):
    """Emit a fixed driver and validated JSON data. All execution stays in the rule interpreter."""
    payload=encode(validate(spec)).decode("utf8")
    if not re.fullmatch(r"[A-Z][A-Z0-9.-]{0,11}",symbol):
        raise ValueError("請核對代號。")
    return (f'"""Run from the Winter installation root with its engine virtual environment."""\n'
            'from pathlib import Path\nimport json\nimport sys\n\n'
            'if __name__ == "__main__":\n'
            '    root = Path.cwd()\n'
            '    if not (root / "winter_agents" / "intraday_cli.py").is_file():\n'
            '        raise SystemExit("Run this file from the Winter installation root.")\n'
            '    sys.path.insert(0, str(root))\n'
            '    from winter_agents.intraday_cli import main\n'
            f'    main(default_rules=json.loads({payload!r}), default_symbol={symbol!r})\n').encode("utf8")


def main(default_rules=None, default_symbol=None):
    import runtime
    runtime.configure(preserve_test_env=os.environ.get("WINTER_ISOLATED_TEST")=="1")
    from . import chan_data, intraday_replay
    p=argparse.ArgumentParser(description="Offline single-symbol validation. No orders.")
    p.add_argument("--rules",type=Path,required=default_rules is None)
    p.add_argument("--symbol",default=default_symbol,required=default_symbol is None)
    p.add_argument("--csv",type=Path)
    p.add_argument("--out",type=Path,help="Optional NEW JSON output. Existing files are never replaced.")
    opts=p.parse_args()
    if opts.rules and opts.rules.stat().st_size>65536:
        p.error("Rule file exceeds 64 KiB.")
    if opts.csv and opts.csv.stat().st_size>20*1024*1024:
        p.error("CSV exceeds 20 MiB.")
    spec=validate(json.loads(opts.rules.read_text(encoding="utf-8-sig")) if opts.rules else default_rules)
    bars=chan_data.from_csv(opts.csv.read_bytes(),opts.symbol) if opts.csv else chan_data.load(opts.symbol)
    doc=intraday_replay.run(bars,spec,bars.attrs["symbol"])
    if opts.out:
        with opts.out.open("xb") as stream:
            stream.write(encode(doc))
    print(json.dumps({k:doc[k] for k in ("status","data","reasons","selected_id","train","validation","holdout")},
                     ensure_ascii=False,indent=2))
    if doc["status"]=="blocked":
        raise SystemExit(2)


if __name__=="__main__":
    main()
