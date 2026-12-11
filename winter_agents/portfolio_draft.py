"""Reviewable preset for a weekly rotation across Winter's eleven US sector ETFs."""
import re
import unicodedata

from .a1 import SECTORS
from .output_language import wording


METHOD = "qlib_sector_rotation_v1"
STRATEGIES = ("ranked_top3", "equal_hold", "equal_weekly")
PRESET = ("用 Qlib 回測 11 隻美國板塊 ETF，每週按過去 20 個交易日升幅選最強 3 隻，與全部等權持有比較。",
          "Backtest the 11 US sector ETFs with Qlib. Each week select the top 3 by 20-session momentum "
          "and compare with equal-weight buy and hold.")


def make_spec():
    return {"kind": METHOD, "universe": sorted(SECTORS), "lookback_sessions": 20, "top_k": 3,
            "rebalance": "weekly", "weight": "equal", "execution": "next_open", "initial_cash": 100000,
            "commission_bps": 5, "slippage_bps": 5, "comparisons": list(STRATEGIES[1:])}


def validate_spec(spec):
    if spec != make_spec():
        raise ValueError("組合條件與已支援的板塊輪動規格不符。 / Unsupported sector rotation specification.")
    return spec


def is_request(text):
    universe = re.search(r"(?:板[塊块]|行[業业])\s*(?:ETF|輪動|轮动)|(?:十一|11)\s*(?:隻|只|個|个)?\s*(?:美[國国股])?(?:板[塊块]|行[業业])|"
                         r"\bsector\s+(?:ETFs?|rotation)\b", text, re.I)
    ranking = re.search(r"輪動|轮动|最[強强弱]|[排前首][名三\d]|等[權权]|\b(?:rotation|top|strongest|rank|equal.weight)\b", text, re.I)
    return bool(universe and ranking)


# The ready draft covers the supported preset only. Preserve unknown words for
# clarification so a different lookback, weighting, filter or date cannot vanish.
_WORDS = re.compile(
    r"幫我把\s*qlib\s*接入\s*winter\s*的策略開發部門|"
    r"美國|美股|過去|最近|一個月|20\s*(?:個)?\s*(?:交易)?[日天]|二十\s*(?:個)?\s*(?:交易)?[日天]|"
    r"每週|每星期|週末|每周|"
    r"全部|所有|等權重?|持有|買入|買進|持倉|最強|升幅|漲幅|最高|排名|首|前|"
    r"板塊|行業|板塊輪動|輪動|基金|實測|回測|測試|組合|動能|"
    r"扣除(?:交易)?成本(?:後)?|扣(?:交易)?成本後|表現|收益|回報|"
    r"比較|對比|有什[麼麽]分別|有甚麼分別|有什[麼麽]不同|有甚麼不同|看看|"
    r"策略開發部門?|請問|幫我|請|那你|我想|先用|從|用|按|以|選擇|選出|揀|選|取|"
    r"最強的|各|隻|只|個|名|大|的|和|與|及|跟|把|再|並|同|"
    r"(?a:\b(?:qlib|etfs?|u\.?s\.?|us|american|sector|rotation|sectors|"
    r"backtest|test|run|compare|against|with|to|vs|versus|use|using|select|pick|hold|holding|"
    r"buy|and|all|equal|equally|weighted|weight|strongest|top|highest|by|"
    r"one.month|20.session[s]?|20.day[s]?|momentum|return[s]?|past|the|each|every|week|weekly|"
    r"after (?:trading )?(?:costs|fees)|please)\b)|[\s,，。.!！?？、:：\-]+",
    re.I)
_TRADITIONAL = str.maketrans("帮块轮动国对权后测实强涨选与较个业门开见过间资买请选择",
                             "幫塊輪動國對權後測實強漲選與較個業門開見過間資買請選擇")
_COUNTS = re.compile(
    r"(?:十一|(?<!\d)11)\s*(?:隻|只|個)?\s*(?=(?:美國|美股)?(?:板塊|行業))|"
    r"(?a:\b(?:11|eleven)\s+(?=(?:(?:US|U\.S\.|American)\s+)?sector\b))|"
    r"(?:最強|最高|首|前)\s*(?:的)?\s*(?:3(?!\d)|三(?!十))|"
    r"(?a:\b(?:the\s+)?(?:top|strongest)\s+(?:3|three)\b)|"
    r"(?a:\b(?:the\s+)?(?:3|three)\s+strongest\b)", re.I)


def prepare(question, previous, language):
    t = wording(language)
    words = unicodedata.normalize("NFKC", question).translate(_TRADITIONAL)
    adopt = bool(previous and re.fullmatch(r"(?:使用|採用|采用)(?:預設|预设)(?:組合|組合策略|组合|组合策略)|use (?:the )?preset", words.strip(), re.I))
    remaining = _WORDS.sub("", _COUNTS.sub(" ", words))
    weekly = re.search(r"每週|每周|每星期|週末|\b(?:weekly|(?:each|every) week)\b", words, re.I)
    # A buy-and-hold instruction for the selected funds differs from weekly rotation.
    static_top = re.search(r"buy\s+and\s+hold\s+(?:the\s+)?(?:top|strongest)|"
                           r"(?:買入並?持有|買入持有)\s*(?:最強|首|前)", words, re.I)
    if not adopt and (not is_request(question) or remaining or not weekly or static_top):
        message = t("這項 Qlib 測試支援 11 隻板塊 ETF、20 日價格動能、每週首 3 隻等權與全體比較。"
                    "若要採用這套條件，請回覆「使用預設組合」，再核對完整草稿。",
                    "This Qlib preset supports eleven sector ETFs, 20-session price momentum and weekly equal weights "
                    "in the top three. Reply “use the preset” to review its complete rules.")
        if remaining and not adopt:
            message += t("\n\n尚待釐清的文字", "\n\nUnresolved wording") + " · " + remaining[:200]
        return {"status": "clarify", "draft_source": "qlib_preset", "spec": None, "partial": {}, "message": message}
    spec = make_spec()
    message = t("**Qlib 板塊輪動組合**\n\n", "**Qlib sector rotation**\n\n")
    message += ", ".join(spec["universe"])
    message += t(
        "\n\n每週最後一個交易日收市，按過去 20 個交易日的收市價升幅排名，同分按 ETF 代號排序。"
        "下一交易日開市把首 3 隻調至等權，允許零股。"
        "\n\n三組各以 100,000 美元起步，每邊佣金 5 基點、滑價 5 基點。"
        "同場比較首次等權買入並持有全部 11 隻，以及每週把全部 11 隻調回等權。"
        "股息計入淨值並保留為應收款，期末按收市價估值。"
        "\n\n請核對條件並確認回測。",
        "\n\nAt each week's final close, rank by the past 20 trading sessions’ closing-price return. "
        "Break ties by ticker. Rebalance the top three to equal weights at the next session's open, allowing fractional shares."
        "\n\nEach portfolio starts with USD 100,000, with 5 bps commission and 5 bps slippage per side. "
        "Compare against all eleven bought once at equal weights, and all eleven rebalanced to equal weights weekly. "
        "Count dividends in NAV as unspent receivables and value ending positions at the final close."
        "\n\nReview these terms and confirm the backtest.")
    return {"status": "ready", "draft_source": "qlib_preset", "spec": spec, "partial": {}, "message": message}
