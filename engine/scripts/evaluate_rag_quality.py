"""Private retrieval packets and blind, evidence-based RAG answer evaluation.

No model API or credential handling is implemented here. Retrieval must run
under an explicitly assigned local Qdrant lease. The original v1 evaluator is
imported for its unchanged metrics/read-only store, not modified.
"""
from __future__ import annotations

import argparse
from contextlib import closing
import hashlib
import importlib.util
import inspect
import json
import math
from pathlib import Path
import random
import statistics
import sys
import time

SPEC = importlib.util.spec_from_file_location("rag_v1_evaluation_helpers", Path(__file__).with_name("evaluate_hybrid_retrieval.py"))
legacy = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(legacy)


def load(path):
    return json.loads(Path(path).read_text(encoding="utf-8-sig"))


def canonical_hash(value):
    return hashlib.sha256(json.dumps(value, ensure_ascii=False, sort_keys=True,
                                    separators=(",", ":"), allow_nan=False).encode()).hexdigest()


def save_new(path, value):
    path = Path(path)
    if path.exists():
        raise ValueError("refusing to overwrite evaluation artifact: " + str(path))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")
    return legacy.sha256_file(path)


def requested_profile(task):
    if task not in {"reading", "method", "cross_news"}:
        raise ValueError("unknown evaluation task")
    return "reading" if task == "reading" else "research"


def load_questions(args):
    fixture = load(args.fixture)
    questions = legacy.validate_fixture(fixture, args.database)
    questions = [{**row, "dataset": "new18"} for row in questions
                 if args.split == "all" or row["split"] == args.split]
    hashes = {"new": legacy.sha256_file(args.fixture)}
    if args.regression_fixture:
        original = load(args.regression_fixture)
        old_rows = legacy.validate_fixture(original, args.database)
        questions = [{**row, "split": "regression", "dataset": "old30", "paired_answer_eval": False,
                      "format_smoke": False} for row in old_rows] + questions
        hashes["regression"] = legacy.sha256_file(args.regression_fixture)
    if len({row["id"] for row in questions}) != len(questions):
        raise ValueError("question IDs collide")
    if not questions:
        raise ValueError("no selected questions")
    return questions, hashes, fixture.get("limitations", [])


def retrieve(args):
    if not args.qdrant_lease:
        raise ValueError("an explicit --qdrant-lease acknowledgement is required")
    out = Path(args.output_dir).resolve()
    if (out / "retrieval_report.json").exists() or (out / "packets").exists():
        raise ValueError("this output directory already contains a run; do not repeat heldout scoring")
    database = Path(args.database).resolve()
    questions, fixture_hashes, limitations = load_questions(args)
    database_hash = legacy.sha256_file(database)
    settings_path = Path(args.settings).resolve()
    settings_hash = legacy.sha256_file(settings_path)
    settings = load(settings_path)
    code_root = Path(args.code_root).resolve()
    runtime_paths = [*(code_root / "src/early_winter/workbench").glob("knowledge_*.py"),
                     *(code_root / "memory_training").glob("knowledge_*.py"),
                     code_root / "memory_training/memory_agent.py"]
    source_hashes = {str(path.relative_to(code_root)): legacy.sha256_file(path) for path in runtime_paths}
    evaluator_hash = legacy.sha256_file(__file__)
    Store, build_context, valid_snapshot, eligible_at, timestamp = legacy._runtime(args.code_root)
    from early_winter.workbench import knowledge_vectors as vectors
    # A source snapshot has no .local tree. Both isolated workers explicitly
    # use the same model/cache root and the same read-only DB namespace.
    vectors.RAG_ROOT = Path(args.cache_root).resolve()
    validated = vectors._validated(settings)
    vectors.load_settings = lambda cache_root=None: dict(validated)
    namespace_alias = None
    if args.index_namespace:
        namespace = str(Path(args.index_namespace).resolve())
        if not args.namespace_proof:
            raise ValueError("cache namespace alias requires an independently saved table-content proof")
        proof = load(args.namespace_proof)
        if (not proof.get("all_table_content_identical") or proof.get("snapshot_db_sha256") != database_hash
                or proof.get("namespace_path") != namespace
                or proof.get("namespace_db_sha256") != legacy.sha256_file(namespace)):
            raise ValueError("namespace alias proof does not match this frozen snapshot/cache identity")
        chat_module = sys.modules[build_context.__module__]
        original_rank = chat_module.rank_documents

        def cache_rank(*rank_args, **rank_kwargs):
            # Only cache identity changes. All prose, eligibility and versions
            # still come from the immutable read-only snapshot; exact point-ID
            # filtering and per-content/version IDs remain in the ranker.
            rank_kwargs["namespace"] = namespace
            return original_rank(*rank_args, **rank_kwargs)

        chat_module.rank_documents = cache_rank
        namespace_alias = {"namespace": namespace, "proof_sha256": legacy.sha256_file(args.namespace_proof),
                           "snapshot_still_read_only": True, "exact_content_version_point_filter_retained": True}
    store = Store(database)
    parameters = inspect.signature(build_context).parameters
    if "retrieval_mode" not in parameters:
        raise ValueError("quality-v2 baseline must be the v1 hybrid implementation")

    def call(question):
        options = {"retrieval_mode": "hybrid", "max_chars": args.max_chars,
                   "max_memories": args.k, "include_relations": True, "as_of": question.get("as_of")}
        if "retrieval_profile" in parameters:
            options["retrieval_profile"] = requested_profile(question["task"])
        return build_context(store, question["source_ids"], question["query"], **options)

    # Warm an exposed regression/development question, never a heldout one.
    warm = next((row for row in questions if row["split"] != "holdout"), None)
    warm_seconds = None
    if warm and not args.no_warmup:
        started = time.perf_counter()
        call(warm)
        warm_seconds = time.perf_counter() - started
    results, packets, smoke_packets = [], [], []
    for question in questions:
        started = time.perf_counter()
        context = call(question)
        elapsed = time.perf_counter() - started
        diagnostics = context.get("retrieval_diagnostics", {})
        candidates = context.get("coverage", {}).get("available_count", 0)
        empty_scope = candidates == 0 and diagnostics.get("fallback_reason") == "no_candidates"
        if diagnostics.get("effective_mode") != "hybrid" and not empty_scope:
            raise RuntimeError("cannot score a silent hybrid fallback for " + question["id"] + ": " +
                               str(diagnostics.get("fallback_reason", "unknown")))
        if diagnostics.get("effective_mode") == "hybrid":
            if diagnostics.get("model_fingerprint") != validated["model_fingerprint"]:
                raise RuntimeError("embedding artifact differs from frozen settings")
        memories = context.get("memories", [])
        delivered = [item["memory_id"] for item in memories]
        scope_errors = [item["memory_id"] for item in memories
                        if not set(item["source_ids"]).issubset(question["source_ids"])]
        time_errors = []
        if question.get("as_of"):
            with closing(store._open()) as db:
                cutoff = timestamp(question["as_of"])
                time_errors = [ident for ident in delivered if not eligible_at(db, store._memory(db, ident), cutoff)]
        packet = {"question_id": question["id"], "task": question["task"], "split": question["split"],
                  "query": question["query"], "context": context,
                  "database_path": str(database), "include_images": True,
                  "image_limits": {"max_images": 8, "max_total_bytes": 20 * 1024 * 1024}}
        packet_path = out / "packets" / (question["id"] + ".json")
        packet_hash = save_new(packet_path, packet)
        pointer = {"question_id": question["id"], "task": question["task"], "split": question["split"],
                   "path": str(packet_path), "sha256": packet_hash}
        if question.get("paired_answer_eval"):
            packets.append(pointer)
        if question.get("format_smoke"):
            smoke_packets.append(pointer)
        results.append({"id": question["id"], "task": question["task"], "split": question["split"],
            "dataset": question["dataset"], "query": question["query"], "source_ids": question["source_ids"],
            "as_of": question.get("as_of"), "no_answer": question.get("no_answer", False),
            "retrieval_profile_requested": requested_profile(question["task"]),
            "retrieval_profile_supported": "retrieval_profile" in parameters,
            "retrieved_ids": delivered, "retrieved_matches": legacy.safe_retrieved_matches(
                memories, effective_mode=diagnostics.get("effective_mode")),
            "metrics": legacy.score_ranking(delivered, question["relevance"], k=args.k,
                groups=question.get("evidence_groups", []), no_answer=question.get("no_answer", False)),
            "elapsed_seconds": elapsed, "scope_violations": scope_errors, "time_violations": time_errors,
            "snapshot_valid": valid_snapshot(store, context["snapshot"]),
            "fallback": diagnostics.get("fallback_reason"), "empty_scope_skip": empty_scope,
            "diagnostics": diagnostics, "candidate_count": candidates, "packet_sha256": packet_hash,
            "context_chars": len(json.dumps(context, ensure_ascii=False, separators=(",", ":")))})
        print(f"{question['id']}: hybrid {requested_profile(question['task'])}, count={len(delivered)}, {elapsed:.3f}s", flush=True)
    if legacy.sha256_file(database) != database_hash or legacy.sha256_file(settings_path) != settings_hash:
        raise RuntimeError("frozen data/settings changed during evaluation")
    if any(legacy.sha256_file(code_root / name) != digest for name, digest in source_hashes.items()):
        raise RuntimeError("runtime sources changed during evaluation")
    if legacy.sha256_file(__file__) != evaluator_hash:
        raise RuntimeError("quality evaluator changed during evaluation")
    report = {"version": 1, "variant": args.variant, "mode": "hybrid", "code_root": str(code_root),
              "cache_root": str(Path(args.cache_root).resolve()), "database_sha256": database_hash,
              "database_unchanged": True, "fixture_sha256": canonical_hash(fixture_hashes),
              "fixture_files_sha256": fixture_hashes, "settings_sha256": settings_hash,
              "settings": validated, "runtime_source_sha256": source_hashes,
              "index_namespace_alias": namespace_alias,
              "evaluator_sha256": evaluator_hash, "k": args.k, "max_chars": args.max_chars,
              "warmup_seconds": warm_seconds, "limitations": limitations,
              "summary": legacy.summarize(results), "results": results}
    if args.compare_before:
        report["comparison"] = legacy.compare_reports(load(args.compare_before), report)
    report_hash = save_new(out / "retrieval_report.json", report)
    manifest = {"version": 1, "variant": args.variant, "code_root": str(code_root),
                "database_sha256": database_hash, "fixture_files_sha256": fixture_hashes,
                "settings_sha256": settings_hash, "retrieval_report_sha256": report_hash,
                "index_namespace_alias": namespace_alias,
                "packets": packets, "packet_count": len(packets),
                "generation_note": "No answers generated here. One response per packet/arm, same model and output cap; no tools. Both arms load production images from this frozen DB, <=8 images/20MiB, and record actual_images IDs/hash/private paths. Do not expose heldout to the implementer."}
    save_new(out / "paired_packet_manifest.json", manifest)
    save_new(out / "smoke_packet_manifest.json", {**manifest, "packets": smoke_packets, "packet_count": len(smoke_packets)})
    print(json.dumps({"summary": report["summary"], "paired_packets": len(packets)}, ensure_ascii=True))


def blind_evidence(context):
    """Retain only what the answer could see, hiding algorithm/variant clues."""
    allowed = {"memory_id", "kind", "title", "locator", "source_ids", "hierarchy_role", "original",
               "understanding", "text", "excerpt", "truncated", "understanding_truncated"}
    memories = [{key: value for key, value in item.items() if key in allowed}
                for item in context.get("memories", [])]
    # Book-level summaries are visible evidence too. Remove only ranking data,
    # never synthesize text from the source DB or add unavailable source prose.
    books = []
    for item in context.get("books", []):
        books.append({key: value for key, value in item.items()
                      if key not in {"retrieval_match", "retrieval_diagnostics"}})
    return {"memories": memories, "books": books,
            "relations": [{key: value for key, value in edge.items() if key != "retrieval_match"}
                          for edge in context.get("relations", [])],
            "time_scope": context.get("time_scope"), "coverage": {
                key: value for key, value in context.get("coverage", {}).items()
                if key in {"available_count", "included_count", "truncated"}}}


def answer_text(answer):
    for key in ("answer_text", "answer", "content", "response"):
        value = answer.get(key)
        if isinstance(value, str):
            return value
        if isinstance(value, dict) and isinstance(value.get("content"), str):
            return value["content"]
    raise ValueError("answer artifact needs answer_text (or answer/content/response string)")


def packet_map(manifest):
    result = {}
    for row in manifest["packets"]:
        if legacy.sha256_file(row["path"]) != row["sha256"]:
            raise ValueError("packet changed after generation manifest")
        result[row["question_id"]] = (row, load(row["path"]))
    return result


def blind(args):
    left, right = load(args.before_manifest), load(args.after_manifest)
    for key in ("database_sha256", "fixture_files_sha256"):
        if left[key] != right[key]:
            raise ValueError("unfair paired generation inputs: " + key)
    before, after = packet_map(left), packet_map(right)
    if before.keys() != after.keys():
        raise ValueError("paired answer question sets differ")
    rubric = load(args.rubric)
    by_id = {row["id"]: row for row in rubric["questions"]}
    rng = random.Random(args.seed)
    mapping, packet_refs = {}, []
    out = Path(args.output_dir).resolve()
    if (out / "sealed_mapping.json").exists():
        raise ValueError("blind package already exists")
    for index, ident in enumerate(sorted(before), 1):
        order = ["before", "after"]
        rng.shuffle(order)
        answers = []
        case_id = f"case_{index:03d}"
        mapping[case_id] = {"question_id": ident, "A": order[0], "B": order[1]}
        for label, arm in zip(("A", "B"), order):
            pointer, packet = (before if arm == "before" else after)[ident]
            directory = args.before_answers if arm == "before" else args.after_answers
            response = load(Path(directory) / (ident + ".json"))
            if response.get("question_id", ident) != ident:
                raise ValueError("answer question_id mismatch")
            if response.get("packet_sha256") and response["packet_sha256"] != pointer["sha256"]:
                raise ValueError("answer was generated from a different packet")
            if packet.get("include_images") and "actual_images" not in response:
                raise ValueError("answer must declare actual_images, including an empty list if none were sent")
            actual_images = response.get("actual_images", [])
            if not isinstance(actual_images, list) or len(actual_images) > 8:
                raise ValueError("invalid actual image manifest")
            total_image_bytes = 0
            for actual_image in actual_images:
                path = actual_image.get("path") or actual_image.get("private_path")
                if not path or not actual_image.get("sha256") or legacy.sha256_file(path) != actual_image["sha256"]:
                    raise ValueError("actual delivered image missing or changed")
                total_image_bytes += Path(path).stat().st_size
            if total_image_bytes > 20 * 1024 * 1024:
                raise ValueError("actual image manifest exceeds production limit")
            answers.append({"label": label, "answer_text": answer_text(response),
                            "actual_delivered_evidence": blind_evidence(packet["context"]),
                            "actual_delivered_images": actual_images})
        question = before[ident][1]
        if any(question[key] != after[ident][1][key] for key in ("query", "task", "split")):
            raise ValueError("paired question changed")
        snapshot = question["context"].get("snapshot", {})
        visible = {"blind_case_id": case_id, "question_id": ident, "task": question["task"],
                   "split": question["split"], "query": question["query"],
                   "scope_constraints": {"as_of": snapshot.get("as_of"),
                                         "source_ids": [row["id"] for row in snapshot.get("sources", [])]},
                   "rubric": by_id[ident], "answers": answers}
        path = out / "reviewer" / (case_id + ".json")
        packet_refs.append({"blind_case_id": case_id, "question_id": ident, "path": str(path),
                            "sha256": save_new(path, visible)})
    save_new(out / "reviewer" / "policy.json", rubric["policy"])
    save_new(out / "reviewer" / "manifest.json", {"version": 1, "packets": packet_refs,
             "rubric_sha256": legacy.sha256_file(args.rubric),
             "instruction": "Do not open sealed_mapping.json or baseline/candidate artifacts. Assess claim-level support in actual delivered evidence; citation IDs alone confer no support."})
    save_new(out / "sealed_mapping.json", {"version": 1, "seed": args.seed,
             "before_variant": left["variant"], "after_variant": right["variant"], "cases": mapping,
             "before_manifest_sha256": legacy.sha256_file(args.before_manifest),
             "after_manifest_sha256": legacy.sha256_file(args.after_manifest)})
    print(json.dumps({"blind_cases": len(mapping), "reviewer_directory": str(out / "reviewer")}))


def review_score(answer, weights):
    dimensions = answer["dimension_scores"]
    if set(dimensions) != set(weights) or any(type(v) is not int or not 0 <= v <= 4 for v in dimensions.values()):
        raise ValueError("review dimensions must all be integers 0..4")
    total = sum(dimensions[key] / 4 * weight for key, weight in weights.items())
    critical = answer.get("critical_errors", [])
    return {"weighted_score": total, "dimensions": dimensions, "critical_error_count": len(critical),
            "strict_pass": not critical and all(value >= 3 for value in dimensions.values()),
            "abstention": answer["abstention"], "citation_count": len(answer.get("citation_checks", [])),
            "unsupported_citation_count": sum(row["support_label"] in {"does_not_support", "not_delivered", "fabricated_id"}
                                              for row in answer.get("citation_checks", []))}


def summarize_reviews(args):
    sealed = load(args.mapping)
    rubric = load(args.rubric)
    by_id = {row["id"]: row for row in rubric["questions"]}
    rows = []
    for case_id, mapping in sealed["cases"].items():
        review = load(Path(args.reviews) / (case_id + ".json"))
        if review["blind_case_id"] != case_id or review["question_id"] != mapping["question_id"]:
            raise ValueError("review identity mismatch")
        answers = {row["label"]: row for row in review["answers"]}
        if set(answers) != {"A", "B"}:
            raise ValueError("review must independently score A and B")
        expected_claims = {claim["id"] for claim in by_id[mapping["question_id"]]["necessary_claims"]}
        for answer in answers.values():
            judgements = answer.get("claim_judgements", [])
            if {item["claim_id"] for item in judgements} != expected_claims or len(judgements) != len(expected_claims):
                raise ValueError("every required claim needs one explicit blind judgement")
            if any(item["status"] not in rubric["policy"]["claim_labels"] for item in judgements):
                raise ValueError("unknown claim judgement")
            if not answer.get("rationale"):
                raise ValueError("review must explain its evidence-based judgement")
            for citation in answer.get("citation_checks", []):
                if citation["support_label"] not in rubric["policy"]["citation_support_labels"]:
                    raise ValueError("unknown citation support judgement")
        by_arm = {mapping[label]: review_score(value, rubric["policy"]["weights"]) for label, value in answers.items()}
        ident = mapping["question_id"]
        preference = review["preference"]
        if preference not in {"A", "B", "tie"}:
            raise ValueError("unknown blind preference")
        rows.append({"id": ident, "task": by_id[ident]["task"], "split": by_id[ident]["split"],
                     "answerability": by_id[ident]["answerability"], **by_arm,
                     "preference": mapping[preference] if preference != "tie" else "tie",
                     "score_delta": by_arm["after"]["weighted_score"] - by_arm["before"]["weighted_score"]})

    def aggregate(group):
        result = {"questions": len(group), "wins": sum(row["preference"] == "after" for row in group),
                  "ties": sum(row["preference"] == "tie" for row in group),
                  "losses": sum(row["preference"] == "before" for row in group)}
        for arm in ("before", "after"):
            result[arm] = {"mean_weighted_score": statistics.mean(row[arm]["weighted_score"] for row in group),
                           "strict_pass_count": sum(row[arm]["strict_pass"] for row in group),
                           "critical_error_count": sum(row[arm]["critical_error_count"] for row in group),
                           "unjustified_refusal_count": sum(bool(row[arm]["abstention"]["unjustified_refusal"]) for row in group),
                           "unsupported_citation_count": sum(row[arm]["unsupported_citation_count"] for row in group),
                           "dimension_means": {key: statistics.mean(row[arm]["dimensions"][key] for row in group)
                                               for key in rubric["policy"]["weights"]}}
        return result
    summary = {"version": 1, "rubric_sha256": legacy.sha256_file(args.rubric),
               "mapping_sha256": legacy.sha256_file(args.mapping), "all": aggregate(rows),
               "by_split": {key: aggregate([row for row in rows if row["split"] == key]) for key in sorted({r["split"] for r in rows})},
               "by_task": {key: aggregate([row for row in rows if row["task"] == key]) for key in sorted({r["task"] for r in rows})},
               "regression_ids": [row["id"] for row in rows if row["score_delta"] < 0 or row["after"]["critical_error_count"] > row["before"]["critical_error_count"]],
               "per_question": rows, "limitations": rubric["policy"]["comparison_plan"]["limitations"],
               "redaction": "No question, answer, source prose, review excerpts or variant mapping included."}
    save_new(args.output, summary)
    print(json.dumps(summary["all"], ensure_ascii=True))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    subs = parser.add_subparsers(dest="command", required=True)
    run = subs.add_parser("retrieve")
    for key in ("database", "fixture", "code-root", "cache-root", "settings", "output-dir", "variant"):
        run.add_argument("--" + key, required=True)
    run.add_argument("--regression-fixture")
    run.add_argument("--index-namespace")
    run.add_argument("--namespace-proof")
    run.add_argument("--split", choices=("development", "holdout", "all"), default="development")
    run.add_argument("--k", type=int, default=8)
    run.add_argument("--max-chars", type=int, default=18000)
    run.add_argument("--no-warmup", action="store_true")
    run.add_argument("--compare-before")
    run.add_argument("--qdrant-lease", action="store_true")
    pairing = subs.add_parser("blind")
    for key in ("before-manifest", "after-manifest", "before-answers", "after-answers", "rubric", "output-dir"):
        pairing.add_argument("--" + key, required=True)
    pairing.add_argument("--seed", type=int, required=True)
    scoring = subs.add_parser("summarize-reviews")
    for key in ("mapping", "rubric", "reviews", "output"):
        scoring.add_argument("--" + key, required=True)
    args = parser.parse_args()
    if args.command == "retrieve":
        if not 1 <= args.k <= 50 or not 768 <= args.max_chars <= 100000:
            parser.error("invalid retrieval budget")
        retrieve(args)
    elif args.command == "blind":
        blind(args)
    else:
        summarize_reviews(args)


if __name__ == "__main__":
    main()
