"""Score actual Winter BM25 evidence selection with date masking and no preselected scope."""
import argparse
import json
from pathlib import Path
import sys


def measure(cases,docs):
    from early_winter.workbench.knowledge_retrieval import rank_documents, diverse_order
    from winter_agents.research_exam import utc
    checks=[]
    for c in cases:
        if c["answer"] is None:
            # Absence is defined only in the supplied case packet, not the entire archive.
            continue
        allowed={d['id']:(d['title'],d['text'],"") for d in docs.values()
                 if utc(d["available_at"]) <= utc(c["as_of"])}
        scores, _ = rank_documents(c["question"],allowed,retrieval_mode="bm25")
        hits=[{"id":k} for k in sorted(scores,key=lambda k:(-scores[k]["score"],k)) if scores[k]["score"]>0]
        ranking=[d["id"] for d in diverse_order(hits,scores,limit=10)][:10]
        required=set(c["gold"])
        checks.append(dict(id=c["id"],category=c["category"],pool=len(allowed),
                           ranked=ranking,gold=sorted(required),
                           **{f"all_at_{n}": required.issubset(ranking[:n]) for n in (1,3,5,10)}))
    def summary(group):
        return dict(total=len(group), **{f"all_at_{n}":sum(q[f"all_at_{n}"] for q in group)
                                      for n in (1,3,5,10)})
    return dict(method="BM25, as-of, diversity reranking, all required snippets",
                corpus_size=len(docs),overall=summary(checks),
                groups={k:summary([q for q in checks if q['category']==k])
                        for k in sorted({q["category"] for q in checks})},queries=checks)


if __name__=="__main__":
    sys.path.insert(0,str(Path(__file__).resolve().parents[1]))
    import runtime
    runtime.configure(preserve_test_env=True)
    from winter_agents.research_exam import load_pack,digest
    parser=argparse.ArgumentParser()
    parser.add_argument("--output", type=Path,required=True)
    opts=parser.parse_args()
    cases,docs=load_pack()
    result=measure(cases,docs)
    result["pack_sha256"]=digest([cases,docs])
    opts.output.write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding="utf-8")
    print(result["overall"],result["groups"])
