"""Exact read-only Assistant intents for the local Vibe paper desks."""
import re
import sqlite3
import unicodedata

from .output_language import wording


_COMMANDS = {
    "查看模擬交易流程": "workflow", "查看模拟交易流程": "workflow", "show paper trading workflow": "workflow",
    "view paper trading workflow": "workflow", "show the paper trading workflow": "workflow",
    "查看模擬帳本": "ledger", "查看模拟账本": "ledger", "查看模擬交易帳本": "ledger", "查看模拟交易账本": "ledger",
    "view paper ledger": "ledger", "show paper ledger": "ledger", "show the paper ledger": "ledger",
    "show my paper ledger": "ledger",
    "我想試模擬": "authorization", "想試模擬": "authorization", "開模擬盤": "authorization",
    "開模擬帳戶": "authorization", "開立模擬盤": "authorization", "幫我開模擬盤": "authorization",
    "開模擬倉": "authorization", "開模擬帳本": "authorization", "open a paper account": "authorization",
    "開模擬盤前的授權": "authorization", "查看待確認委託": "orders", "查看模擬委託": "orders",
    "待確認委託": "orders", "預覽模擬單": "orders", "review pending paper orders": "orders",
    "暫停模擬": "controls", "恢復模擬": "controls", "終止模擬": "controls",
    "查看模擬盤表現": "ledger", "查看模擬交易表現": "ledger", "我的模擬盤表現如何": "ledger",
    "我想開模擬盤": "authorization", "想試試模擬盤": "authorization", "試試模擬盤": "authorization",
    "我要下模擬單": "orders", "幫我下模擬單": "orders", "幫我下模擬單前預覽": "orders",
    "模擬下單": "orders", "請幫我確認模擬委託": "orders",
}


def dispatch(question, route, options):
    if route not in ("auto", "chat") or options.get("report_id") or options.get("confirm_draft_id"):
        return None
    text = " ".join(unicodedata.normalize("NFKC", question).casefold().split()).strip("。.!? ")
    text = re.sub(r"^(?:請|请|please\s+)\s*", "", text)
    source = re.fullmatch(r"(?:幫我|帮我)?(?:用|為|为|替)?\s*(vf-[0-9a-f]{64})\s*(?:開(?:立)?模擬盤|準備模擬提案|开模拟盘)", text)
    if source:
        return dict(source="rule", intent="scenario_lookup", vibe_paper_view="authorization",
                    paper_report_id="VF-" + source[1][3:])
    target = _COMMANDS.get(text)
    if target == "ledger" and options.get("autonomous_research") and re.search(r"表現|績效", text):
        return None
    if target:
        return dict(source="rule", intent="scenario_lookup", vibe_paper_view=target)
    return None


def reply(target, language, source_report=None):
    t = wording(language)
    candidate_id = None
    report_id = None
    if target in ("authorization", "orders", "controls"):
        texts = {
            "authorization": ("請核對已通過風控的策略、模式及虛擬本金。開盤授權後，初始委託數為零。",
                              "Review the approved strategy, mode and virtual capital. A new account starts with zero orders."),
            "orders": ("請逐筆核對帳戶、標的、方向、數量和價格條件，再決定是否送出。",
                       "Review the account, symbol, side, size and price terms before confirming each order."),
            "controls": ("請選擇要管理的模擬帳本及操作。", "Choose the paper ledger and action to manage."),
        }
        text = t(*texts[target])
        card = dict(type="vibe_paper_navigation", paper_action=target, markdown=text,
                    summary=text, output_language=language)
        if target == "authorization" and source_report:
            from . import vibe_paper_desk as desk
            try:
                row = desk.prepare_proposal(source_report)
                card.update(candidate_id=row["id"], report_id=source_report)
                if row["state"] != "passed":
                    text = t("已查核指定策略的模擬提案，目前狀態", "The selected paper proposal has status") + " · " + row["state"]
                    card.update(markdown=text, summary=text)
            except (ValueError, OSError, RuntimeError, sqlite3.Error) as exc:
                text = t("無法為指定版本準備提案。", "Could not prepare this version.") + " " + str(exc)[:280]
                card.update(paper_action=None, report_id=source_report, markdown=text, summary=text)
        return card
    if target == "ledger":
        from . import vibe_paper_desk as desk
        try:
            rows = desk.records()
            latest = desk.get(rows[0]["id"]) if rows else None
        except (ValueError, RuntimeError, OSError, sqlite3.Error):
            return t("無法讀取本機模擬帳本。請在模擬交易執行部核對紀錄。",
                     "The local paper ledger could not be read. Check the saved records in Paper execution.")
        if latest:
            candidate_id = latest["id"]
            report_id = latest.get("report_id")
            state = latest["state"]
            names = {"proposed": ("待風控審查", "Awaiting risk review"), "blocked": ("風控未通過", "Risk review blocked"),
                     "passed": ("待本人授權", "Awaiting your authorization"), "active": ("模擬進行中", "Active"),
                     "paused": ("已暫停", "Paused"), "stopped": ("已終止", "Stopped"), "completed": ("已完成", "Completed")}
            caption = t(f"最近提交的因子策略為 {latest['factor_id']}。", f"The most recently submitted factor strategy is {latest['factor_id']}.")
            lines = [caption, t("目前狀態", "Current status") + " · " + t(*names[state])]
            acc = latest.get("account")
            if acc:
                observed = (acc.get("last_day") if acc.get("cursor") else None) or "—"
                mode = t("向前模擬", "Forward paper trading") if latest["mode"]=="forward_paper" else t("歷史重播", "Historical replay")
                lines += [mode + " · " + t(f"最近入帳日 {observed}", f"Last booked session {observed}"),
                          t(f"虛擬淨值 USD {acc['nav']:,.2f}，現金 USD {acc['cash']:,.2f}。",
                            f"Virtual equity USD {acc['nav']:,.2f} and cash USD {acc['cash']:,.2f}.")]
            else:
                lines.append(t("這項提案尚未開立虛擬帳本。", "This proposal does not have a virtual account yet."))
        else:
            lines = [t("目前沒有模擬策略提案或帳本。請先在策略開發部選擇一份已保存的 Vibe 因子比較。",
                       "There are no paper proposals or accounts yet. Start with a saved Vibe factor comparison in Strategy development.")]
    else:
        lines = [t("策略開發部從已保存的 Vibe 因子研究提交固定規則。風控部核對歷史訊號、成交與限額。通過後，你可以在模擬交易執行部選擇向前模擬或歷史重播，並明確授權開立虛擬帳本。",
                   "Strategy development submits the rule from a saved Vibe factor study. Risk checks its signals, fills and limits. After approval, choose forward paper trading or historical replay in Execution and explicitly authorize a virtual account.")]
    lines.append(t("這段對話只供查閱及前往部門，沒有授權、更新行情或發出訂單。",
                   "This chat only reads saved information and opens desks. No authorization, price update or order was submitted."))
    text = "\n\n".join(lines)
    return dict(type="vibe_paper_navigation", candidate_id=candidate_id, report_id=report_id,
                markdown=text, summary=text, output_language=language)

