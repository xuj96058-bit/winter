"""Explicit findings for catalog entries that do not have a usable collector."""

REVIEWED_BLOCKERS = {
    6: ('permission_required', '港交所网站条款限制程序化访问。待确认获准的 DI 数据接口或授权导出。',
        'https://www.hkex.com.hk/Global/Exchange/Terms-of-Use?sc_lang=en'),
    9: ('permission_required', 'FUNDA 条款要求系统化采集取得书面许可。', 'https://funda.ai/terms'),
    10: ('permission_required', 'SemiWiki 有公开 RSS，发布方对内容使用有单独限制，暂未入库。',
         'https://semiwiki.com/semiwiki-legal-and-sponsor-disclosure/'),
    23: ('permission_required', 'Bianco 研究入口需要登录。公开 Rational Dissent 订阅的托管规则跳转到网页，待发布方提供适用的订阅入口。',
         'https://www.biancoresearch.com/search-results/'),
    24: ('permission_required', '已核对 Peter Berezin 的 BCA 作者页。BCA 研究材料需取得书面许可。',
         'https://www.bcaresearch.com/marketing/disclaimer-0'),
    32: ('permission_required', 'SemiAnalysis 条款限制系统化或自动采集；保留发布方入口。',
         'https://semianalysis.com/terms-and-conditions/'),
    39: ('account_required', '官网的实时评论和交易资讯属于 Private Access 会员服务。', None),
    74: ('permission_required', 'Bernstein 官网条款限制未经许可的自动抓取。研究数据接入需获准。',
         'https://www.bernsteinresearch.com/brweb/Public/DisplayContent.aspx?c=Terms_Of_Use&f=1'),
    75: ('permission_required', 'Seeking Alpha 对自动下载和索引有限制，暂未接入。',
         'https://about.seekingalpha.com/terms'),
    76: ('client_access_required', '原 TS Lombard 官网已转到 GlobalData，研究产品由其提供。', None),
    29: ('candidate_needs_confirmation', '已找到海通国际署名 Jeff Pu, CFA 的公开研报入口。与 INVESTAT 标签的对应关系仍待核对，研报存储和分发须获许可。',
         'https://equities.htisec.com/app/public-research/report-view-direct?_S=U2U4dV0urU6cTVWKdRa&language=en'),
    42: ('official_api_required', 'X 官方嵌入接口已核对原帖的作者名与账号 @quinnoutlook。持续采集仍需获准的 X 官方接口。',
         'https://x.com/en/tos'),
    43: ('official_api_required', 'X 官方嵌入接口已核对原帖的作者名与账号 @ScrooogeUncle。持续采集仍需获准的 X 官方接口。',
         'https://x.com/en/tos'),
    53: ('candidate_needs_confirmation', '已找到 KGI 香港和新加坡的官方财富管理入口。两地均有此业务，需用 INVESTAT 原始文章标题或页眉地区确认栏目。',
         'https://www.kgi.com/en/about-page/kgis'),
    63: ('source_url_missing', '公开搜索未找到能对应「财报tracker」标签的原作者。需要 INVESTAT 中一篇带标题和署名的文章，或原始账号主页。', None),
    71: ('source_url_missing', '公开结果中有多位金融领域作者名为 Florian。需要 INVESTAT 文章里的完整姓名、机构或原发账号。', None),
}
REVIEWED_SOURCE_ENTRIES = {
    23: 'https://podcasts.apple.com/ca/podcast/rational-dissent/id6794454429',
    24: 'https://www.bcaresearch.com/strategists/peter-berezin',
    42: 'https://x.com/quinnoutlook',
    43: 'https://x.com/ScrooogeUncle',
    76: 'https://www.globaldata.com/tslombard/',
}
REVIEW_ALIASES = {
    6: ('港交所权益披露', '港交所權益披露'),
    42: ('Quinn', 'Quinn政經瞭望', 'quinnoutlook'),
    43: ('Uncle Scrooge', 'ScrooogeUncle'),
    53: ('KGI 财富管理', 'KGI 財富管理', '凯基私人财富', '凱基私人財富'),
    63: ('財報tracker', '财报 tracker', '財報 tracker'),
}
REVIEW_LINKS = {
    29: (
        ('海通国际 · Jeff Pu 署名报告',
         'https://equities.htisec.com/app/public-research/report-view-direct?_S=U2U4dV0urU6cTVWKdRa&language=en'),
        ('海通国际 · 资料使用条件', 'https://www.htisec.com/zh-cn/disclaimers'),
    ),
    42: (
        ('Quinn · X 原始账号', 'https://x.com/quinnoutlook'),
        ('Quinn · 已核对署名的原帖', 'https://x.com/quinnoutlook/status/2123598375744688383'),
    ),
    43: (
        ('Uncle Scrooge · X 原始账号', 'https://x.com/ScrooogeUncle'),
        ('Uncle Scrooge · 已核对署名的原帖', 'https://x.com/ScrooogeUncle/status/2121072330927726936'),
    ),
    53: (
        ('KGI 香港 · 官网', 'https://www.kgi.com.hk/en/why-kgis/hong-kong'),
        ('KGI 新加坡 · 财富管理官网', 'https://www.kgieworld.sg/wm/'),
    ),
}


def review_links(number):
    return [{'label': label, 'url': url} for label, url in REVIEW_LINKS.get(number, ())]


REVIEWED_BLOCKERS.update({
    number: ('official_api_required', '此项是 X 账号，待配置获准的官方接口；现保留原账号链接。',
             'https://x.com/en/tos')
    for number in (7,8,17,20,72)
})
REVIEWED_BLOCKERS.update({
    number: ('permission_required', '此刊由 Substack 托管，平台条款限制自动抓取，保留发布方入口。',
             'https://substack.com/tos')
    for number in (15, 19, 30, 36, 46)
})
