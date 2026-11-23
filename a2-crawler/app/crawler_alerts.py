"""Bounded public-feed checks; discovery commits before optional body work."""
import argparse
from dataclasses import replace
from datetime import datetime, timezone
from functools import partial
import json
from pathlib import Path
from time import perf_counter
from xml.etree.ElementTree import ParseError

from sqlalchemy import text

from app.alert_sources import FEEDS, parse
from app.core.config import Settings
from app.disclosure_browser import BROKERS, render as render_disclosures
from app.monitor_speed import Lease
from app.repositories import crawler_alerts as repo, web_pilot
from app.web_extract import extract, ExtractionError
from app.web_http import FetchError, Reader
from app.web_pilot import CACHE

ALERT_CACHE = CACHE.parent / 'alert-cache'


def _alive(lease, checkpoint):
    checkpoint()
    if not lease.acquired or lease.c.closed or lease.c.invalidated:
        raise ValueError('lease_lost')
    # Never write under a silent reconnect after losing the advisory lock.
    with lease.c.begin():
        if lease.c.execute(text('SELECT pg_backend_pid()')).scalar_one() != lease.pid:
            raise ValueError('lease_lost')


def collect(settings, key, *, checkpoint=None, reader_factory=Reader, retry_dns=False):
    feed = FEEDS[key]
    checkpoint = checkpoint or (lambda: None)
    with Lease(settings, 'alert:' + key) as lease:
        if not lease.acquired:
            return {'source': key, 'status': 'busy'}
        check = partial(_alive, lease, checkpoint)
        check()
        with lease.c.begin():
            state = repo.source_state(lease.c, key)
            if state['paused']:
                return {'source': key, 'status': 'paused', 'reason': state['last_outcome']}
            dns_recovery = retry_dns and state['last_outcome'] in ('dns_unavailable', 'non_public_dns')
            if state['next_at'] and state['next_at'] > state['now'] and not dns_recovery:
                return {'source': key, 'status': 'not_due'}
        started = perf_counter()
        try:
            broker = BROKERS.get(key)
            # One browser at a time per issuer-list host, including the robots check.
            endpoint = replace(feed, key='disclosures-' + feed.host) if broker else feed
            with reader_factory(endpoint, cache_dir=ALERT_CACHE, checkpoint=check, max_requests=4,
                                max_seconds=25, request_timeout=9, content_types=feed.types,
                                max_bytes=feed.max_bytes) as reader:
                page = reader.fetch(feed.index)
                if broker:
                    page, items = render_disclosures(broker, ALERT_CACHE, proxy=reader.proxy)
                else:
                    items = parse(feed, page.body)
                check()
            with lease.c.begin():
                result = repo.keep(lease.c, feed, items, page.fetched_at, page.sha256,
                                   elapsed_ms=round((perf_counter()-started)*1000, 3),
                                   started_at=state['now'])
            return {**result, 'fetch_state': page.state}
        except (FetchError, ParseError, ValueError, KeyError, TypeError, AttributeError, OSError) as error:
            if str(error) in ('worker_stop_requested', 'lease_lost', 'source_busy'):
                return {'source': key, 'status': str(error)}
            code = str(error) if isinstance(error, FetchError) else 'feed_format_needs_review'
            pause = isinstance(error, FetchError) and (
                error.http_status in (401, 403) or
                error.http_status == 429 and error.retry_seconds is None or
                code in ('robots_disallowed', 'robots_html_response', 'invalid_robots_type',
                         'crawl_delay_requires_separate_schedule'))
            check()
            with lease.c.begin():
                repo.fail(lease.c, feed, code, getattr(error, 'retry_seconds', None), pause=pause,
                          elapsed_ms=round((perf_counter()-started)*1000, 3))
            return {'source': key, 'status': 'paused' if pause else 'failed', 'reason': code}


def collect_bodies(settings, key, *, checkpoint=None, reader_factory=Reader):
    feed = FEEDS[key]
    checkpoint = checkpoint or (lambda: None)
    if not feed.body:
        return {'source': key, 'status': 'link_only'}
    with Lease(settings, 'alert-body:' + key) as lease:
        if not lease.acquired:
            return {'source': key, 'status': 'busy'}
        check = partial(_alive, lease, checkpoint)
        check()
        with lease.c.begin():
            rows = repo.pending(lease.c, key)
        result = []
        if not rows:
            return {'source': key, 'status': 'no_pending_bodies', 'items': []}
        # A separate lane with a shared per-feed request lock; a slow body cannot delay
        # notice commit. It is skipped if the same source is checking its feed.
        try:
            with reader_factory(feed.body, cache_dir=ALERT_CACHE, checkpoint=check, max_requests=5,
                                max_seconds=30, request_timeout=9) as reader:
                for row in rows:
                    try:
                        page = reader.fetch(row['url'])
                        document = extract(page.body, url=page.url, source=feed.body)
                        check()
                        with lease.c.begin():
                            saved = web_pilot.save_document(lease.c, feed.body.key, document, row['first_seen_at'],
                                                           source=feed.body)
                            status = repo.finish_body(lease.c, row, saved['document_id'])
                        result.append({'notice_id': row['notice_id'], 'status': status,
                                       'document_id': saved['document_id']})
                    except (FetchError, ExtractionError) as error:
                        check()
                        http_status = getattr(error, 'http_status', None)
                        permanently_unavailable = (http_status in (401, 403, 404, 410) or
                                                   str(error) in ('robots_disallowed','robots_html_response'))
                        with lease.c.begin():
                            status = repo.finish_body(lease.c, row, retry_seconds=getattr(
                                error, 'retry_seconds', None) or (300 if http_status == 429 else 0),
                                permanent=permanently_unavailable)
                        result.append({'notice_id': row['notice_id'], 'status': status, 'reason': str(error)})
                        if http_status in (401, 403, 429):
                            break
        except FetchError as error:
            return {'source': key, 'status': str(error), 'items': result}
        return {'source': key, 'status': 'completed', 'items': result}


def main(argv=None):
    parser = argparse.ArgumentParser(description='A2 official notice pilot; run a finite check.')
    parser.add_argument('action', choices=('once', 'bodies', 'resume'))
    parser.add_argument('--source', action='append', choices=FEEDS, required=True)
    parser.add_argument('--retry-dns', action='store_true', help='Retry a previous DNS failure once after network recovery.')
    parser.add_argument('--out', type=Path)
    args = parser.parse_args(argv)
    if args.retry_dns and args.action != 'once':
        parser.error('--retry-dns requires once')
    settings = Settings()
    try:
        if args.action == 'resume':
            sources = list(dict.fromkeys(args.source))
            for key in sources:
                with Lease(settings, 'alert:' + key) as lease:
                    if not lease.acquired:
                        raise ValueError('source_busy')
                    with lease.c.begin():
                        lease.c.execute(text("UPDATE crawler_alert_sources SET next_at=NULL,last_outcome='reviewed_resume' "
                                             "WHERE source=:source AND next_at='infinity'"), {'source': key})
            rows = [{'source': key, 'status': 'resume_requested'} for key in sources]
        else:
            from concurrent.futures import ThreadPoolExecutor
            gather = partial(collect, retry_dns=args.retry_dns) if args.action == 'once' else collect_bodies
            with ThreadPoolExecutor(max_workers=len(set(args.source))) as pool:
                # English and Chinese checks start independently, so one cannot bias the other.
                rows = list(pool.map(partial(gather, settings), dict.fromkeys(args.source)))
        result = json.dumps({'mode': args.action, 'checked_at': datetime.now(timezone.utc),
                             'items': rows}, default=str, ensure_ascii=False, indent=2)
        if args.out:
            with args.out.open('x', encoding='utf-8') as stream:
                stream.write(result)
        print(result)
        return int(any(row['status'] in ('failed','paused','busy') for row in rows))
    except Exception:
        print('公告采集未完成，请检查数据库迁移、来源与运行配置。未输出凭证。')
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
