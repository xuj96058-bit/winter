"""Public, source-linked research decisions for Winter's A1 research loop."""
from copy import deepcopy


def research_guidance():
    return """
你是本題的主責研究員。先界定用戶要做的判斷與時間範圍，形成可修正的初步解釋。對需要推論的題，使用 record_research_turn 留下一句可公開的暫定判斷及下一個最能區分解釋的問題。
按這個問題挑選資料。可搜尋任何相關產業、對手、客戶、監管機構、價格或文件，也可以由一份原始公告直接回答；來源類別由本題決定。搜尋摘要只是線索，需要從原文確認。每讀到足以改變方向的新發現就更新研究記錄，附證據編號，下一次查詢可換來源和研究對象。每次提問要可查，說明哪種結果會令判斷改變。問題與證據有需要才邀請相關人物；人物意見不是新增的一手證據。
需要美國申報公司的財務數字來解答爭點時，先用 research_filing_financials 選相關指標，分清單季、財年累計、去年同期和推算值。交給人物時使用同批原始 E 來源。財報只解答了數字時，再按需要找公司披露與附註查原因。若只有公告摘錄，核實它實際披露的期間、欄名及單位。
人物可用 follow_up 提出補查問題及改判條件。如果人物在評語提出問題，或 A1 發現會影響該判斷的新資料，也可補查。取得新的 E 編號後，用 reassess_analyst 指定原評閱 R 編號，將新證據交回同一人物，記下它根據哪項新證據維持或修訂判斷。來源仍無法解答時留下具體疑點。只問數字時可直接答覆。
當關鍵分歧有答案、另一項查詢對結論影響已小，或資料/預算已用盡，記錄 supported 或 limited 收尾。交代有依據的結論、剩下不確定的部分、後續可觀察的改判條件。只能證實出貨，就把結論收窄至出貨。A1 獨立決定結論，不以人物票數決定。僅記錄可交付給讀者的結果與出處。
"""


def research_definition():
    short_text = {"type": "string", "maxLength": 420}
    properties = {
        "disposition": {"type": "string", "enum": ["investigate", "revise", "supported", "limited"]},
        "finding": dict(short_text, description="當前可公開的暫定判斷或已查到的事實。"),
        "evidence_ids": {"type": "array", "items": {"type": "string"}, "maxItems": 16},
        "next_question": dict(short_text, description="下一項具判別力的查詢。收尾時可留空。"),
        "boundary": dict(short_text, description="證據的界限；若收尾，指出停止查找的具體原因。"),
        "reconsider_if": dict(short_text, description="哪項可觀察結果最可能改變目前判斷。"),
    }
    return {"type": "function", "name": "record_research_turn", "strict": True,
            "description": "記錄一次研究決定與來源，提出下一項查詢或寫明交稿的界限。此工具本身不會搜尋。",
            "parameters": {"type": "object", "properties": properties, "required": list(properties),
                           "additionalProperties": False}}


def record_research_turn(runtime, args):
    row = {key: value.strip() if isinstance(value, str) else value for key, value in args.items()}
    ids = list(dict.fromkeys(row["evidence_ids"]))
    if any(identifier not in runtime.evidence for identifier in ids):
        raise ValueError("research_turn_requires_acquired_evidence")
    row["evidence_ids"] = ids
    closing = row["disposition"] in {"supported", "limited"}
    if not row["finding"] or not row["reconsider_if"]:
        raise ValueError("research_turn_requires_finding_and_observable_condition")
    if closing and not row["boundary"]:
        raise ValueError("research_turn_requires_stopping_reason")
    if not closing and not row["next_question"]:
        raise ValueError("research_turn_requires_next_question")
    if row["disposition"] in {"revise", "supported"} and not ids:
        raise ValueError("research_turn_requires_acquired_evidence")

    state = getattr(runtime, "open_research_state", {})
    history = state.get("history", [])
    if not history or history[-1] != row:
        runtime.open_research_state = {"history": [*history, deepcopy(row)], "decision": deepcopy(row)}
        runtime.conclusion_ready = False
    if closing:
        runtime.open_research_close_sources = frozenset(runtime.evidence)
    return {"status": "recorded", "disposition": row["disposition"], "evidence_ids": ids,
            "next_question": row["next_question"]}


def validate_research_close(runtime, args):
    state = getattr(runtime, "open_research_state", {})
    if not state and not getattr(runtime, "open_research_required", False):
        return
    decision = state.get("decision", {})
    if decision.get("disposition") not in {"supported", "limited"}:
        raise ValueError("record_research_turn_with_supported_or_limited_before_submission")
    if getattr(runtime, "open_research_close_sources", None) != frozenset(runtime.evidence):
        raise ValueError("reassess_stopping_decision_after_new_evidence")
    if not set(decision["evidence_ids"]).issubset(args["evidence_ids"]):
        raise ValueError("include_final_research_turn_sources_in_submission")

