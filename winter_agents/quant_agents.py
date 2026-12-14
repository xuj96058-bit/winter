"""Two bounded research roles. No orders, generated code, discretionary approvals or hidden retries."""
from __future__ import annotations

import json
from uuid import uuid4
import numpy as np
import pandas as pd

from . import quant_committee as committee, quant_replay as replay

HYPOTHESES = {
    "trend_filter": "代理市場處於 120 日均線之下時留現金，觀察回撤能否改善。",
    "vol_filter": "市場 20 日年化波動超過 25% 時留現金，檢查尾部風險集中。",
    "half_turnover": "每日以新目標和前一日平滑目標各佔一半，沿用原換倉日，檢查能否減少換手。",
    "weekly": "只在每週最後收市確認目標，檢查日頻換倉的必要性。",
}
ATTACKS = {
    "late_double": "多等一個交易日並加倍佣金、滑價和借券費。",
    "exclude_best_year": "將歷史貢獻最佳的一年設成現金，檢查時期依賴。",
    "expensive": "單邊成本 30 基點及年化借券成本 500 基點。",
    "trim": "將盈利最高的十個交易日設為零，檢查少數日期依賴。",
}
MODEL = "gpt-6.2-sol"


def _ask(stage, facts, choices, mode, key, job):
    instruction = ("你是獨立的量化策略研究員。根據實驗失效條件選擇一個最值得嘗試的新假設。"
                   if stage == "researcher" else
                   "你是獨立反方研究員。選擇一個最可能推翻這個策略的額外反證實驗。")
    instruction += "只按歷史研究證據選擇允許的工具，不給交易指令。返回一項工具代碼。"
    packet = dict(evidence=facts, available=choices)
    receipt = dict(stage=stage, input_sha256=committee.digest(packet), cost_usd=0., engine=mode)
    if mode == "rules":
        code = next(iter(choices))
    elif mode == "local":
        from . import vibe_local_model as local
        result = local.choose_fields([dict(ref=stage, **packet)], instruction, {stage: list(choices)})
        if result["status"] != "completed":
            raise RuntimeError("Qwen 未完成評閱 · " + str(result["reason"])[:48])
        code = result["choices"][stage]
        receipt.update(model=local.MODEL_NAME, elapsed_ms=result["elapsed_ms"])
    elif mode == "cloud":
        code, cost = _cloud(stage, instruction, packet, key, job)
        receipt.update(model=MODEL, cost_usd=cost)
    else:
        raise ValueError("Unknown reviewer")
    if code not in choices:
        raise ValueError("Unrecognized experiment")
    return dict(receipt, tool=code, description=choices[code])


def _cloud(stage, instruction, packet, key, job):
    from early_winter.workbench import chat
    from early_winter.workbench.research_api import provider_response_identity
    from . import paid_calls
    schema = dict(type="object", additionalProperties=False, required=["choice"],
                  properties={"choice": dict(type="string", enum=list(packet["available"]))})
    payload = dict(model=MODEL, instructions=instruction, input=committee.encode(packet).decode(),
                   reasoning={"effort":"low"}, service_tier="default", store=False, max_output_tokens=640,
                   text={"format":dict(type="json_schema", name="quant_research_choice", strict=True, schema=schema)})
    if not key or key in committee.encode(payload).decode():
        raise ValueError("Invalid session")
    def send():
        return chat._send_json("https://api.openai.com/v1/responses", payload,
                               {"Authorization":"Bearer "+key, "X-Client-Request-Id":str(uuid4())})
    try:
        reply = paid_calls.send_once(payload, send, stage="quant_"+stage, job_id=job)
        meta, error = provider_response_identity(reply, MODEL, key)
        cost = paid_calls._usage_cost(reply, paid_calls._rates(MODEL)[0])
        if error or not meta.get("response_model") or cost is None or reply.get("status") != "completed":
            raise ValueError("Unverified reply")
        text, = [part["text"] for msg in reply["output"] if msg.get("role") == "assistant"
                 for part in msg.get("content", []) if part["type"] == "output_text"]
        row = json.loads(text)
        if set(row) != {"choice"} or row["choice"] not in packet["available"]:
            raise ValueError("Invalid tool")
        return row["choice"], float(cost)
    except paid_calls.PaidBudgetError:
        raise RuntimeError("模型預算不足，已停止研究。") from None
    except Exception:
        raise RuntimeError("雲端評閱未獲確認，請查看本機預算紀錄。") from None


def _modify(market, original, code):
    prices = market.signals()
    benchmark = (prices["SPY"] if "SPY" in prices else
                 (1+prices.pct_change(fill_method=None).mean(axis=1).fillna(0)).cumprod())
    if code == "trend_filter":
        return original.mul(benchmark >= benchmark.rolling(120).mean(), axis=0)
    if code == "vol_filter":
        realized = benchmark.pct_change(fill_method=None).rolling(20).std()*np.sqrt(252)
        return original.mul(realized < .25, axis=0)
    if code == "half_turnover":
        return original.ewm(alpha=.5, adjust=False).mean()
    if code == "weekly":
        # Mask on known calendar only. The first *execution* day of each week uses the prior close.
        due = replay.scheduled("rotation", prices.index)
        return original.where(pd.Series(np.r_[due[1:], False], index=prices.index), axis=0).ffill().fillna(0)
    raise ValueError("Unknown hypothesis")


def challenge(doc, kind, *, mode="rules", key=None, previous=()):
    """Blind alternative choice followed by a second bounded tool selection and verified replay."""
    if committee.protocol() != doc["protocol"] or kind not in committee.RULES:
        raise ValueError("研究規則已更新，請重跑。")
    item = doc["strategies"][kind]
    market = committee._markets()[kind]
    prices = market.signals()
    start = prices.index.get_loc(committee.START)
    original = replay.targets(kind, prices)
    _, reference = replay.replay(market, original, start, kind=kind, verify=True)
    if reference != item["base"]:
        raise ValueError("Reconstructed base differs")
    tried = {p["researcher"]["tool"] for p in previous if p["kind"] == kind}
    choices = {k:v for k,v in HYPOTHESES.items() if k not in tried and not (kind=="rotation" and k=="weekly")}
    if not choices:
        raise ValueError("此版本已完成所有可用假設。")
    job = "quant-" + uuid4().hex
    facts = dict(strategy=kind, period=[committee.START,committee.DEV_END],
                 base={k: reference[k] for k in ("return_pct","max_drawdown_pct","turnover","sharpe")},
                 caveats=item["flags"], double_cost_return=item["stress"]["double"]["return_pct"])
    proposal = _ask("researcher", facts, choices, mode, key, job)
    changed = _modify(market, original, proposal["tool"])
    cadence = "rotation" if proposal["tool"]=="weekly" else kind
    series, result = replay.replay(market, changed, start, kind=cadence, verify=True)
    current = dict(facts, hypothesis=proposal["tool"], new_metrics=replay.metrics(series))
    critic = _ask("critic", current, ATTACKS, mode, key, job)
    perturb = critic["tool"]
    if perturb in ("expensive","late_double"):
        args = dict(cost=30, borrow=500) if perturb=="expensive" else dict(delay=2, cost=20, borrow=200)
        _, stressed = replay.replay(market, changed, start, kind=cadence, verify=True, **args)
    else:
        alt = series.copy()
        if perturb == "trim":
            alt.loc[series.nlargest(10).index] = 0.
        else:
            yearly = (1+series).groupby(series.index.year).prod()
            alt.loc[series.index.year == yearly.idxmax()] = 0.
        stressed = replay.metrics(alt)
    if result["ledger_sha256"] == reference["ledger_sha256"]:
        decision = "duplicate"
    elif min(result["return_pct"], stressed["return_pct"]) <= 0 or result["max_drawdown_pct"] >= 25:
        decision = "reject"
    elif ((result["sharpe"] or 0) <= (reference["sharpe"] or 0) or
          result["max_drawdown_pct"] > reference["max_drawdown_pct"]):
        decision = "revise"
    else:
        decision = "exploratory"
    return dict(kind=kind, researcher=proposal, critic=critic, base=reference, experiment=result,
                stress=stressed, decision=decision, research_only=True, execution_authorized=False,
                candidate_returns=series.tolist(), job_id=job, parent_sha256=committee.digest(doc),
                limitation="Adaptive search using seen data. No holdout or trading eligibility.")
