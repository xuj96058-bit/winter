"""Compare frozen, source-grounded retrieval questions without model API calls.

Run against a read-only knowledge snapshot, never a live KnowledgeStore. The
fixture and detailed outputs may contain private research questions and belong
in .local/rag/evaluation (or another private directory), not source control.
Metrics describe retrieval of *annotated* evidence, not answer correctness.
"""
from __future__ import annotations

import argparse
from collections import defaultdict
from contextlib import closing
from datetime import datetime, timezone
import hashlib
import inspect
import json
import math
from pathlib import Path
import sqlite3
import statistics
import sys
import time


def sha256_file(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def safe_retrieved_matches(memories, *, effective_mode=None):
    """Keep numeric ranking evidence, never source text or matched query terms.

    Missing channel ranks remain null: a rank among the delivered snippets is
    not the channel rank among all eligible candidates. Older code snapshots
    need not provide the optional hybrid fields for reports to stay comparable.
    """
    fields = ("score", "lexical_score", "semantic_score", "lexical_rank",
              "semantic_rank", "rrf_score")
    result = []
    for row in memories:
        match = row.get("retrieval_match") or {}
        numeric = {key: value if type(value) in (int, float) and math.isfinite(value) else None
                   for key in fields for value in [match.get(key)]}
        if effective_mode == "hybrid" and numeric["rrf_score"] is None:
            numeric["rrf_score"] = numeric["score"]
        if effective_mode == "bm25" and numeric["lexical_score"] is None:
            numeric["lexical_score"] = numeric["score"]
        result.append({"memory_id": int(row["memory_id"]), **numeric})
    return result


def score_ranking(retrieved, relevance, *, k=8, groups=(), no_answer=False):
    """Score unique ranked IDs; empty gold is an abstention case, never 100%."""
    ranked = list(dict.fromkeys(int(item) for item in retrieved))[:k]
    gold = {int(key): float(value) for key, value in relevance.items() if float(value) > 0}
    if no_answer:
        if gold:
            raise ValueError("no-answer question cannot have relevant evidence")
        return {"hit_at_k": None, "annotated_recall_at_k": None, "mrr_at_k": None,
                "ndcg_at_k": None, "evidence_group_coverage": None,
                "no_answer_false_positive": bool(ranked), "retrieved_count": len(ranked)}
    if not gold:
        raise ValueError("answerable question needs at least one annotated record")
    hit_ids = set(ranked) & set(gold)
    gains = [(2 ** gold.get(ident, 0) - 1) / math.log2(pos + 2)
             for pos, ident in enumerate(ranked)]
    ideal = sum((2 ** grade - 1) / math.log2(pos + 2)
                for pos, grade in enumerate(sorted(gold.values(), reverse=True)[:k]))
    return {"hit_at_k": int(bool(hit_ids)),
            "annotated_recall_at_k": len(hit_ids) / len(gold),
            "mrr_at_k": next((1 / (pos + 1) for pos, ident in enumerate(ranked) if ident in gold), 0),
            "ndcg_at_k": sum(gains) / ideal if ideal else 0,
            "evidence_group_coverage": (sum(bool(set(group) & set(ranked)) for group in groups) / len(groups)
                                        if groups else None),
            "no_answer_false_positive": None, "retrieved_count": len(ranked)}


def aggregate(rows):
    result = {"questions": len(rows), "answerable_questions": sum(not row["no_answer"] for row in rows),
              "no_answer_questions": sum(row["no_answer"] for row in rows)}
    for key in ("hit_at_k", "annotated_recall_at_k", "mrr_at_k", "ndcg_at_k", "evidence_group_coverage"):
        values = [row["metrics"][key] for row in rows if row["metrics"][key] is not None]
        result[key] = statistics.mean(values) if values else None
    negatives = [row["metrics"]["no_answer_false_positive"] for row in rows if row["no_answer"]]
    result["no_answer_false_positive_count"] = sum(negatives)
    result["no_answer_false_positive_rate"] = statistics.mean(negatives) if negatives else None
    result["scope_violation_count"] = sum(len(row["scope_violations"]) for row in rows)
    result["time_violation_count"] = sum(len(row["time_violations"]) for row in rows)
    result["invalid_snapshot_count"] = sum(not row["snapshot_valid"] for row in rows)
    result["fallback_count"] = sum(bool(row.get("fallback")) for row in rows)
    timings = [row["elapsed_seconds"] for row in rows]
    result["median_seconds"] = statistics.median(timings) if timings else None
    result["max_seconds"] = max(timings) if timings else None
    return result


def summarize(rows):
    by_split, by_task = defaultdict(list), defaultdict(list)
    for row in rows:
        by_split[row["split"]].append(row)
        by_task[row["task"]].append(row)
    return {"all": aggregate(rows),
            "by_split": {key: aggregate(value) for key, value in sorted(by_split.items())},
            "by_task": {key: aggregate(value) for key, value in sorted(by_task.items())}}


def validate_fixture(fixture, database):
    questions = fixture.get("questions", [])
    if not questions or len({row["id"] for row in questions}) != len(questions):
        raise ValueError("fixture must contain nonempty unique question IDs")
    expected = fixture.get("database_sha256")
    if expected and sha256_file(database) != expected:
        raise ValueError("database differs from the frozen evaluation snapshot")
    with closing(sqlite3.connect(Path(database).resolve().as_uri() + "?mode=ro", uri=True)) as db:
        for question in questions:
            if question["split"] not in {"development", "holdout"}:
                raise ValueError("unknown question split")
            if not isinstance(question["query"], str) or not question["query"].strip():
                raise ValueError("question query is required")
            if bool(question.get("no_answer")) == bool(question.get("relevance")):
                raise ValueError("questions must have positive labels OR be explicit no-answer cases")
            for ident, expected_hash in question.get("gold_text_sha256", {}).items():
                row = db.execute("SELECT raw FROM notes WHERE id=?", (int(ident),)).fetchone()
                if not row or hashlib.sha256(row[0].encode("utf-8")).hexdigest() != expected_hash:
                    raise ValueError(f"gold memory {ident} differs from its reviewed text")
    return questions


def _runtime(code_root):
    root = Path(code_root).resolve()
    sys.path[:0] = [str(root), str(root / "src")]
    from memory_training.knowledge_store import KnowledgeStore
    from early_winter.workbench.knowledge_chat import (
        build_knowledge_context, validate_source_snapshot, _eligible_at,
    )
    from memory_training.memory_agent import timestamp

    class ReadOnlyKnowledgeStore(KnowledgeStore):
        def __init__(self, path):
            self.path = Path(path).resolve()

        def _open(self):
            db = sqlite3.connect(self.path.as_uri() + "?mode=ro", uri=True)
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA query_only=ON")
            return db

    return ReadOnlyKnowledgeStore, build_knowledge_context, validate_source_snapshot, _eligible_at, timestamp


def compare_reports(before, after):
    for key in ("fixture_sha256", "database_sha256", "k", "max_chars"):
        if before.get(key) != after.get(key):
            raise ValueError(f"unfair comparison: {key} differs")
    old = {row["id"]: row for row in before["results"]}
    new = {row["id"]: row for row in after["results"]}
    if old.keys() != new.keys():
        raise ValueError("reports contain different questions")
    changes = []
    for ident, row in new.items():
        prior = old[ident]
        if any(row[key] != prior[key] for key in ("query", "source_ids", "as_of", "split", "task")):
            raise ValueError("question settings changed between evaluation runs")
        delta = {key: row["metrics"][key] - prior["metrics"][key]
                 for key in ("hit_at_k", "annotated_recall_at_k", "mrr_at_k", "ndcg_at_k", "evidence_group_coverage")
                 if row["metrics"][key] is not None}
        negative_change = (int(row["metrics"]["no_answer_false_positive"]) -
                           int(prior["metrics"]["no_answer_false_positive"])) if row["no_answer"] else None
        changes.append({"id": ident, "split": row["split"], "task": row["task"], "delta": delta,
                        "no_answer_false_positive_delta": negative_change,
                        "before_ids": prior["retrieved_ids"], "after_ids": row["retrieved_ids"]})
    return {"before_mode": before["mode"], "after_mode": after["mode"],
            "before_summary": before["summary"], "after_summary": after["summary"],
            "per_question": changes,
            "regression_ids": [row["id"] for row in changes if any(v < -1e-12 for v in row["delta"].values())
                               or row["no_answer_false_positive_delta"] == 1],
            "improvement_ids": [row["id"] for row in changes if any(v > 1e-12 for v in row["delta"].values())
                                or row["no_answer_false_positive_delta"] == -1]}


def evaluate(args):
    fixture_path, database = Path(args.fixture).resolve(), Path(args.database).resolve()
    fixture = json.loads(fixture_path.read_text(encoding="utf-8"))
    questions = validate_fixture(fixture, database)
    split = "development" if args.split == "dev" else args.split
    if split != "all":
        questions = [row for row in questions if row["split"] == split]
    before_hash = sha256_file(database)
    Store, retrieve, valid_snapshot, eligible_at, timestamp = _runtime(args.code_root)
    store = Store(database)
    accepts_mode = "retrieval_mode" in inspect.signature(retrieve).parameters
    if args.mode != "bm25" and not accepts_mode:
        raise ValueError("this code snapshot has no hybrid retrieval implementation")

    def run(question):
        kwargs = {"max_chars": args.max_chars, "max_memories": args.k,
                  "as_of": question.get("as_of"), "include_relations": True}
        if accepts_mode:
            kwargs["retrieval_mode"] = args.mode
        return retrieve(store, question["source_ids"], question["query"], **kwargs)

    # Warm only a development question. The warm-up is reported separately and
    # does not determine labels, settings, or selection of holdout questions.
    warmup = next((q for q in questions if q["split"] == "development"), None)
    warmup_seconds = None
    if warmup and not args.no_warmup:
        started = time.perf_counter()
        run(warmup)
        warmup_seconds = time.perf_counter() - started
    results = []
    for question in questions:
        started = time.perf_counter()
        context = run(question)
        elapsed = time.perf_counter() - started
        memories = context["memories"]
        delivered = [row["memory_id"] for row in memories]
        scope_errors = [row["memory_id"] for row in memories if not set(row["source_ids"]).issubset(question["source_ids"])]
        time_errors = []
        if question.get("as_of"):
            cutoff = timestamp(question["as_of"])
            with closing(store._open()) as db:
                time_errors = [ident for ident in delivered if not eligible_at(db, store._memory(db, ident), cutoff)]
        diagnostics = context.get("retrieval_diagnostics", {})
        fallback = diagnostics.get("fallback_reason") or diagnostics.get("fallback")
        if args.mode == "hybrid" and context.get("coverage", {}).get("available_count", 0):
            if diagnostics.get("effective_mode") != "hybrid":
                raise RuntimeError("hybrid evaluation cannot score a BM25 fallback: " + str(fallback or diagnostics))
        metrics = score_ranking(delivered, question["relevance"], k=args.k,
                                groups=question.get("evidence_groups", []), no_answer=question.get("no_answer", False))
        results.append({"id": question["id"], "task": question["task"], "split": question["split"],
                        "query": question["query"], "source_ids": question["source_ids"],
                        "as_of": question.get("as_of"), "no_answer": question.get("no_answer", False),
                        "retrieved_ids": delivered, "metrics": metrics, "elapsed_seconds": elapsed,
                        "retrieved_matches": safe_retrieved_matches(
                            memories, effective_mode=diagnostics.get("effective_mode", args.mode)),
                        "scope_violations": scope_errors, "time_violations": time_errors,
                        "snapshot_valid": valid_snapshot(store, context["snapshot"]),
                        "fallback": fallback, "diagnostics": diagnostics,
                        "candidate_count": context.get("coverage", {}).get("available_count"),
                        "context_chars": len(json.dumps(context, ensure_ascii=False, separators=(",", ":")))} )
        print(f"{question['id']}: {args.mode}, ids={delivered}, {elapsed:.3f}s", flush=True)
    after_hash = sha256_file(database)
    if before_hash != after_hash:
        raise RuntimeError("evaluation mutated the source snapshot")
    code_root = Path(args.code_root).resolve()
    runtime_sources = {str(path.relative_to(code_root)): sha256_file(path)
                       for path in (code_root / "src/early_winter/workbench").glob("knowledge_*.py")}
    report = {"version": 1, "created_at": datetime.now(timezone.utc).isoformat(), "mode": args.mode,
              "code_root": str(Path(args.code_root).resolve()), "fixture_sha256": sha256_file(fixture_path),
              "runtime_source_sha256": runtime_sources,
              "database_sha256": before_hash, "database_unchanged": True, "k": args.k,
              "max_chars": args.max_chars, "warmup_seconds": warmup_seconds,
              "limitations": fixture.get("limitations", []), "summary": summarize(results), "results": results}
    if args.compare_before:
        report["comparison"] = compare_reports(json.loads(Path(args.compare_before).read_text(encoding="utf-8")), report)
    destination = Path(args.output)
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(report["summary"], ensure_ascii=False, indent=2))
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--database", required=True, help="frozen SQLite snapshot; opened read-only")
    parser.add_argument("--fixture", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--mode", choices=("bm25", "hybrid"), default="bm25")
    parser.add_argument("--code-root", default=str(Path(__file__).resolve().parents[1]))
    parser.add_argument("--split", choices=("all", "dev", "development", "holdout"), default="all")
    parser.add_argument("--k", type=int, default=8)
    parser.add_argument("--max-chars", type=int, default=18000)
    parser.add_argument("--no-warmup", action="store_true")
    parser.add_argument("--compare-before")
    args = parser.parse_args()
    if not 1 <= args.k <= 50 or not 768 <= args.max_chars <= 100000:
        parser.error("retrieval limits out of supported range")
    evaluate(args)


if __name__ == "__main__":
    main()
