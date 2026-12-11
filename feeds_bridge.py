"""Collect public feeds through the retained Earlywinter parsers."""
from concurrent.futures import ThreadPoolExecutor


def collect(journal, data_dir, source_ids=None, fetcher=None):
    import runtime
    runtime.configure(preserve_test_env=True)
    from analysis import analyze_article
    from early_winter_news.feeds import fetch_source, load_sources
    sources = {source.id:source for source in load_sources() if source.enabled}
    selected = ["rthk_finance", "fed_monetary", "ecb", "bbc_business"] if source_ids is None else source_ids
    if not isinstance(selected,list) or not 1 <= len(selected) <= 8 or any(not isinstance(i,str) or i not in sources for i in selected):
        raise ValueError("請選擇一至八個已登記的新聞來源。")
    outcome = {"processed":0, "added":0, "skipped":0, "failures":[]}
    query = fetcher or fetch_source
    with ThreadPoolExecutor(max_workers=4) as pool:
        jobs = {i:pool.submit(query, sources[i], timeout=10) for i in dict.fromkeys(selected)}
        for i, job in jobs.items():
            try:
                entries = job.result()
            except Exception:
                outcome["failures"].append(sources[i].name)
                continue
            for article in entries[:6]:
                body = article.content or article.summary
                if not body or not article.url or not article.published_at:
                    outcome["skipped"] += 1
                    continue
                try:
                    item = analyze_article(dict(title=article.title,body=body,publisher=article.source_name,
                        kind="primary" if article.source_kind == "official" else "report",url=article.url,
                        published_at=article.published_at,mode="extractive"), data_dir)
                    item["caveats"] = list(dict.fromkeys([*item.get("caveats", []), "此版本採用資料源提供的摘錄。"]))
                    event = journal.publish(item)
                    outcome["processed"] += 1
                    outcome["added"] += int(event.get("created", False))
                except ValueError:
                    outcome["skipped"] += 1
    return outcome
