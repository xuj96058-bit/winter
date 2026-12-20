"""US and Hong Kong equity datasets. Preserve each upstream price basis."""

from __future__ import annotations

import json
import re

from .acquire import HK, REVS, auto_items, pub_items, pub_lfs
from .store import Store, sqlfile

HASHES = {
    "auto_ndx.csv": "316117654af3532ca65b73d0bc369ed75a17c097af3391740214867834a4415a",
    "auto_spx.csv": "cbd84c88cb5f193397eed09d49cac81c7f7461e2ad4a225002d944ebfb6e4ac0",
    "hk.csv": "56c12a96d76303e832ba777e3fe64802b9b1a37bbb41d7675cfc091d91e20b27",
    "th_ndx.csv": "c7de3905bfdd228eefbd3c7df1539a1178bee9006a04688fb319314a646e18e8",
    "th_spx.csv": "5b4841d4f8e703656cb8f3fa6ce5983052dc07019f84cd54b0b4508fbffcee11",
}

VALID = """open>0 AND low>0 AND low<=least(open,close) AND high>=greatest(open,close)
         AND isfinite(high) AND close>0 AND volume>=0 AND isfinite(volume)
         AND open IS NOT NULL AND close IS NOT NULL AND volume IS NOT NULL"""


def check_inputs(s, items):
    seen = set()
    for url, path, size, sha in items:
        if path in seen or not path.is_file() or path.stat().st_size != size:
            raise ValueError("Missing, duplicate or truncated source: " + path.name)
        s.source(path, url, sha, len(sha) == 40)
        seen.add(path)
    return sorted(seen)


def scan(files, filename=False):
    if not files:
        raise ValueError("No files")
    return (
        "read_parquet(["
        + ",".join(sqlfile(f) for f in files)
        + "],union_by_name=true,filename="
        + str(filename).lower()
        + ")"
    )


def duplicates(c, table, fields="symbol,day"):
    r = c.execute(f"select {fields} from {table} group by {fields} having count(*)>1 limit 1").fetchone()
    if r:
        raise ValueError(f"Duplicate {fields} for {r}")


def hk(root, raw, install):
    with Store(root, "hong_kong") as s:
        c = s.conn
        path = s.source(
            raw / "hk.csv", f"https://github.com/{HK}/blob/{REVS[HK]}/hk_market_5y.csv", HASHES["hk.csv"]
        )
        c.execute(f"""create temp table hk as select ticker symbol,date::date as day,date::date available_on,
            open,high,low,close,adj_close,volume,coalesce(({VALID}) and volume>0,false) valid
            from read_csv({path},header=true,sample_size=-1) where market='HK'""")
        duplicates(c, "hk")
        s.audit["hk_total_invalid_tickers"] = c.execute(
            "select count(*),count(*) filter(where not valid),count(distinct symbol) from hk"
        ).fetchone()
        s.add(
            "hk_daily",
            "select * from hk where valid and day<=current_date order by symbol,day",
            provider="Yahoo · alo54",
            basis="HKD · quoted OHLC and separate adjusted close · fixed roster",
        )
        return s.publish()


def github(root, raw, install):
    with Store(root, "github") as s:
        items = check_inputs(s, auto_items(raw, False))
        files = [f for f in items if f.suffix == ".parquet"]
        if len(files) != 518:
            raise ValueError("Unexpected tracker universe")
        c = s.conn
        c.execute(f"""create temp table h as select upper(ticker) symbol,date::date as day,date::date available_on,
            open,high,low,close,adj_close,volume,split_ratio,coalesce(({VALID}),false) valid from {scan(files)}""")
        duplicates(c, "h")
        s.audit["invalid"] = c.execute("select count(*) from h where not valid").fetchone()[0]
        s.add(
            "us_tracker",
            "select * from h where valid and day<=current_date order by symbol,day",
            provider="Yahoo · Auto-Index",
            basis="Quoted OHLC · adjusted close separate · current constituents bias",
        )
        raw_alias = raw / "us_data/raw_ohlcv/ticker_aliases.csv"
        s.audit["alias_pairs_not_mapped"] = c.execute(
            f"select count(*) from read_csv({sqlfile(raw_alias)})"
        ).fetchone()[0]
        check_inputs(s, pub_items(raw, False))
        paths = check_inputs(s, pub_lfs(raw))
        if len(paths) != 19:
            raise ValueError("Missing valuation panels")
        pub = sqlfile(raw / "pubdata" / "*.csv")
        s.add(
            "us_valuation",
            f"""select regexp_extract(filename,'([A-Z]+)[.]csv$',1) as symbol,
                date::date as day,date::date available_on,open,high,low,close,volume,ttm_net_eps,pe_ratio
                from read_csv({pub},header=true,filename=true,union_by_name=true,sample_size=-1)
                where date::date<=current_date and close>0 order by symbol,day""",
            provider="Pubmarks · 19 issuers",
            basis="Retrospective TTM EPS and P/E · initial release times unknown",
        )
        return s.publish()


def local(root, raw, install):
    with Store(root, "winter") as s:
        data = install / "data"
        cap = data / "ndxbots_market"
        key = json.loads((cap / "current.json").read_bytes())["capture"]
        if not re.fullmatch("[0-9TZ]+-[a-f0-9]{8}", key):
            raise ValueError("Unknown capture")
        m = json.loads((cap / key / "metadata.json").read_bytes())
        if m["capture"] != key or m["missing_symbols"]:
            raise ValueError("Incomplete NDXBots daily snapshot")
        panel = s.source(cap / key / "daily.parquet", "Winter NDXBots " + key, m["panel_sha256"])
        s.add(
            "us_current",
            f"""select substr(code,4) as symbol,date::date as day,date::date available_on,
              open,high,low,close,raw_close,volume,turnover from read_parquet({panel}) order by symbol,day""",
            provider="Yahoo · Winter NDXBots",
            basis="Adjusted OHLC · raw_close on latest split basis · current roster",
        )
        if s.pending["us_current"]["rows"] != m["coverage"]["history_rows"]:
            raise ValueError("Incomplete daily panel")
        s.audit["market_capture"] = key
        s.audit["coverage"] = m["coverage"]
        old = install / "engine/data"
        if (old / "panel/daily.parquet").is_file():
            legacy = s.source(old / "panel/daily.parquet", "Winter frozen NDXBots")
            s.add(
                "us_frozen",
                f"""select substr(code,4) symbol,date::date as day,date::date available_on,
                open,high,low,close,volume,turnover from read_parquet({legacy}) order by symbol,day""",
                provider="Winter · NDXBots reference",
                basis="Legacy daily panel · frozen research version",
            )
        ks = sorted((old / "intraday/kline").glob("US_*.parquet"))
        if ks:
            for f in ks:
                s.source(f, "Winter frozen Futu archive")
            s.add(
                "us_futu_5m",
                f"""select substr(code,4) as symbol,date::date as day,date::date available_on,
                epoch_ms(bar_end) as end_ms,open,high,low,close,volume,turnover from {scan(ks)} order by symbol,end_ms""",
                provider="Futu · Winter frozen",
                basis="USD unadjusted · end_ms UTC · selected sessions only",
            )
        repair = data / "evidence_repair"
        if (repair / "per-session.csv").is_file():
            checks = s.source(repair / "per-session.csv", "Winter repair review")
            s.add(
                "us_gaps",
                f"""select substr(code,4) symbol,date::date as day,date::date available_on,
                status,complete,basis_match,paired_match,best_basis_error_bps,expected1 from read_csv({checks},header=true)""",
                provider="Winter · session audit",
                basis="Original diagnostics only · no prices inserted",
            )
        return s.publish()
