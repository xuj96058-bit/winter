"""Reconstruct metrics from independently stored case responses. Missing calls never become abstentions."""
from datetime import datetime, timezone
import json
from pathlib import Path
import statistics

from . import research_exam as exam
from . import research_exam_cloud as cloud


def summarize(rows, total):
    answered = [r for r in rows if r["answer"] is not None]
    abstain = [r for r in rows if r["answer"] is None]
    numeric = [r for r in rows if type(r["answer"]) in (float,int)]
    return dict(planned=total, completed=len(rows), unanswered=total-len(rows),
                correct=sum(r["correct"] for r in rows), strict=sum(r["strict"] for r in rows),
                valid=sum(r["valid"] for r in rows),
                answerable=len(answered), cited_exact=sum(r["citation_exact"] for r in answered),
                numeric=len(numeric), numeric_correct=sum(r["correct"] for r in numeric),
                missing_evidence=sum(bool(r["omitted"]) for r in answered),
                false_abstentions=sum(r["refused"] for r in answered),
                should_abstain=len(abstain), safe_abstentions=sum(r["strict"] for r in abstain),
                median_seconds=round(statistics.median(r["seconds"] for r in rows),3) if rows else None,
                incremental_usd=round(sum(r["usd"] for r in rows),6),
                pipeline_usd=round(sum(r["pipeline_usd"] for r in rows),6),
                manual_corrections=None)


def collect(directory, *, pack=exam.PACK, partial=False):
    cases, docs = exam.load_pack(pack,partial=partial)
    data = {}
    for arm in exam.ARMS:
        for path in sorted((directory / arm).glob("*.json")):
            packet = json.loads(path.read_text(encoding="utf8"))
            if packet["arm"]!=arm or packet["key"]!=path.stem:
                raise ValueError("Invalid response identity")
            by_id = {c["id"]: c for c in cases}
            inputs = {}
            receipt = packet["receipt"]
            n = len(packet["entries"])
            if n != 1:
                raise ValueError("Expected one question per context")
            for idx,(ident, entry) in enumerate(packet["entries"].items(),1):
                c = by_id[ident]
                ref = "q"+str(idx)
                if ident in data.get(arm,{}):
                    raise ValueError("Duplicate answer. Keep runs separate.")
                base = data.get("sol",{}).get(ident) if arm.startswith("team") else None
                source = cloud.prepare(c,docs,arm,base["prediction"] if base else None)["q1"]
                if entry["case_sha256"]!=exam.digest(c) or entry["input_sha256"]!=exam.digest(source):
                    raise ValueError("Question or evidence changed")
                inputs[ref] = source
                pred = entry["prediction"]
                elapsed = receipt["seconds"]/n + (base["seconds"] if base else 0)
                usd = receipt["usd"]/n
                data.setdefault(arm,{})[ident] = dict(**c, prediction=pred, **exam.grade(c,pred),
                    model=receipt["model"], usd=usd, pipeline_usd=usd+(base["usd"] if base else 0),
                    seconds=elapsed, packet=path.stem, completed_at=packet["completed_at"],
                    method_notes=list(source.get("method_notes",{})))
            if packet["key"]!=exam.packet_key(inputs, arm):
                raise ValueError("Evidence or instructions changed")
            if arm!="qwen" and receipt["request_sha256"]!=exam.digest(cloud.request(inputs,arm)):
                raise ValueError("Cloud payload changed")
    metrics, splits, paired = {}, {}, {}
    for arm in exam.ARMS:
        rows = list(data.get(arm,{}).values())
        metrics[arm] = summarize(rows,len(cases))
        splits[arm] = {k:summarize([r for r in rows if r["category"]==k],n) for k,n in exam.COUNTS.items()}
    for a,b in (("sol","qwen"),("team","sol"),("team","team_no_memory")):
        left,right = data.get(a,{}),data.get(b,{})
        ids = left.keys() & right.keys()
        wins = sum(left[i]["strict"] and not right[i]["strict"] for i in ids)
        losses = sum(right[i]["strict"] and not left[i]["strict"] for i in ids)
        paired[a+" vs "+b] = dict(matched=len(ids), wins=wins, losses=losses, ties=len(ids)-wins-losses)
    return dict(pack_sha256=exam.digest([cases,docs]), policy=exam.POLICY, metrics=metrics,
                by_category=splits, paired=paired, results=data,
                generated_at=datetime.now(timezone.utc).isoformat())
