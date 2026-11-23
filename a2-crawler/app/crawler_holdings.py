"""Finite import of public SEC 13F information tables for tracked filers."""
import argparse
from datetime import datetime
import json
import re
from urllib.parse import urljoin
from xml.etree import ElementTree

from bs4 import BeautifulSoup
from sqlalchemy import text

from app.core.config import Settings
from app.crawler_sec import BY_NUMBER, CACHE, user_agent
from app.source_catalog import execute
from app.web_http import FetchError, Reader, MAX_CONFIGURED_RESPONSE_BYTES

FORMS = ('13F-HR', '13F-HR/A')
ACCESSION = r'[0-9]{10}-[0-9]{2}-[0-9]{6}'
FILER_NS = '{http://www.sec.gov/edgar/thirteenffiler}'
TABLE_NS = '{http://www.sec.gov/edgar/document/thirteenf/informationtable}'


class Archive:
    key = 'sec-holdings'
    host = 'www.sec.gov'

    def __init__(self, cik, accession):
        if not re.fullmatch(ACCESSION, accession):
            raise ValueError('invalid_accession')
        self.folder = f'https://{self.host}/Archives/edgar/data/{cik}/{accession.replace("-", "")}/'
        self.index = self.folder + accession + '-index.htm'
        self.allowed = {f'https://{self.host}/robots.txt', self.index, self.index + 'l'}

    def url(self, url):
        if url not in self.allowed:
            raise FetchError('outside_sec_filing_archive')
        return url

    def documents(self, raw):
        files = {kind: set() for kind in ('cover', 'holdings')}
        for row in BeautifulSoup(raw, 'html.parser').select('table.tableFile tr'):
            cells = row.find_all('td', recursive=False)
            if len(cells) < 4:
                continue
            anchor = cells[2].find('a', href=True)
            if not anchor:
                continue
            kind = cells[3].get_text(' ', strip=True)
            url = urljoin(self.index, anchor['href'])
            if not url.startswith(self.folder) or not re.fullmatch(
                    r'[A-Za-z0-9_-][A-Za-z0-9_.-]{0,199}\.xml', url[len(self.folder):], re.I):
                continue
            if kind in FORMS:
                files['cover'].add(url)
            if kind == 'INFORMATION TABLE':
                files['holdings'].add(url)
        if any(len(urls) != 1 for urls in files.values()):
            raise FetchError('unexpected_13f_document_index')
        cover, holdings = (next(iter(urls)) for urls in files.values())
        self.allowed.update((cover, holdings))
        return cover, holdings


def xml_root(raw, name):
    if b'\x00' in raw or re.search(br'<!\s*(?:DOCTYPE|ENTITY)', raw, re.I):
        raise ValueError('unsafe_13f_xml')
    root = ElementTree.fromstring(raw)
    if root.tag != name:
        raise ValueError('unexpected_13f_xml')
    return root


def field(element, ns, path):
    return (element.findtext('/'.join(ns + part for part in path.split('/'))) or '').strip()


def number(value):
    if not re.fullmatch(r'[0-9]{1,19}', value):
        raise ValueError('invalid_13f_number')
    return int(value)


def parse(cover, holdings, cik, form):
    report = xml_root(cover, FILER_NS + 'edgarSubmission')
    get = lambda path: field(report, FILER_NS, path)
    if (number(get('headerData/filerInfo/filer/credentials/cik')) != cik
            or get('headerData/submissionType') != form):
        raise ValueError('13f_filer_or_form_mismatch')
    period = datetime.strptime(get('headerData/filerInfo/periodOfReport'), '%m-%d-%Y').date()
    expected_count = number(get('formData/summaryPage/tableEntryTotal'))
    expected_value = number(get('formData/summaryPage/tableValueTotal'))
    table = xml_root(holdings, TABLE_NS + 'informationTable')
    rows = []
    for index, item in enumerate(table, 1):
        if item.tag != TABLE_NS + 'infoTable':
            raise ValueError('unexpected_13f_table_row')
        value = lambda path: field(item, TABLE_NS, path)
        row = {'row': index, 'issuer': value('nameOfIssuer'), 'class': value('titleOfClass'),
               'cusip': value('cusip'), 'figi': value('figi') or None,
               'value_usd': number(value('value')), 'quantity': number(value('shrsOrPrnAmt/sshPrnamt')),
               'quantity_type': value('shrsOrPrnAmt/sshPrnamtType'), 'put_call': value('putCall') or None,
               'investment_discretion': value('investmentDiscretion') or None,
               'other_manager': value('otherManager') or None}
        if not row['issuer'] or not row['class'] or not row['cusip'] or row['quantity_type'] not in ('SH', 'PRN'):
            raise ValueError('incomplete_13f_table_row')
        rows.append(row)
    if len(rows) != expected_count:
        raise ValueError('13f_table_count_mismatch')
    return {'period': period, 'rows': rows, 'reported_value_usd': expected_value,
            'value_total_matches': sum(row['value_usd'] for row in rows) == expected_value,
            'confidential_omitted': get('formData/summaryPage/isConfidentialOmitted').lower() == 'true'}


def eligible_filing(conn, cik, accession=None):
    return conn.execute(text("""
        SELECT f.accession,f.form,h.accession IS NOT NULL AS saved FROM crawler_sec_filings f
        LEFT JOIN crawler_13f_holdings h USING (cik,accession)
        WHERE f.cik=:cik AND f.form IN ('13F-HR','13F-HR/A') AND f.filed_on>=DATE '2023-01-03'
          AND (CAST(:accession AS text) IS NULL OR f.accession=:accession)
        ORDER BY f.filed_on DESC,f.accepted_at DESC NULLS LAST,f.position DESC LIMIT 1
    """), {'cik': cik, 'accession': accession}).mappings().one_or_none()


def save(conn, data):
    query = text("""
        INSERT INTO crawler_13f_holdings
            (cik,accession,period,cover_url,source_url,first_seen_at,sha256,reported_value_usd,
             value_total_matches,confidential_omitted,rows)
        VALUES
            (:cik,:accession,:period,:cover_url,:source_url,:first_seen_at,:sha256,:reported_value_usd,
             :value_total_matches,:confidential_omitted,CAST(:rows AS jsonb))
        ON CONFLICT (cik,accession) DO NOTHING
    """)
    return conn.execute(query, {**data, 'rows': json.dumps(data['rows'], ensure_ascii=False)}).rowcount


def page(conn, cik, accession, offset, limit):
    query = text("""
        SELECT f.accession,f.form,f.filed_on,f.primary_url AS filing_url,
               h.period,h.cover_url,h.source_url,h.first_seen_at,h.sha256,h.reported_value_usd,
               h.value_total_matches,h.confidential_omitted,jsonb_array_length(h.rows) AS row_count,
               ARRAY(SELECT item FROM jsonb_array_elements(h.rows) WITH ORDINALITY AS r(item,position)
                     ORDER BY position OFFSET :offset LIMIT :limit) AS items
        FROM crawler_13f_holdings h JOIN crawler_sec_filings f USING (cik,accession)
        WHERE h.cik=:cik AND (CAST(:accession AS text) IS NULL OR h.accession=:accession)
        ORDER BY f.filed_on DESC,f.accepted_at DESC NULLS LAST,f.position DESC LIMIT 1
    """)
    result = conn.execute(query, {'cik': cik, 'accession': accession,
                                  'offset': offset, 'limit': limit}).mappings().one_or_none()
    if result is None:
        return None
    result = dict(result)
    rows = result.pop('items')
    result['reported_value_usd'] = int(result['reported_value_usd'])
    return {'report': result, 'items': rows,
            'next_offset': offset + limit if offset + limit < result['row_count'] else None}


def collect(settings, issuer, *, accession=None):
    agent = user_agent(settings)
    if not agent:
        raise FetchError('sec_contact_required')
    filing = execute(settings, eligible_filing, issuer.cik, accession, readonly=True)
    if filing is None or filing['saved']:
        return ({'status': 'already_saved', 'accession': filing['accession']} if filing else
                {'status': 'no_eligible_filing'})
    archive = Archive(issuer.cik, filing['accession'])
    with Reader(archive, cache_dir=CACHE, max_requests=6, max_seconds=40, request_timeout=10,
                user_agent=agent, max_bytes=MAX_CONFIGURED_RESPONSE_BYTES,
                content_types=('text/html', 'text/xml', 'application/xml', 'application/octet-stream')) as reader:
        try:
            index = reader.fetch(archive.index)
        except FetchError as error:
            if error.http_status != 404:
                raise
            index = reader.fetch(archive.index + 'l')
        cover_url, source_url = archive.documents(index.body)
        cover = reader.fetch(cover_url)
        table = reader.fetch(source_url)
        data = parse(cover.body, table.body, issuer.cik, filing['form'])
        saved = execute(settings, save, {
            **data, 'cik': issuer.cik, 'accession': filing['accession'], 'cover_url': cover_url,
            'source_url': source_url, 'first_seen_at': table.fetched_at, 'sha256': table.sha256,
        })
    return {'status': 'saved' if saved else 'already_saved', 'accession': filing['accession'],
            'rows': len(data['rows']), 'value_total_matches': data['value_total_matches']}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source-number', type=int, required=True,
                        choices=[n for n, issuer in BY_NUMBER.items() if issuer.forms.intersection(FORMS)])
    parser.add_argument('--accession', help='Pick a specific eligible filing already in the local SEC index.')
    args = parser.parse_args()
    if args.accession is not None and not re.fullmatch(ACCESSION, args.accession):
        parser.error('--accession must match the EDGAR accession format')
    try:
        print(json.dumps(collect(Settings(), BY_NUMBER[args.source_number], accession=args.accession)))
        return 0
    except FetchError as error:
        print(json.dumps({'status': 'unavailable', 'reason': str(error), 'http_status': error.http_status}))
    except (ValueError, ElementTree.ParseError):
        print(json.dumps({'status': 'format_needs_review'}))
    return 1


if __name__ == '__main__':
    raise SystemExit(main())
