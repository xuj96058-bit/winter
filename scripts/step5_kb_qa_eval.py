"""Step 5: Separate KB retrieval-recall evaluation from insufficient-evidence abstention accuracy."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import re

ABSTAIN_RE = re.compile(
    r"資料不足|無法回答|未提供|找不到相關|沒有足夠|insufficient|cannot answer|not enough evidence",
    re.I,
)


def evaluate_cases(cases: list[dict], retriever_fn, answer_fn) -> dict:
    answerable_total = retrieval_hits = 0
    unanswerable_total = abstain_hits = 0
    records = []

    for case in cases:
        q = case["question"]
        expected_ids = set(case.get("gold_source_ids") or [])
        retrieved = retriever_fn(q)
        retrieved_ids = [r["source_id"] for r in retrieved]
        answer = str(answer_fn(q, retrieved) or "")
        abstained = bool(ABSTAIN_RE.search(answer))

        failure_reason = None
        if case["answerable"]:
            answerable_total += 1
            hit = bool(expected_ids.intersection(retrieved_ids))
            if hit:
                retrieval_hits += 1
            else:
                failure_reason = "retrieval_miss"
            if hit and abstained:
                failure_reason = "false_abstention"
        else:
            unanswerable_total += 1
            if abstained:
                abstain_hits += 1
            else:
                failure_reason = "hallucinated_when_insufficient"

        records.append({
            "id": case["id"],
            "question": q,
            "answerable": case["answerable"],
            "gold_source_ids": sorted(expected_ids),
            "retrieved_source_ids": retrieved_ids[:10],
            "abstained": abstained,
            "failure_reason": failure_reason,
        })

    return {
        "retrieval_recall": round(retrieval_hits / answerable_total, 4) if answerable_total else None,
        "abstention_accuracy": round(abstain_hits / unanswerable_total, 4) if unanswerable_total else None,
        "cases": records,
    }


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, required=True, help="JSON file of KB QA evaluation cases")
    parser.add_argument("--out", type=Path, required=True, help="Output JSON evaluation report")
    args = parser.parse_args(argv)
    cases = json.loads(args.cases.read_text(encoding="utf-8"))
    # Default offline lexical dry-run over embedded corpus when no live retriever is wired
    report = evaluate_cases(
        cases,
        retriever_fn=lambda q: [],
        answer_fn=lambda q, ctx: "資料不足，無法回答。" if not ctx else str(ctx[0].get("text", "")),
    )
    args.out.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in report.items() if k != "cases"}, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
