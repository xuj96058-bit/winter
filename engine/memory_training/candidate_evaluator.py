"""Offline replay adapter for retrospective memory-guided development.

The entire available history is development data. A candidate is a single
HalfCenteredPolicy or factor strategy after the 252-session common bootstrap;
the incumbent remains the frozen five-fold v4 router. Neither is a new test.
Completed artifacts are immutable and checked before cache reuse. Network
guards are deliberately scoped so the caller can use a model between replays.
"""
from __future__ import annotations

from contextlib import contextmanager, ExitStack
from copy import deepcopy
from dataclasses import asdict, fields
from datetime import datetime, timezone
import hashlib
import importlib.metadata
import importlib.util
import io
import json
import math
from pathlib import Path
import platform
import re
import shutil
import time
from unittest.mock import patch
import uuid

import pandas as pd

from early_winter.half_centered_policy import HalfCenteredConfig, HalfCenteredPolicy, build_shadow_observations
from early_winter.policies import FixedPolicy
from early_winter.runner import clean_json, load_configuration, load_inputs, sha256, verify_inputs, write_json
from early_winter.scoring_v3 import DEFAULT_SCORING_PROTOCOL
from early_winter.training import BootstrapThenPolicy, build_folds
from early_winter.training_runner import checked_simulate, csv, save_validation_case
from early_winter.training_v3 import load_risk_free, score_period
from early_winter.training_v4 import RouterV4, candidates_v4

from .factor_strategy import (FactorStrategyPolicy, factor_diagnostics,
                              strategy_signature, validate_strategy)


STATUS = "retrospective development"
VERSION = "memory-candidate-evaluator-2"
METRICS = ("total_return", "sharpe", "max_drawdown", "max_underwater_sessions", "total_costs", "total_turnover")
BOOTSTRAP_TABLES = ("curve", "fills", "holdings", "targets", "completion")


def _digest(value):
    return hashlib.sha256(json.dumps(clean_json(value), sort_keys=True, separators=(",", ":"),
                                     allow_nan=False).encode("utf-8")).hexdigest()


def _read(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def _validate_candidate_id(candidate_id):
    if (not isinstance(candidate_id, str) or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]{0,79}", candidate_id)
            or candidate_id.upper().split(".")[0] in {"CON", "PRN", "AUX", "NUL", *[f"COM{i}" for i in range(1, 10)], *[f"LPT{i}" for i in range(1, 10)]}):
        raise ValueError("candidate_id must be a safe, nonreserved directory name")


@contextmanager
def offline_simulation():
    """Prevent Python network transports during replay; restore them on errors."""
    with ExitStack() as guards:
        for target in ("socket.create_connection", "socket.getaddrinfo", "socket.socket.connect",
                       "socket.socket.connect_ex", "socket.socket.sendto"):
            guards.enter_context(patch(target, side_effect=RuntimeError("Candidate replay is offline")))
        yield


def _csv_view(frame):
    # Compare the exact serialized numbers, including a persisted/reloaded path.
    return pd.read_csv(io.StringIO(frame.to_csv(index=False)), float_precision="round_trip")


def _same_path(result, directory, cutoff=None):
    """Compare all account tables, ignoring only controller explanation text."""
    for name in BOOTSTRAP_TABLES:
        actual = _csv_view(result[name])
        expected = pd.read_csv(directory / f"{name}.csv", float_precision="round_trip")
        columns = [c for c in actual if c != "agent_reason"]
        if cutoff is not None:
            actual = actual.loc[pd.to_datetime(actual.date).le(pd.Timestamp(cutoff))]
            expected = expected.loc[pd.to_datetime(expected.date).le(pd.Timestamp(cutoff))]
        pd.testing.assert_frame_equal(actual[columns].reset_index(drop=True),
                                      expected[columns].reset_index(drop=True),
                                      check_exact=True, check_dtype=False)


def _seal(directory, fingerprint, result):
    """The manifest is written last; an interrupted directory is never a cache."""
    write_json(directory / "result.json", result)
    files = {p.relative_to(directory).as_posix(): sha256(p)
             for p in sorted(directory.rglob("*")) if p.is_file()}
    write_json(directory / "cache_manifest.json", {
        "version": VERSION, "fingerprint": fingerprint, "files": files,
        "created_at": datetime.now(timezone.utc).isoformat(),
    })


def _cached(directory, fingerprint):
    manifest = _read(directory / "cache_manifest.json")
    if manifest.get("version") != VERSION or manifest.get("fingerprint") != fingerprint:
        raise ValueError(f"Cache identity mismatch: {directory}; use a new output directory")
    files = manifest.get("files")
    if not isinstance(files, dict) or "result.json" not in files or "protocol.json" not in files:
        raise ValueError(f"Incomplete cache manifest: {directory}")
    actual = {p.relative_to(directory).as_posix() for p in directory.rglob("*") if p.is_file()}
    if actual != set(files) | {"cache_manifest.json"}:
        raise ValueError(f"Cache file set changed: {directory}")
    for relative, expected in files.items():
        path = (directory / relative).resolve()
        if not path.is_relative_to(directory.resolve()) or sha256(path) != expected:
            raise ValueError(f"Cache artifact changed: {relative}")
    result = _read(directory / "result.json")
    if result.get("fingerprint") != fingerprint:
        raise ValueError("Cached result fingerprint mismatch")
    return result


class CandidateEvaluator:
    """Create immutable, failure_events-compatible candidate replay directories.

    ``output`` is a loop-owned directory. This adapter uses only its
    ``_baselines``, ``candidates``, and ``_incomplete`` children. Concurrent
    evaluate calls in one process are unsupported because socket guards are
    process-wide. Initialization is lazy; constructing the adapter reads no keys.
    """

    def __init__(self, root, output):
        self.root, self.output = Path(root).resolve(), Path(output).resolve()
        self.frozen = self.root / "runs/stage4-diagnosed-20261025"
        if self.output == self.frozen or self.output.is_relative_to(self.frozen):
            raise ValueError("Evaluator output must not be inside frozen v4 artifacts")
        self._prepared = False

    def _prepare(self):
        if self._prepared:
            self._assert_unchanged()
            return
        with offline_simulation():
            # This independent audit verifies all 300 historical candidates,
            # selected models, saved arithmetic, original sources, and the one
            # documented trainer path relocation. It performs no simulation.
            spec = importlib.util.spec_from_file_location("_memory_v4_audit", self.root / "scripts/verify_v4.py")
            audit = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(audit)
            historical_audit = audit.verify(self.frozen, self.root)
            self.frozen_protocol = _read(self.frozen / "protocol.json")
            self.frozen_summary = _read(self.frozen / "summary.json")
            _, self.settings = load_configuration(self.root, self.root / "config/agent.json")
            self.frames, observations, self.manifest = load_inputs(self.root, self.settings)
            self.dates = observations.loc[self.settings.bt_start:self.settings.bt_end].index
            self.folds = build_folds(self.dates)
            self.scoring = deepcopy(DEFAULT_SCORING_PROTOCOL)
            if (self.folds != self.frozen_protocol["folds"] or len(self.folds) != 5
                    or self.folds[0]["train_sessions"] != 252
                    or self.frozen_protocol["candidates"] != candidates_v4()
                    or self.scoring != self.frozen_protocol["scoring"]):
                raise ValueError("Frozen v4 dates, bootstrap, candidate pool, or scoring changed")
            expected_settings = deepcopy(self.frozen_protocol["settings"])
            current_settings = clean_json(asdict(self.settings))
            for name in ("data_root", "intraday_root"):
                expected_settings[name] = current_settings[name]
            if expected_settings != current_settings:
                raise ValueError("Settings differ from frozen v4 beyond data path relocation")
            self.start, self.end = self.folds[0]["validation_start"], self.folds[-1]["validation_end"]
            if (self.start != self.frozen_summary["validation_start"]
                    or self.end != self.frozen_summary["validation_end"]):
                raise ValueError("Frozen v4 evaluation boundaries changed")
            self.cutoff = self.folds[0]["train_end"]
            self.selections = self.frozen_summary["selections"]["primary"]
            audited_choices = {row["fold"]: row["primary"] for row in historical_audit["selections"]}
            for fold, choice in zip(self.folds, self.selections):
                saved = _read(self.frozen / "models" / f"{fold['fold_id']}-primary.json")
                if choice != saved or choice["candidate_id"] != audited_choices[fold["fold_id"]]:
                    raise ValueError("Incumbent selections differ from independently audited v4 choices")
            if len(self.selections) != len(self.folds):
                raise ValueError("Incumbent must contain all five frozen routes")
            shadow_source = self.root / "runs/stage3-user-score-20261025/baseline/curve.csv"
            # Match v4's exact CSV parser, rather than silently replacing its
            # frozen shadow account with the candidate's own performance.
            shadow = pd.read_csv(shadow_source, parse_dates=["date"])
            self.observations = build_shadow_observations(observations, shadow)
            self.rates, self.rate_frame = load_risk_free(self.root / "research_inputs/DGS3MO.csv", self.dates)
            self.identity_paths = set()
            old_root = audit.historical_project_root(self.frozen_protocol["input_hashes"])
            for recorded in self.frozen_protocol["input_hashes"]:
                self.identity_paths.add(audit.map_input_path(recorded, self.root, old_root))
            for relative in self.frozen_protocol["code_sha256"]:
                self.identity_paths.add(audit.safe_project_path(self.root, relative))
            self.identity_paths.update((self.root / audit.ARCHIVED_TRAINER,
                                        self.root / "scripts/verify_v4.py", Path(__file__).resolve(),
                                        Path(__file__).with_name("factor_strategy.py").resolve()))
            # Include the full audited research archive so altered selections or
            # saved comparator results cannot silently inherit the same cache.
            self.identity_paths.update(p for p in self.frozen.rglob("*") if p.is_file())
            self.file_hashes = self._file_hashes()
            self.identity = {
                "version": VERSION, "research_status": STATUS,
                "files": self.file_hashes, "settings": current_settings,
                "scoring": self.scoring, "bootstrap_sessions": 252,
                "validation_start": self.start, "validation_end": self.end,
                "python": platform.python_version(),
                "packages": {name: importlib.metadata.version(name) for name in
                             ("numpy", "pandas", "pyarrow", "PyYAML", "python-dotenv")},
                "candidate_policy": "one fresh HalfCenteredPolicy or FactorStrategyPolicy after common bootstrap; no fold resets",
                "incumbent_policy": "frozen v4 primary RouterV4 with all five original routes",
            }
            self.base_fingerprint = _digest(self.identity)
        self._prepared = True

    def _file_hashes(self):
        return {p.relative_to(self.root).as_posix(): sha256(p) for p in sorted(self.identity_paths)}

    def _assert_unchanged(self):
        verify_inputs(self.root / "data")
        if self._file_hashes() != self.file_hashes:
            raise ValueError("Frozen inputs, source, or research artifacts changed during evaluator lifetime")

    def _simulate(self, policy):
        with offline_simulation():
            from ndxbots.backtest.intraday import IntradaySimulator
            from ndxbots.backtest.intraday_prices import IntradayPriceStore
            # New simulator/account and policy state for every replay.
            simulator = IntradaySimulator(self.settings, *self.frames,
                                          minute_store=IntradayPriceStore(self.settings.intraday_root))
            if not pd.DatetimeIndex(simulator.dates).equals(self.dates):
                raise ValueError("Simulator dates differ from the frozen chronological sessions")
            return checked_simulate(simulator, self.settings, policy)

    def _metrics(self, result):
        raw = score_period(result, self.start, self.end, self.settings.initial_cash, self.rates, self.scoring)
        metrics = {key: raw[key] for key in METRICS}
        metrics["turnover"] = metrics["total_turnover"]
        if any(value is None or isinstance(value, bool) or not math.isfinite(float(value)) for value in metrics.values()):
            raise ValueError("Candidate has undefined or nonfinite required evaluation metrics")
        return clean_json(metrics), raw

    def _schedule(self, candidate_id, policy=None):
        if isinstance(policy, RouterV4):
            metadata = policy.provenance(self.dates)
        else:
            metadata = pd.DataFrame({"date": self.dates,
                                     "phase": ["bootstrap" if d <= pd.Timestamp(self.cutoff) else "retrospective_development" for d in self.dates],
                                     "fold_id": None, "candidate_id": candidate_id,
                                     "training_cutoff": None})
        metadata["research_status"] = STATUS
        return metadata

    def _protocol(self, fingerprint, candidate=None):
        return {**deepcopy(self.identity), "fingerprint": fingerprint,
                "candidate": candidate, "network_used": False, "broker_orders_sent": False,
                "all_available_history_is_development": True,
                "selection_warning": "Memories and repeated proposals can see this entire history; performance is retrospective development only.",
                "shadow_source": "frozen v3 original baseline, same causal rolling observations as v4",
                "created_at": datetime.now(timezone.utc).isoformat()}

    def _staging(self, name):
        path = self.output / "_incomplete" / f"{name}-{uuid.uuid4().hex}"
        path.mkdir(parents=True, exist_ok=False)
        return path

    def _base_result(self):
        self._prepare()
        directory = self.output / "_baselines"
        if directory.exists():
            return _cached(directory, self.base_fingerprint)
        started = time.perf_counter()
        staged = self._staging("baselines")
        write_json(staged / "protocol.json", self._protocol(self.base_fingerprint))
        policies = {
            "baseline": None,
            "fixed_half": BootstrapThenPolicy(self.cutoff, FixedPolicy(.5)),
            "incumbent": RouterV4(self.observations, self.folds, self.selections, candidates_v4()),
        }
        rows = {}
        for name, policy in policies.items():
            result = self._simulate(policy)
            _same_path(result, self.frozen / ("primary" if name == "incumbent" else name))
            if name != "baseline":
                _same_path(result, staged / "baseline", self.cutoff)
            save_validation_case(staged / name, result, self.observations, self._schedule(name, policy), self.settings)
            rows[name], raw = self._metrics(result)
            write_json(staged / name / "validation_metrics.json", raw)
        self._assert_unchanged()
        result = {"fingerprint": self.base_fingerprint, "metrics": rows,
                  "artifact_dir": str(directory), "research_status": STATUS,
                  "saved_v4_path_identity": True, "common_bootstrap_verified": True,
                  "elapsed_seconds": time.perf_counter() - started}
        _seal(staged, self.base_fingerprint, result)
        staged.rename(directory)
        return result

    def baselines(self):
        return deepcopy(self._base_result()["metrics"])

    def provenance(self) -> dict:
        """Audit and identify this evaluator without replaying or writing files.

        Callers can freeze this record in their own run protocol and require an
        exact match when resuming, including when every candidate is complete.
        The fingerprint covers source, data manifest, archived v4 results,
        runtime dependencies, settings, scoring, and the evaluation procedure.
        Every call verifies the current data and code against that identity.
        """
        self._prepare()
        self._assert_unchanged()
        return {"fingerprint": self.base_fingerprint, "research_status": STATUS,
                "version": VERSION, "validation_start": self.start,
                "validation_end": self.end, "bootstrap_sessions": 252}

    def evaluate(self, parameters: dict, candidate_id: str) -> dict:
        _validate_candidate_id(candidate_id)
        if not isinstance(parameters, dict) or set(parameters) != {f.name for f in fields(HalfCenteredConfig)}:
            raise ValueError("Candidate must supply exactly the five HalfCenteredConfig fields")
        config = HalfCenteredConfig(**parameters)
        parameters = clean_json(asdict(config))
        declaration = {"candidate_id": candidate_id, "family": "half_centered", "parameters": parameters}
        return self._evaluate_candidate(declaration, lambda: HalfCenteredPolicy(self.observations, config))

    def evaluate_strategy(self, strategy: dict, candidate_id: str) -> dict:
        """Replay a bounded generated factor program with the original account.

        Factor values include the decision date's close; the unchanged engine
        executes the resulting target on the next trading session. Signals and
        their diagnostics are descriptive development artifacts, never an
        independently selected test or an automatic deployment instruction.
        """
        _validate_candidate_id(candidate_id)
        validate_strategy(strategy)
        strategy = deepcopy(strategy)
        declaration = {"candidate_id": candidate_id, "family": "factor_strategy",
                       "strategy": strategy, "strategy_signature": strategy_signature(strategy)}
        return self._evaluate_candidate(declaration, lambda: FactorStrategyPolicy(self.observations, strategy))

    def verify_saved(self, evaluation: dict) -> dict:
        """Verify a loop's saved result against immutable artifacts, without replay.

        The caller's metrics are checked too: a valid on-disk manifest must not
        make altered research-state metrics acceptable on completed-run resume.
        Directory names are derived locally rather than following saved paths.
        """
        if not isinstance(evaluation, dict):
            raise ValueError("Saved evaluation must be an object")
        candidate_id = evaluation.get("candidate_id")
        _validate_candidate_id(candidate_id)
        family = evaluation.get("family")
        if family == "half_centered":
            parameters = evaluation.get("parameters")
            if not isinstance(parameters, dict) or set(parameters) != {f.name for f in fields(HalfCenteredConfig)}:
                raise ValueError("Invalid saved policy parameters")
            parameters = clean_json(asdict(HalfCenteredConfig(**parameters)))
            declaration = {"candidate_id": candidate_id, "family": family, "parameters": parameters}
        elif family == "factor_strategy":
            strategy = evaluation.get("strategy")
            validate_strategy(strategy)
            declaration = {"candidate_id": candidate_id, "family": family,
                           "strategy": strategy, "strategy_signature": strategy_signature(strategy)}
        else:
            raise ValueError("Unknown saved candidate family")
        self._prepare()
        fingerprint = _digest({"base_fingerprint": self.base_fingerprint, **declaration})
        directory = self.output / "candidates" / candidate_id
        if (not isinstance(evaluation.get("artifact_dir"), str)
                or Path(evaluation["artifact_dir"]).resolve() != directory.resolve()
                or evaluation.get("fingerprint") != fingerprint
                or evaluation.get("baseline_fingerprint") != self.base_fingerprint):
            raise ValueError("Saved evaluation identity mismatch")
        result = _cached(directory, fingerprint)
        comparable = lambda row: {k: v for k, v in row.items() if k != "cache_hit"}
        if comparable(evaluation) != comparable(result):
            raise ValueError("Saved evaluation differs from sealed artifacts")
        return deepcopy(result)

    def verify_baselines(self, metrics: dict) -> dict:
        """Verify existing baseline artifacts and loop metrics without replay."""
        self._prepare()
        result = _cached(self.output / "_baselines", self.base_fingerprint)
        if metrics != result["metrics"]:
            raise ValueError("Saved baseline metrics differ from sealed artifacts")
        return deepcopy(result["metrics"])

    def _evaluate_candidate(self, declaration, policy_factory):
        candidate_id = declaration["candidate_id"]
        self._prepare()
        fingerprint = _digest({"base_fingerprint": self.base_fingerprint, **declaration})
        directory = self.output / "candidates" / candidate_id
        if directory.exists():
            result = _cached(directory, fingerprint)
            return {**result, "cache_hit": True}
        baseline = self._base_result()
        staged = self._staging(candidate_id)
        started = time.perf_counter()
        write_json(staged / "protocol.json", self._protocol(fingerprint, declaration))
        candidate_policy = policy_factory()
        diagnostics = {}
        decision_observations = self.observations
        if declaration["family"] == "factor_strategy":
            # Persist the exact signals used by the policy, not a second
            # calculation that could diverge from the evaluated controller.
            signals = candidate_policy.signals
            decision_observations = self.observations.join(signals, how="left", validate="one_to_one")
            csv(staged / "factor_signals.csv", signals.rename_axis("date").reset_index())
            diagnostics = {"factor_diagnostics": {
                **factor_diagnostics(signals.loc[self.start:self.end], declaration["strategy"]),
                "start": self.start, "end": self.end,
                "scope": "retrospective development; descriptive signal diagnostics only",
            }}
            write_json(staged / "strategy.json", declaration["strategy"])
            write_json(staged / "factor_diagnostics.json", diagnostics["factor_diagnostics"])
        policy = BootstrapThenPolicy(self.cutoff, candidate_policy)
        replay = self._simulate(policy)
        _same_path(replay, self.output / "_baselines" / "baseline", self.cutoff)
        checks = save_validation_case(staged / "primary", replay, decision_observations,
                                      self._schedule(candidate_id), self.settings)
        metrics, raw = self._metrics(replay)
        write_json(staged / "primary/validation_metrics.json", raw)
        for name in ("fixed_half", "baseline"):
            (staged / name).mkdir()
            shutil.copyfile(self.output / "_baselines" / name / "curve.csv", staged / name / "curve.csv")
        csv(staged / "risk_free_aligned.csv", self.rate_frame)
        result = {**declaration, **diagnostics, "metrics": metrics, "artifact_dir": str(directory),
                  "fingerprint": fingerprint, "baseline_fingerprint": self.base_fingerprint,
                  "research_status": STATUS, "cache_hit": False,
                  "validation_start": self.start, "validation_end": self.end,
                  "elapsed_seconds": time.perf_counter() - started}
        write_json(staged / "summary.json", {**result, "checks": checks,
                   "common_bootstrap_verified": True, "baselines": baseline["metrics"],
                   "protocol_sha256": sha256(staged / "protocol.json")})
        self._assert_unchanged()
        _seal(staged, fingerprint, result)
        directory.parent.mkdir(parents=True, exist_ok=True)
        staged.rename(directory)
        return deepcopy(result)
