"""Check the closed-book Winter research benchmark without importing Winter."""

from __future__ import annotations

from collections import Counter
from datetime import datetime, timezone
import hashlib
import json
import math
from pathlib import Path
import re
from urllib.parse import urlsplit


ROOT = Path(__file__).resolve().parent
EXPECTED = {
    "financial": 20, "news": 20, "macro": 15, "risk": 15, "strategy": 15, "abstain": 15
}
FINGERPRINTS = {
    "cases.json": "91ed5b7488f8a276e184c428944e78f1489d8479651a28d1e5774ed67337e6e9",
    "etf_cases.json": "c3713fc2d4ff1e5eed1996ad73d80d31aa71ad0029fc619cda88815f98603ec1",
    "sources.json": "a5d9220ad92179b27db93e5a926e70d7eefdf496927ddc883ddc926617429c57",
}
AUDITS = {"Winter-275日回測對帳.csv", "Winter-歷史回測稽核.json"}


def require(ok: object, detail: str) -> None:
    if not ok:
        raise ValueError(detail)


def instant(text: str) -> datetime:
    require(re.fullmatch(r"\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}Z", text), f"UTC format: {text}")
    return datetime.strptime(text, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=timezone.utc)


def validate(core: list[dict], etf: list[dict], evidence: list[dict]) -> dict:
    """Validate semantics of each record before checking the frozen fingerprints."""
    require(Counter(c["category"] for c in core) == EXPECTED, "core category counts")
    require(Counter(c["category"] for c in etf) == {"risk": 5}, "ETF category counts")
    docs = {}
    for source in evidence:
        key = source["id"]
        require(key not in docs and re.fullmatch(r"D[A-F0-9]{6}", key), f"{key} source ID")
        require(set(source) == {"id", "title", "url", "available_at", "text"}, f"{key} fields")
        require(source["title"].strip() and 0 < len(source["text"].strip()) <= 500, f"{key} text")
        url = urlsplit(source["url"])
        web = url.scheme == "https" and url.hostname and not url.username and not url.password
        local = not url.scheme and not url.netloc and url.path in AUDITS and url.fragment
        require(web or local, f"{key} provenance")
        docs[key] = instant(source["available_at"])

    used, ids, questions = set(), set(), set()
    for c in core + etf:
        key, scope, gold = c["id"], c["scope"], c["gold"]
        require(key not in ids and re.fullmatch(r"Q[A-F0-9]{6}", key), f"{key} case ID")
        ids.add(key)
        require(set(c) == {"id", "category", "question", "as_of", "scope", "gold",
                           "answer", "tolerance", "unit", "explanation"}, f"{key} fields")
        prompt = "".join(c["question"].split())
        require(prompt and prompt not in questions and c["explanation"].strip(), f"{key} question")
        questions.add(prompt)
        require(not re.search(r"[DQ][A-F0-9]{6}", prompt), f"{key} leaked document ID")
        require(isinstance(scope, list) and 2 <= len(set(scope)) == len(scope) <= 5, f"{key} scope")
        require(isinstance(gold, list) and len(gold) == len(set(gold)), f"{key} gold IDs")
        require(set(gold) < set(scope), f"{key} gold or distractor")
        cutoff = instant(c["as_of"])
        require(all(d in docs and docs[d] <= cutoff for d in scope), f"{key} unknown or future source")
        used.update(scope)
        ans, tol = c["answer"], c["tolerance"]
        require(type(tol) in (int, float) and math.isfinite(tol) and tol >= 0, f"{key} tolerance")
        require(c["unit"].strip(), f"{key} unit")
        if c["category"] == "abstain":
            require(ans is None and not gold and tol == 0, f"{key} abstention")
        else:
            require(gold and ans is not None, f"{key} missing reference")
            if isinstance(ans, str):
                require(ans.strip() and tol == 0, f"{key} canonical string")
            else:
                require(type(ans) in (int, float) and math.isfinite(ans), f"{key} number")
                if tol:
                    places = {0.001: "三", 0.01: "兩"}.get(tol)
                    require(places and f"保留{places}位小數" in prompt, f"{key} precision")
    require(used == set(docs), "unused documents")
    return {
        "core": len(core), "etf_supplement": len(etf), "sources": len(docs),
        "multi_source_core": sum(len(c["gold"]) > 1 for c in core),
        "numeric_core": sum(type(c["answer"]) in (int, float) for c in core),
        "text_core": sum(isinstance(c["answer"], str) for c in core),
        "abstain_core": sum(c["answer"] is None for c in core),
    }


def verify(root: Path = ROOT) -> dict:
    raw = {name: (root / name).read_bytes().replace(b"\r\n", b"\n") for name in FINGERPRINTS}
    stats = validate(*(json.loads(raw[name].decode("utf-8")) for name in FINGERPRINTS))
    for name, content in raw.items():
        require(hashlib.sha256(content).hexdigest() == FINGERPRINTS[name], f"{name} changed")
    return stats


if __name__ == "__main__":
    print(json.dumps(verify(), indent=2))
