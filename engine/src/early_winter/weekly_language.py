"""Presentation of archived market metadata for English weekly publications."""
import re


def chinese(zh, en):
    return zh


def english(zh, en):
    return en


def language_text(output_language):
    if output_language not in ("en", "zh-Hant"):
        raise ValueError("Unsupported report language")
    return english if output_language == "en" else chinese


# Only Winter's own display names and acquisition messages are localized.
# Published source titles and source excerpts retain their original wording.
MARKET_NAMES = {
    "標普 500": "S&P 500", "標普 500 ETF（SPY）": "SPDR S&P 500 ETF (SPY)",
    "納斯達克 100": "Nasdaq 100", "羅素 2000": "Russell 2000", "恒生指數": "Hang Seng Index",
    "日經 225": "Nikkei 225", "歐元區 STOXX 50": "EURO STOXX 50",
    "美國兩年期國債收益率": "US 2-year Treasury yield", "美國十年期國債收益率": "US 10-year Treasury yield",
    "美國十年期通脹保值國債實質收益率": "US 10-year TIPS real yield", "美國高收益債期權調整利差": "US high-yield option-adjusted spread",
    "美國高收益企業債 ETF（HYG）": "iShares US high-yield corporate bond ETF (HYG)",
    "歐元兌美元": "EUR/USD", "美元兌日圓": "USD/JPY", "WTI 原油近月期貨": "Front-month WTI crude futures",
    "黃金近月期貨": "Front-month gold futures", "美國財政部": "US Treasury",
    "點": "points", "億美元": "USD 100 million", "USD/桶": "USD/barrel", "USD/金衡盎司": "USD/troy oz",
    "新聞庫": "News archive", "未具名序列": "Unnamed series",
    "僅採用截止週五及之前的行情。歷史序列為回溯取得，未經當時發布版本驗證。":
        "Market data are limited to Friday and earlier. Historical observations were retrieved retrospectively and were not verified against their original publication vintages.",
    "本機新聞庫暫時無法讀取。": "The local news archive could not be read.",
    "一組外部來源無法取得，保留可核實的其餘資料。": "One external source group was unavailable. Other verifiable material was retained.",
    "聯儲局部分講稿未能核實日期或正文。": "The date or text of some Federal Reserve speeches could not be verified.",
}
for sector, name in {
    "能源":"Energy", "原材料":"Materials", "工業":"Industrials", "非必需消費":"Consumer discretionary",
    "必需消費":"Consumer staples", "醫療":"Health care", "金融":"Financials", "資訊科技":"Technology",
    "通訊服務":"Communication services", "公用事業":"Utilities", "房地產":"Real estate",
}.items():
    MARKET_NAMES["美股" + sector + " ETF"] = "US " + name + " ETF"


def market_text(value):
    return MARKET_NAMES.get(value, value)


def gap_text(value):
    if value in MARKET_NAMES:
        return MARKET_NAMES[value]
    patterns = (
        (r"(.+)（([^（）]+)）：本機缺少這段期間的完整觀測。", "Complete local observations are unavailable for {1}."),
        (r"(.+)（([^（）]+)）：來源沒有兩個可核對的週末收盤值。", "Two verifiable weekly closes are unavailable for {1}."),
        (r"(.+)（([^（）]+)）：公開來源未取得有效觀測（(.+)）。", "Public observations for {1} could not be verified ({2})."),
        (r"(.+) 的本機存檔未涵蓋這一整週。", "The local {0} archive does not cover the entire week."),
        (r"(.+) 公告索引未能讀取（(.+)）。", "The {0} release index could not be read ({1})."),
        (r"(.+) (\d{4}-\d{2}-\d{2}) 公告未能核實（(.+)）。", "The {0} release dated {1} could not be verified ({2})."),
        (r"(.+) 未有完整的本機來源存檔。", "No complete local source archive for {0}."),
        (r"(.+) 原始文件未能核實（(.+)）。", "The original {0} document could not be verified ({1})."),
        (r"(.+) 的當週原文未完整封存。", "The original {0} material was not fully archived for this week."),
        (r"(.+) 無法取得適用於本週的具名解讀。", "No attributable {0} commentary was available for this week."),
    )
    for pattern, message in patterns:
        if match := re.fullmatch(pattern, value):
            return message.format(*match.groups())
    return value

