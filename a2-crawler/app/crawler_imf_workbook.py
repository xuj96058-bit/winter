"""Collect the two WEO series that are unavailable through DataMapper."""
import argparse
from io import BytesIO
import json
import math
import re
from xml.etree import ElementTree as ET
from zipfile import BadZipFile, ZipFile

from sqlalchemy.exc import SQLAlchemyError

from app.core.config import PROJECT_ROOT, Settings
from app.crawler_imf import COUNTRIES, YEARS, save
from app.source_catalog import execute
from app.web_http import FetchError, Reader

HOST = 'data.imf.org'
VINTAGE = 'October 2026'
WORKBOOK = ('https://data.imf.org/-/media/iData/External-Storage/Documents/'
            '0FA3DC49A04D446E9D69DBEB29979E1C/en/WEOOct2026all.xlsx')
UNITS = {'LUR': 'Percent', 'GGXWDG_NGDP': 'Percent of GDP'}
NS = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
RID = '{http://schemas.openxmlformats.org/officeDocument/2006/relationships}id'


class Endpoint:
    key = 'imf-weo-workbook'
    host = HOST

    def url(self, value):
        if value not in (WORKBOOK, f'https://{HOST}/robots.txt'):
            raise FetchError('url_outside_imf_workbook')
        return value


def xml_part(archive, name, limit):
    entry = archive.getinfo(name)
    if entry.file_size > limit:
        raise ValueError('weo_xml_too_large')
    content = archive.read(entry)
    if re.search(br'<!\s*(?:DOCTYPE|ENTITY)', content, re.I):
        raise ValueError('unsafe_weo_xml')
    return content


def sheet_rows(xml, strings):
    for _, row in ET.iterparse(BytesIO(xml), events=('end',)):
        if row.tag != NS + 'row':
            continue
        fields = {}
        for cell in row.findall(NS + 'c'):
            reference = cell.attrib['r']
            column = re.fullmatch(r'([A-Z]{1,3})[1-9]\d{0,4}', reference)
            value = cell.findtext(NS + 'v')
            if column is None or value is None or cell.find(NS + 'f') is not None:
                continue
            fields[column[1]] = strings[int(value)] if cell.get('t') == 's' else value
        yield fields
        row.clear()


def latest_actual_year(value):
    if not re.fullmatch(r'[12]\d{3}|FY[12]\d{3}/\d{2}|0', value):
        raise ValueError('invalid_weo_actual_period')
    year = int(value[2:6] if value.startswith('FY') else value)
    if value.startswith('FY') and (year+1) % 100 != int(value[-2:]):
        raise ValueError('invalid_weo_actual_period')
    return year


def parse(page):
    with ZipFile(BytesIO(page.body)) as archive:
        book = ET.fromstring(xml_part(archive, 'xl/workbook.xml', 512_000))
        relations = ET.fromstring(xml_part(archive, 'xl/_rels/workbook.xml.rels', 64_000))
        paths = {node.get('Id'): node.get('Target', '') for node in relations}
        sheets = {}
        for node in book.findall(f'{NS}sheets/{NS}sheet'):
            target = paths.get(node.get(RID), '')
            if re.fullmatch(r'worksheets/sheet[1-9]\d?\.xml', target):
                sheets[node.get('name')] = 'xl/' + target
        shared = ET.fromstring(xml_part(archive, 'xl/sharedStrings.xml', 2_000_000))
        strings = [''.join(node.itertext()) for node in shared]
        cover = sheet_rows(xml_part(archive, sheets[VINTAGE + ' WEO'], 64_000), strings)
        if not any(value == VINTAGE for row in cover for value in row.values()):
            raise ValueError('weo_vintage_mismatch')
        rows = sheet_rows(xml_part(archive, sheets['Countries'], 32_000_000), strings)
        header = {name: column for column, name in next(rows).items()}
        years = {str(year): header[str(year)] for year in YEARS}
        selected = {}
        for row in rows:
            country = row.get(header['COUNTRY.ID'])
            indicator = row.get(header['INDICATOR.ID'])
            if country not in COUNTRIES or indicator not in UNITS:
                continue
            series = (country, indicator)
            actual = row[header['LATEST_ACTUAL_ANNUAL_DATA']]
            published = row[header['PUBLICATION_DATE']]
            if (series in selected or row[header['SERIES_CODE']] != f'{country}.{indicator}.A' or
                    not re.fullmatch(r'IMF\.RES:WEO\([0-9.]+\)', row[header['DATASET']]) or
                    not re.fullmatch(r'2026-10-\d{2}T\d{2}:\d{2}:\d{2}Z', published)):
                raise ValueError('invalid_weo_series_identity')
            observations = {year: float(row[column]) for year, column in years.items() if column in row}
            if not observations or not all(map(math.isfinite, observations.values())):
                raise ValueError('invalid_weo_observations')
            selected[series] = {'country': country, 'indicator': indicator,
                                'dataset_vintage': f'World Economic Outlook ({VINTAGE})',
                                'unit': UNITS[indicator], 'latest_actual_period': actual,
                                'projection_start': latest_actual_year(actual) + 1,
                                'source_format': 'weo_workbook', 'published_at': published,
                                'observations': observations}
    if set(selected) != {(country, indicator) for country in COUNTRIES for indicator in UNITS}:
        raise ValueError('incomplete_weo_workbook')
    return list(selected.values())


def collect(settings, dry_run=False):
    with Reader(Endpoint(), cache_dir=PROJECT_ROOT / '.runtime' / 'crawler-imf',
                content_types=('application/vnd.openxmlformats-officedocument.spreadsheetml.sheet',),
                max_requests=2, max_bytes=8*1024*1024, max_seconds=60) as reader:
        page = reader.fetch(WORKBOOK)
        rows = parse(page)
        saved = 0 if dry_run else execute(settings, save, [(page, row) for row in rows])
    return {'status': 'validated' if dry_run else 'completed', 'source_format': 'weo_workbook',
            'series_checked': len(rows), 'series_saved': saved, 'source_sha256': page.sha256}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--dry-run', action='store_true')
    try:
        result = collect(Settings(), parser.parse_args().dry_run)
    except FetchError as error:
        print(json.dumps({'status': 'source_unavailable', 'reason': str(error)}))
        return 1
    except (OSError, ValueError, ET.ParseError, BadZipFile, IndexError, KeyError, StopIteration, SQLAlchemyError):
        print(json.dumps({'status': 'collection_failed', 'reason': 'workbook_or_storage_requires_review'}))
        return 1
    print(json.dumps(result))
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
