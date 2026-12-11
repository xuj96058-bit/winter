"""Local, version-specific strategy handoffs for the Winter departments."""
from __future__ import annotations

from contextlib import closing, contextmanager
from datetime import datetime, timezone
import json
import math
from pathlib import Path
import sqlite3

from . import a1, portfolio_draft


_SCHEMA = """
CREATE TABLE IF NOT EXISTS versions (
    id TEXT PRIMARY KEY, strategy_id TEXT NOT NULL, number INTEGER NOT NULL,
    fingerprint TEXT NOT NULL UNIQUE, artifact_id TEXT NOT NULL, job_id TEXT NOT NULL,
    artifact TEXT NOT NULL, summary TEXT NOT NULL, state TEXT NOT NULL,
    review TEXT, created_at TEXT NOT NULL, UNIQUE(strategy_id, number)
);
CREATE TABLE IF NOT EXISTS runs (
    job_id TEXT PRIMARY KEY, artifact_id TEXT NOT NULL, version_id TEXT REFERENCES versions(id)
);
CREATE TABLE IF NOT EXISTS executors (
    strategy_id TEXT PRIMARY KEY, version_id TEXT NOT NULL REFERENCES versions(id), authorized_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS history (
    id INTEGER PRIMARY KEY, version_id TEXT NOT NULL REFERENCES versions(id),
    action TEXT NOT NULL, occurred_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS qlib_comparisons (
    id TEXT PRIMARY KEY, created_at TEXT NOT NULL, names TEXT NOT NULL, result TEXT NOT NULL
);
"""


def _now():
    return datetime.now(timezone.utc).isoformat(timespec="microseconds")


def _json(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":"))


def _percent(value, label, *, positive=False):
    if type(value) not in (int, float) or not 0 <= value <= 100 or (positive and value == 0):
        raise ValueError(f"{label} 必須是有效的百分比。 / Invalid percentage: {label}.")
    return float(value)


def _portfolio_summary(artifact):
    spec = portfolio_draft.validate_spec(artifact.get("rule_spec"))
    runs = artifact["strategies"]
    if (artifact.get("rule_source") not in ("confirmed_draft", "assistant_historical_draft") or not artifact.get("draft_job_id")
            or artifact.get("rule_hash") != a1._digest(spec)
            or any(artifact.get(key) != spec[key] for key in ("commission_bps", "slippage_bps"))
            or set(runs) != set(portfolio_draft.STRATEGIES)):
        raise ValueError("組合結果與已確認的條件不符。 / Portfolio result differs from the reviewed preset.")
    metrics = runs["ranked_top3"]["metrics"]
    returns = {name: runs[name]["metrics"]["return_pct"] for name in portfolio_draft.STRATEGIES}
    if any(type(value) not in (int, float) or not math.isfinite(value) for value in returns.values()):
        raise ValueError("組合回報無效。 / Invalid portfolio return.")
    summary = {"strategy_id": portfolio_draft.METHOD, "method": portfolio_draft.METHOD, "symbol": "US sector ETFs",
               "rule_spec": spec, "rule_hash": artifact["rule_hash"], "draft_job_id": artifact["draft_job_id"],
               "target_pct": 100, "start": artifact["start"], "end": artifact["end"],
               "commission_bps": spec["commission_bps"], "slippage_bps": spec["slippage_bps"],
               "holdout_return_pct": None, "full_return_pct": returns["ranked_top3"], "comparison_returns": returns,
               "worst_drawdown_pct": _percent(metrics["max_drawdown_pct"], "Maximum drawdown")}
    fingerprint = a1._digest([spec, artifact["qlib_version"], artifact["protocol"], artifact["rankings"], runs,
                              sorted((s["symbol"], s["sha256"]) for s in artifact["history_sources"])])
    return summary, fingerprint


def _summarize(artifact):
    """Admit only intact result artifacts from the supported local A3 engine."""
    if not isinstance(artifact, dict) or artifact.get("type") != "backtest":
        raise ValueError("需要本機回測結果。 / A completed local backtest is required.")
    body = {k: v for k, v in artifact.items() if k not in ("revision_id", "id")}
    revision = a1._digest(body)
    if artifact.get("revision_id") != revision or artifact.get("id") != "A3-" + revision[:20]:
        raise ValueError("回測版本雜湊不符。 / Invalid backtest artifact hash.")
    method = artifact["strategy_version"]
    if method == portfolio_draft.METHOD:
        return _portfolio_summary(artifact)
    symbol = artifact["symbol"]
    strategy_id = f"{symbol}-{method}"
    custom = {}
    if method == "custom_rules_v1":
        from .strategy_rules import validate_spec
        spec = artifact.get("rule_spec")
        validate_spec(spec)
        if (artifact.get("rule_source") not in ("confirmed_draft", "assistant_historical_draft") or not artifact.get("draft_job_id")
                or artifact.get("rule_hash") != a1._digest(spec)
                or any(artifact.get(key) != spec[key] for key in
                       ("symbol", "target_pct", "commission_bps", "slippage_bps"))):
            raise ValueError("回測與已確認的策略條件不符。 / Backtest differs from its confirmed rules.")
        strategy_id = f"{symbol}-custom-{spec['entry']['kind']}-{spec['exit']['kind']}"
        if any(spec[side]["kind"] == "expression" for side in ("entry", "exit")):
            from .rule_expression import expression_family_key
            family = [expression_family_key(rule["expr"]) if rule["kind"] == "expression" else rule["kind"]
                      for rule in (spec["entry"], spec["exit"])]
            strategy_id += "-" + a1._digest(family)[:16]
        custom = {key: artifact[key] for key in ("rule_spec", "rule_hash", "draft_job_id")}
    elif method == "sector_relative_strength_v1":
        hypothesis = artifact["hypothesis"]
        if (symbol not in a1.SECTORS or hypothesis["symbol"] != symbol or hypothesis["method"] != method
                or hypothesis["benchmark"] != "SPY" or hypothesis["lookback_sessions"] != 10):
            raise ValueError("尚未支援這項策略的版本交接。 / Unsupported strategy handoff.")
    else:
        raise ValueError("尚未支援這項策略的版本交接。 / Unsupported strategy handoff.")
    target = _percent(artifact.get("target_pct", 100), "目標倉位 / target allocation", positive=True)
    periods = [artifact[name] for name in ("train", "holdout", "full")]
    drawdown = max(_percent(p["metrics"]["max_drawdown_pct"], "最大回撤 / drawdown") for p in periods)
    realised = artifact["holdout"]["metrics"]["return_pct"]
    if not math.isfinite(realised):
        raise ValueError("回測回報無效。 / Invalid backtest return.")
    summary = {
        **custom, "strategy_id": strategy_id, "symbol": symbol, "method": method, "target_pct": target,
        "worst_drawdown_pct": drawdown, "holdout_return_pct": realised,
        "start": artifact["full"]["start"], "end": artifact["full"]["end"],
        "commission_bps": artifact["commission_bps"], "slippage_bps": artifact["slippage_bps"],
        "report_id": artifact.get("report_id"), "report_revision_id": artifact.get("report_revision_id"),
        "source_report_id": artifact.get("source_report_id"),
    }
    # Prose, language, report links and re-submission time don't create another
    # validation round. An actual new configuration, test period or NAV path does.
    identity = [method, symbol, target, float(summary["commission_bps"]),
                float(summary["slippage_bps"]), [p["nav"] for p in periods]]
    if custom:
        identity.append(custom["rule_hash"])
    fingerprint = a1._digest(identity)
    return summary, fingerprint


class DepartmentWorkflow:
    def __init__(self, data_dir):
        directory = Path(data_dir)
        directory.mkdir(parents=True, exist_ok=True)
        self.path = directory / "departments.sqlite3"
        self.jobs_path = directory / "winter_a5.sqlite3"
        with self._db() as db:
            db.executescript(_SCHEMA)

    @contextmanager
    def _db(self, write=False):
        with closing(sqlite3.connect(self.path.resolve().as_uri(), uri=True, timeout=15)) as db, db:
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys = ON")
            db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            yield db

    def compare_scenarios(self, scenarios, *, as_of=None):
        from .qlib_scenarios import run_scenarios

        result = run_scenarios(scenarios) if as_of is None else run_scenarios(scenarios, as_of=as_of)
        comparison_id = "QC-" + a1._digest(result)
        names = [scenario["name"] for scenario in result["scenarios"]]
        # Run the worker before taking the write lock. Identical concurrent runs
        # reuse the same completed comparison and its original creation time.
        with self._db(write=True) as db:
            db.execute("""INSERT INTO qlib_comparisons (id, created_at, names, result)
                          VALUES (?, ?, ?, ?) ON CONFLICT(id) DO NOTHING""",
                       (comparison_id, _now(), _json(names), _json(result)))
            created_at = db.execute("SELECT created_at FROM qlib_comparisons WHERE id=?", (comparison_id,)).fetchone()[0]
        return dict(result, id=comparison_id, created_at=created_at)

    def list_scenario_comparisons(self):
        with self._db() as db:
            rows = db.execute("SELECT id, created_at, names FROM qlib_comparisons ORDER BY created_at DESC, id")
            return [dict(id=row["id"], created_at=row["created_at"], scenario_names=json.loads(row["names"])) for row in rows]

    def get_scenario_comparison(self, comparison_id):
        with self._db() as db:
            row = db.execute("SELECT created_at, result FROM qlib_comparisons WHERE id=?", (comparison_id,)).fetchone()
        if row is not None:
            return dict(json.loads(row["result"]), id=comparison_id, created_at=row["created_at"])
        return None

    def record_backtest(self, job_id, artifact):
        if not isinstance(job_id, str) or not job_id.strip():
            raise ValueError("需要回測工作 ID。 / Backtest job ID required.")
        summary, fingerprint = _summarize(artifact)
        with self._db(write=True) as db:
            old = db.execute("SELECT * FROM runs WHERE job_id=?", (job_id,)).fetchone()
            if old is not None:
                if old["artifact_id"] != artifact["id"]:
                    raise ValueError("同一工作已有另一回測結果。 / This job already has a different backtest.")
                return self._version(db, old["version_id"])
            version = db.execute("SELECT id FROM versions WHERE fingerprint=?", (fingerprint,)).fetchone()
            if version:
                version_id = version["id"]
            else:
                strategy = summary["strategy_id"]
                number = db.execute("SELECT COALESCE(MAX(number),0)+1 FROM versions WHERE strategy_id=?",
                                    (strategy,)).fetchone()[0]
                version_id = f"{strategy}-v{number}"
                db.execute("""INSERT INTO versions(id,strategy_id,number,fingerprint,artifact_id,job_id,
                    artifact,summary,state,created_at) VALUES (?,?,?,?,?,?,?,?,'tested',?)""",
                           (version_id, strategy, number, fingerprint, artifact["id"], job_id,
                            _json(artifact), _json(summary), _now()))
                self._event(db, version_id, "backtested")
            db.execute("INSERT INTO runs VALUES (?,?,?)", (job_id, artifact["id"], version_id))
            return self._version(db, version_id)

    def _adopt_completed(self):
        if not self.jobs_path.is_file():
            return
        # Both databases are local. Fetch only unregistered, completed A3 jobs;
        # older conversations keep their original job and artifact identities.
        with self._db() as db:
            db.execute("ATTACH DATABASE ? AS commander", (self.jobs_path.resolve().as_uri() + "?mode=ro",))
            if not db.execute("SELECT 1 FROM commander.sqlite_master WHERE type='table' AND name='jobs'").fetchone():
                return
            results = db.execute("""SELECT j.id, json_extract(j.result,'$.a3') AS a3
                FROM commander.jobs j LEFT JOIN runs r ON r.job_id=j.id
                WHERE r.job_id IS NULL AND j.status='completed' AND j.route IN ('a3','a1_a3')
                AND json_type(j.result,'$.a3')='object' ORDER BY j.rowid""").fetchall()
        for job_id, result in results:
            try:
                self.record_backtest(job_id, json.loads(result))
            except (ValueError, KeyError, TypeError):
                # Unsupported historical outputs remain accessible in their original jobs.
                continue

    def _version(self, db, version_id):
        row = db.execute("""SELECT id,strategy_id,number,artifact_id,job_id,summary,state,review,created_at
                          FROM versions WHERE id=?""", (version_id,)).fetchone()
        if row is None:
            raise ValueError("找不到指定的策略版本。 / Unknown strategy version.")
        item = dict(row)
        item.update(json.loads(item.pop("summary")))
        item["review"] = json.loads(item["review"]) if item["review"] else None
        item["round_count"] = db.execute("SELECT COUNT(*) FROM versions WHERE strategy_id=?",
                                         (item["strategy_id"],)).fetchone()[0]
        return item

    @staticmethod
    def _executor(db, row):
        agent = dict(row, id="futu-sim-" + row["strategy_id"], state="awaiting_futu_connection",
                    broker="Futu", environment="SIMULATE")
        if db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_cycles'").fetchone():
            cycle = db.execute("""SELECT record FROM paper_cycles WHERE strategy_id=? AND version_id=?
                AND json_extract(record,'$.authorized_at')=? ORDER BY signal_date DESC, rowid DESC LIMIT 1""",
                (agent["strategy_id"], agent["version_id"], agent["authorized_at"])).fetchone()
            if cycle:
                plan = json.loads(cycle["record"])
                agent.update(state="paper_cycle_recorded", last_cycle_status=plan["status"],
                             last_cycle_id=plan["id"], last_signal_date=plan["signal_date"],
                             filled_qty=plan.get("filled_qty", 0), position_verified=plan.get("position_verified"))
        return agent

    @staticmethod
    def _paper_history(db, agents):
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='paper_cycles'").fetchone():
            return []
        current = {(agent["version_id"], agent["authorized_at"]) for agent in agents}
        keys = ("id", "strategy_id", "version_id", "code", "status", "signal_date", "authorized_at", "prepared_at",
                "filled_qty", "order_id", "side", "qty", "limit_price", "average_fill", "position_verified",
                "submitted_at", "reconciled_at")
        rows = db.execute("SELECT record FROM paper_cycles ORDER BY signal_date DESC, rowid DESC")
        summaries = []
        for row in rows:
            plan = json.loads(row["record"])
            summary = {key: plan[key] for key in keys if key in plan}
            summary["current_authorization"] = (plan["version_id"], plan["authorized_at"]) in current
            summaries.append(summary)
        return summaries

    def snapshot(self):
        self._adopt_completed()
        with self._db() as db:
            versions = [self._version(db, row["id"]) for row in db.execute("SELECT id FROM versions ORDER BY rowid DESC")]
            agents = [self._executor(db, row) for row in db.execute("SELECT * FROM executors ORDER BY strategy_id")]
            activity = []
            version_index = {version["id"]: version for version in versions}
            for version in versions:
                version["backtest_jobs"] = []
            for run in db.execute("SELECT r.version_id, r.job_id FROM runs r JOIN versions v ON v.id=r.version_id ORDER BY r.rowid"):
                version_index[run["version_id"]]["backtest_jobs"].append(run["job_id"])
            managers = {"backtested": ("strategy", "strategy_manager"), "selected": ("strategy", "customer"),
                        "approved": ("risk", "risk_manager"), "rejected": ("risk", "risk_manager")}
            for row in db.execute("""SELECT h.*,v.strategy_id FROM history h JOIN versions v ON v.id=h.version_id
                                     ORDER BY h.id DESC"""):
                department, role = managers.get(row["action"], ("execution", "execution_manager"))
                activity.append(dict(row, department=department, role=role))
                version = version_index[row["version_id"]]
                if department == "execution":
                    version.setdefault("execution_state", row["action"])
                if row["action"] == "authorized":
                    version.setdefault("last_authorized_at", row["occurred_at"])
            for version in versions:
                version.setdefault("execution_state", "never_authorized")
            return {"versions": versions, "executors": agents, "history": activity, "activity": activity,
                    "paper_cycles": self._paper_history(db, agents)}

    @staticmethod
    def _event(db, version_id, action, when=None):
        db.execute("INSERT INTO history(version_id,action,occurred_at) VALUES(?,?,?)", (version_id, action, when or _now()))

    def select_candidate(self, version_id):
        from .strategy_library import is_available
        if not is_available("strategy", version_id):
            raise ValueError("此版本已從策略庫移除。 / Restore this version to the strategy library first.")
        with self._db(write=True) as db:
            version = self._version(db, version_id)
            if version["state"] == "selected":
                return version
            if version["state"] != "tested" or version["round_count"] < 2:
                raise ValueError("策略至少需要兩輪不同的本機回測，才可選取未送審的版本。 / "
                                 "Select an unsubmitted version after two distinct local backtests of this strategy.")
            db.execute("UPDATE versions SET state='selected' WHERE id=?", (version_id,))
            self._event(db, version_id, "selected")
            return self._version(db, version_id)

    @staticmethod
    def authorize(version_id, confirmed=False, expected_version_id=None):
        raise ValueError("風控部尚未開放審批，候選版本會保留在策略開發部。 / "
                         "Risk review is pending. Candidate versions remain in strategy development.")

    def deactivate(self, strategy_id, version_id=None):
        with self._db(write=True) as db:
            row = db.execute("SELECT * FROM executors WHERE strategy_id=?", (strategy_id,)).fetchone()
            if row and version_id is not None and row["version_id"] != version_id:
                raise ValueError("啟用版本已變更，請重新整理。 / The active version changed. Refresh the view.")
            if row:
                db.execute("DELETE FROM executors WHERE strategy_id=?", (strategy_id,))
                self._event(db, row["version_id"], "deactivated")
            return {"strategy_id": strategy_id, "state": "inactive"}
