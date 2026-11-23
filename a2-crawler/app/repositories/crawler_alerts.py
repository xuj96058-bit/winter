"""Transactional notice cursor, bilingual evidence, and retry state."""
import json
from uuid import uuid4

from fastapi.encoders import jsonable_encoder
from sqlalchemy import text

from app.alert_sources import BLOOMBERG_PODCASTS, FEEDS
from app.core.database import create_read_engine
from app.disclosure_browser import BROKERS

RETAIN = 10000
FIELDS = """notice_id,source,language,release_key,title,url,published_at,page_date,
            precision,first_seen_at,previous_check_at,sample_kind,feed_sha256,body_status,document_id"""
EVIDENCE_KINDS = {
    **dict.fromkeys(('macrovoices', 'bcg_podcast', 'mckinsey_podcast', 'allin_episodes', 'a16z_show', *BLOOMBERG_PODCASTS),
                    'publisher_episode_notice'),
    **dict.fromkeys(BROKERS, 'issuer_disclosure_index'),
    'rhodium_cim': 'publisher_research_index',
    'haver_economy': 'publisher_research_index',
    'meta_collison_interview': 'publisher_interview_index',
    **dict.fromkeys(('zerohedge_rss', 'macro_roundup', 'sohu_data_elements'), 'publisher_article_index'),
}


def event_payload(row):
    result = dict(row)
    result['detail_path'] = (f"/api/v1/crawler/institutional-documents/{result['document_id']}"
                             if result['document_id'] else None)
    result['evidence_kind'] = EVIDENCE_KINDS.get(result['source'], 'official_feed_notice')
    return result


def emit(c, kind, notice_id):
    # Same transaction as the notice. The single row lock orders commits.
    head = c.execute(text("""UPDATE crawler_alert_clock SET position=position+1
                           WHERE singleton RETURNING position""")).scalar_one()
    row = c.execute(text(f'SELECT {FIELDS} FROM crawler_alerts WHERE notice_id=:id'),
                    {'id': notice_id}).mappings().one()
    payload = event_payload(row)
    payload['queued_at'] = c.execute(text('SELECT clock_timestamp()')).scalar_one()
    c.execute(text("""INSERT INTO crawler_alert_changes(position,notice_id,kind,event)
                      VALUES(:p,:id,:kind,CAST(:payload AS jsonb))"""),
              {'p': head, 'id': notice_id, 'kind': kind,
               'payload': json.dumps(jsonable_encoder(payload), ensure_ascii=False)})
    if head > RETAIN:
        c.execute(text('DELETE FROM crawler_alert_changes WHERE position=:cutoff'),
                  {'cutoff': head - RETAIN})


def source_state(c, key):
    return c.execute(text("""SELECT source,last_ok_at,failures,last_outcome,
        CASE WHEN next_at<>'infinity' THEN next_at END AS next_at,
        COALESCE(next_at='infinity',false) AS paused,clock_timestamp() AS now
        FROM crawler_alert_sources WHERE source=:key"""),
                     {'key': key}).mappings().one()


def keep(c, feed, items, observed_at, sha, *, elapsed_ms=None, started_at=None):
    state = source_state(c, feed.key)
    previous = state['last_ok_at']
    known = c.execute(text("""SELECT url,release_key FROM crawler_alerts WHERE source=:key
          AND (url=ANY(CAST(:urls AS text[])) OR release_key=ANY(CAST(:release_keys AS text[])))"""),
          {'key': feed.key, 'urls': [item['url'] for item in items],
           'release_keys': [item['release_key'] for item in items if item['release_key']]}).all()
    urls = {row.url for row in known}
    release_keys = {row.release_key for row in known if row.release_key}
    candidates = [item for item in items if item['url'] not in urls and item['release_key'] not in release_keys]
    gap = (observed_at - previous).total_seconds() if previous else None
    continuous = bool(gap is not None and known and state['failures'] == 0
                      and 0 < gap <= feed.interval * 3)
    baseline = previous is None
    # Reserve the shared clock before modifying notice rows. No network work in this transaction.
    if candidates and not baseline:
        c.execute(text('SELECT position FROM crawler_alert_clock WHERE singleton FOR UPDATE')).scalar_one()
    inserted = 0
    for item in reversed(candidates):
        # Reordered or delayed older items must not be reported as fresh releases.
        current = bool(feed.track_release_time and previous and (
            item['published_at'] >= previous if item['published_at'] else
            item['page_date'] and item['page_date'] >= previous.astimezone(feed.time_zone).date()
        ))
        sample = 'baseline' if baseline else ('live' if continuous and current else 'catchup')
        identifier = c.execute(text("""INSERT INTO crawler_alerts(
            notice_id,source,language,release_key,title,url,published_at,page_date,precision,first_seen_at,
            previous_check_at,sample_kind,feed_sha256,body_status)
            VALUES(:id,:source,:language,:release_key,:title,:url,:published_at,:page_date,:precision,:seen,
                   :previous,:sample,:sha,:body)
            ON CONFLICT DO NOTHING RETURNING notice_id"""),
           {**item, 'id': uuid4(), 'source': feed.key, 'language': feed.language, 'seen': observed_at,
            'previous': previous, 'sample': sample, 'sha': sha,
            'body': 'pending' if feed.body else 'link_only'}).scalar_one_or_none()
        if identifier is not None:
            inserted += 1
            if sample != 'baseline':
                emit(c, 'notice', identifier)
    outcome = 'baseline' if baseline else ('coverage_gap' if not known else
              ('new_records' if inserted else 'no_update'))
    # Pace round starts; waiting a full interval after each response added a worker tick.
    c.execute(text("""UPDATE crawler_alert_sources SET last_ok_at=:at,
              next_at=GREATEST(:at,:start+make_interval(secs=>:sec)),
              failures=0,last_outcome=:outcome WHERE source=:key"""),
              {'at': observed_at, 'start': started_at or observed_at, 'sec': feed.interval,
               'outcome': outcome, 'key': feed.key})
    record_check(c, feed.key, observed_at, outcome, elapsed_ms, gap)
    return {'source': feed.key, 'status': outcome, 'stored': inserted, 'window_items': len(items)}


def fail(c, feed, error, retry_seconds=None, *, pause=False, elapsed_ms=None):
    row = source_state(c, feed.key)
    delay = max(retry_seconds or 0, min(3600, feed.interval * 2 ** min(row['failures']+1, 6)))
    c.execute(text("""UPDATE crawler_alert_sources SET failures=failures+1,last_outcome=:outcome,
        next_at=CASE WHEN :pause THEN 'infinity'::timestamptz ELSE clock_timestamp()+make_interval(secs=>:delay) END
        WHERE source=:key"""), {'key': feed.key, 'delay': delay, 'outcome': error, 'pause': pause})
    record_check(c, feed.key, row['now'], 'paused' if pause else 'failed', elapsed_ms, None)


def record_check(c, key, at, outcome, elapsed_ms, gap):
    c.execute(text("""INSERT INTO crawler_alert_checks(source,checked_at,outcome,elapsed_ms,gap_seconds)
        VALUES(:source,:at,:outcome,:elapsed,:gap) ON CONFLICT DO NOTHING"""),
        {'source': key, 'at': at, 'outcome': outcome, 'elapsed': elapsed_ms, 'gap': gap})
    c.execute(text("""DELETE FROM crawler_alert_checks WHERE source=:source
        AND checked_at < clock_timestamp()-interval '7 days'"""), {'source': key})


def check_summary(c):
    rows = c.execute(text("""SELECT s.source,
      count(p.checked_at) AS checks,
      count(*) FILTER (WHERE p.outcome NOT IN ('failed','paused')) AS successful_checks,
      count(*) FILTER (WHERE p.outcome='coverage_gap') AS coverage_gaps,
      count(p.gap_seconds) AS interval_samples,
      count(*) FILTER (WHERE p.gap_seconds > 3 * cfg.seconds) AS interrupted_intervals,
      count(*) FILTER (WHERE p.gap_seconds > 0 AND p.gap_seconds <= 3 * cfg.seconds)
        AS regular_interval_samples,
      round(percentile_cont(.5) WITHIN GROUP (ORDER BY p.gap_seconds)::numeric, 2) AS check_interval_p50_seconds,
      round(percentile_cont(.95) WITHIN GROUP (ORDER BY p.gap_seconds)::numeric, 2) AS check_interval_p95_seconds,
      round((percentile_cont(.95) WITHIN GROUP (ORDER BY p.gap_seconds)
          FILTER (WHERE p.gap_seconds > 0 AND p.gap_seconds <= 3 * cfg.seconds))::numeric, 2)
          AS regular_interval_p95_seconds,
      round((max(p.gap_seconds))::numeric, 2) AS longest_check_interval_seconds,
      round(percentile_cont(.95) WITHIN GROUP (ORDER BY p.elapsed_ms)
          FILTER (WHERE p.outcome NOT IN ('failed','paused'))::numeric, 2) AS fetch_and_parse_p95_ms
      FROM crawler_alert_sources s
      JOIN LATERAL (SELECT (CAST(:intervals AS jsonb)->>s.source)::integer AS seconds) cfg ON true
      LEFT JOIN crawler_alert_checks p
        ON p.source=s.source AND p.checked_at>=clock_timestamp()-interval '24 hours'
      GROUP BY s.source ORDER BY s.source"""),
      {'intervals':json.dumps({key:feed.interval for key,feed in FEEDS.items()})}).mappings()
    return [dict(row, target_interval_seconds=FEEDS[row['source']].interval) for row in rows]


def pending(c, key):
    return [dict(r) for r in c.execute(text("""SELECT notice_id,url,first_seen_at,body_attempts
        FROM crawler_alerts WHERE source=:source AND body_status='pending'
        AND (body_retry_at IS NULL OR body_retry_at<=clock_timestamp())
        ORDER BY first_seen_at DESC,page_date DESC NULLS LAST,published_at DESC NULLS LAST,url LIMIT 2"""), {'source': key}).mappings()]


def finish_body(c, row, document_id=None, *, retry_seconds=None, permanent=False):
    c.execute(text('SELECT position FROM crawler_alert_clock WHERE singleton FOR UPDATE')).scalar_one()
    attempts = row['body_attempts'] + 1
    status = 'available' if document_id else ('source_only' if permanent or attempts >= 3 else 'pending')
    sample = c.execute(text("""UPDATE crawler_alerts SET body_status=:status,document_id=:doc,
        body_attempts=:attempt,body_retry_at=clock_timestamp()+make_interval(secs=>:delay)
        WHERE notice_id=:id AND body_status='pending' RETURNING sample_kind"""),
        {'id': row['notice_id'], 'status': status, 'doc': document_id,
         'attempt': attempts, 'delay': max(60 * attempts, retry_seconds or 0)}).scalar_one_or_none()
    if sample and sample != 'baseline' and status != 'pending':
        emit(c, 'body', row['notice_id'])
    return status


def read_rows(c, source=None, limit=20, before=None, notice_id=None, *, date_order=False, sources=None):
    order = ('page_date DESC NULLS LAST,published_at DESC NULLS LAST,first_seen_at DESC,notice_id DESC'
             if date_order else 'first_seen_at DESC,notice_id DESC')
    sql = f"""SELECT {FIELDS} FROM crawler_alerts WHERE
        (CAST(:source AS text) IS NULL OR source=:source)
        AND (CAST(:sources AS text[]) IS NULL OR source=ANY(CAST(:sources AS text[])))
        AND (CAST(:id AS uuid) IS NULL OR notice_id=:id)
        AND (CAST(:before AS uuid) IS NULL OR (first_seen_at,notice_id) <
             (SELECT first_seen_at,notice_id FROM crawler_alerts WHERE notice_id=:before))
        ORDER BY {order} LIMIT :limit"""
    return [event_payload(r) for r in c.execute(text(sql),
            {'source': source, 'sources': list(sources) if sources is not None else None,
             'id': notice_id, 'before': before, 'limit': limit}).mappings()]


def statuses(c):
    rows = c.execute(text("""SELECT s.source,s.last_ok_at,
       CASE WHEN s.next_at<>'infinity' THEN s.next_at END AS next_at,
       COALESCE(s.next_at='infinity',false) AS paused,s.failures,s.last_outcome,
       (SELECT count(*) FROM crawler_alerts a WHERE a.source=s.source) AS records
       FROM crawler_alert_sources s ORDER BY s.source""")).mappings()
    return [dict(r, target_interval_seconds=FEEDS[r['source']].interval or None) for r in rows]


def batch(settings, after=None):
    engine = create_read_engine(settings)
    try:
        with engine.connect().execution_options(isolation_level='REPEATABLE READ') as c:
            return select_batch(c, after)
    finally:
        engine.dispose()


def select_batch(c, after=None):
    state = c.execute(text('SELECT epoch,position FROM crawler_alert_clock WHERE singleton')).mappings().one()
    floor = max(0, state['position']-RETAIN)
    result = {'epoch': state['epoch'].hex, 'head': state['position'], 'floor': floor, 'items': []}
    if after and after[0] == result['epoch'] and floor <= after[1] <= result['head']:
        result['items'] = [{'position': r.position, 'kind': r.kind, **r.event} for r in c.execute(text(
            'SELECT position,kind,event FROM crawler_alert_changes WHERE position>:after ORDER BY position LIMIT 100'),
            {'after': after[1]})]
    return result


def pairs(c, limit):
    rows = c.execute(text("""SELECT COALESCE(e.release_key,z.release_key) AS release_key,
        e.notice_id AS english_id,z.notice_id AS chinese_id,e.url AS english_url,z.url AS chinese_url,
        e.first_seen_at AS english_first_seen,z.first_seen_at AS chinese_first_seen,
        e.previous_check_at AS english_previous_check,z.previous_check_at AS chinese_previous_check,
        e.sample_kind AS english_sample,z.sample_kind AS chinese_sample
        FROM (SELECT * FROM crawler_alerts WHERE source='hkma_en') e
        FULL JOIN (SELECT * FROM crawler_alerts WHERE source='hkma_zh') z
          ON z.release_key=e.release_key
        ORDER BY GREATEST(e.first_seen_at,z.first_seen_at) DESC,
                 GREATEST(e.page_date,z.page_date) DESC,COALESCE(e.release_key,z.release_key) DESC LIMIT :limit"""),
        {'limit': limit}).mappings()
    return [pair_metrics(dict(row)) for row in rows]


def pair_metrics(pair):
    en, zh = pair['english_first_seen'], pair['chinese_first_seen']
    en_prev, zh_prev = pair['english_previous_check'], pair['chinese_previous_check']
    valid = bool(en and zh and en_prev and zh_prev and
                 pair['english_sample'] == pair['chinese_sample'] == 'live')
    pair['status'] = 'unpaired' if not en or not zh else 'live_pair' if valid else 'historical_or_interrupted'
    pair['observed_chinese_minus_english_seconds'] = round((zh-en).total_seconds(), 3) if valid else None
    pair['check_window_overlap'] = bool(max(en_prev, zh_prev) <= min(en, zh)) if valid else None
    pair['visibility_window_min_seconds'] = round((zh_prev-en).total_seconds(), 3) if valid else None
    pair['visibility_window_max_seconds'] = round((zh-en_prev).total_seconds(), 3) if valid else None
    return pair
