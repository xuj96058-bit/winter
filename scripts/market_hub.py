"""Winter market hub CLI. Market data only. No arbitrary queries, file URLs or broker APIs."""

from __future__ import annotations

import argparse
import contextlib
import json
import os
import sys
from pathlib import Path

INSTALL = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(INSTALL))
from winter_agents.market_hub import store


def build(root, raw, base, group):
    from winter_agents.market_hub import (
        archive,
        coverage,
        edgar_feed,
        equities,
        exact_periods,
        five_minute_review,
        former,
        half_hour,
        historical_panel,
        hongkong,
        members,
        sec_archive,
        sec_detail,
        updates,
        us_recent,
    )

    steps = {
        "local": equities.local,
        "existing": sec_detail.existing,
        "members": members.build,
        "hk": equities.hk,
        "github": equities.github,
        "history": archive.history,
        "intraday": archive.intraday,
        "insider": sec_archive.insider,
        "former": former.links,
        "financials": sec_archive.financials,
        "institutions": sec_archive.institutions,
        "company": sec_detail.company,
        "reference": edgar_feed.reference,
        "quality": coverage.quality,
        "half_hour": half_hour.check,
        "candidates": former.candidates,
        "roster_link": historical_panel.build,
        "xbrl": exact_periods.build,
        "bar_review": five_minute_review.build,
    }
    if group == "ak_seed" or (group == "all" and (raw / "ak_hk").is_dir()):
        steps.update(ak_seed=updates.seed)
    if group == "hk_review" or (
        group == "all" and (raw / "ak_hk").is_dir() and (raw / "hk_final").is_dir()
    ):
        steps.update(hk_review=hongkong.checks)
    if group == "sina_seed" or (group == "all" and (raw / "us_sina").is_dir()):
        steps.update(sina_seed=us_recent.seed)
    if group == "sina_checks":
        steps.update(sina_checks=us_recent.compare)
    if group not in (*steps, "all"):
        raise ValueError("Unknown import group")
    return {g: fn(root, raw, base) for g, fn in steps.items() if group == "all" or group == g}


def download(raw, group):
    from winter_agents.market_hub import acquire as ac

    if group not in ("all", "base", "us", "pub", "bars", "sec", "facts", "hongkong"):
        raise ValueError("Unknown download group")
    if group in ("all", "base"):
        ac.base(raw)
    for k, fn in [
        ("us", ac.auto_items),
        ("pub", ac.pub_items),
        ("pub", ac.pub_lfs),
        ("bars", ac.bars_items),
        ("sec", ac.sec_items),
        ("facts", ac.facts_items),
    ]:
        if group in ("all", k):
            ac.batch(list(fn(raw)))
    if group in ("all", "hongkong"):
        from winter_agents.market_hub.hongkong import download as hk_download

        hk_download(raw)
    return dict(checked=group)


def execute(task, args, root, base, raw):
    if os.getenv("WINTER_ISOLATED_TEST") == "1" and task in (
        "download",
        "alpaca",
        "edgar",
        "akshare",
        "sina_us",
        "tencent_hk",
        "sync",
    ):
        raise ValueError("No network in isolated tests")
    if task == "query":
        from winter_agents.market_hub.query import run

        return run(root, args)
    if task == "lab":
        from winter_agents.market_hub.lab import read_panel

        return read_panel(root, **args)
    if task == "verify":
        return store.verify(root, full=True)
    if task == "profile":
        from winter_agents.market_hub.report import profile

        return profile(root)
    if task == "catalog":
        return store.catalog(root)
    if task == "local":
        result = build(root, raw, base, "local")
        if (base / "data/evidence_data/ledger.sqlite3").is_file():
            result.update(build(root, raw, base, "existing"))
        if {"us_history", "us_sip_day", "us_intraday_checks"} <= store.catalog(root)["tables"].keys():
            result.update(build(root, raw, base, "quality"))
            if {"us_30m_checks", "us_segments"} <= store.catalog(root)["tables"].keys():
                result.update(build(root, raw, base, "candidates"))
        if {"us_futu_5m", "us_sip_5m", "us_sessions", "us_intraday_checks", "us_sip_day"} <= store.catalog(
            root
        )["tables"].keys():
            result.update(build(root, raw, base, "bar_review"))
        if "us_sina" in store.catalog(root)["tables"]:
            result.update(build(root, raw, base, "sina_checks"))
        return result
    if task == "sync":
        from winter_agents.market_hub.bulk import sync

        return sync(root, raw, INSTALL, **args)
    if task == "sina_us":
        from winter_agents.market_hub.us_recent import refresh

        return refresh(root, INSTALL, **args)
    if task == "tencent_hk":
        from winter_agents.market_hub.hongkong import refresh

        return refresh(root, **args)
    if task == "akshare":
        from winter_agents.market_hub.updates import run_ak

        result = run_ak(root, INSTALL, **args)
        tables = store.catalog(root)["tables"]
        if ("hk_tencent" in tables or (raw / "hk_final").is_dir()) and "hk_daily" in tables:
            result.update(build(root, raw, base, "hk_review"))
        return result
    if task == "alpaca":
        from winter_agents.market_hub.alpaca_feed import ingest

        return ingest(root, **args)
    if task == "edgar":
        from winter_agents.market_hub.edgar_feed import ingest

        return ingest(root, **args)
    if task == "download":
        return download(raw, **args)
    if task == "build":
        return build(root, raw, base, **args)
    raise ValueError("Invalid command")


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument(
        "command",
        choices=[
            "catalog",
            "profile",
            "query",
            "lab",
            "verify",
            "local",
            "akshare",
            "sina_us",
            "tencent_hk",
            "sync",
            "alpaca",
            "edgar",
            "download",
            "build",
        ],
    )
    p.add_argument("--stdin", action="store_true", help="Read up to 32 KiB of JSON parameters from stdin")
    p.add_argument("--args", default="{}", help="JSON parameters without secrets")
    p.add_argument("--raw", type=Path, help="Offline import / download folder")
    p.add_argument("--store", type=Path, help="Alternative local catalog for CLI validation")
    ns = p.parse_args()
    task = ns.command
    try:
        base = INSTALL
        if os.getenv("WINTER_ISOLATED_TEST") == "1":
            if not os.getenv("WINTER_TEST_ROOT"):
                raise ValueError("An isolated root is required")
            base = Path(os.environ["WINTER_TEST_ROOT"]).resolve()
            if ns.store or ns.raw:
                raise ValueError("No store override in fixture mode")
        root = ns.store.resolve() if ns.store else base / "data/market_hub"
        raw = ns.raw.resolve() if ns.raw else root / "incoming"
        if task in ("query", "lab", "verify") and not (root / "catalog.json").is_file():
            raise ValueError("No market data installed")
        payload = sys.stdin.buffer.read(32769).decode("utf-8-sig") if ns.stdin else ns.args
        if len(payload) > 32768:
            raise ValueError("Request too large")
        params = json.loads(payload)
        if not isinstance(params, dict):
            raise ValueError("Expected a JSON object")
        with contextlib.redirect_stdout(sys.stderr):
            out = execute(task, params, root, base, raw)
            result = store.json_text(dict(ok=True, result=out))
        print(result, flush=True)
        return 0
    except Exception as exc:
        # Raw library errors may contain query fragments, local paths, or request headers.
        msg = str(exc) if type(exc) is ValueError else "Worker failed (" + type(exc).__name__ + ")"
        if task in ("edgar", "alpaca") and type(exc) is not ValueError:
            msg = "Unable to contact data service"
        if task in ("edgar", "alpaca") and any(
            os.getenv(k) and os.environ[k] in msg
            for k in ("SEC_USER_AGENT", "APCA_API_KEY_ID", "APCA_API_SECRET_KEY")
        ):
            msg = "Data provider configuration error"
        print(store.json_text({"ok": False, "error": msg[:260]}), flush=True)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
