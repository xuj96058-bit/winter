"""Identify open-ended requests for individual stock ideas across research entry points."""
import re


_STOCKS = re.compile(r"股票|個股|个股|哪[些隻只支]股|(?:科技|金融|能源|醫療|医疗|半導體|半导体)股|\b(?:stocks?|equities|share picks?)\b", re.I)
_REGIONAL_STOCKS = re.compile(r"美股|港股|台股|日股|滬股|沪股|深股|[Aa]股")
_PICKS = re.compile(r"推[薦荐介]|[選选]股|[篩筛][選选]|哪[些隻只支]|值[得不].{0,5}[買买]|[買买]什[麼么麽]")
_STOCK_MODIFIER = re.compile(
    r"(?:股票型?|美股|港股|個股|个股)\s*(?:市場|市场|大[盤盘]|指[數数]|基金|ETF)|"
    r"\b(?:stocks?|equities|equity)\s+(?:market|index|indices|funds?|etfs?)\b", re.I)
_IDEAS = re.compile(
    r"推[薦荐介]|看好|[關关]注|留意|觀察名單|观察名单|[選选]股|[篩筛][選选]|投[資资](?:方向|[機机][會会]|建[議议])|"
    r"(?:哪[些個个一隻只]|什[麼么麽]).{0,8}(?:股|可[買买]|值得)|值得.{0,5}[買买投]|"
    r"\b(?:recommend\w*|picks?|ideas?|opportunit(?:y|ies)|watchlist|shortlist|screen|suggest\w*|"
    r"(?:which|what)\s+(?:\w+\s+){0,3}(?:stocks?|equities)|(?:stocks?|equities)\s+to\s+(?:watch|buy|research))\b",
    re.I)
_FUND_ONLY = re.compile(
    r"(?:只|僅|仅).{0,5}(?:ETF|基金)|(?:不(?:要|看|用|選|选)|排除).{0,3}(?:股票|個股|个股)|"
    r"\b(?:etfs?|funds?)\s+only\b|\b(?:only\s+(?:\w+\s+){0,2}(?:etfs?|funds?)|(?:no|exclude|excluding|without)\s+(?:individual\s+)?stocks?)\b",
    re.I)


def is_stock_discovery(question):
    if _FUND_ONLY.search(question):
        return False
    terms = _STOCK_MODIFIER.sub(" ", question)
    return bool((_STOCKS.search(terms) and _IDEAS.search(terms))
                or (_REGIONAL_STOCKS.search(terms) and _PICKS.search(terms)))
