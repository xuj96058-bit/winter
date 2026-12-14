"""Re-run a public seven-source sample in a disposable database. Output contains no article text."""
from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from tempfile import TemporaryDirectory


TARGETS = {"finra_news", "finra_notices", "sec_jpm", "bls_cpi", "bls_employment",
           "costco_ir", "hkex_announcements"}


def inspect_sample():
    from early_winter import document_parser
    from early_winter_news.news_store import NewsStore
    from winter_agents import news_signal_channels as channels, vibe_news_versions as versions

    sources = [s for s in channels.catalog() if s.id in TARGETS]
    if {s.id for s in sources} != TARGETS or len(sources) != len(TARGETS):
        raise ValueError("Expected seven distinct source definitions")
    with TemporaryDirectory(prefix="winter-public-sample-") as temporary:
        path = Path(temporary) / "public.sqlite3"
        report = channels.refresh(path=path, sources=sources)
        report["ocr_runtime"] = document_parser.parser_revision()
        report["method"] = "One public sample. An excerpt or notice does not establish full-text coverage."
        with NewsStore(path) as store:
            reject = {"invalid": 0}
            store.connection.execute(versions._SCHEMA)
            records = list(versions.read(store.connection, reject))
            originals = store.connection.execute(
                f"SELECT source_id,url,observed_at,version_sha256,public_json FROM {versions.TABLE} "
                "ORDER BY source_id,url").fetchall()
            samples = {}
            for sid, url, stamp, digest, raw in originals:
                item = json.loads(raw)
                if versions._project(item) != item:
                    raise ValueError("Public source projection changed")
                samples.setdefault(sid, []).append(dict(
                    url=url, observed=stamp, published=item["published_at"], version_sha256=digest,
                    content_length=len(item["content"]), summary_length=len(item["summary"]),
                    attachment=item.get("supporting_url"), attachment_sha256=item.get("supporting_sha256")))
            report.update(immutable_versions=len(originals), valid_readback=len(records),
                          invalid_readback=reject["invalid"], version_samples=samples,
                          scope_counts=dict(store.connection.execute(
                              "SELECT json_extract(raw_metadata_json,'$.content_scope'),COUNT(*) "
                              "FROM article_sources GROUP BY 1")))
        complete = all(row["status"] == "ok" and row["eligible"] and row["usable_text"] == row["eligible"]
                       and not row.get("limited") and not row.get("gap") for row in report["sources"])
        intact = (len(originals) > 0 and len(originals) == len(records) == report["added"]
                  and not reject["invalid"])
        report["verification"] = "invalid" if not intact else "complete_sample" if complete else "gaps"
        return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True, help="Contact the public publishers")
    parser.parse_args()
    sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
    import runtime
    runtime.configure(preserve_test_env=True)
    report = inspect_sample()
    sys.stdout.buffer.write(json.dumps(report, ensure_ascii=False, indent=2).encode("utf-8") + b"\n")
    return {"complete_sample": 0, "gaps": 2, "invalid": 1}[report["verification"]]


if __name__ == "__main__":
    sys.exit(main())
