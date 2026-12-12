"""Score local KB retrieval and optional recorded answers on a frozen snapshot."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re
import sqlite3
import sys

ROOT = Path(__file__).resolve().parents[1]

ABSTAIN_RE = re.compile(
    r"資料不足|無法回答|未提供|找不到相關|沒有足夠|insufficient|cannot answer|not enough evidence",
    re.I,
)


def evaluate_cases(cases: list[dict], retriever_fn, answer_fn=None) -> dict:
    """Allow injected retrievers and answers for offline experiments."""
    def rows():
        for case in cases:
            q = case["question"]
            retrieved = list(retriever_fn(q))
            answer = answer_fn(q, retrieved) if answer_fn else case.get("answer")
            yield case, [r["source_id"] for r in retrieved], answer

    return _score(rows())


def _score(rows) -> dict:
    answerable_total = retrieval_hits = 0
    recall_sum = 0.0
    unanswerable_total = abstention_scored = abstain_hits = 0
    records = []

    for case, source_ids, answer in rows:
        expected_ids = set(case.get("gold_source_ids") or [])
        if type(case["answerable"]) is not bool or case["answerable"] != bool(expected_ids):
            raise ValueError("Only answerable cases must have gold_source_ids")
        retrieved_ids = list(dict.fromkeys(source_ids))
        if answer is not None and not isinstance(answer, str):
            raise ValueError("Recorded answer must be text or null")
        abstained = bool(ABSTAIN_RE.search(answer)) if answer and answer.strip() else None

        failure_reason = None
        if case["answerable"]:
            answerable_total += 1
            hits = len(expected_ids.intersection(retrieved_ids))
            recall_sum += hits / len(expected_ids)
            if hits:
                retrieval_hits += 1
            else:
                failure_reason = "retrieval_miss"
            if hits and abstained:
                failure_reason = "false_abstention"
        else:
            unanswerable_total += 1
            if abstained is not None:
                abstention_scored += 1
                if abstained:
                    abstain_hits += 1
                else:
                    failure_reason = "no_abstention_detected"

        records.append({
            "id": case["id"],
            "question": case["question"],
            "answerable": case["answerable"],
            "source_ids": case.get("source_ids"),
            "as_of": case.get("as_of"),
            "gold_source_ids": sorted(expected_ids),
            "retrieved_source_ids": retrieved_ids,
            "abstained": abstained,
            "failure_reason": failure_reason,
        })

    return {
        "answerable_total": answerable_total,
        "retrieval_recall": round(recall_sum / answerable_total, 4) if answerable_total else None,
        "retrieval_hit_rate": round(retrieval_hits / answerable_total, 4) if answerable_total else None,
        "unanswerable_total": unanswerable_total,
        "abstention_scored": abstention_scored,
        "abstention_unscored": unanswerable_total - abstention_scored,
        "abstention_accuracy": round(abstain_hits / abstention_scored, 4) if abstention_scored else None,
        "cases": records,
    }


def evaluate_snapshot(cases, database: Path, *, k=8) -> dict:
    # Share the read-only store with the production retrieval benchmark.
    if str(ROOT) not in sys.path:
        sys.path.insert(0, str(ROOT))
    from engine.scripts.evaluate_hybrid_retrieval import _runtime, sha256_file

    if not isinstance(cases, list) or not cases:
        raise ValueError("Expected a nonempty JSON array of cases")
    before = sha256_file(database)
    Store, retrieve, valid_snapshot, _, _ = _runtime(ROOT / "engine")
    store = Store(database)

    def rows():
        seen = set()
        for case in cases:
            if not isinstance(case, dict):
                raise ValueError("Each case must be an object")
            ident = case.get("id")
            if not isinstance(ident, str) or not ident.strip() or ident in seen:
                raise ValueError("Each case needs a unique nonempty string id")
            seen.add(ident)
            question = case.get("question")
            if not isinstance(question, str) or not question.strip():
                raise ValueError(f"{ident}: question is required")
            scope = case.get("source_ids")
            if not isinstance(scope, list) or not scope or not all(isinstance(s, str) for s in scope):
                raise ValueError(f"{ident}: supply source_ids independently of the gold labels")
            gold = case.get("gold_source_ids", [])
            if not isinstance(gold, list) or not all(isinstance(s, str) and s in scope for s in gold):
                raise ValueError(f"{ident}: gold_source_ids must be a list within source_ids")
            context = retrieve(store, scope, question, as_of=case.get("as_of"),
                               max_memories=k, retrieval_mode="bm25")
            if not valid_snapshot(store, context["snapshot"]):
                raise ValueError(f"{ident}: invalid source snapshot")
            sources = [s for m in context["memories"] for s in m["source_ids"]]
            yield case, sources, case.get("answer")

    report = _score(rows())
    if before != sha256_file(database):
        raise ValueError("Database changed during evaluation")
    report.update(database_sha256=before, retrieval_mode="bm25", k=k)
    return report


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True, help="Frozen knowledge SQLite snapshot (read only)")
    parser.add_argument("--cases", type=Path, required=True, help="JSON file of KB QA evaluation cases")
    parser.add_argument("--k", type=int, default=8, help="Maximum retrieved memories per case (1-50)")
    parser.add_argument("--out", type=Path, required=True, help="Output JSON evaluation report")
    args = parser.parse_args(argv)
    try:
        if args.out.exists() and any(args.out.samefile(path) for path in (args.db, args.cases)):
            parser.error("Output must not overwrite the database or cases")
        cases = json.loads(args.cases.read_text(encoding="utf-8-sig"))
        report = evaluate_snapshot(cases, args.db, k=args.k)
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    except (ValueError, KeyError, sqlite3.Error, OSError) as exc:
        parser.error(str(exc))
    print(json.dumps({k: v for k, v in report.items() if k != "cases"}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
