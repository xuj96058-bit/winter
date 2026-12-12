"""Rebuild read-only research examples from verified public inputs, in private test directories.

Each test class receives its own SQLite files. Immutable archive bytes are cached
in the test process. No production database or order gateway is required.
"""
from contextlib import contextmanager
from copy import deepcopy
from functools import lru_cache
import json
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch


@contextmanager
def _published_parent(draft, approval):
    """Supply only the public archive's original IDs and scope, never a user confirmation."""
    from winter_agents import factor_idea_drafts as drafts

    load = drafts.load
    confirmation = drafts.confirmation

    def read_draft(key):
        return deepcopy(draft) if key == draft["id"] else load(key)

    def read_approval(key):
        return deepcopy(approval) if key == draft["id"] else confirmation(key)

    with patch.object(drafts, "load", read_draft), patch.object(drafts, "confirmation", read_approval):
        yield


@lru_cache(maxsize=1)
def _rebuild_qqq():
    from winter_agents import strategy_library

    with TemporaryDirectory() as tmp, patch.object(strategy_library, "a1", SimpleNamespace(PRIVATE=Path(tmp))):
        return _replay_public_qqq(Path(tmp))


def _replay_public_qqq(directory):
    from winter_agents import blend_backtest as blend, custom_pool_data
    from winter_agents import factor_idea_drafts as drafts, qqq_holdings, qqq_study as pinned

    roster = qqq_holdings.load_verified(pinned.SOURCES["holdings"])
    market = custom_pool_data.load_verified(pinned.SOURCES["market"])[2]
    proposal = drafts._terms("從 QQQ 成分股中每天選 3 隻做日內交易", market=market, roster=roster, archived=True)
    if proposal["state"] != "draft" or blend._digest(proposal["spec"]) != pinned.SPEC_SHA:
        raise AssertionError("Reconstructed QQQ rules do not match the sealed public specification")
    # The historical supplement publishes the version IDs, but the original
    # conversation text and approval timestamps belong to the user's private DB.
    draft = dict(proposal, id=pinned.DRAFT)
    approval = dict(id=pinned.CONFIRMATION, draft_id=pinned.DRAFT, spec_sha256=pinned.SPEC_SHA,
                    permission="historical_backtest_only", paper=False, live=False,
                    source_sha256=dict(pinned.SOURCES))
    database = directory / "blend.sqlite3"
    with _published_parent(draft, approval), patch.object(blend, "_db", return_value=database):
        replay = blend.run(pinned.DRAFT)
        if replay["id"] != pinned.RESULT:
            raise AssertionError("QQQ replay does not match the original full evidence digest")
        return database.read_bytes(), blend._raw(draft), blend._raw(approval)


@contextmanager
def qqq_archive():
    """Replay the 101-stock QQQ strategy once, with fresh SQLite state for each caller."""
    from winter_agents import blend_backtest as blend, blend_risk_review, qqq_study

    data, draft, approval = _rebuild_qqq()
    with TemporaryDirectory() as tmp, _published_parent(json.loads(draft), json.loads(approval)):
        database = Path(tmp) / "blend.sqlite3"
        database.write_bytes(data)
        with patch.object(blend, "_db", return_value=database):
            yield blend_risk_review._bind(qqq_study.RESULT)


@contextmanager
def _factor_paths():
    from winter_agents import long_factor_research as factors, strategy_comparison as comparisons

    with TemporaryDirectory() as tmp:
        controls = Path(tmp) / "controls.sqlite3"
        studies = Path(tmp) / "factors.sqlite3"
        with patch.object(comparisons, "_db", return_value=controls), patch.object(factors, "_db", return_value=studies):
            yield controls, studies


@lru_cache(maxsize=1)
def _rebuild_factor():
    from winter_agents import long_factor_research as factors, sector_history_archive, strategy_comparison, strategy_library

    bars, source = sector_history_archive.load_verified()
    with _factor_paths() as (controls, studies):
        with patch.object(strategy_library, "a1", SimpleNamespace(PRIVATE=controls.parent)):
            for report in strategy_comparison.build_many(bars, source):
                strategy_comparison.store(report)
            result = factors.run("qlib158_roc20", "weakest")
            return controls.read_bytes(), studies.read_bytes(), result["id"]


@contextmanager
def factor_archive():
    """Build all six disjoint/overlapping windows and their same-source Qlib controls."""
    from winter_agents import long_factor_research as factors

    benchmarks, evidence, identifier = _rebuild_factor()
    with _factor_paths() as (controls, studies):
        controls.write_bytes(benchmarks)
        studies.write_bytes(evidence)
        yield factors.load(identifier)
