"""Portable independent v0.4 artifact audit; never imports strategy/scoring code.

Default: print the report only. --output creates a new report and never replaces
the historical independent_audit.json or any other existing file.
"""
import argparse
import ast
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path, PurePosixPath, PureWindowsPath

import numpy as np
import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
TRAINER = "src/early_winter/training_v4.py"
ARCHIVED_TRAINER = "research_history/v0.4/original_source/training_v4.py"
OLD_DIAGNOSIS = b'root.parent/"stage4-diagnostics/gap_analysis.json"'
NEW_DIAGNOSIS = b'root/"research_inputs/v4-diagnosis/gap_analysis.json"'
read = lambda p: json.loads(p.read_text(encoding="utf-8"))
csv = lambda p: pd.read_csv(p, float_precision="round_trip")
hashfile = lambda p: hashlib.sha256(p.read_bytes()).hexdigest()


def safe_project_path(project, relative):
    """Resolve a project-relative path without traversal or symlink escapes."""
    relative = str(relative).replace("\\", "/")
    parts = PurePosixPath(relative).parts
    if (not relative or relative.startswith("/") or PureWindowsPath(relative).drive
            or any(part in (".", "..") for part in relative.split("/"))):
        raise ValueError(f"Unsafe project-relative path: {relative}")
    root = Path(project).resolve()
    resolved = root.joinpath(*parts).resolve()
    if not resolved.is_relative_to(root):
        raise ValueError(f"Path escapes project: {relative}")
    return resolved


def historical_project_root(input_hashes):
    suffix = "/data/manifest.json"
    candidates = [str(p).replace("\\", "/")[:-len(suffix)]
                  for p in input_hashes if str(p).replace("\\", "/").lower().endswith(suffix)]
    if len(candidates) != 1 or not candidates[0]:
        raise ValueError("Exactly one historical data/manifest.json input is required")
    if any(part in (".", "..") for part in candidates[0].split("/")):
        raise ValueError("Historical project path contains traversal")
    return candidates[0].rstrip("/")


def map_input_path(recorded, project, historical_root):
    """Map only known historical project inputs and the one diagnosis file."""
    path = str(recorded).replace("\\", "/")
    old = str(historical_root).replace("\\", "/").rstrip("/")
    if any(part in (".", "..") for part in path.split("/")):
        raise ValueError(f"Historical input contains traversal: {recorded}")
    diagnosis = old.rsplit("/", 1)[0] + "/stage4-diagnostics/gap_analysis.json"
    if path.casefold() == diagnosis.casefold():
        relative = "research_inputs/v4-diagnosis/gap_analysis.json"
    elif path.casefold().startswith(old.casefold() + "/"):
        relative = path[len(old) + 1:]
    else:
        raise ValueError(f"Unexpected historical input outside original project: {recorded}")
    return safe_project_path(project, relative)


def verify_source_hashes(project, recorded_hashes):
    """Historical trainer identity and its sole permitted relocation are separate."""
    if TRAINER not in recorded_hashes:
        raise ValueError("Historical source manifest must include training_v4.py")
    exact = 0
    relocations = []
    for relative, expected in recorded_hashes.items():
        current = safe_project_path(project, relative)
        if relative != TRAINER:
            if hashfile(current) != expected:
                raise ValueError(f"Historical source hash mismatch: {relative}")
            exact += 1
            continue
        archived = safe_project_path(project, ARCHIVED_TRAINER)
        original = archived.read_bytes()
        if hashlib.sha256(original).hexdigest() != expected:
            raise ValueError("Archived training_v4.py differs from the historical source hash")
        if original.count(OLD_DIAGNOSIS) != 1:
            raise ValueError("Historical trainer must contain exactly one declared diagnosis path")
        relocated = original.replace(OLD_DIAGNOSIS, NEW_DIAGNOSIS, 1)
        if current.read_bytes() != relocated:
            raise ValueError("Current training_v4.py has changes beyond the declared path relocation")
        relocations.append({
            "path": relative, "archived_original": ARCHIVED_TRAINER,
            "historical_sha256": expected, "current_sha256": hashfile(current),
            "old_bytes_utf8": OLD_DIAGNOSIS.decode(), "new_bytes_utf8": NEW_DIAGNOSIS.decode(),
            "exact_declared_replacement_only": True,
        })
    return {"historical_sources_checked": len(recorded_hashes),
            "current_sources_matching_historical_hash": exact,
            "declared_path_relocations": relocations}


def close(actual, expected, name):
    if actual is None or expected is None:
        assert actual is None and expected is None, (name, actual, expected)
    else:
        assert math.isclose(float(actual), float(expected), rel_tol=1e-8, abs_tol=2e-8), (name, actual, expected)


def streak(values):
    best = n = 0
    for v in values:
        n = n + 1 if v else 0
        best = max(best, n)
    return best


def raw(curve, start, end, rates):
    dates = pd.to_datetime(curve.date)
    chosen = curve.loc[dates.between(pd.Timestamp(start), pd.Timestamp(end))]
    i = chosen.index[0]
    initial = float(curve.equity.iloc[i - 1]) if i else 20000.
    nav = np.r_[initial, chosen.equity.to_numpy(dtype=float)]
    rtn = nav[1:] / nav[:-1] - 1
    rf = rates.reindex(pd.to_datetime(chosen.date)).to_numpy(dtype=float)
    assert np.isfinite(rf).all()
    ex = rtn - rf
    sd = float(np.std(ex, ddof=1))
    sharpe = float(np.mean(ex) / sd * np.sqrt(252)) if sd > 1e-12 else None
    peaks = np.maximum.accumulate(nav)
    dd = nav / peaks - 1
    periods = [float(nav[j + 21] / nav[j] - 1) for j in range(0, len(rtn) - 20, 21)]
    return {
        "sessions": len(rtn), "initial_equity": initial, "ending_equity": nav[-1],
        "total_return": nav[-1] / initial - 1, "sharpe": sharpe, "drawdown_magnitude": -dd.min(),
        "max_drawdown": dd.min(), "max_underwater_sessions": streak(nav[1:] < peaks[1:]),
        "positive_period_ratio": sum(r > 0 for r in periods) / len(periods) if periods else None,
        "net_return_volatility": np.std(rtn, ddof=1) * np.sqrt(252),
        "longest_nonpositive_periods": streak(r <= 0 for r in periods) if periods else None,
        "stability_complete_periods": len(periods), "stability_positive_periods": sum(r > 0 for r in periods),
        "stability_excluded_tail_sessions": len(rtn) % 21, "total_costs": float(chosen.cost.sum()),
        "total_turnover": float(chosen.turnover.sum()),
    }


directions = {
    "sharpe": True, "drawdown_magnitude": False, "max_underwater_sessions": False,
    "total_return": True, "positive_period_ratio": True, "net_return_volatility": False,
    "longest_nonpositive_periods": False,
}


def group(rows):
    scored = [dict(r) for r in rows]
    for name, higher in directions.items():
        vals = [r[name] for r in rows if r[name] is not None]
        lo, hi = (min(vals), max(vals)) if vals else (None, None)
        for r in scored:
            v = r[name]
            score = 0 if v is None else 50 if hi == lo else 100 * ((v - lo) / (hi - lo) if higher else (hi - v) / (hi - lo))
            r.setdefault("submetric_scores", {})[name] = score
    for r in scored:
        s = r["submetric_scores"]
        c = {"sharpe": s["sharpe"], "return": s["total_return"],
             "drawdown": (s["drawdown_magnitude"] + s["max_underwater_sessions"]) / 2,
             "stability": (s["positive_period_ratio"] + s["net_return_volatility"] + s["longest_nonpositive_periods"]) / 3 if r["stability_complete_periods"] else 0}
        r["component_scores"] = c
        r["score"] = .35 * c["sharpe"] + .25 * c["return"] + .25 * c["drawdown"] + .15 * c["stability"]
    return scored


def parsed(value):
    return ast.literal_eval(value) if isinstance(value, str) else value


def compare_metric(expected, actual, tag):
    for k, v in expected.items():
        if k in ("component_scores", "submetric_scores"):
            for sub, value in v.items():
                close(parsed(actual[k])[sub], value, tag + "/" + k + "/" + sub)
        elif k not in ("candidate_id", "family", "case"):
            close(actual[k], v, tag + "/" + k)


def verify(run, project=ROOT):
    if not __debug__:
        raise RuntimeError("Run without -O: the independent arithmetic audit requires assertions")
    project, run = Path(project).resolve(), Path(run).resolve()
    summary = read(run / "summary.json")
    protocol = read(run / "protocol.json")
    acceptance = read(run / "acceptance.json")
    assert summary["checks"]["passed"] and acceptance["passed"]
    rates_frame = csv(run / "risk_free_aligned.csv")
    rates = pd.Series(rates_frame.daily_return.to_numpy(), index=pd.to_datetime(rates_frame.date))
    assert (pd.to_datetime(rates_frame.available_date) < pd.to_datetime(rates_frame.date)).all()
    assert np.allclose(rates_frame.daily_return, np.expm1(np.log1p(rates_frame.annual_percent / 100) / 252), rtol=0, atol=1e-15)
    prior = read(project / "runs/stage3-user-score-20261025/protocol.json")
    assert protocol["scoring"] == prior["scoring"]
    assert hashfile(project / "src/early_winter/scoring_v3.py") == prior["code_sha256"]["src/early_winter/scoring_v3.py"] == protocol["scoring_sha256"]
    assert hashfile(run / "protocol.json") == summary["protocol_sha256"]
    old_root = historical_project_root(protocol["input_hashes"])
    mappings = []
    for recorded, expected in protocol["input_hashes"].items():
        mapped = map_input_path(recorded, project, old_root)
        assert hashfile(mapped) == expected, f"Historical input changed: {mapped}"
        mappings.append({"historical_path": recorded,
                         "repository_path": mapped.relative_to(project).as_posix(), "sha256": expected})
    source_check = verify_source_hashes(project, protocol["code_sha256"])

    train_count = 0
    choices = []
    for directory in sorted((run / "training").iterdir()):
        saved = csv(directory / "candidate_scores.csv")
        recent_saved = csv(directory / "recent_candidate_scores.csv")
        assert len(saved) == len(recent_saved) == 50
        raws, recent_raws = [], []
        for row in saved.to_dict("records"):
            cid = row["candidate_id"]
            c = csv(directory / cid / "curve.csv")
            assert hashfile(directory / cid / "curve.csv") == row["curve_sha256"]
            expected = raw(c, row["start"], row["end"], rates)
            compare_metric(expected, row, directory.name + "/" + cid + "/expanding")
            expected.update(candidate_id=cid, family=row["family"])
            raws.append(expected)
            rr = recent_saved.loc[recent_saved.candidate_id.eq(cid)].iloc[0].to_dict()
            expected_recent = raw(c, rr["start"], rr["end"], rates)
            compare_metric(expected_recent, rr, directory.name + "/" + cid + "/recent")
            expected_recent.update(candidate_id=cid, family=row["family"])
            recent_raws.append(expected_recent)
            train_count += 1
        scored, recent_scored = group(raws), group(recent_raws)
        for r in scored:
            compare_metric(r, saved.loc[saved.candidate_id.eq(r["candidate_id"])].iloc[0].to_dict(), directory.name + "/" + r["candidate_id"] + "/group")
        for r in recent_scored:
            compare_metric(r, recent_saved.loc[recent_saved.candidate_id.eq(r["candidate_id"])].iloc[0].to_dict(), directory.name + "/" + r["candidate_id"] + "/recent_group")
        rank = lambda rows: sorted(rows, key=lambda r: (-round(r["score"], 10), r["drawdown_magnitude"], r["total_turnover"], r["candidate_id"]))[0]["candidate_id"]
        selected = {"primary": rank(scored),
                    "incumbents_plus_fixed": rank([r for r in scored if r["family"] != "half_centered"]),
                    "incumbents_only": rank([r for r in scored if r["family"] in ("rules", "recovery")]),
                    "recent252": rank(recent_scored)}
        for k, cid in selected.items():
            assert read(run / "models" / f"{directory.name}-{k}.json")["candidate_id"] == cid, (directory.name, k, cid)
        choices.append({"fold": directory.name, **selected})

    raw_validation = []
    for r in summary["comparison"]:
        curve = csv(run / r["case"] / "curve.csv")
        expected = raw(curve, summary["validation_start"], summary["validation_end"], rates)
        compare_metric(expected, r, "validation/" + r["case"])
        expected.update(case=r["case"])
        raw_validation.append(expected)
    validated = group(raw_validation)
    for r in validated:
        expected = next(x for x in summary["comparison"] if x["case"] == r["case"])
        compare_metric(r, expected, "validation/" + r["case"] + "/group")
        saved = read(run / r["case"] / "validation_metrics.json")
        compare_metric(r, saved, "validation/" + r["case"] + "/saved")
    assert train_count == acceptance["candidate_replays"] == 300
    assert len(validated) == acceptance["validation_cases"] == 10
    assert len(choices) * 2 == 12
    return {
        "passed": True, "created_at_utc": datetime.now(timezone.utc).isoformat(),
        "method": "Independent arithmetic on CSV curves and rates; no model/scoring/ranking imports.",
        "checks": {"raw_training_metrics": True, "all_group_scores": True,
                   "four_selection_procedures": True, "ten_validation_metrics_and_scores": True,
                   "scorer_unchanged_from_v3": True, "historical_input_and_protocol_hashes": True,
                   "historical_source_identity_and_declared_portability": True, "risk_free_alignment": True},
        "portability": {"historical_project_root": old_root, "input_path_mappings": mappings,
                        "source_identity": source_check},
        "training_candidates_checked": train_count, "training_score_cohorts_checked": len(choices) * 2,
        "validation_cases_checked": len(validated), "selections": choices, "validation_summary": validated,
        "limitations": "Verifies saved arithmetic and recorded identities. The trainer has one declared path-only relocation; its current hash is not its historical hash. These historical results are not a new blind test or evidence of future profitability.",
    }


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run", type=Path, default=ROOT / "runs/stage4-diagnosed-20261025")
    parser.add_argument("--output", type=Path, help="Create a new report; default is stdout only")
    args = parser.parse_args(argv)
    run = args.run.resolve()
    if args.output and args.output.resolve() == run / "independent_audit.json":
        parser.error("The historical independent_audit.json must not be replaced")
    if args.output and args.output.exists():
        parser.error("Output already exists; choose a new report path")
    result = verify(run, ROOT)
    text = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if args.output:
        with args.output.open("x", encoding="utf-8") as handle:
            handle.write(text)
    print(text, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
