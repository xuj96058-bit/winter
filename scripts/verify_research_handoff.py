"""Replay a pinned public snapshot through the local, proposal-only Winter desk.

Run this as a standalone process. Requires the Dec 12 public news / quote
snapshots and the pinned local Qwen runtime. No desktop service is started.
"""
from __future__ import annotations

import argparse
from contextlib import closing, contextmanager, ExitStack
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import sqlite3
import sys
import tempfile
import time
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
CUTOFF = datetime(2026, 12, 12, 13, 30, tzinfo=timezone.utc)
# Pin source, first local observation, and digest. No general article export.
PUBLIC = (
    ("fed_monetary", "2026-12-12T13:14:13.370367+00:00",
     "338d21719cc0beeedce21c158cb880237f40993b05000ee640dbe9e5459f0468"),
    ("sec_cost", "2026-12-12T13:15:16.641108+00:00",
     "6add3f2cc90e41c6a1d92dd1d5f26c7239c0cc8f3fc11ca2baac897bb9fbef4f"),
    ("sec_nvda", "2026-12-12T13:15:24.123136+00:00",
     "24ffc296b8495f4b60e3aef27814f7ac1b8cbc51187ccae452260956f6ef0961"),
)
MARKET = {
    "news_signal_market.sqlite3": "fbd7cb4cc9d2f4e12463f5b278105f396a607203b9a0363a171e74339e20eaca",
    "news_signal_market_sector.sqlite3": "aa9d25dd55970a271d15d61029efd952a90ffff84b1c373631c017667b62473c",
}


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def pinned_file(install, name):
    path = install / name
    require(path.resolve() == path and path.is_file(), "missing or redirected public input")
    return path


def readonly(file):
    # Immutable readers never create a journal, WAL or shared-memory file.
    # A pin not yet checkpointed will be reported as missing.
    con = sqlite3.connect(file.as_uri() + "?mode=ro&immutable=1", uri=True)
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA trusted_schema=OFF")
    con.execute("PRAGMA query_only=ON")
    return closing(con)


def read_public(install):
    from winter_agents import vibe_news_versions as versions, vibe_news
    events = []
    with readonly(pinned_file(install, "engine/modules/news/data/news.sqlite3")) as con:
        for sid, seen, digest in PUBLIC:
            hits = con.execute(
                "SELECT url, public_json FROM winter_vibe_public_news_versions "
                "WHERE source_id=? AND observed_at=? AND version_sha256=?", (sid, seen, digest)
            ).fetchall()
            require(len(hits) == 1, f"{sid} public version unavailable")
            raw = json.loads(hits[0]["public_json"])
            item = versions._project(raw)
            require(item and item == raw and item["source_id"] == sid and item["url"] == hits[0]["url"]
                    and vibe_news._digest(item) == digest, "changed public version")
            observed = datetime.fromisoformat(seen)
            require(datetime.fromisoformat(item["published_at"]) <= observed <= CUTOFF,
                    "observation outside cutoff")
            events.append((item, observed))
    return events


def stage_market(install, root):
    from winter_agents import news_signal_market as market
    manifests = []
    for name, digest in MARKET.items():
        symbols = market.SECTOR_SYMBOLS if "_sector" in name else market.SYMBOLS
        target = market._pool_path(symbols)
        require(target.resolve().is_relative_to(root) and not target.exists(), "expected disposable market store")
        target.parent.mkdir(parents=True, exist_ok=True)
        with readonly(pinned_file(install, "data/commander/" + name)) as con:
            row = con.execute(
                "SELECT id, observed_at, first_session, last_session, calendar_through, manifest "
                "FROM market_snapshots WHERE id=?", (digest,)).fetchone()
            require(row and datetime.fromisoformat(row["observed_at"]) <= CUTOFF,
                    "pinned market snapshot unavailable at cutoff")
            meta = market._checked_manifest(con, row, symbols)
            require(datetime.fromisoformat(meta.get("quotes_observed_at", row["observed_at"])) <= CUTOFF,
                    "quotes outside cutoff")
            with closing(sqlite3.connect(target)) as db, db:
                db.executescript(market._SCHEMA)
                db.execute("INSERT INTO market_snapshots VALUES(?,?,?,?,?,?)", tuple(row))
                db.executemany("INSERT INTO market_responses VALUES(?,?,?)", con.execute(
                    "SELECT snapshot_id, symbol, raw FROM market_responses WHERE snapshot_id=?", (digest,)))
        manifests.append(meta)
    require(manifests[0]["calendar"] == manifests[1]["calendar"], "market calendars disagree")
    return manifests[0]["calendar"]


@contextmanager
def wait_slot(lock, max_wait):
    """Wait for the existing OS byte lock. Never create or change the lock file."""
    import msvcrt
    deadline = time.monotonic() + max_wait
    with lock.open("rb") as stream:
        while True:
            try:
                msvcrt.locking(stream.fileno(), msvcrt.LK_NBLCK, 1)
                break
            except OSError:
                if time.monotonic() >= deadline:
                    raise TimeoutError("GPU slot unavailable")
                time.sleep(0.5)
        try:
            yield True
        finally:
            stream.seek(0)
            msvcrt.locking(stream.fileno(), msvcrt.LK_UNLCK, 1)


def replay_refresh(items, catalog, refresh, path):
    """Feed existing publisher records through the real selector and store."""
    result = {"sources": [], "added": 0, "updated": 0, "duplicates": 0}
    for item, observed in items:
        source = catalog[item["source_id"]]
        def snapshot(src, now, timeout):
            require(src == source and now == observed, "unexpected snapshot request")
            return [dict(item, region=source.region)], {}
        with patch("early_winter_news.news_store._now", return_value=observed.isoformat()):
            receipt = refresh(sources=[source], path=path, now=observed, fetch=snapshot)
        require(len(receipt["sources"]) == 1 and receipt["sources"][0]["status"] == "ok",
                "publisher ingestion did not succeed")
        result["sources"].extend(receipt["sources"])
        for field in ("added", "updated", "duplicates"):
            result[field] += receipt[field]
    return result


def fields(row, *names):
    return {name: row[name] for name in names if name in row}


def trace_summary(messages):
    calls = []
    for msg in messages:
        if msg["type"] != "request":
            continue
        require(msg["payload"].get("execution_mode") == "proposals", "non-proposal desk request")
        replies = [m for m in messages if m.get("correlation_id") == msg["msg_id"]]
        require(len(replies) == 1 and replies[0]["sender"] == msg["recipient"], "unpaired desk message")
        reply = replies[0]
        tool = (reply.get("payload") or {}).get("selected_tool", {})
        if msg["recipient"] == "Execution" and reply["status"] == "ok":
            require(tool.get("tool") == "save_proposal_only", "unexpected execution tool")
        calls.append(dict(agent=msg["recipient"], method=msg["method"], status=reply["status"],
                          tool=tool.get("tool"), selection_ms=tool.get("elapsed_ms"),
                          latency_ms=reply.get("latency_ms"), evidence_id=msg["payload"].get("evidence_id")))
    return calls


def record_summary(row):
    event, risk, strategy, intent = (row[k] for k in ("event", "risk", "strategy", "intent"))
    require(event["source_sha256"] in {r[2] for r in PUBLIC}, "unrecognized event")
    require(datetime.fromisoformat(event["available_at"]) <= CUTOFF, "event outside cutoff")
    manager = risk.get("manager") or {}
    if intent:
        require(intent["status"] == "proposed" and intent["evidence_id"] == event["evidence_id"]
                and event["evidence_id"] in manager["evidence_ids"]
                and manager["status"] == "decided" and intent["quantity"] == risk["quantity"]
                and intent["side"] == strategy["action"] == manager["inputs"]["side"]
                and intent["take_profit"] == strategy["take_profit"]
                and intent["stop_loss"] == manager["stop_loss"]
                and datetime.fromisoformat(intent["as_of"]) == CUTOFF, "proposal linkage failed")
    return dict(event=fields(event, "evidence_id", "source_sha256", "url", "title", "published_at",
                             "available_at", "symbol", "observed_pct", "candidate_direction",
                             "model_status", "workflow_reason", "reason"),
                strategy=fields(strategy, "action", "reason", "version", "take_profit"),
                risk=fields(risk, "status", "reason", "last_session", "quantity", "stop_loss"),
                manager=fields(manager, "status", "version", "rationale_code", "capacity_pct",
                               "stop_atr_multiple", "evidence_ids", "error"),
                price=fields(row.get("price_source") or {}, "manifest_sha256", "sha256", "captured_at"),
                proposal=fields(intent, "id", "status", "evidence_id", "expires_at") if intent else None,
                market_session=row.get("market_session"))


def run(install, root, max_wait, inputs_only):
    os.environ.update(WINTER_ISOLATED_TEST="1", WINTER_TEST_ROOT=str(root), WINTER_ALLOW_REAL="0")
    sys.path.insert(0, str(ROOT))
    import runtime
    runtime.configure(preserve_test_env=True)
    from winter_agents import (a1, news_model_context, news_signal_auto as auto,
                               news_signal_channels as channels, news_signal_events as events,
                               news_signal_market as market, news_signal_replay as ledger,
                               vibe_local_model as model)
    from winter_agents.coordinator import Coordinator
    from winter_agents.local_trading_desk import LocalTradingDesk

    items = read_public(install)
    catalog = {s.id: s for s in channels.catalog()}
    calendar = stage_market(install, root)
    require(runtime.storage_root() == root and a1.PRIVATE.is_relative_to(root), "unexpected private store")
    db = root / "proposals.sqlite3"
    news = root / "engine/modules/news/data/news.sqlite3"
    refresh = channels.refresh
    forbidden = []
    def deny(*args, **kwargs):
        forbidden.append("blocked")
        raise PermissionError("network, credential, payment and order calls are disabled")
    def collect():
        return replay_refresh(items, catalog, refresh, news)
    def frozen_market(*, symbols=market.SYMBOLS, **kwargs):
        return market.market_status(symbols=symbols, now=CUTOFF)
    def calendar_for(day):
        require(calendar["start"] <= day.isoformat() <= calendar["through"], "calendar out of range")
        return calendar
    report = dict(mode="isolated_archived_public_inputs_proposals_only", as_of=CUTOFF.isoformat(),
                  actual_start=datetime.now(timezone.utc).isoformat(), input_count=len(items),
                  market=frozen_market(), sector_market=frozen_market(symbols=market.SECTOR_SYMBOLS),
                  source_access="read_only_pinned_rows", live_fetch=False, new_brief=False)
    with ExitStack() as stack:
        for target in ("socket.socket.connect", "socket.socket.connect_ex", "requests.sessions.Session.request",
                       "winter_agents.coordinator._environment_connection", "winter_agents.paid_calls.attempt_hooks",
                       "winter_agents.department_paper.PaperExecution.submit"):
            stack.enter_context(patch(target, deny))
        stack.enter_context(patch.object(a1, "ENGINE", root / "engine"))
        stack.enter_context(patch.object(channels, "refresh", collect))
        stack.enter_context(patch.object(market, "refresh_market", frozen_market))
        stack.enter_context(patch.object(market, "_calendar", calendar_for))
        stack.enter_context(patch.object(auto, "_now", lambda: CUTOFF))
        # Suppress the unrelated recurring brief. All decisions and persistence are production code.
        stack.enter_context(patch.object(auto, "_daily_brief", lambda now: None))
        if inputs_only:
            report["added"] = collect()["added"]
            day = CUTOFF.date().isoformat()
            rows = events.collect_events(day, day, observed_until=CUTOFF, managed=True)
            report["input_check"] = [fields(r, "source_sha256", "available_at", "direction", "reason") for r in rows]
            require({r["source_sha256"] for r in rows} == {r[2] for r in PUBLIC}, "lost public inputs")
            return report
        home = install / "engine/.local/winter-model"
        lock = pinned_file(install, "engine/.local/winter-model/inference.lock")
        stack.enter_context(patch.object(model, "HOME", home))
        stack.enter_context(patch.object(model, "BIN", home / model.BIN.name))
        stack.enter_context(patch.object(model, "MODEL", home / model.MODEL_FILE))
        stack.enter_context(patch.object(model, "_machine_slot", lambda: wait_slot(lock, max_wait)))
        stack.enter_context(news_model_context.using(model))
        ready = model.status()
        require(ready["available"], ready["reason"])
        report.update(model=model.MODEL_NAME, weights_sha256=model.MODEL_SHA, engine=model.ENGINE_NAME)
        co = Coordinator(root / "chat", start_worker=False, daily_limit_usd=0)
        stack.callback(co.close)
        desk = LocalTradingDesk("news", mode="proposals", coordinator=co)
        require(not auto.status(db)["enabled"] and not db.exists(), "unexpected existing ledger")
        auto.set_enabled(True, db)
        try:
            state = auto.tick(db, desk_factory=lambda: desk)
        finally:
            auto.set_enabled(False, db)
        calls = trace_summary(co.get_trace(desk.trace_id)["messages"])
        report.update(state=state["state"], calls=calls, trace_id=desk.trace_id,
                      cloud_usd=0, forbidden_calls=len(forbidden), local_switch_reset=not auto.status(db)["enabled"])
        if state.get("last_error"):
            report["failure"] = state["last_error"].split(":", 1)[0]
        if state.get("last_cycle"):
            cycle = state["last_cycle"]
            run = ledger.get_run(cycle["run_id"], db)
            require(run["trace_id"] == desk.trace_id, "trace mismatch")
            report.update(records=[record_summary(r) for r in run["records"]], counts=run["counts"],
                          analysis=cycle["analysis"], sector=fields(run["sector"], "status", "reason"),
                          run_id=run["id"])
            require({s["event"]["source_sha256"] for s in report["records"]} == {r[2] for r in PUBLIC},
                    "incomplete event set")
        with closing(ledger._read(db)) as conn:
            report["saved_proposals"] = conn.execute("SELECT count(*) FROM auto_proposals").fetchone()[0]
        require(report["saved_proposals"] == report.get("counts", {}).get("intents", 0), "proposal count mismatch")
        snapshot = co.workflow.snapshot()
        report.update(executors=len(snapshot["executors"]), paper_cycles=len(snapshot["paper_cycles"]),
                      actual_finish=datetime.now(timezone.utc).isoformat())
        require(not forbidden and not report["executors"] and not report["paper_cycles"], "unexpected side effect")
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--installation", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--inputs-only", action="store_true")
    parser.add_argument("--gpu-wait", type=int, default=720)
    args = parser.parse_args()
    output, install = args.output.resolve(), args.installation.resolve()
    require(output.suffix == ".json" and not output.exists() and not output.is_relative_to(install),
            "supply a new JSON file outside the installation")
    with tempfile.TemporaryDirectory(prefix="winter-handoff-", dir=output.parent) as tmp:
        report = run(install, Path(tmp).resolve(), args.gpu_wait, args.inputs_only)
    with output.open("x", encoding="utf-8") as stream:
        json.dump(report, stream, ensure_ascii=False, indent=2, allow_nan=False)
    print(report.get("state", "inputs checked"), report.get("counts", report.get("added")))
    if report.get("state") == "failed":
        raise SystemExit(1)


if __name__ == "__main__":
    main()
