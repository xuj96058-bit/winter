"""Fixed public endpoints and narrow link validation for the A2 notice pilot."""
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from email.utils import parsedate_to_datetime
import json
import re
from urllib.parse import urljoin, urlsplit
from xml.etree import ElementTree

from bs4 import BeautifulSoup

from app.disclosure_browser import BROKERS
from app.web_http import MAX_BYTES, MAX_CONFIGURED_RESPONSE_BYTES
from app.web_sources import SOURCES, Source

RSS_TYPES = ('application/rss+xml', 'application/xml', 'text/xml')
BLOOMBERG_PODCASTS = ('bloomberg_odd_lots', 'bloomberg_surveillance')
META_INTERVIEW_PATH = '/news/2019/11/a-conversation-with-mark-zuckerberg-patrick-collison-and-tyler-cowen/'
META_INTERVIEW_TRANSCRIPT = 'https://about.fb.com/wp-content/uploads/2019/11/Progress-Challenge-Transcript.pdf'


@dataclass(frozen=True)
class Feed:
    key: str
    host: str
    index: str
    link_host: str
    link_path: str
    language: str
    interval: int
    types: tuple[str, ...]
    body: Source | None = None
    catalog_number: int | None = None
    time_zone: timezone = timezone.utc
    track_release_time: bool = True
    rss_title: str | None = None
    rss_item_title: str = 'title'
    rss_day_only: bool = False
    max_bytes: int = MAX_BYTES
    scheduled: bool = True

    def url(self, value, *, detail=False):
        if detail:
            if not self.body:
                raise ValueError('body_not_configured')
            return self.body.url(value, detail=True)
        if value not in (self.index, 'https://' + self.host + '/robots.txt'):
            raise ValueError('outside_reviewed_feed')
        return value

    def article(self, value):
        if (not isinstance(value, str) or len(value) > 2048 or
                re.search(r'[\s%\\\x00-\x1f\x7f]', value)):
            return None
        if self.body:
            try:
                return self.body.url(value, detail=True)
            except ValueError:
                return None
        try:
            parsed = urlsplit(value)
        except ValueError:
            return None
        path = '/' + parsed.path.lstrip('/')
        if (parsed.scheme != 'https' or parsed.netloc != self.link_host or
                parsed.query or parsed.fragment or not re.fullmatch(self.link_path, path)):
            return None
        return 'https://' + self.link_host + path


FED_PATH = r'/newsevents/pressreleases/monetary[0-9]{8}[a-z][0-9]?\.htm'
FED_URL = 'https://www.federalreserve.gov/feeds/press_monetary.xml'
FED_BODY = Source('fed_policy', 'Federal Reserve monetary policy', 'Federal Reserve',
                  'www.federalreserve.gov', FED_URL, FED_PATH, '#article', 'h3.title',
                  '.article__time', 'https://www.federalreserve.gov/disclaimer.htm',
                  'Official Federal Reserve text; third-party attachments excluded.')


def hkma(language, parameter, prefix):
    return Feed('hkma_' + language, 'api.hkma.gov.hk',
                f'https://api.hkma.gov.hk/public/press-releases?lang={parameter}&offset=0',
                'www.hkma.gov.hk',
                rf'/{prefix}/news-and-media/press-releases/\d{{4}}/\d{{2}}/(\d{{8}}-\d{{1,4}})/?',
                language, 60, ('application/json',), time_zone=timezone(timedelta(hours=8)))


FEEDS = {
    'haver_economy': Feed('haver_economy', 'www.haver.com', 'https://www.haver.com/economy-in-brief',
                          'www.haver.com', r'/articles/[a-z0-9-]{1,220}', 'en', 14400,
                          ('text/html',), catalog_number=3, track_release_time=False),
    'fed_policy': Feed('fed_policy', 'www.federalreserve.gov', FED_URL,
                       'www.federalreserve.gov', FED_PATH, 'en', 60, RSS_TYPES, FED_BODY),
    'eia_today': Feed('eia_today', 'www.eia.gov', 'https://www.eia.gov/rss/todayinenergy.xml',
                      'www.eia.gov', SOURCES['eia'].detail_pattern, 'en', 1800, RSS_TYPES,
                      SOURCES['eia'], track_release_time=False, rss_title='Today in Energy'),
    'ecb_press': Feed('ecb_press', 'www.ecb.europa.eu', 'https://www.ecb.europa.eu/rss/press.html',
                      'www.ecb.europa.eu',
                      r'/press/(?:key|pr|inter|pressconf|accounts)/date/\d{4}/html/ecb\.[a-z0-9_]+~[a-f0-9]+\.en\.(?:html|pdf)',
                      'en', 60, RSS_TYPES),
    'hkma_en': hkma('en', 'en', 'eng'),
    'hkma_zh': hkma('zh', 'tc', 'chi'),
    'fraunhofer_ipt': Feed('fraunhofer_ipt', 'www.ipt.fraunhofer.de',
                           'https://www.ipt.fraunhofer.de/de/ipt.rss', 'www.ipt.fraunhofer.de',
                           r'/de/presse/Pressemitteilungen/[A-Za-z0-9_-]+\.html',
                           'de', 900, RSS_TYPES, catalog_number=79),
    'macrovoices': Feed('macrovoices', 'feed.podbean.com',
                        'https://feed.podbean.com/macrovoices/feed.xml',
                        'macrovoices.podbean.com', r'/e/[a-z0-9-]{1,180}/',
                        'en', 900, RSS_TYPES, catalog_number=60),
    'allin_episodes': Feed('allin_episodes', 'allin.com', 'https://allin.com/episodes',
                           'youtube.com', r'/v/[A-Za-z0-9_-]{11}', 'en', 14400, ('text/html',),
                           catalog_number=11, track_release_time=False),
    'meta_collison_interview': Feed(
        'meta_collison_interview', 'about.fb.com', 'https://about.fb.com' + META_INTERVIEW_PATH,
        'about.fb.com', re.escape(META_INTERVIEW_PATH), 'en', 0, ('text/html',),
        catalog_number=84, track_release_time=False, max_bytes=4*1024*1024, scheduled=False),
    'bloomberg_odd_lots': Feed('bloomberg_odd_lots', 'www.omnycontent.com',
                              'https://www.omnycontent.com/d/playlist/e73c998e-6e60-432f-8610-ae210140c5b1/'
                              '8a94442e-5a74-4fa2-8b8d-ae27003a8d6b/982f5071-765c-403d-969d-ae27003a8d83/podcast.rss',
                              'omny.fm', r'/shows/odd-lots/[a-z0-9-]{1,220}/?',
                              'en', 14400, RSS_TYPES, catalog_number=12, track_release_time=False,
                              rss_title='Odd Lots', max_bytes=8*1024*1024),
    'bloomberg_surveillance': Feed('bloomberg_surveillance', 'omny.fm',
                                  'https://omny.fm/shows/bloomberg-surveillance/playlists/podcast',
                                  'omny.fm', r'/shows/bloomberg-surveillance/[a-z0-9-]{1,220}/?',
                                  'en', 14400, ('text/html',), track_release_time=False),
    'a16z_show': Feed('a16z_show', 'feeds.simplecast.com', 'https://feeds.simplecast.com/JGE3yC0V',
                       'a16z.simplecast.com', r'/episodes/[A-Za-z0-9_-]{1,220}/?',
                       'en', 14400, RSS_TYPES, catalog_number=22, track_release_time=False,
                       rss_title='The a16z Show', max_bytes=MAX_CONFIGURED_RESPONSE_BYTES),
    'zerohedge_rss': Feed('zerohedge_rss', 'cms.zerohedge.com',
                         'https://cms.zerohedge.com/fullrss2.xml', 'www.zerohedge.com',
                         r'/[a-z][a-z0-9-]{0,39}/[a-z0-9-]{1,220}',
                         'en', 900, RSS_TYPES, catalog_number=16, track_release_time=False,
                         rss_title='ZeroHedge News'),
    'macro_roundup': Feed('macro_roundup', 'www.edwardconard.com',
                         'https://www.edwardconard.com/feed/macro-roundup-daily/', 'www.edwardconard.com',
                         r'/macro-roundup/[a-z0-9-]{1,240}/',
                         'en', 3600, RSS_TYPES, catalog_number=18, track_release_time=False,
                         rss_title='Edward Conard', rss_item_title='source', rss_day_only=True),
    'bcg_podcast': Feed('bcg_podcast', 'feeds.captivate.fm',
                        'https://feeds.captivate.fm/the-so-what-from-bcg/',
                        'the-so-what-from-bcg.captivate.fm', r'/episode/[a-z0-9-]{1,180}/?',
                        'en', 14400, RSS_TYPES, catalog_number=44, rss_title='The So What from BCG'),
    'mckinsey_podcast': Feed('mckinsey_podcast', 'www.omnycontent.com',
                             'https://www.omnycontent.com/d/playlist/708664bd-6843-4623-8066-aede00ce0c8a/'
                             '3f6f52af-fba1-496d-b11b-af040139456a/bfe0b44a-082f-495a-952a-af0401394590/podcast.rss',
                             'omny.fm', r'/shows/the-mckinsey-podcast/[a-z0-9-]{1,220}/?',
                             'en', 14400, RSS_TYPES, catalog_number=78, rss_title='The McKinsey Podcast'),
    'rhodium_cim': Feed('rhodium_cim', 'www.cleaninvestmentmonitor.org',
                        'https://www.cleaninvestmentmonitor.org/reports', 'www.cleaninvestmentmonitor.org',
                        r'/reports/[a-z0-9-]{1,180}', 'en', 14400, ('text/html',),
                        catalog_number=45, track_release_time=False),
    'kuveyt_portfoy': Feed('kuveyt_portfoy', 'www.kuveytturkportfoy.com.tr',
                           'https://www.kuveytturkportfoy.com.tr/kurumsal/duyurular/',
                           'www.kuveytturkportfoy.com.tr', r'/kurumsal/duyurular/(?:fonlar|yatirim)/[a-z0-9-]{1,220}/',
                           'tr', 14400, ('text/html',), catalog_number=52, track_release_time=False),
    'pxs_research': Feed('pxs_research', 'pxsresearch.com', 'https://pxsresearch.com/',
                         'pxsresearch.com', r'/(?:research/[a-z-]+|companies)/[a-z0-9-]{1,150}/',
                         'en', 3600, ('text/html',), catalog_number=80, track_release_time=False),
    'sohu_data_elements': Feed('sohu_data_elements', 'mp.sohu.com',
                                'https://mp.sohu.com/profile?xpt=NzEwOTVhYjQtNmU1Mi00MjMzLTg1YzMtZjhlYzE0ZTgyZDQy',
                                'www.sohu.com', r'/a/[0-9]{1,12}_121394207', 'zh', 14400, ('text/html',),
                                catalog_number=81, time_zone=timezone(timedelta(hours=8)), track_release_time=False),
    'gartner_newsroom': Feed('gartner_newsroom', 'www.gartner.com', 'https://www.gartner.com/en/newsroom',
                             'www.gartner.com', r'/en/newsroom/press-releases/\d{4}-\d{2}-\d{2}-[a-zA-Z0-9-]{1,240}',
                             'en', 14400, ('text/html',), catalog_number=62, track_release_time=False),
}
FEEDS.update({
    key: Feed(key, broker.host, broker.index, broker.host, r'(?!)', 'zh', 14400, ('text/html',),
              catalog_number=broker.number, time_zone=timezone(timedelta(hours=8)), track_release_time=False)
    for key, broker in BROKERS.items()
})


def rss_date(raw):
    if not raw or len(raw) > 100:
        return None, None, 'unknown'
    try:
        value = parsedate_to_datetime(raw)
    except (ValueError, TypeError, OverflowError):
        return None, None, 'unknown'
    if value.utcoffset() is None:
        return None, value.date(), 'day'
    # A machine timestamp is only the source's claim, even at second precision.
    precise = 'second' if re.search(r'\b\d{1,2}:\d{2}:\d{2}\b', raw) else 'minute'
    return value.astimezone(timezone.utc), value.date(), precise


def publisher_notice_rows(feed, raw):
    soup = BeautifulSoup(raw, 'html.parser')
    if feed.key == 'kuveyt_portfoy':
        selector, heading, day_selector = 'a.uk-link-reset', 'h4', 'span.uk-text-xsmall'
        months = 'Ocak Şubat Mart Nisan Mayıs Haziran Temmuz Ağustos Eylül Ekim Kasım Aralık'.split()
        day_pattern = r'(\d{1,2}) ([^\s]+) (\d{4})'
    else:
        selector, heading, day_selector = 'a.report-card', '.card-heading', '.featured-reports-label'
        months = 'Jan Feb Mar Apr May Jun Jul Aug Sep Oct Nov Dec'.split()
        day_pattern = r'([A-Z][a-z]{2}) (\d{1,2}), (\d{4})'
    for card in soup.select(selector, limit=160):
        if feed.key == 'rhodium_cim':
            authors = {name.strip() for tag in card.select('.author')
                       for name in tag.get_text(' ', strip=True).split('|')}
            if 'Rhodium Group' not in authors:
                continue
        url = feed.article(urljoin(feed.index, card.get('href', '')))
        title, stamp = card.select_one(heading), card.select_one(day_selector)
        if not (url and title and stamp):
            continue
        match = re.fullmatch(day_pattern, ' '.join(stamp.get_text(' ', strip=True).split()))
        if not match:
            continue
        first, second, year = match.groups()
        day, month = (first, second) if feed.key == 'kuveyt_portfoy' else (second, first)
        if month in months:
            yield title.get_text(' ', strip=True), url, None, date(int(year), months.index(month)+1, int(day)), 'day', None


def allin_episode_rows(feed, raw):
    soup = BeautifulSoup(raw, 'html.parser')
    if not soup.title or soup.title.get_text(strip=True) != 'All-In - Episodes':
        raise ValueError('unexpected_episode_index')
    for anchor in soup.select('.uppercase.font-bold > a[href]', limit=60):
        url = feed.article(anchor['href'])
        stamp = anchor.parent.find_previous_sibling('div', class_='mt-2')
        if not url or not stamp:
            continue
        day = re.fullmatch(r'\[\s*(\d{1,2}/\d{1,2}/\d{4})\s*\]', stamp.get_text(' ', strip=True))
        if day:
            video_id = urlsplit(url).path.rsplit('/', 1)[1]
            yield (anchor.get_text(' ', strip=True), f'https://www.youtube.com/watch?v={video_id}',
                   None, datetime.strptime(day[1], '%m/%d/%Y').date(), 'day', None)


def sohu_author_rows(feed, raw):
    soup = BeautifulSoup(raw, 'html.parser')
    assignment = 'window.blockRenderData = '
    script = next((tag.string for tag in soup.find_all('script')
                   if (tag.string or '').startswith(assignment)), None)
    if not soup.title or soup.title.get_text(strip=True) != '数据要素社的个人主页' or not script:
        raise ValueError('unexpected_publisher_profile')
    page, _ = json.JSONDecoder().raw_decode(script[len(assignment):])
    for key, section in page.items():
        if not key.startswith('FeedSlideloadAuthor_'):
            continue
        for item in section['param']['data2']['list'][:60]:
            if item.get('authorId') != 121394207 or item.get('contentType') != 2:
                continue
            link = urlsplit(urljoin(feed.index, item['url']))._replace(query='', fragment='')
            url = feed.article(link.geturl())
            millis = item.get('postTime')
            if (type(item.get('id')) is int and url == f'https://www.sohu.com/a/{item["id"]}_121394207'
                    and type(millis) is int and 946684800000 <= millis <= 4102444800000):
                published = datetime.fromtimestamp(millis / 1000, timezone.utc)
                yield (item['title'], url, published, published.astimezone(feed.time_zone).date(), 'second', None)


def surveillance_rows(feed, raw):
    soup = BeautifulSoup(raw, 'html.parser')
    script = soup.select_one('script#__NEXT_DATA__[type="application/json"]')
    props = json.loads(script.string)['props']['pageProps']
    if props['playlist']['Id'] != '9739700c-72c3-4176-ae55-ae27003e2b96':
        raise ValueError('unexpected_bloomberg_playlist')
    for item in props['playlistPage']['Clips'][:60]:
        url = feed.article(item['PublishedUrl'])
        stamp = item['PublishedUtc']
        if url and re.fullmatch(r'\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z', stamp):
            published = datetime.fromisoformat(stamp)
            yield item['Title'], url, published, published.date(), 'second', None


def meta_interview_rows(feed, raw):
    soup = BeautifulSoup(raw, 'html.parser')
    canonical = soup.select_one('link[rel="canonical"][href]')
    heading = soup.select_one('h1')
    posted = soup.select_one('meta[property="article:published_time"][content]')
    transcript = soup.find('a', href=META_INTERVIEW_TRANSCRIPT)
    if not (canonical and heading and posted and transcript and feed.article(canonical['href']) == feed.index):
        raise ValueError('unexpected_meta_interview_page')
    title = heading.get_text(' ', strip=True)
    if title != 'A Conversation with Mark Zuckerberg, Patrick Collison and Tyler Cowen':
        raise ValueError('unexpected_meta_interview_title')
    # Keep the publication day as displayed in the dated newsroom URL.
    published = datetime.fromisoformat(posted['content'])
    if published.tzinfo is None or published.date() != date(2019, 11, 25):
        raise ValueError('unexpected_meta_interview_day')
    yield title, feed.index, published, date(2019, 11, 25), 'second', None


def institutional_index_rows(feed, raw):
    soup = BeautifulSoup(raw, 'html.parser')
    if feed.key == 'haver_economy':
        if not soup.title or soup.title.get_text(strip=True) != 'Economy in Brief - Haver Analytics':
            raise ValueError('unexpected_haver_index')
        for a in soup.select('a[href^="/articles/"]', limit=90):
            title = a.get_text(' ', strip=True)
            stamp = a.find_previous_sibling('div', class_='text-sm')
            url = feed.article(urljoin(feed.index, a['href']))
            if url and title and stamp:
                day = re.search(r'\|\s*([A-Z][a-z]{2} \d{1,2} \d{4})$', stamp.get_text(' ', strip=True))
                if day:
                    yield title, url, None, datetime.strptime(day[1], '%b %d %Y').date(), 'day', None
    else:
        if not soup.title or not soup.title.get_text(strip=True).endswith('| Gartner'):
            raise ValueError('unexpected_gartner_index')
        for a in soup.select('a[href^="/en/newsroom/press-releases/"]', limit=60):
            values = list(a.stripped_strings)
            if len(values) < 2:
                continue
            category, sep, posted = values[0].partition('|')
            if not sep or category.strip() not in ('Press Release', 'Announcement'):
                continue
            title_index = 1 if posted.strip() else 2
            day = posted.strip() or values[1]
            url = feed.article(urljoin(feed.index, a['href']))
            if url and len(values) > title_index and re.fullmatch(r'[A-Z][a-z]{2} \d{1,2}, \d{4}', day):
                yield values[title_index], url, None, datetime.strptime(day, '%b %d, %Y').date(), 'day', None


def parse(feed, raw):
    rows = []
    if feed.key == 'pxs_research':
        soup = BeautifulSoup(raw, 'html.parser')
        for card in soup.select('.home-changes a.change-card[href]', limit=20):
            url = feed.article(urljoin(feed.index, card['href']))
            title, stamp = card.find('b'), card.find('time', datetime=True)
            if url and title and stamp:
                date_text = stamp['datetime']
                if re.fullmatch(r'\d{4}-\d{2}-\d{2}(?:T\d{2}:\d{2}:\d{2}(?:\.\d+)?Z)?', date_text):
                    rows.append((title.get_text(' ', strip=True), url, None,
                                 date.fromisoformat(date_text[:10]), 'day', None))
    elif feed.key in ('rhodium_cim', 'kuveyt_portfoy'):
        rows.extend(publisher_notice_rows(feed, raw))
    elif feed.key == 'allin_episodes':
        rows.extend(allin_episode_rows(feed, raw))
    elif feed.key == 'sohu_data_elements':
        rows.extend(sohu_author_rows(feed, raw))
    elif feed.key == 'bloomberg_surveillance':
        rows.extend(surveillance_rows(feed, raw))
    elif feed.key == 'meta_collison_interview':
        rows.extend(meta_interview_rows(feed, raw))
    elif feed.key in ('haver_economy', 'gartner_newsroom'):
        rows.extend(institutional_index_rows(feed, raw))
    elif feed.types == ('application/json',):
        payload = json.loads(raw)
        if payload.get('header', {}).get('success') is not True:
            raise ValueError('feed_api_error')
        records = payload['result']['records']
        if not isinstance(records, list) or len(records) > 500:
            raise ValueError('invalid_feed_window')
        for item in records:
            url = feed.article(item['link'])
            if url:
                # Both locales use the same official release number. Never match by title/date.
                key = re.fullmatch(feed.link_path, urlsplit(url).path).group(1)
                rows.append((item['title'], url.rstrip('/') + '/', None,
                             date.fromisoformat(item['date']), 'day', key))
    else:
        if b'\x00' in raw or re.search(br'<!\s*(?:DOCTYPE|ENTITY)', raw, re.I):
            raise ValueError('unsafe_xml')
        tree = ElementTree.fromstring(raw)
        if tree.tag != 'rss' or tree.find('channel') is None:
            raise ValueError('unexpected_rss_structure')
        if feed.rss_title and tree.findtext('./channel/title', '').strip().casefold() != feed.rss_title.casefold():
            raise ValueError('unexpected_rss_title')
        for item in tree.findall('./channel/item')[:100]:
            url = feed.article(item.findtext('link'))
            if url:
                instant, day, precision = rss_date(item.findtext('pubDate'))
                if feed.rss_day_only:
                    if day is None:
                        raise ValueError('missing_feed_item_date')
                    instant, precision = None, 'day'
                rows.append((item.findtext(feed.rss_item_title), url, instant, day, precision, None))
    unique = {}
    for title, url, instant, day, precision, key in rows:
        if not isinstance(title, str) or not title.strip() or len(title) > 1000:
            raise ValueError('invalid_feed_title')
        unique.setdefault(url, dict(title=title, url=url, published_at=instant, page_date=day,
                                    precision=precision, release_key=key))
    if not unique:
        raise ValueError('no_supported_feed_items')
    return list(unique.values())
