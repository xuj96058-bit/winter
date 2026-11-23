import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from datetime import datetime, timedelta, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient
from sqlalchemy import text

from app.alert_sources import FEEDS, META_INTERVIEW_TRANSCRIPT, parse
from app.core.config import Settings
from app.disclosure_browser import BROKERS, parse as parse_disclosures
from app.main import create_app
from app.repositories import crawler_alerts as repo
from examples.a2_alert_consumer import capture, save_cursor
import test_task_queue_db as fixtures


NOW = datetime(2026, 11, 19, 10, 0, tzinfo=timezone.utc)
HASH = '0' * 64


def item(key, slot, at=None):
    is_hkma = key.startswith('hkma')
    prefix = 'eng' if key == 'hkma_en' else 'chi'
    url = (f'https://www.hkma.gov.hk/{prefix}/news-and-media/press-releases/2026/11/20261119-{slot}/'
           if is_hkma else f'https://www.federalreserve.gov/newsevents/pressreleases/monetary20261119{slot}.htm')
    return dict(title='An official release', url=url, release_key= f'20261119-{slot}' if is_hkma else None,
                page_date=NOW.date(), precision='day' if is_hkma else 'second', published_at=at)


class FeedFormatTests(unittest.TestCase):
    def test_eia_rss_honors_declared_encoding_and_exact_article_query(self):
        raw = '''<?xml version="1.0" encoding="ISO-8859-1" ?>
        <rss><channel><title>Today in Energy</title>
          <item><title>Piñon fuel report</title>
            <link>https://www.eia.gov/todayinenergy/detail.php?id=68484</link></item>
          <item><title>Broken link</title>
            <link>https://www.eia.gov/todayinenergy/detail.php?id=</link></item>
          <item><title>Extra parameters</title>
            <link>https://www.eia.gov/todayinenergy/detail.php?id=68484&amp;extra=true</link></item>
        </channel></rss>'''.encode('iso-8859-1')
        news, = parse(FEEDS['eia_today'], raw)
        self.assertEqual(news['title'], 'Piñon fuel report')
        self.assertEqual(news['url'], 'https://www.eia.gov/todayinenergy/detail.php?id=68484')

    def test_bcg_accepts_only_the_registered_podcast_and_episode_links(self):
        raw = b'''<rss><channel><title>The So What from BCG</title>
          <item><title>Example episode</title>
            <link>https://the-so-what-from-bcg.captivate.fm/episode/example</link>
            <pubDate>Fri, 20 Nov 2026 10:00:00 GMT</pubDate></item>
          <item><title>Unrelated</title><link>https://example.org/episode/example</link></item>
        </channel></rss>'''
        episode, = parse(FEEDS['bcg_podcast'], raw)
        self.assertEqual(episode['title'], 'Example episode')
        self.assertEqual(episode['precision'], 'second')
        with self.assertRaisesRegex(ValueError, 'unexpected_rss_title'):
            parse(FEEDS['bcg_podcast'], raw.replace(b'The So What from BCG', b'Wrong channel'))

    def test_zerohedge_preserves_article_links_without_attributing_upstream_content(self):
        raw = b'''<rss><channel><title>ZeroHedge News</title>
          <item><title>Example article</title><link>https://www.zerohedge.com/markets/example</link>
            <description>Example article body</description></item>
          <item><title>Upstream</title><link>https://example.org/markets/example</link></item>
        </channel></rss>'''
        row, = parse(FEEDS['zerohedge_rss'], raw)
        self.assertEqual(row['url'], 'https://www.zerohedge.com/markets/example')
        self.assertNotIn('description', row)

    def test_macro_roundup_uses_short_headline_and_edition_day(self):
        raw = b'''<rss><channel><title>Edward Conard</title>
          <item><title>A long summary should stay at the source</title>
            <source url="https://other.example/article">Short headline</source>
            <link>https://www.edwardconard.com/macro-roundup/example/</link>
            <pubDate>Fri, 20 Nov 2026 00:00:00 +0000</pubDate></item>
        </channel></rss>'''
        row, = parse(FEEDS['macro_roundup'], raw)
        self.assertEqual(row['title'], 'Short headline')
        self.assertEqual(row['url'], 'https://www.edwardconard.com/macro-roundup/example/')
        self.assertEqual(row['page_date'].isoformat(), '2026-11-20')
        self.assertEqual(row['precision'], 'day')
        self.assertIsNone(row['published_at'])
        with self.assertRaisesRegex(ValueError, 'invalid_feed_title'):
            parse(FEEDS['macro_roundup'], raw.replace(b'Short headline', b''))

    def test_turkish_and_rhodium_indexes_extract_dated_publisher_records(self):
        kuveyt = '''<a class="uk-link-reset" href="/kurumsal/duyurular/fonlar/example/">
          <span class="uk-text-xsmall">03 Kasım 2026</span><h4>Example fund notice</h4></a>'''
        row, = parse(FEEDS['kuveyt_portfoy'], kuveyt.encode())
        self.assertEqual(row['page_date'].isoformat(), '2026-11-03')
        self.assertIsNone(row['published_at'])
        cim = b'''<a class="report-card" href="/reports/example"><h2 class="card-heading">An example</h2>
          <div class="featured-reports-label">Nov 19, 2026</div><div class="author">Rhodium Group | MIT CEEPR</div></a>'''
        row, = parse(FEEDS['rhodium_cim'], cim)
        self.assertEqual(row['page_date'], NOW.date())
        with self.assertRaisesRegex(ValueError, 'no_supported_feed_items'):
            parse(FEEDS['rhodium_cim'], cim.replace(b'Rhodium Group | ', b''))

    def test_disclosure_url_preserves_minute_when_the_publisher_supplies_it(self):
        import json
        broker = BROKERS['guosen_securities']
        date_string = '2026-11-19 17:20'
        link = '/new/disclosure/detail?plate=szse&orgId=9900004734&stockCode=002736&announcementId=1225679422'
        sample = {'code': '002736', 'organization': '9900004734', 'title': '国信证券公告',
                  'url': link + '&announcementTime=' + date_string, 'date': date_string}
        alternate = dict(sample, url=link + '&announcementTime=2026-11-19%2017%3A20')
        row, = parse_disclosures(broker, json.dumps([sample, alternate]).encode())
        self.assertEqual(row['release_key'], '1225679422')
        self.assertEqual(row['page_date'], NOW.date())
        self.assertIn('announcementTime=2026-11-19%2017%3A20', row['url'])
        self.assertIsNone(row['published_at'])
        with self.assertRaisesRegex(ValueError, 'disclosure_issuer_mismatch'):
            parse_disclosures(broker, json.dumps([dict(sample, code='000001')]).encode())
        with self.assertRaisesRegex(ValueError, 'no_reviewed_disclosures'):
            parse_disclosures(broker, json.dumps([dict(sample, url='https://wrong.example' + sample['url'])]).encode())

    def test_locale_number_and_time_precision(self):
        import json
        for key in ('hkma_en', 'hkma_zh'):
            value = item(key, 1)
            parsed = parse(FEEDS[key], json.dumps({'header': {'success': True}, 'result': {'records': [
                {'title': value['title'], 'link': value['url'], 'date': '2026-11-19'},
                {'title': 'lookalike', 'link': 'https://example.com' + value['url'], 'date': '2026-11-19'},
            ]}}).encode())
            self.assertEqual([(x['release_key'], x['published_at']) for x in parsed], [('20261119-1', None)])

    def test_feed_refuses_unregistered_xml_and_denies_unsafe_urls(self):
        with self.assertRaisesRegex(ValueError, 'unsafe_xml'):
            parse(FEEDS['fed_policy'], b'<!DOCTYPE rss [<!ENTITY inner "text">]><rss/>')
        for bad in ('https://www.federalreserve.gov@evil.example/newsevents/pressreleases/monetary20261119a.htm',
                    'https://www.federalreserve.gov/newsevents/pressreleases/monetary20261119a.htm?bad=1'):
            self.assertIsNone(FEEDS['fed_policy'].article(bad))

    def test_pxs_reads_only_public_activity_links_and_a_page_date(self):
        result = parse(FEEDS['pxs_research'], b'''<section class="home-changes">
          <a class="change-card" href="/research/physical-ai/power/"><b>Power delivery</b>
            <time datetime="2026-11-19T12:00:00Z">Nov 19</time></a>
          <a class="change-card" href="//example.com/companies/company/"><b>External</b>
            <time datetime="2026-11-19">Nov 19</time></a>
        </section>''')
        self.assertEqual(len(result), 1)
        self.assertEqual(result[0]['url'], 'https://pxsresearch.com/research/physical-ai/power/')
        self.assertEqual(result[0]['page_date'], NOW.date())
        self.assertIsNone(result[0]['published_at'])

    def test_allin_preserves_index_date_and_canonical_video_link(self):
        raw = b'''<title>All-In - Episodes</title>
        <div class="mt-2">[ 11/19/2026 ]</div>
        <div class="uppercase font-bold">
            <a href="https://youtube.com/v/abcdefghijk">Episode on the official index</a>
            <a href="https://example.org/v/abcdefghijk">External site</a>
        </div>'''
        row, = parse(FEEDS['allin_episodes'], raw)
        self.assertEqual(row['url'], 'https://www.youtube.com/watch?v=abcdefghijk')
        self.assertEqual(row['page_date'], NOW.date())
        self.assertIsNone(row['published_at'])

    def test_meta_interview_requires_the_original_page_and_transcript(self):
        feed = FEEDS['meta_collison_interview']
        raw = f'''<link rel="canonical" href="{feed.index}">
        <meta property="article:published_time" content="2019-11-25T18:16:40+00:00">
        <h1>A Conversation with Mark Zuckerberg, Patrick Collison and Tyler Cowen</h1>
        <a href="{META_INTERVIEW_TRANSCRIPT}">Transcript</a>'''.encode()
        row, = parse(feed, raw)
        self.assertEqual(row['url'], feed.index)
        self.assertEqual(row['page_date'].isoformat(), '2019-11-25')
        self.assertFalse(feed.scheduled)
        with self.assertRaisesRegex(ValueError, 'unexpected_meta_interview_page'):
            parse(feed, raw.replace(META_INTERVIEW_TRANSCRIPT.encode(), b'https://example.org/transcript'))

    def test_sohu_profile_requires_author_identity_and_canonical_article(self):
        item = {'authorId': 121394207, 'contentType': 2, 'id': 123, 'title': 'Example notice',
                'url': 'https://www.sohu.com/a/123_121394207?campaign=one',
                'postTime': int((NOW + timedelta(hours=7)).timestamp() * 1000)}
        payload = {'FeedSlideloadAuthor_test': {'param': {'data2': {'list': [
            dict(item, authorId=1), dict(item, id=456), item,
        ]}}}}
        raw = ('<title>数据要素社的个人主页</title><script>window.blockRenderData = '
               + json.dumps(payload) + '</script>')
        row, = parse(FEEDS['sohu_data_elements'], raw.encode('utf-8'))
        self.assertEqual(row['url'], 'https://www.sohu.com/a/123_121394207')
        self.assertEqual(row['page_date'], (NOW + timedelta(days=1)).date())
        self.assertEqual(row['published_at'], NOW + timedelta(hours=7))

    def test_bloomberg_surveillance_checks_playlist_and_publisher_episode_links(self):
        episode = {'PublishedUrl': 'https://omny.fm/shows/bloomberg-surveillance/example',
                   'PublishedUtc': '2026-11-19T10:00:00Z', 'Title': 'Example episode'}
        props = {'playlist': {'Id': '9739700c-72c3-4176-ae55-ae27003e2b96'},
                 'playlistPage': {'Clips': [episode, dict(episode, PublishedUtc='2026-11-19'),
                                            dict(episode, PublishedUrl='https://omny.fm/shows/odd-lots/example')]}}
        raw = ('<script id="__NEXT_DATA__" type="application/json">'
               + json.dumps({'props': {'pageProps': props}}) + '</script>').encode()
        row, = parse(FEEDS['bloomberg_surveillance'], raw)
        self.assertEqual(row['published_at'], NOW)
        self.assertEqual(row['url'], episode['PublishedUrl'])
        with self.assertRaisesRegex(ValueError, 'unexpected_bloomberg_playlist'):
            parse(FEEDS['bloomberg_surveillance'], raw.replace(b'9739700c', b'00000000'))


@unittest.skipUnless(os.environ.get('PQ_ALERT_DB_TESTS') == '1', 'Isolated-schema checks are opt-in')
class AlertDatabaseTests(unittest.TestCase):
    setUpClass = classmethod(fixtures.TaskDatabaseTests.setUpClass.__func__)
    drop_schema = classmethod(fixtures.TaskDatabaseTests.drop_schema.__func__)

    def setUp(self):
        with self.engine.begin() as c:
            c.execute(text("TRUNCATE crawler_alert_changes,crawler_alerts,crawler_alert_checks"))
            c.execute(text("UPDATE crawler_alert_clock SET position=0,epoch=gen_random_uuid()"))
            c.execute(text("UPDATE crawler_alert_sources SET next_at=NULL,failures=0,last_ok_at=NULL,last_outcome='not_checked'"))

    def save(self, key, items, at):
        with self.engine.begin() as c:
            return repo.keep(c, FEEDS[key], items, at, HASH)

    def batch(self, after=None):
        with self.engine.connect().execution_options(isolation_level='REPEATABLE READ') as c:
            return repo.select_batch(c, after)

    def test_pxs_catalog_ignores_repeated_links_and_editorial_dates_for_release_timing(self):
        at = datetime.now(timezone.utc)
        old = dict(item('fed_policy', 'a'), page_date=at.date(), url='https://pxsresearch.com/companies/first/')
        new = dict(old, url='https://pxsresearch.com/companies/second/')
        self.assertEqual(self.save('pxs_research', [old], at)['stored'], 1)
        self.assertEqual(self.save('pxs_research', [new, old], at+timedelta(hours=1))['stored'], 1)
        self.assertEqual(self.save('pxs_research', [new, old], at+timedelta(hours=2))['stored'], 0)
        with self.engine.begin() as conn:
            rows = {row['url']: row for row in repo.read_rows(conn, 'pxs_research', 10)}
        self.assertEqual(rows[new['url']]['sample_kind'], 'catchup')
        self.assertEqual(rows[new['url']]['body_status'], 'link_only')

    def test_broker_keeps_a_stable_notice_id_if_the_date_in_the_url_changes(self):
        at = datetime.now(timezone.utc)
        key = 'guosen_securities'
        baseline = dict(item('fed_policy', 'a'), release_key='1225679422',
                        url='https://www.cninfo.com.cn/new/disclosure/detail?announcementTime=2026-11-19')
        changed = dict(baseline, url=baseline['url'] + '%2017%3A20')
        self.assertEqual(self.save(key, [baseline], at)['stored'], 1)
        result = self.save(key, [changed], at+timedelta(hours=4))
        self.assertEqual((result['status'],result['stored']), ('no_update',0))
        with self.engine.begin() as conn:
            row, = repo.read_rows(conn, key, 10)
        self.assertEqual(row['evidence_kind'], 'issuer_disclosure_index')

    def test_checks_count_no_update_and_failures_without_inventing_publication_delay(self):
        now = datetime.now(timezone.utc)
        old = item('hkma_en',1)
        with self.engine.begin() as c:
            repo.keep(c,FEEDS['hkma_en'],[old],now-timedelta(seconds=120),HASH,elapsed_ms=50)
            repo.keep(c,FEEDS['hkma_en'],[old],now-timedelta(seconds=60),HASH,elapsed_ms=100,
                      started_at=now-timedelta(seconds=62))
            self.assertEqual(repo.source_state(c,'hkma_en')['next_at'],now-timedelta(seconds=2))
            repo.fail(c,FEEDS['hkma_en'],'http_status_503',elapsed_ms=5000)
            rows = {row['source']:row for row in repo.check_summary(c)}
        self.assertEqual((rows['hkma_en']['checks'],rows['hkma_en']['successful_checks']), (3,2))
        self.assertEqual(rows['hkma_en']['check_interval_p95_seconds'],60)
        self.assertEqual(rows['hkma_en']['fetch_and_parse_p95_ms'],97.5)
        self.assertIsNone(rows['hkma_zh']['check_interval_p95_seconds'])

    def test_large_gap_is_visible_but_not_counted_as_regular_cadence(self):
        now = datetime.now(timezone.utc)
        with self.engine.begin() as c:
            for offset,gap in ((1,61),(2,60),(3,9200)):
                repo.record_check(c,'hkma_zh',now-timedelta(minutes=offset),'no_update',50,gap)
            row=next(r for r in repo.check_summary(c) if r['source']=='hkma_zh')
        self.assertEqual((row['interval_samples'],row['regular_interval_samples'],row['interrupted_intervals']),(3,2,1))
        self.assertEqual(float(row['regular_interval_p95_seconds']),60.95)
        self.assertEqual(row['longest_check_interval_seconds'],9200)

    def test_baseline_then_browser_notice_body_and_downstream_resume(self):
        old = item('fed_policy','a',NOW-timedelta(days=1))
        new = item('fed_policy','b',NOW+timedelta(seconds=25))
        self.assertEqual(self.save('fed_policy',[old],NOW)['status'],'baseline')
        epoch = self.batch()['epoch']
        self.assertEqual(self.batch()['head'], 0)
        self.save('fed_policy',[new,old],NOW+timedelta(seconds=45))
        self.assertEqual(self.save('fed_policy',[new,old],NOW+timedelta(seconds=75))['status'],'no_update')
        self.assertEqual(self.batch()['head'],1)
        row = self.batch((epoch,0))['items'][0]
        self.assertEqual((row['kind'],row['body_status'],row['sample_kind']),('notice','pending','live'))

        def read(_request, query):
            with self.engine.begin() as conn:
                return query(conn)

        settings = Settings(environment='test', reminder_processing_enabled=False, knowledge_indexing_enabled=False)
        with (patch('app.api.crawler_alerts.repo.batch', lambda settings, after=None:self.batch(after)),
              patch('app.api.crawler_alerts.read', side_effect=read), TemporaryDirectory() as directory):
            state = Path(directory) / 'consumer.cursor'
            receipts = Path(directory) / 'receipts.jsonl'
            save_cursor(state, f'{epoch}:0')
            with TestClient(create_app(settings)) as client:
                history = client.get('/api/v1/crawler/alerts', params={'source': 'fed_policy'}).json()['items']
                self.assertEqual({r['sample_kind'] for r in history}, {'baseline', 'live'})
                self.assertEqual(capture(client, state, receipts, 0), 0)
                self.assertEqual(state.read_text().strip(), f'{epoch}:1')
            with self.engine.begin() as c:
                candidate = next(x for x in repo.pending(c,'fed_policy') if str(x['notice_id']) == row['notice_id'])
                repo.finish_body(c,candidate,permanent=True)
            with TestClient(create_app(settings)) as client:
                self.assertEqual(capture(client, state, receipts, 0), 0)
                self.assertEqual(capture(client, state, receipts, 0), 0)
                self.assertEqual(client.get('/api/v1/crawler/alerts/state').json()['cursor'],f'{epoch}:2')
                result=client.get('/api/v1/crawler/alerts/changes',params={'after':f'{epoch}:1'}).json()
                self.assertEqual([(x['kind'],x['body_status']) for x in result['items']],[('body','source_only')])
                self.assertEqual(client.get('/api/v1/crawler/alerts/changes',params={'after':result['next_cursor']}).json()['items'],[])
                self.assertEqual(client.get('/api/v1/crawler/alerts/changes',params={'after':f'{epoch}:100'}).status_code,409)
            events = [json.loads(line) for line in receipts.read_text(encoding='utf8').splitlines()]
            self.assertEqual([(event['kind'], event['position']) for event in events],
                             [('notice', f'{epoch}:1'), ('body', f'{epoch}:2')])
            self.assertEqual({event['notice_id'] for event in events}, {row['notice_id']})

    def test_interrupted_sources_do_not_create_false_latency(self):
        for key in ('hkma_en','hkma_zh'):
            self.save(key,[item(key,1)],NOW)
        self.save('hkma_en',[item('hkma_en',2),item('hkma_en',1)],NOW+timedelta(seconds=43))
        self.save('hkma_zh',[item('hkma_zh',2),item('hkma_zh',1)],NOW+timedelta(seconds=52))
        self.save('hkma_en',[item('hkma_en',3)],NOW+timedelta(seconds=120))
        self.save('hkma_zh',[item('hkma_zh',3)],NOW+timedelta(seconds=125))
        epoch = self.batch()['epoch']
        self.assertEqual([x['sample_kind'] for x in self.batch((epoch,0))['items']],
                         ['live','live','catchup','catchup'])
        with self.engine.connect() as c:
            rows = {x['release_key']:x for x in repo.pairs(c,10)}
        self.assertEqual(rows['20261119-2']['observed_chinese_minus_english_seconds'],9)
        self.assertTrue(rows['20261119-2']['check_window_overlap'])
        self.assertLess(rows['20261119-2']['visibility_window_min_seconds'],0)
        self.assertEqual(rows['20261119-3']['status'],'historical_or_interrupted')
        self.assertIsNone(rows['20261119-3']['observed_chinese_minus_english_seconds'])
        self.assertIsNone(rows['20261119-1']['observed_chinese_minus_english_seconds'])
