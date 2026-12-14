"""Regrade a saved experiment offline. Optional local inference only, never calls a paid endpoint."""
from __future__ import annotations

import argparse
import csv
from pathlib import Path
import json
import sys

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
import runtime
if __name__ == "__main__":
    runtime.configure()

from winter_agents import research_exam as exam
from winter_agents.research_exam_reports import collect, summarize


def extra_cases():
    from scripts.check_research_retrieval import measure
    cases, docs = exam.load_pack()
    ranking = {q["id"]:q["ranked"][:5] for q in measure(cases,docs)["queries"]}
    groups = {"retrieval_5": [dict(c,scope=ranking[c["id"]]) for c in cases if c["id"] in ranking],
              "etf":json.loads((exam.PACK/"etf_cases.json").read_text(encoding="utf-8"))}
    if len(groups["retrieval_5"]) != 85 or len(groups["etf"]) != 5:
        raise ValueError("Unexpected supplement")
    for cases in groups.values():
        for c in cases:
            if not c["scope"] or any(exam.utc(docs[d]["available_at"]) > exam.utc(c["as_of"]) for d in c["scope"]):
                raise ValueError("Unusable evidence")
    return groups, docs


def supplements(path, run=False):
    groups, docs = extra_cases()
    reports = {}
    for name, cases in groups.items():
        rows = []
        for c in cases:
            inputs = {"q1":exam.public_input(c,docs)}
            key = exam.packet_key(inputs,"qwen")
            file = path/"qwen"/(key + ".json")
            if not file.is_file() and run:
                answer, receipt = exam.local_answer(inputs)
                exam.store_result(path,"qwen",[c],inputs,answer,receipt)
            if not file.is_file():
                continue
            packet = json.loads(file.read_text(encoding="utf8"))
            entry = packet["entries"][c["id"]]
            if (packet["arm"] != "qwen" or len(packet["entries"]) != 1 or packet["key"] != key
                    or entry["input_sha256"] != exam.digest(inputs["q1"]) or entry["case_sha256"] != exam.digest(c)):
                raise ValueError("Supplement changed")
            pred = entry["prediction"]
            rows.append(dict(**c, prediction=pred, **exam.grade(c,pred),
                             all_evidence=set(c["gold"]).issubset(c["scope"]),packet=key,
                             seconds=packet["receipt"]["seconds"],usd=0,pipeline_usd=0))
        reports[name] = dict(metrics=summarize(rows,len(cases)), results=rows)
    return reports


def review_report(report, template=None, decisions=None):
    """Allocate opaque row IDs. Reviewers inspect answers with evidence before being told the arm."""
    rows = {}
    _,docs = exam.load_pack()
    for arm, entries in report["results"].items():
        for c in entries.values():
            key = exam.digest([report["pack_sha256"],arm,c["packet"],c["prediction"]])[:24]
            evidence = "\n".join(f'[{i}] {docs[s]["title"]} • {docs[s]["text"]}' for i,s in enumerate(c["scope"],1))
            rows[key] = (arm,c,evidence)
    if template is not None:
        with template.open("x",encoding="utf-8-sig",newline="") as f:
            writer = csv.writer(f)
            writer.writerow(("review_id","question","as_of","unit","evidence","prediction_json","decision"))
            for key,(_,c,evidence) in sorted(rows.items()):
                writer.writerow([key,c["question"],c["as_of"],c["unit"],evidence,exam.compact(c["prediction"]),""])
    if decisions is not None:
        seen = set()
        counts = {arm:dict(keep=0,edit=0,reject=0) for arm in report["metrics"]}
        with decisions.open(encoding="utf-8-sig",newline="") as f:
            for row in csv.DictReader(f):
                key = row["review_id"]
                vote = row["decision"].strip()
                if key not in rows or key in seen or vote not in ("","keep","edit","reject"):
                    raise ValueError("Foreign, duplicate or invalid review row")
                arm,c,evidence = rows[key]
                if (row["question"]!=c["question"] or row["as_of"]!=c["as_of"] or row["unit"]!=c["unit"]
                        or row["evidence"].replace("\r\n","\n")!=evidence or json.loads(row["prediction_json"])!=c["prediction"]):
                    raise ValueError("Reviewed material changed")
                seen.add(key)
                if vote:
                    counts[arm][vote] += 1
        for arm,votes in counts.items():
            m = report["metrics"][arm]
            m["human_review"] = dict(**votes,assessed=sum(votes.values()))
            if sum(votes.values()) == m["completed"] and m["completed"]:
                m["manual_corrections"] = votes["edit"] + votes["reject"]


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--directory", type=Path, default=runtime.storage_root()/"data"/"research_exam"/exam.POLICY)
    p.add_argument("--output", type=Path)
    p.add_argument("--run-qwen", action="store_true", help="Run missing local cases, one fresh context each")
    p.add_argument("--supplement", type=Path, help="Separate results folder for top-five retrieval and ETF cases")
    p.add_argument("--review-template", type=Path, help="Create a new blinded human-review CSV")
    p.add_argument("--reviewed", type=Path, help="Read the same CSV with keep, edit, reject or blank decisions")
    args = p.parse_args()
    if args.supplement and args.directory.resolve() == args.supplement.resolve():
        p.error("Keep the core and supplement responses separate")
    if args.run_qwen:
        for current,total in exam.local_run(args.directory):
            print(f"Qwen {current}/{total}",flush=True)
    result = collect(args.directory)
    review_report(result,args.review_template,args.reviewed)
    if args.supplement:
        result["supplement"] = supplements(args.supplement,args.run_qwen)
    if args.output:
        args.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    print(json.dumps(result["metrics"],indent=2))


if __name__ == "__main__":
    main()
