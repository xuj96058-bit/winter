import json
import os
import unittest
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

from fastapi.testclient import TestClient

from app.alert_sources import BLOOMBERG_PODCASTS, FEEDS
from app.core.config import Settings
from app import crawler_holdings, crawler_imf
from app.crawler_imf_workbook import latest_actual_year
from app.crawler_sec import BY_NUMBER, BY_TICKER, ISSUERS, SCHEDULED_ISSUERS, Endpoint, collect, parse, save
from app.main import create_app
from app.repositories import crawler_alerts
from app.repositories.web_pilot import save_document
from app.web_http import FetchError, Page
import hashlib
import test_agent_tools_db as fixtures


def payload(issuer, sequence, *, form='8-K', primary='report.htm'):
    rows = [f'{issuer.cik:010d}-26-{n:06d}' for n in sequence]
    recent = {
        'accessionNumber': rows,
        'filingDate': ['2026-11-18'] * len(rows),
        'acceptanceDateTime': ['2026-11-18T14:01:00Z'] * len(rows),
        'form': [form] * len(rows),
        'primaryDocument': [primary] * len(rows),
    }
    data = {'cik': issuer.cik, 'name':issuer.filer_name,
            'tickers': [issuer.ticker] if issuer.ticker else [], 'filings': {'recent': recent}}
    return Page(issuer.url, json.dumps(data).encode(), 'a'*64, datetime.now(timezone.utc), 'fetched')


class SecContractTests(unittest.TestCase):
    def test_holdings_checks_table_size_filer_and_report_amount(self):
        cover = b'''<edgarSubmission xmlns="http://www.sec.gov/edgar/thirteenffiler">
            <headerData><submissionType>13F-HR</submissionType><filerInfo>
              <filer><credentials><cik>1350694</cik></credentials></filer>
              <periodOfReport>09-30-2026</periodOfReport>
            </filerInfo></headerData>
            <formData><summaryPage><tableEntryTotal>1</tableEntryTotal>
              <tableValueTotal>1200</tableValueTotal>
            </summaryPage></formData></edgarSubmission>'''
        table = b'''<informationTable xmlns="http://www.sec.gov/edgar/document/thirteenf/informationtable">
            <infoTable><nameOfIssuer>Example Issuer</nameOfIssuer><titleOfClass>COM</titleOfClass>
              <cusip>001234567</cusip><value>1200</value>
              <shrsOrPrnAmt><sshPrnamt>7</sshPrnamt><sshPrnamtType>SH</sshPrnamtType></shrsOrPrnAmt>
            </infoTable></informationTable>'''
        result = crawler_holdings.parse(cover, table, 1350694, '13F-HR')
        self.assertEqual(result['period'], date(2026, 9, 30))
        self.assertEqual(result['rows'][0]['cusip'], '001234567')
        self.assertTrue(result['value_total_matches'])
        inconsistent = crawler_holdings.parse(cover, table.replace(b'1200', b'1201'), 1350694, '13F-HR')
        self.assertFalse(inconsistent['value_total_matches'])
        with self.assertRaisesRegex(ValueError, '13f_table_count_mismatch'):
            crawler_holdings.parse(cover.replace(b'>1<', b'>2<'), table, 1350694, '13F-HR')
        with self.assertRaisesRegex(ValueError, '13f_filer_or_form_mismatch'):
            crawler_holdings.parse(cover, table, 1649339, '13F-HR')

    def test_holdings_document_index_uses_only_xml_in_same_accession(self):
        archive = crawler_holdings.Archive(1350694, '0001350694-26-000004')
        foreign = 'https://elsewhere.example/cover.xml'
        index = f'''<table class="tableFile">
          <tr><td>1</td><td>Cover</td><td><a href="{foreign}">XML</a></td><td>13F-HR</td></tr>
          <tr><td>1</td><td>Cover</td><td><a href="{archive.folder}primary.xml">XML</a></td><td>13F-HR</td></tr>
          <tr><td>2</td><td>Table</td><td><a href="{archive.folder}table.xml">XML</a></td><td>INFORMATION TABLE</td></tr>
        </table>'''.encode()
        self.assertEqual(archive.documents(index), (archive.folder+'primary.xml', archive.folder+'table.xml'))
        with self.assertRaises(FetchError):
            archive.url(foreign)

    def test_weo_period_uses_the_start_year_for_fiscal_year_labels(self):
        self.assertEqual(latest_actual_year('FY2025/26'), 2025)
        self.assertEqual(latest_actual_year('2024'), 2024)
        self.assertEqual(latest_actual_year('0'), 0)
        with self.assertRaisesRegex(ValueError, 'invalid_weo_actual_period'):
            latest_actual_year('FY2025/27')

    def test_same_cik_and_wrong_related_filer_name_is_rejected(self):
        filer = BY_NUMBER[35]
        sample = payload(filer,[1],form='X-17A-5')
        wrong=json.loads(sample.body)
        wrong['name']='CITADEL ADVISORS LLC'
        with self.assertRaisesRegex(FetchError,'sec_issuer_mismatch'):
            parse(Page(sample.url,json.dumps(wrong).encode(),sample.sha256,sample.fetched_at,sample.state),filer)
        self.assertEqual(parse(payload(filer,[1],form='13F-HR'),filer),[])
        self.assertIn('-index.htm',parse(sample,filer)[0]['primary_url'])

    def test_large_recent_window_and_renamed_issuer_keep_identity_and_legacy_alias(self):
        issuer = BY_TICKER['BK']
        self.assertEqual(issuer.ticker, 'BNY')
        self.assertEqual(len(parse(payload(issuer, range(5001)), issuer)), 5001)

    def test_issuer_mismatch_and_external_url_are_rejected(self):
        with self.assertRaisesRegex(FetchError, 'sec_issuer_mismatch'):
            parse(payload(BY_TICKER['META'], [1]), BY_TICKER['IBM'])
        with self.assertRaisesRegex(FetchError, 'url_outside_sec_allowlist'):
            Endpoint().url('https://data.sec.gov/submissions/CIK0000000001.json')

    def test_form4_transformed_path_falls_back_to_accession_index(self):
        issuer = BY_TICKER['NVDA']
        row, = parse(payload(issuer, [1], form='4', primary='xslF345X05/doc.xml'), issuer)
        self.assertTrue(row['primary_url'].endswith(row['accession']+'-index.htm'))
        self.assertEqual(row['accepted_at'].utcoffset().total_seconds(), 0)

    def test_missing_contact_makes_no_network_or_database_calls(self):
        with patch('app.crawler_sec.execute') as db, patch('app.crawler_sec.Reader') as reader:
            report = collect(Settings(_env_file=None, sec_contact_email=''), ISSUERS, reader_factory=reader)
            self.assertEqual(report['status'], 'contact_required')
            reader.assert_not_called()
            db.assert_not_called()

    def test_throttle_stops_batch_and_persists_retry_window(self):
        issuer = BY_TICKER['IBM']
        settings = Settings(_env_file=None, sec_contact_email='team@example.invalid')
        with patch('app.crawler_sec.execute') as execute, patch('app.crawler_sec.Reader') as factory:
            execute.side_effect = [False, None, None]
            reader = factory.return_value.__enter__.return_value
            reader.fetch.side_effect = FetchError('access_denied_or_rate_limited', http_status=429, retry_seconds=1800)
            report = collect(settings, (issuer, BY_TICKER['META']), reader_factory=factory)
            self.assertEqual(report['items'][0]['http_status'], 429)
            reader.fetch.assert_called_once_with(issuer.url)
            self.assertEqual(execute.call_args_list[-2].args[-1], 1800)

    def test_dns_failure_stops_once_and_records_only_the_round(self):
        issuer = BY_TICKER['IBM']
        settings = Settings(_env_file=None, sec_contact_email='team@example.invalid')
        with patch('app.crawler_sec.execute', side_effect=[False,None]) as run, patch('app.crawler_sec.Reader') as factory:
            reader = factory.return_value.__enter__.return_value
            reader.fetch.side_effect = FetchError('dns_unavailable')
            report = collect(settings, (issuer, BY_TICKER['META']), reader_factory=factory, mode='scheduled')
            self.assertEqual((report['status'],report['reason']),('unavailable','dns_unavailable'))
            reader.fetch.assert_called_once_with(issuer.url)
            self.assertEqual(run.call_args.args[1].__name__,'store_round')


@unittest.skipUnless(os.environ.get('PQ_CRAWLER_DB_TESTS') == '1', 'Isolated crawler database tests are opt-in')
class SecDatabaseTests(unittest.TestCase):
    setUpClass = classmethod(fixtures.AgentToolDatabaseTests.setUpClass.__func__)
    drop_schema = classmethod(fixtures.AgentToolDatabaseTests.drop_schema.__func__)

    def test_holdings_backfill_only_selects_the_requested_issuer_and_eligible_form(self):
        issuer = BY_NUMBER[40]
        rows = parse(payload(issuer, [204, 203, 202, 201], form='13F-HR'), issuer)
        for row, day in zip(rows, (date(2026, 11, 16), date(2026, 8, 14),
                                   date(2026, 5, 15), date(2022, 11, 14)), strict=True):
            row['filed_on'] = day
        rows[2]['form'] = '13F-NT'
        with self.engine.connect() as conn:
            tx = conn.begin()
            try:
                save(conn, issuer, rows)
                select = crawler_holdings.eligible_filing
                self.assertEqual(select(conn, issuer.cik)['accession'], rows[0]['accession'])
                self.assertEqual(select(conn, issuer.cik, rows[1]['accession'])['accession'], rows[1]['accession'])
                self.assertIsNone(select(conn, issuer.cik, rows[2]['accession']))
                self.assertIsNone(select(conn, issuer.cik, rows[3]['accession']))
                self.assertIsNone(select(conn, BY_NUMBER[31].cik, rows[1]['accession']))
            finally:
                tx.rollback()

    def test_filing_year_and_inclusive_api_dates_filter_by_submission_date(self):
        issuer = BY_TICKER['NVDA']
        rows = parse(payload(issuer, [3, 2, 1], form='10-K'), issuer)
        for row, year in zip(rows, (2025, 2024, 2023)):
            row['filed_on'] = date(year, 2, 16)
        with self.engine.connect() as conn:
            tx = conn.begin()
            try:
                save(conn, issuer, rows)

                def execute(_settings, fn, *args, readonly=False):
                    self.assertTrue(readonly)
                    return fn(conn, *args)

                with patch('app.api.crawler.execute', side_effect=execute), TestClient(create_app(
                        Settings(_env_file=None, environment='test'))) as client:
                    result = client.get('/api/v1/crawler/filings', params={
                        'ticker': 'NVDA', 'filed_from': '2024-02-16', 'filed_to': '2024-02-16'}).json()
                    self.assertEqual([x['filed_on'] for x in result['items']], ['2024-02-16'])
                    r = client.get('/api/v1/crawler/filings?filed_from=2025-01-01&filed_to=2024-01-01')
                    self.assertEqual(r.status_code, 422)
                    found = client.post('/api/v1/crawler/lookup',
                                        json={'question':'英伟达 2023 至 2024 年提交的年报'}).json()
                    self.assertIn('2023–2024', found['message'])
                    self.assertEqual([x['page_date'] for x in found['items']], ['2024-02-16', '2023-02-16'])
            finally:
                tx.rollback()

    def test_related_sources_are_searchable_without_changing_listed_stream(self):
        listed=BY_TICKER['NVDA']; person=BY_NUMBER[83]; advisor=BY_NUMBER[65]; broker=BY_NUMBER[35]
        notice=BY_NUMBER[55]
        with self.engine.begin() as conn:
            for filer,form in ((listed,'4'),(person,'4'),(advisor,'13F-HR'),(broker,'X-17A-5'),(notice,'13F-NT')):
                save(conn,filer,parse(payload(filer,[1],form=form),filer))
        def execute(_settings,fn,*args,readonly=False):
            self.assertTrue(readonly)
            with self.engine.begin() as conn:
                return fn(conn,*args)
        with patch('app.api.crawler.execute',side_effect=execute), TestClient(create_app(
                Settings(_env_file=None,environment='test'))) as c:
            def ask(q):
                response=c.post('/api/v1/crawler/lookup',json={'question':q})
                self.assertEqual(response.status_code,200)
                return response.json()
            self.assertEqual([x['cik'] for x in c.get('/api/v1/crawler/filings?form=4').json()['items']],
                             [listed.cik])
            self.assertEqual([x['catalog_number'] for x in ask('第2项 Form 4')['items']],[listed.catalog_number])
            self.assertEqual({x['filer_role'] for x in c.get('/api/v1/crawler/filings?scope=all').json()['items']},
                             {'issuer','institution','person'})
            single=c.get('/api/v1/crawler/filings?source_number=83').json()['items'][0]
            self.assertIsNone(single['ticker'])
            self.assertEqual(single['filer_name'],'Musk Elon')
            self.assertIn('机构申报',ask('Ken Griffin 的 13F')['message'])
            self.assertEqual(ask('Citadel Securities 的申报')['items'][0]['catalog_number'],35)
            self.assertEqual(ask('Eastspring 13F-NT')['items'][0]['form_label'],'13F 申报通知')
            rows={x['number']:x for x in c.get('/api/v1/crawler/coverage').json()['items']}
            self.assertEqual(rows[2]['records'],1)
            self.assertEqual(rows[83]['coverage'],'sec_person_metadata')

    def test_backfill_is_labeled_idempotent_and_does_not_move_live_frontier(self):
        issuer = BY_TICKER['TSM']
        day = datetime.now(timezone.utc).date()
        first, older, again = parse(payload(issuer,[2,1,3],form='20-F'),issuer)
        first['filed_on'] = again['filed_on'] = day
        older['filed_on'] = day-timedelta(days=180)
        with self.engine.begin() as conn:
            self.assertEqual(save(conn,issuer,[older],history_days=365)['status'],'history_needs_baseline')
            save(conn,issuer,[first])
            self.assertEqual(save(conn,issuer,[first,older],history_days=365)['saved'],1)
            self.assertEqual(save(conn,issuer,[first,older],history_days=365)['saved'],0)
            self.assertEqual(save(conn,issuer,[again,older,first])['saved'],1)
        def execute(_settings,fn,*args,readonly=False):
            self.assertTrue(readonly)
            with self.engine.begin() as conn:
                return fn(conn,*args)
        with patch('app.api.crawler.execute',side_effect=execute), TestClient(create_app(
                Settings(_env_file=None,environment='test'))) as client:
            r=client.get('/api/v1/crawler/filings?ticker=TSM&window=history')
            self.assertEqual(r.status_code,200)
            self.assertEqual([x['accession'] for x in r.json()['items']],[older['accession']])
            self.assertEqual(client.post('/api/v1/crawler/lookup',json={'question':'台积电回补 SEC 申报'}).json()
                             ['items'][0]['collection_kind'],'history')
            annual = client.post('/api/v1/crawler/lookup',json={'question':'台积电有哪些历史年报？'}).json()
            self.assertEqual({x['accession'] for x in annual['items']},
                             {first['accession'],older['accession'],again['accession']})

    def test_scion_archive_fills_older_rows_and_stays_out_of_recent_feed(self):
        scion = BY_NUMBER[31]
        self.assertNotIn(scion, SCHEDULED_ISSUERS)
        archive_rows = parse(payload(scion, range(33), form='13F-HR'), scion)
        with self.engine.begin() as conn:
            self.assertEqual(save(conn, scion, archive_rows[:25])['saved'], 25)
            self.assertEqual(save(conn, scion, archive_rows)['saved'], 8)
            self.assertEqual(save(conn, scion, archive_rows)['saved'], 0)

        def execute(_settings, fn, *args, readonly=False):
            self.assertTrue(readonly)
            with self.engine.begin() as conn:
                return fn(conn, *args)

        with patch('app.api.crawler.execute', side_effect=execute), TestClient(create_app(
                Settings(_env_file=None, environment='test'))) as client:
            answer = client.post('/api/v1/crawler/lookup', json={'question': '迈克尔·伯里的13F'}).json()
            self.assertTrue(answer['items'][0]['archive_only'])
            self.assertEqual(answer['items'][0]['catalog_number'], 31)
            recent = client.post('/api/v1/crawler/lookup', json={'question': '最近新增了什么？'}).json()
            self.assertFalse(any(item.get('catalog_number') == 31 for item in recent['items']))
            self.assertEqual(client.get('/api/v1/crawler/coverage').json()['items'][30]['records'], 33)
            self.assertEqual(client.get('/api/v1/crawler/filings?source_number=31&window=regular').json()['items'], [])
            archive = client.get('/api/v1/crawler/filings?source_number=31&window=history').json()['items']
            self.assertEqual(len(archive), 33)

    def test_imf_scope_dedup_and_lookup(self):
        code = 'NGDP_RPCH'
        data = {
            'api': {'version': '2'},
            'indicators': {code: {'dataset': 'WEO', 'source': 'World Economic Outlook (October 2026)',
                                  'unit': 'Annual percent change', 'projection-year': 2026}},
            'values': {code: {'USA': {'2026': 2.1, '2040': 9.0}, 'CHN': {'2026': 4.2}, 'JPN': {'2026': 1}}},
        }
        page = Page(crawler_imf.URLS[code], json.dumps(data).encode(), 'a'*64, datetime.now(timezone.utc), 'fetched')
        snapshots = [(page, row) for row in crawler_imf.parse(page, code)]
        with self.engine.begin() as conn:
            self.assertEqual(crawler_imf.save(conn, snapshots), 3)
            self.assertEqual(crawler_imf.save(conn, snapshots), 0)

        def execute(_settings, fn, *args, readonly=False):
            self.assertTrue(readonly)
            with self.engine.begin() as conn:
                return fn(conn, *args)

        with patch('app.api.crawler.execute', side_effect=execute), TestClient(create_app(
                Settings(_env_file=None, environment='test'))) as client:
            reply = client.post('/api/v1/crawler/lookup', json={'question': 'IMF 的中国 GDP 数据'}).json()
            self.assertEqual(reply['status'], 'found')
            self.assertEqual(len(reply['items']), 1)
            self.assertEqual(reply['items'][0]['display_url'],
                             'https://www.imf.org/external/datamapper/NGDP_RPCH@WEO/CHN')
            self.assertEqual(reply['items'][0]['source_url'], crawler_imf.URLS[code])
            snapshot = client.get(reply['items'][0]['detail_path']).json()
            self.assertEqual(snapshot['country'], 'CHN')
            self.assertEqual(snapshot['payload']['observations'], {'2026': 4.2})
            self.assertEqual(snapshot['payload']['projection_start'], 2026)
            comparison = client.post('/api/v1/crawler/lookup', json={'question': 'IMF 中国和日本 GDP'}).json()
            self.assertEqual({item['title'] for item in comparison['items']},
                             {'中国 · 实际 GDP 增长率', '日本 · 实际 GDP 增长率'})
            missing = client.post('/api/v1/crawler/lookup', json={'question': 'IMF 日本失业率'}).json()
            self.assertEqual(missing['status'], 'no_records')
            self.assertEqual(missing['reference_url'], crawler_imf.LANDING_URL)
            self.assertEqual(client.get('/api/v1/crawler/macro-series?country=JPN').json()['items'][0]['country'], 'JPN')
            self.assertEqual(client.get('/api/v1/crawler/coverage').json()['items'][27]['records'], 3)

    def test_bootstrap_repeat_and_delta_api(self):
        issuer = BY_TICKER['META']
        first = parse(payload(issuer, range(30, 0, -1)), issuer)
        with self.engine.begin() as conn:
            self.assertEqual(save(conn, issuer, first)['saved'], 25)
            self.assertEqual(save(conn, issuer, first)['status'], 'no_update')
            delta = parse(payload(issuer, range(32, 0, -1)), issuer)
            self.assertEqual(save(conn, issuer, delta)['saved'], 2)
            high = parse(payload(issuer, range(103, 100, -1)), issuer)
            self.assertEqual(save(conn, issuer, high)['status'], 'coverage_gap')
            body = 'Energy inventory public report. ' * 8
            digest = hashlib.sha256(body.encode()).hexdigest()
            document = save_document(conn, 'eia', {
                'url': 'https://www.eia.gov/todayinenergy/detail.php?id=111',
                'title': 'Illustrative Energy Inventory', 'body_text': body,
                'body_characters': len(body), 'body_sha256': digest, 'html_sha256': 'b'*64,
                'page_date': '2026-11-18', 'date_precision': 'day',
            }, datetime.now(timezone.utc))
            observed = datetime.now(timezone.utc)
            for source, slug in zip(BLOOMBERG_PODCASTS, ('odd-lots', 'bloomberg-surveillance'), strict=True):
                episode = {'title': 'An example episode', 'url': f'https://omny.fm/shows/{slug}/example',
                           'published_at': observed, 'page_date': observed.date(),
                           'precision': 'second', 'release_key': None}
                self.assertEqual(crawler_alerts.keep(conn, FEEDS[source], [episode], observed, 'a' * 64)['stored'], 1)
                self.assertEqual(crawler_alerts.keep(conn, FEEDS[source], [episode], observed + timedelta(hours=4),
                                                     'a' * 64)['stored'], 0)
        def execute(_settings, fn, *args, readonly=False):
            assert readonly
            with self.engine.begin() as conn:
                return fn(conn, *args)
        with patch('app.api.crawler.execute', side_effect=execute), TestClient(create_app(
                Settings(_env_file=None, environment='test'))) as client:
            first_page = client.get('/api/v1/crawler/filings?ticker=META&limit=25').json()
            self.assertTrue(first_page['has_more'])
            last_page = client.get('/api/v1/crawler/filings?ticker=META', params={'after': first_page['next_cursor']}).json()
            self.assertEqual(len(last_page['items']), 5)
            self.assertEqual(last_page['items'][0]['evidence_kind'], 'filing_metadata')
            self.assertFalse(last_page['has_more'])
            coverage = client.get('/api/v1/crawler/coverage').json()
            self.assertEqual(len(coverage['items']), 84)
            self.assertEqual(coverage['items'][56]['records'], 30)
            self.assertEqual([x['records'] for x in coverage['items'][11]['channels']], [1, 1])
            self.assertEqual(coverage['items'][11]['records'], 2)
            group_route = coverage['items'][11]['records_url']
            page = client.get(group_route, params={'limit': 1}).json()
            tail = client.get(group_route, params={'limit': 1, 'before': page['next_before']}).json()
            self.assertEqual({x['source'] for x in page['items'] + tail['items']}, set(BLOOMBERG_PODCASTS))
            self.assertIsNone(tail['next_before'])
            self.assertEqual(client.get('/api/v1/crawler/filings?ticker=UNKNOWN').status_code, 422)
            documents = client.get('/api/v1/crawler/institutional-documents?source=eia').json()['items']
            self.assertNotIn('main_text', documents[0])
            saved = client.get('/api/v1/crawler/institutional-documents/'+document['document_id']).json()
            self.assertEqual(saved['main_text'], body)
            self.assertIsNone(saved['person_id'])

            def ask(question, limit=5):
                response = client.post('/api/v1/crawler/lookup', json={'question': question, 'limit': limit})
                self.assertEqual(response.status_code, 200, response.text)
                return response.json()

            eia = ask('EIA 最近爬了什么？')
            self.assertEqual(eia['status'], 'found')
            item = eia['items'][0]
            self.assertEqual(item['kind'], 'institutional_document')
            self.assertEqual(client.get(item['detail_path']).json()['main_text'], body)
            self.assertEqual(ask('第49項的原文')['items'], eia['items'])
            meta = ask('Meta 最近有哪些 SEC 申报？', limit=2)
            self.assertEqual(meta['status'], 'found')
            self.assertTrue(meta['has_more'])
            self.assertEqual(len(meta['items']), 2)
            self.assertTrue(all(item['kind'] == 'filing_metadata' and 'detail_path' not in item for item in meta['items']))
            self.assertEqual(ask('英伟达有哪些 SEC 申报？')['status'], 'contact_required')
            self.assertEqual(ask('苹果最近有哪些 SEC 申报？')['status'], 'needs_clarification')
            self.assertEqual(ask('Boomberg')['status'], 'needs_clarification')
            bloomberg = ask('Bloomberg 最近爬了什么？')
            self.assertEqual(bloomberg['status'], 'found')
            self.assertIn('单集索引', bloomberg['message'])
            self.assertEqual({x['source_name'] for x in bloomberg['items']},
                             {'Bloomberg · Odd Lots', 'Bloomberg · Surveillance'})
            self.assertEqual({x['source_name'] for x in ask('Bloomberg Odd Lots')['items']},
                             {'Bloomberg · Odd Lots'})
            hkex = ask('港交所权益披露')
            self.assertEqual(hkex['status'],'permission_required')
            self.assertTrue(hkex['reference_url'].startswith('https://www2.hkexnews.hk/'))
            for number, query, status, expected_links in (
                (29, 'Jeff Pu', 'candidate_needs_confirmation', 2),
                (42, 'quinnoutlook', 'official_api_required', 2),
                (43, 'Uncle Scrooge', 'official_api_required', 2),
                (53, 'KGI 財富管理', 'candidate_needs_confirmation', 2),
                (63, '財報tracker', 'source_url_missing', 0),
                (71, 'Florian', 'source_url_missing', 0),
            ):
                with self.subTest(source=number):
                    reviewed = ask(query)
                    self.assertEqual(reviewed, ask(f'第{number}项爬到了什么？'))
                    self.assertEqual(reviewed['status'], status)
                    self.assertEqual(reviewed['items'], [])
                    self.assertEqual(len(reviewed.get('review_links', [])), expected_links)
                    entry = coverage['items'][number - 1]
                    self.assertEqual(entry['coverage'], status)
                    self.assertEqual(entry.get('review_links'), reviewed.get('review_links'))
                    self.assertFalse(entry.get('records'))
            self.assertEqual(ask('第85项爬到了什么？')['status'], 'source_not_in_catalog')
            self.assertEqual(ask('EIA 和 Meta')['status'], 'needs_clarification')
            self.assertEqual(ask('最近新增了什么？', limit=1)['status'], 'found')
