"""Resolve public A2 collection scopes without a model or external requests."""
import re
from dataclasses import dataclass
from unicodedata import normalize

from sqlalchemy import text

from app.alert_sources import BLOOMBERG_PODCASTS

from app.crawler_sec import BY_NUMBER
from app.crawler_source_reviews import REVIEWED_BLOCKERS, REVIEW_ALIASES
from app.disclosure_browser import BROKERS
from app.monitoring_status import SOURCES
from app.source_catalog import load_manifest


@dataclass(frozen=True)
class Scope:
    kind: str
    key: object
    label: str


INSTITUTIONS = {
    'eia': ('美国能源信息署', '美國能源資訊署', 'energy information administration'),
    'treasury': ('美国财政部', '美國財政部', 'us treasury', 'treasury'),
}
PERSON_SOURCES = {
    'ecb': ('欧洲央行', '歐洲央行', 'european central bank'),
    'fed': ('美联储', '美聯儲', 'federal reserve'),
    'trump': ('特朗普档案', '川普档案', 'trump archive'),
}
COMPANY_ALIASES = {
    'APO': ('阿波罗',), 'JPM': ('摩根大通', '小摩', 'jpmorgan'),
    'UBS': ('瑞银',), 'GS': ('高盛',), 'MS': ('摩根士丹利', '大摩'),
    'BCS': ('巴克莱',), 'BLK': ('贝莱德', '貝萊德'),
    'DB': ('德意志银行', '德银'), 'C': ('花旗', '花旗集团'),
    'ASML': ('阿斯麦', '艾司摩爾'), 'BAC': ('美国银行', '美國銀行'),
    'BNY': ('纽约梅隆银行', '紐約梅隆銀行', 'BK'), 'TSM': ('台積電', '台积电', 'tsmc'),
    'AB': ('联博', '聯博'), 'NMR': ('野村控股', 'Nomura'), 'KKR': ('KKR 全球宏观',),
    'SPCX': ('太空探索技术公司', 'Space Exploration Technologies'),
    'NVDA': ('英伟达', '英偉達', '輝達', '辉达', 'nvidia'),
    'TSLA': ('特斯拉',), 'IBM': ('国际商业机器',),
    'LRCX': ('泛林集团',), 'CME': ('芝商所',),
}
PERSON_ALIASES = {
    'barr': ('barr', '巴尔', '巴爾'),
    'lagarde': ('lagarde', '拉加德'),
    'trump': ('trump', '特朗普', '川普', '川朗普'),
    'bowman': ('bowman', '鲍曼', '鮑曼'),
}
IMF_REGIONS = {
    'CHN': r'中国|中國|\b(?:chn|china|prc)\b',
    'USA': r'美国|美國|\b(?:usa|united states)\b',
    'HKG': r'香港|\b(?:hkg|hong kong)\b',
    'JPN': r'日本|\b(?:jpn|japan)\b',
    'GBR': r'英国|英國|\b(?:gbr|uk|united kingdom)\b',
    'DEU': r'德国|德國|\b(?:deu|germany)\b',
    'FRA': r'法国|法國|\b(?:fra|france)\b',
    'IND': r'印度|\b(?:ind|india)\b',
}
IMF_MEASURES = {
    'PCPIPCH': r'通胀|通脹|通膨|\b(?:inflation|cpi|pcpipch)\b',
    'LUR': r'失业率|失業率|\b(?:unemployment|lur)\b',
    'GGXWDG_NGDP': r'政府.*(?:债务|債務|负债|負債)|公债|公債|\b(?:debt|ggxwdg_ngdp)\b',
    'NGDP_RPCH': r'gdp\s*(?:增速|增长|增長|growth)|经济增速|經濟增速|\bngdp_rpch\b',
}
FORM = re.compile(r'(?<![a-z0-9])(?:form\s*)?(13f-(?:hr|nt)(?:/a)?|(?:schedule|sc) 13[dg](?:/a)?|x-17a-5(?:/a)?|40-app(?:/a)?|4/a|10-[kq](?:/a)?|20-f(?:/a)?|40-f(?:/a)?|[68]-k(?:/a)?)(?![a-z0-9])|form\s*4(?![a-z0-9/])')
RELATED_ALIASES = {14:('罗伯特·弗里德兰','Robert Friedland'),26:('双线资本','DoubleLine'),
    27:('Atreides','加文·贝克'),31:('Michael Burry','Michael J. Burry','迈克尔·伯里','麥可·貝瑞','Scion'),
    35:('城堡证券','Citadel Securities'),40:('橋水','Bridgewater'),
    41:('太平洋投资管理','Pacific Investment Management'),54:('安联环球投资','安聯環球投資','AllianzGI'),
    55:('瀚亚投资','瀚亞投資','Eastspring'),65:('Citadel Advisors','Ken Griffin','肯·格里芬','Citadel'),
    70:('Chamath','帕利哈皮蒂亚'),83:('马斯克','馬斯克','Elon Musk')}
SEC = re.compile(r'^(?:(?:查询|查詢|看看|列出|最近|最新|已采集的|已採集的)\s*)*'
                 r'(?:sec|edgar)(?![a-z0-9])')
CATALOG_NUMBER = re.compile(r'(?:第\s*(\d{1,2})\s*(?:项|項|号|號)|(?:来源|來源)\s*#\s*(\d{1,2}))(?!\d)')
GENERAL = re.compile(
    r'(?:^(?:a2\s*)?(?:目前|现在|現在|最近|最新|刚刚|剛剛|今天|这次|這次)?\s*'
    r'(?:新增|抓取|采集|採集|抓到|抓了|爬到|爬了|入库|入庫|有什么|有什麼)|'
    r'^(?:给我|給我|看看|列出)\s*(?:a2\s*)?(?:最近|最新|已采集|已採集|新增)|'
    r'^(?:最近|最新)?\s*(?:原文|來源|来源)(?:链接|連結)?$)'
)


def matches(question, terms):
    for term in terms:
        if not term:
            continue
        term = normalize('NFKC', term).casefold().strip()
        if not term:
            continue
        # Treat Latin names and tickers as whole tokens, including beside Chinese.
        start = r'(?<![a-z0-9])' if term[0].isascii() and term[0].isalnum() else ''
        end = r'(?![a-z0-9])' if term[-1].isascii() and term[-1].isalnum() else ''
        yield from re.finditer(start + re.escape(term) + end, question)


def macro_filters(question):
    query = normalize('NFKC', question).casefold()
    query = re.sub(r'(?:中国|中國)\s*香港', '香港', query)
    countries = [code for code, pattern in IMF_REGIONS.items() if re.search(pattern, query)]
    indicators = [code for code, pattern in IMF_MEASURES.items() if re.search(pattern, query)]
    if 'GGXWDG_NGDP' not in indicators and 'NGDP_RPCH' not in indicators and re.search(r'gdp', query):
        indicators.append('NGDP_RPCH')
    return countries, indicators


def resolve(conn, question):
    """Return matched scopes, preferring long labels over overlapping short ones."""
    query = normalize('NFKC', question).casefold()
    found = []

    def add(scope, aliases):
        found.extend((m.start(), m.end(), scope) for m in matches(query, aliases))

    for key, aliases in INSTITUTIONS.items():
        add(Scope('institution', key, 'EIA' if key == 'eia' else '美国财政部'), (key, *aliases))
    add(Scope('macro', 'imf', 'IMF WEO'),
        ('IMF', '国际货币基金组织', '國際貨幣基金組織', 'WEO', '世界经济展望', '世界經濟展望'))
    add(Scope('alerts', 'fed_policy', '美联储货币政策公告'),
        ('美联储货币政策', '美聯儲貨幣政策', '美联储政策公告', 'fomc', 'fed monetary policy'))
    add(Scope('alerts', 'eia_today', 'EIA Today in Energy'),
        ('EIA 快讯', 'EIA 快訊', 'Today in Energy', '美国能源信息署快讯', '美國能源資訊署快訊'))
    add(Scope('alerts', 'ecb_press', 'ECB 快讯'), ('ECB 快讯','欧洲央行公告','歐洲央行公告'))
    add(Scope('alerts', 'hkma_en', '港金管局英文公告'),
        ('HKMA', '港金管局', '香港金管局', '香港金融管理局', '金管局英文'))
    add(Scope('alerts', 'hkma_zh', '港金管局繁中公告'),
        ('港金管局中文', '香港金管局中文', '香港金融管理局中文', '金管局繁中', 'HKMA 中文'))
    for key, source_id, _ in SOURCES:
        names = PERSON_SOURCES[key]
        add(Scope('person_source', source_id, names[0]), (key, *names) if key != 'trump' else names)
    people = conn.execute(text('SELECT person_id,name_original,name_zh,aliases FROM people')).mappings()
    for row in people:
        original = row['name_original']
        extra = PERSON_ALIASES.get(original.casefold().split()[-1], ())
        add(Scope('person', row['person_id'], row['name_zh'] or original), (original, row['name_zh'], *(row['aliases'] or []), *extra))

    entries = {entry['number']: entry for entry in load_manifest()['entries']}
    broker_sources = {broker.number: (key, broker) for key, broker in BROKERS.items()}
    scopes = {}
    for number, entry in entries.items():
        filer = BY_NUMBER.get(number)
        label = entry['name']
        if filer:
            scope = Scope('filings', number, label)
            ticker = filer.ticker
            aliases = (label, filer.filer_name, *RELATED_ALIASES.get(number,()), *COMPANY_ALIASES.get(ticker, ()))
            if ticker and (len(ticker)>1 or re.search(r'(?<![A-Za-z0-9])C(?![A-Za-z0-9])', question)):
                aliases += (ticker,)
        elif number in (2, 49):
            scope = Scope('filings', None, 'SEC Form 4') if number == 2 else Scope('institution', 'eia', 'EIA')
            aliases = ()  # The form parser and institutional aliases handle these two rows.
        elif number == 28:
            scope, aliases = Scope('macro', 'imf', 'IMF WEO'), ()
        elif number in broker_sources:
            key, broker = broker_sources[number]
            short_name = {'guotai_haitong': '国泰海通', 'tianfeng_securities': '天风', 'guosen_securities': '国信'}[key]
            scope, aliases = Scope('alerts', key, label), (label, broker.code, short_name)
        elif number in REVIEWED_BLOCKERS:
            scope = Scope('reviewed_blocker', number, label)
            aliases = (label, *REVIEW_ALIASES.get(number, ()))
        elif number == 79:
            scope, aliases = Scope('alerts', 'fraunhofer_ipt', label), (label, 'Fraunhofer')
        elif number == 60:
            scope, aliases = Scope('alerts', 'macrovoices', label), (label, 'MacroVoices')
        elif number == 16:
            scope, aliases = Scope('alerts', 'zerohedge_rss', label), (label, 'Zero Hedge')
        elif number == 18:
            scope, aliases = Scope('alerts', 'macro_roundup', label), (label, 'Macro Roundup', 'Edward Conard', 'Ed Conard')
        elif number == 11:
            scope, aliases = Scope('alerts', 'allin_episodes', label), (label, 'All-In', 'All In Podcast')
        elif number == 22:
            scope, aliases = Scope('alerts', 'a16z_show', label), (label, 'The a16z Show', 'Andreessen Horowitz')
        elif number == 81:
            scope, aliases = Scope('alerts', 'sohu_data_elements', label), (label, '數據要素社')
        elif number == 84:
            scope, aliases = Scope('alerts', 'meta_collison_interview', label), (
                label, 'Patrick Collison', 'Meta Patrick Collison', 'Meta Collison 访谈', 'Meta Collison 訪談')
        elif number == 12:
            scope, aliases = Scope('alert_group', BLOOMBERG_PODCASTS, label), (label, '彭博')
            add(Scope('alerts', 'bloomberg_odd_lots', 'Bloomberg · Odd Lots'), ('Odd Lots', 'Bloomberg Odd Lots'))
            add(Scope('alerts', 'bloomberg_surveillance', 'Bloomberg · Surveillance'),
                ('Bloomberg Surveillance', 'Surveillance'))
        elif number == 3:
            scope, aliases = Scope('alerts', 'haver_economy', label), (label, 'Haver', 'Economy in Brief')
        elif number == 62:
            scope, aliases = Scope('alerts', 'gartner_newsroom', label), (label, '高德纳', '高德納', 'Gartner Newsroom')
        elif number == 44:
            scope, aliases = Scope('alerts', 'bcg_podcast', label), (label, 'BCG', '波士顿咨询', 'The So What from BCG')
        elif number == 45:
            scope, aliases = Scope('alerts', 'rhodium_cim', label), (label, 'Rhodium', '荣鼎', '榮鼎', 'Clean Investment Monitor')
        elif number == 52:
            scope, aliases = Scope('alerts', 'kuveyt_portfoy', label), (label, 'Kuveyt Türk', 'Kuveyt Turk', 'Kuveyt Türk Portföy')
        elif number == 78:
            scope, aliases = Scope('alerts', 'mckinsey_podcast', label), (label, '麦肯锡', '麥肯錫')
        elif number == 80:
            scope, aliases = Scope('alerts', 'pxs_research', label), (label, 'PXS')
        else:
            scope = Scope('candidate' if entry['original']['reference_url'] else 'missing_url', number, label)
            aliases = (label,)
        scopes[number] = scope
        add(scope, aliases)

    form_match = FORM.search(query)
    form = (form_match.group(1) or '4').upper() if form_match else None
    numbered = CATALOG_NUMBER.search(query)
    if numbered:
        number = int(numbered.group(1) or numbered.group(2))
        scope = scopes.get(number, Scope('unknown_number', number, f'第 {number} 项'))
        return [scope], '4' if number == 2 else form

    spans = []
    scopes = []
    for start, end, scope in sorted(found, key=lambda item: item[0] - item[1]):
        if any(start >= left and end <= right for left, right in spans):
            continue
        spans.append((start, end))
        if scope not in scopes:
            scopes.append(scope)
    if not scopes:
        if SEC.search(query) or (form and re.match(r'^(?:(?:最近|最新|查询|查詢|看看|列出)\s*)*form\s*4', query)):
            scopes = [Scope('filings', None, 'SEC 申报')]
        elif GENERAL.search(query):
            scopes = [Scope('all', None, '全部已采集来源')]
    return scopes, form
