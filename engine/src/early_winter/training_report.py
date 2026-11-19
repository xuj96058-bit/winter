"""Self-contained Chinese report for the frozen Stage 2 research protocol."""
from __future__ import annotations

from datetime import date, datetime
import html
import json
import math
from pathlib import Path


def _text(value):
    return html.escape(str(value), quote=True)


def _number(value):
    if isinstance(value, bool) or value is None:
        return None
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _pct(value):
    number = _number(value)
    return "—" if number is None else f"{number * 100:,.2f}%"


def _points(value):
    number = _number(value)
    return "—" if number is None else f"{number * 100:+,.2f} 個百分點"


def _money(value):
    number = _number(value)
    return "—" if number is None else f"{number:,.2f}"


def _get(row, key, default=None):
    if key in row:
        return row[key]
    for container in ("metrics", "training_metrics", "selected_metrics"):
        nested = row.get(container)
        if isinstance(nested, dict) and key in nested:
            return nested[key]
    return default


def _json_default(value):
    if isinstance(value, (Path, date, datetime)):
        return str(value)
    if hasattr(value, "item"):
        return value.item()
    return str(value)


def _json(value):
    return _text(json.dumps(value, ensure_ascii=False, indent=2,
                            default=_json_default))


def _table(headers, rows, *, empty="沒有可顯示的紀錄。"):
    heading = "".join(f"<th scope=\"col\">{_text(x)}</th>" for x in headers)
    body = "".join("<tr>" + "".join(f"<td>{_text(x)}</td>" for x in row)
                   + "</tr>" for row in rows)
    if not body:
        body = f'<tr><td colspan="{len(headers)}">{_text(empty)}</td></tr>'
    return f'<div class="table-wrap"><table><thead><tr>{heading}</tr></thead><tbody>{body}</tbody></table></div>'


def _case_label(row):
    return row.get("label") or row.get("case") or "未命名策略"


def _find_cases(comparison):
    baseline = next((row for row in comparison if row.get("case") in
                     ("baseline", "original", "always_one")), None)
    learned = next((row for row in comparison if row.get("case") in
                    ("walk_forward", "learned", "agent_0_2", "stage2")), None)
    return baseline, learned


def _conclusion(comparison):
    baseline, learned = _find_cases(comparison)
    if not baseline or not learned:
        return "請以完整驗證比較表評估結果；尚無足夠欄位自動產生相對原策略的判讀。"
    learned_score = _number(_get(learned, "score"))
    baseline_score = _number(_get(baseline, "score"))
    if learned_score is None or baseline_score is None:
        return "評分資料不完整，不能判定學習版是否改善。"
    delta = learned_score - baseline_score
    if delta > 1e-12:
        verdict = "學習版在這次歷史研究驗證中，平衡評分高於原策略"
    elif delta < -1e-12:
        verdict = "學習版在這次歷史研究驗證中，平衡評分低於原策略，這一輪未改善既定目標"
    else:
        verdict = "學習版在這次歷史研究驗證中，平衡評分與原策略相同"
    return f"{verdict}（差異 {_points(delta)}）。此結論僅適用於本次資料與固定協定，不能證明未來會改善。"


def _comparison_table(comparison):
    baseline, _ = _find_cases(comparison)
    baseline_score = _number(_get(baseline, "score")) if baseline else None
    rows = []
    for row in comparison:
        score = _number(_get(row, "score"))
        delta = score - baseline_score if score is not None and baseline_score is not None else None
        rows.append([
            _case_label(row), _money(_get(row, "ending_equity")),
            _pct(_get(row, "total_return")), _pct(_get(row, "cagr")),
            _pct(_get(row, "drawdown_magnitude")), _pct(score), _points(delta),
            _money(_get(row, "total_costs")), _pct(_get(row, "average_close_gross")),
        ])
    return _table(["策略", "期末資產", "區間淨收益", "扣成本年化收益", "最大回撤幅度",
                   "平衡評分", "評分相對原策略", "區間交易成本", "平均收盤總曝險"], rows)


def _selection_table(folds, selections):
    fold_by_id = {str(row.get("fold_id")): row for row in folds}
    rows = []
    for choice in selections:
        fold = fold_by_id.get(str(choice.get("fold_id")), {})
        params = choice.get("parameters") or choice.get("params") or {}
        rows.append([
            choice.get("fold_id", "—"),
            f'{fold.get("train_start", "—")} ～ {fold.get("train_end", "—")}',
            fold.get("train_sessions", "—"),
            f'{fold.get("validation_start", "—")} ～ {fold.get("validation_end", "—")}',
            fold.get("validation_sessions", "—"), choice.get("candidate_id", "—"),
            _pct(params.get("reduce_volatility")), _pct(params.get("stop_volatility")),
            _pct(params.get("reduce_drawdown")), _pct(params.get("stop_drawdown")),
            _pct(_get(choice, "score")),
        ])
    return _table(["段落", "累積訓練日期", "訓練日數", "後續驗證日期", "驗證日數", "選中候選",
                   "波動減半", "波動空倉", "市場回撤減半", "市場回撤空倉", "訓練評分"], rows)


def _fold_table(fold_comparison):
    return _table(["段落", "策略", "交易日數", "區間淨收益", "扣成本年化收益", "最大回撤幅度",
                   "平衡評分", "交易成本"], [
        [row.get("fold_id", "—"), _case_label(row), _get(row, "sessions", "—"),
         _pct(_get(row, "total_return")), _pct(_get(row, "cagr")),
         _pct(_get(row, "drawdown_magnitude")), _pct(_get(row, "score")),
         _money(_get(row, "total_costs"))]
        for row in fold_comparison
    ])


def write_report(path, summary):
    """Write a dependency-free UTF-8 HTML report from a runner summary mapping.

    The renderer never makes selection decisions or recomputes account metrics.
    Values are displayed exactly from the completed, audited replay summary.
    """
    path = Path(path)
    comparison = summary.get("comparison", [])
    folds = summary.get("folds", [])
    selections = summary.get("selections", [])
    fold_comparison = summary.get("fold_comparison", [])
    protocol = summary.get("protocol", {})
    start = summary.get("validation_start", "—")
    end = summary.get("validation_end", "—")
    baseline, _ = _find_cases(comparison)
    reference = baseline or (comparison[0] if comparison else {})
    initial = _money(_get(reference, "initial_equity"))
    sessions = _get(reference, "sessions", "—")
    limitations = summary.get("limitations", [])
    limitation_html = "".join(f"<li>{_text(item)}</li>" for item in limitations)
    if not limitation_html:
        limitation_html = "<li>現有歷史曾用於研究；本次只能稱為研究驗證，不能稱為完全未見的測試。</li>"
    comparison_html = _comparison_table(comparison)
    selection_html = _selection_table(folds, selections)
    fold_html = _fold_table(fold_comparison)
    document = f'''<!doctype html>
<html lang="zh-Hant"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Early Winter · Agent 0.2 研究驗證</title>
<style>
:root{{--ink:#183229;--muted:#5c7066;--paper:#f4f6f1;--line:#d6e1d7;--accent:#24654b;--soft:#e9f1e8}}
*{{box-sizing:border-box}}body{{margin:0;background:var(--paper);color:var(--ink);font:16px/1.7 "Microsoft JhengHei","PingFang TC",system-ui,sans-serif}}
main{{max-width:1440px;margin:auto;padding:36px 28px 72px}}header{{border-top:5px solid var(--accent);padding-top:24px;margin-bottom:28px}}
.eyebrow{{color:var(--accent);font-size:13px;letter-spacing:.13em;font-weight:700}}h1{{font-size:clamp(27px,4vw,42px);line-height:1.3;margin:12px 0}}h2{{font-size:23px;line-height:1.4;margin:0 0 16px}}h3{{font-size:17px;margin:22px 0 8px}}
p{{margin:10px 0}}.muted,.caption{{color:var(--muted);font-size:14px}}section{{background:white;border:1px solid var(--line);border-radius:14px;padding:24px;margin:20px 0}}
.lead{{font-size:19px;background:var(--soft);border-left:4px solid var(--accent);padding:20px 22px;border-radius:0 10px 10px 0}}
.facts{{display:flex;flex-wrap:wrap;gap:12px;margin:20px 0}}.fact{{background:white;border:1px solid var(--line);border-radius:10px;padding:13px 18px;min-width:170px}}.fact span{{display:block;color:var(--muted);font-size:13px}}.fact strong{{font-size:18px}}
.table-wrap{{overflow-x:auto;border:1px solid var(--line);border-radius:8px;margin:18px 0}}table{{border-collapse:collapse;width:100%;font-size:14px;font-variant-numeric:tabular-nums}}th,td{{padding:12px 14px;text-align:right;white-space:nowrap;border-bottom:1px solid var(--line)}}th{{background:var(--soft);font-weight:600}}th:first-child,td:first-child{{text-align:left}}tr:last-child td{{border-bottom:0}}tbody tr:nth-child(even){{background:#fafcf9}}
ul,ol{{padding-left:25px}}li{{margin:7px 0}}a{{color:#186444;text-underline-offset:3px}}code{{background:#edf2eb;border-radius:4px;padding:2px 5px;font-family:Consolas,monospace;overflow-wrap:anywhere}}pre{{padding:16px;background:#f2f5ef;border:1px solid var(--line);border-radius:8px;overflow:auto;font-size:13px;line-height:1.5}}details{{margin:15px 0}}summary{{cursor:pointer;font-weight:600}}.files{{display:grid;grid-template-columns:repeat(auto-fit,minmax(260px,1fr));gap:8px 24px}}footer{{color:var(--muted);font-size:13px}}
@media(max-width:600px){{main{{padding:20px 14px 48px}}section{{padding:18px}}.lead{{font-size:17px}}th,td{{padding:10px}}}}
@media print{{body{{background:white}}main{{padding:0;max-width:none}}section{{break-inside:avoid;border-radius:0}}.table-wrap{{overflow:visible}}table{{font-size:9px}}th,td{{padding:5px;white-space:normal}}details{{display:block}}}}
</style></head><body><main>
<header><div class="eyebrow">EARLY WINTER / AGENT 0.2</div>
<h1>有限門檻搜尋與逐段研究驗證</h1>
<p class="muted">目標：平衡收益與回撤。評分在訓練前固定為「扣成本年化收益 − 最大回撤幅度」。</p>
<div class="facts"><div class="fact"><span>驗證日期</span><strong>{_text(start)} ～ {_text(end)}</strong></div>
<div class="fact"><span>驗證交易日</span><strong>{_text(sessions)}</strong></div>
<div class="fact"><span>驗證起點資產（前一交易日收盤）</span><strong>{_text(initial)}</strong></div>
<div class="fact"><span>有限候選</span><strong>24 組 · 每段固定後再驗證</strong></div></div>
<p class="lead">{_text(_conclusion(comparison))}</p></header>

<section><h2>完整驗證區間比較</h2>
<p>以下僅統計訓練暖身期之後的驗證交易日。所有比較策略均從同一段 252 日原策略暖身帳戶開始，因此第一個驗證日前的持倉、現金與待成交指令相同。</p>
{comparison_html}
<p class="caption">回撤以正的「幅度」列示，愈小愈好；平衡評分愈高愈好。評分不是另一種收益率，而是兩個百分比相減的比較尺度。交易成本已從資產淨值扣除，沒有在評分時重複扣款。平均總曝險可能受原策略槓桿設定影響。</p>
<p class="caption">固定減半與第一階段人工規則在驗證期起點才接管共同帳戶；這張表不能與第一階段從頭回放全歷史的總收益直接比較。</p></section>

<section><h2>Agent 這次學會了甚麼</h2>
<p>Agent 搜尋的是四個門檻：波動率何時減半、何時空倉，以及市場回撤何時減半、何時空倉。它從事先固定的 24 組組合中挑選訓練評分最高的一組，沒有訓練語言模型權重，也不需要 API key。</p>
<ul><li>動作仍為 <code>0 / 0.5 / 1</code>，代表原策略目標曝險的零倍、半倍或一倍；不代表帳戶固定持有 0%、50% 或 100% 股票。</li>
<li>觀察沿用第一階段：QQQ 的 20 日年化波動率、相對過去 63 日高點的回撤，以及 60 日均線。均線減倉條件與特徵窗口固定。</li>
<li>達到任一空倉門檻時選擇 0；否則達到任一減倉門檻或價格低於 60 日均線時選擇 0.5；其餘選擇 1。</li>
<li>每組候選完整回放自己的持倉、現金、交易成本與拒單路徑；沒有用原策略收益簡單乘上動作倍數。</li></ul>
<h3>每段選出的參數</h3>{selection_html}
<p class="caption">門檻的市場回撤以負數表示，例如 −6% 表示從 63 日高點回落 6%。表中訓練評分只用該段驗證開始前的資料；它與後續驗證評分是不同資料區間。</p></section>

<section><h2>逐段結果</h2>{fold_html}
<p class="caption">每段指標以前一交易日收盤資產為起點；帳戶沒有在分段處重新注資。分段收益率不可直接相加，分段年化收益與回撤也不可平均後當作整體結果。尾段若只有 23 日，其年化數值特別不穩定，請優先看區間淨收益及回撤。</p></section>

<section><h2>時間順序與成交規則</h2>
<ol><li>先固定候選範圍、評分公式、排序規則與時間分段，保存為 <a href="protocol.json">protocol.json</a>，再開始計算候選評分。</li>
<li>第一段使用前 252 個交易日訓練，之後每 63 日擴大訓練資料並選一次參數；最後不足 63 日的尾段仍保留。</li>
<li>每段驗證開始前完成選參，驗證期間凍結參數。下一段訓練可使用前面已經經過的驗證歷史。</li>
<li>學習版及比較策略都先以動作 1 跑完共同的 252 日暖身期。第一個驗證日先執行上一日已有的待成交指令，當日收盤才由各自政策產生新決策。</li>
<li>驗證區間使用同一條連續帳戶路徑。換段不重設現金、不重設持倉，也不取消上一段留下的待成交指令。</li>
<li>當日收盤決策最早於下一交易日成交，沿用原引擎的調倉時點、資金限制與交易成本。資金不足可能只成交部分或拒單；期末沒有下一交易日的指令仍是待成交。</li></ol>
<p>最大回撤計算含區間開始前的起點淨值；年化採 252 個交易日。排序及平手處理以已保存的協定為準，不以驗證結果重新挑參數。</p>
<details><summary>查看固定協定</summary><pre>{_json(protocol)}</pre></details>
<details><summary>查看執行與一致性檢查</summary><pre>{_json(summary.get("checks", {}))}</pre></details></section>

<section><h2>資料、模型與可追查紀錄</h2>
<p>訓練輸入仍在專案的 <code>data/</code>：日線、因子、選股分數、市場狀態及原生分鐘資料。學到的「模型」是每段選出的四個門檻及其訓練截止日期，保存在本次執行目錄。每日決策是輸出紀錄，並不是需要手工填寫的訓練標籤。</p>
<ul class="files"><li><a href="protocol.json">固定協定與候選範圍</a></li><li><a href="candidate_scores.csv">全部候選訓練評分</a></li>
<li><a href="selected_parameters.json">各段選中參數</a></li><li><a href="validation_summary.csv">完整驗證比較表</a></li>
<li><a href="validation_folds.csv">逐段驗證比較表</a></li><li><a href="walk_forward/decisions.csv">學習版每日決策</a></li>
<li><a href="walk_forward/curve.csv">學習版連續資產曲線</a></li><li><a href="walk_forward/fills.csv">學習版模擬成交</a></li>
<li><a href="walk_forward/completion.csv">學習版指令完成與拒單狀態</a></li></ul>
<p class="caption">CSV 可用 Excel 開啟。每日決策與資產紀錄可包含暖身期；績效比較採上方明列的驗證區間。請以 phase、fold_id、candidate_id、training_cutoff 等實際輸出欄位追蹤決策來源。</p></section>

<section><h2>這次結論的適用範圍</h2><ul>{limitation_html}</ul>
<p>如果學習版評分沒有提高，應如實保留本輪結果。看到驗證結果後再改候選範圍或評分，屬於新的研究輪次；不能把重新挑選後的結果稱為本輪預先固定的驗證。</p></section>
<footer>產生時間：{_text(summary.get("generated_at", "—"))} · Early Winter Agent 0.2 · 歷史研究驗證</footer>
</main></body></html>'''
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(document, encoding="utf-8")
