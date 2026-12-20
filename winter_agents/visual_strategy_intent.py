"""Recognize requests to turn a reading into a strategy, using only the user's words."""
import re
import unicodedata


_TARGET = (r"策略|(?:交易|[買买][賣卖]|[進进]出[場场])(?:[規规][則则]|[條条]件|[計计][劃划])|"
           r"\b(?:strateg(?:y|ies)|trading (?:rules|plan|system)|entry and exit (?:rules|conditions))\b")
_ACTION = (r"生成|[產产]生|建立|[創创]建|[設设][計计]|制[訂定]|[擬拟]定|起草|提取|[寫写]|[製制]作|"
           r"做[個个一套出成]|做(?=(?:交易)?策略)|[幫帮]我做|想做|[轉转變变改](?:化?[成為为]|[寫写編编])|整理成|"
           r"\b(?:generate|develop|create|write|build|draft|design|derive|extract|adapt|convert|turn|make)\b")
_REQUEST = re.compile(
    rf"(?:{_ACTION}).{{0,56}}?(?:{_TARGET})|策略草[稿案]|\bstrategy draft\b|"
    rf"(?:{_TARGET}).{{0,18}}?(?:改[成為为]|[轉转]成|[應应]用到)", re.I)
_NEGATED = re.compile(
    r"(?:不要|不用|不必|不需要|[別别勿]|[暫暂]不|\b(?:do not|don['’]t|never|no need to|without)\b)"
    rf"\s*(?:[幫帮]我|再)?(?:{_REQUEST.pattern})", re.I)


def is_strategy_request(question):
    """An explanation of a strategy does not itself request a new draft."""
    if not isinstance(question, str):
        return False
    text = " ".join(unicodedata.normalize("NFKC", question).split())
    return bool(_REQUEST.search(_NEGATED.sub("", text)))
