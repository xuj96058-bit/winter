"""Offline study page and local audit bundle. No raw quotes or credentials."""
from __future__ import annotations
from html import escape
from io import BytesIO
import json
import zipfile

from ..lab_data_sources import canonical, digest
from . import journal, mandate, sources

STATUSES = dict(passed="研究門檻通過",rejected="沒有版本通過",blocked="留待新樣本",cancelled="已取消",
                expired="已達時限",failed="研究中止",ready="排隊中",running="進行中",paused="已暫停")
TRIALS = dict(invalid="程式未通過",disproved="開發期否決",duplicate="重複訊號",
              inconclusive="證據不足",shortlist="開發期達標")
PHASES = {"train":"開發期","validation":"驗證期","final":"最終期"}
ORIGINS = dict(local="本機演算法",openai="OpenAI",user="使用者",draft="原稿",formula="自訂公式")
CSS = """
*{box-sizing:border-box}html{scroll-behavior:smooth}body{font:15px/1.75 -apple-system,BlinkMacSystemFont,"Segoe UI",
"Microsoft JhengHei",sans-serif;margin:0;color:#162e44;background:#f0f4f5}
main,header>div{width:min(1100px,94%);margin:auto}header{background:#0d3040;color:white;padding:35px 0 28px}
header p{color:#c7dce5;max-width:830px;margin:8px 0}header small{color:#83e2d5;font-weight:600;letter-spacing:.1em}
h1,h2,h3,p{margin:0}h1{font-size:clamp(25px,3.8vw,40px);line-height:1.35;margin:7px 0}h2{font-size:23px;letter-spacing:.015em}
h3{font-size:17px;margin:25px 0 7px}nav{display:flex;gap:10px;flex-wrap:wrap;margin-top:20px}
nav a{color:white;text-decoration:none;border:1px solid #73909c;padding:5px 16px;border-radius:20px}
a{color:#075988;text-underline-offset:3px}article{margin:20px auto 24px;background:white;border:1px solid #d9e3e9;
border-radius:16px;padding:clamp(16px,3.4vw,34px)}article>p{margin:8px 0}
small,.small{font-size:13px;color:#536c7c}b{color:#0a7168}span.tag{display:inline-block;color:#7a490e;font-weight:650;
font-size:13px;background:#fff2d7;border-radius:18px;padding:2px 12px;margin:4px 0}span.pass{background:#d4f2e9;color:#005e51}
.row{display:flex;justify-content:space-between;gap:6px;align-items:center;flex-wrap:wrap}
.blocks{display:grid;grid-template-columns:repeat(auto-fit,minmax(140px,1fr));gap:10px;margin:18px 0}
.blocks>div{padding:12px 15px;background:#f4f8fa;border-radius:10px}.blocks strong{display:block;font-size:21px;color:#0f3f56}
.note{padding:12px 16px;border-left:4px solid #169384;background:#effaf7;margin:16px 0 10px}
.scroll{overflow:auto}table{border-collapse:collapse;width:100%;font-size:14px;font-variant-numeric:tabular-nums}
th{color:#456077;font-size:13px;background:#f5f8fb}td,th{text-align:right;white-space:nowrap;padding:9px 10px;border-bottom:1px solid #dbe5ed}
td:first-child,th:first-child,td:nth-child(2),th:nth-child(2){text-align:left}
td:nth-child(2){white-space:normal;min-width:170px}.neg{color:#984323}.pos{color:#07634f}
details{border-top:1px solid #dce6eb;padding:12px 0}summary{cursor:pointer;font-weight:600;color:#0e506b}
details p{padding:6px 0}pre{padding:18px;background:#0c2936;color:#d5eeed;border-radius:10px;overflow:auto;line-height:1.6}
code{font-family:Consolas,monospace;font-size:13px;word-break:break-all}footer{margin:24px auto 45px;color:#456077}
svg{width:100%;height:auto;display:block;max-height:240px}svg text{font-family:Arial,sans-serif;font-size:12px;fill:#496476}
@media print{body{background:white;font-size:12px}article{break-inside:auto}details:not([open]){display:none}nav{display:none}
header{background:white;color:#183447}header p,header small{color:#334f5f}tr,.blocks{break-inside:avoid}}
"""


def esc(text):
    return escape(str(text),quote=True)


def outcome(doc):
    return (doc.get("decision") or {}).get("status",doc["state"])


def pc(value):
    if value is None:
        return "—"
    return f'<span class="{"neg" if value<0 else "pos"}">{value:+.2f}%</span>'


def table(headers,rows):
    top = "".join("<th scope='col'>"+esc(x)+"</th>" for x in headers)
    body = "".join("<tr>"+"".join(f"<td>{x}</td>" for x in row)+"</tr>" for row in rows)
    return f"<div class='scroll'><table><thead><tr>{top}</tr></thead><tbody>{body}</tbody></table></div>"


def _spark(curve,initial):
    if not curve:
        return ""
    values = [100*(x[1]/initial-1) for x in curve]
    hi,lo = max(.2,max(values)),min(-.2,min(values))
    def y(v):
        return 16+(hi-v)/(hi-lo)*132
    points=" ".join(f"{63+814*i/max(1,len(values)-1):.1f},{y(v):.1f}" for i,v in enumerate(values))
    return (f'<svg viewBox="0 0 900 180" role="img" aria-label="共用帳戶每日收盤淨報酬率">'
            + "".join(f'<line x1="63" y1="{y(v)}" x2="877" y2="{y(v)}" stroke="#d3e0e5"/>'
                      f'<text x="3" y="{y(v)+4}">{v:.1f}%</text>' for v in (hi,0,lo))
            + f'<polyline points="{points}" fill="none" stroke="#067e78" stroke-width="1.9"/>'
            f'<text x="63" y="170">{esc(curve[0][0])}</text>'
            f'<text x="804" y="170">{esc(curve[-1][0])}</text></svg>')


def _title(doc):
    p=doc["plan"]
    return p["mode"]+"　"+mandate.MODES[p["mode"]]+(" · 同題再研究" if doc.get("experience",{}).get("studies") else "")


def remedy_text(item):
    change=item.get("remedy",{})
    diff=change.get("comparison")
    if not diff:
        return ""
    pattern=change["pattern"]
    return (f"對照 V{change['parent']+1}。開發期這組每筆平均 {pattern['flagged_bps']:+.1f} 基點，"
            f"其餘 {pattern['other_bps']:+.1f} 基點。三段中有 {pattern['blocks']} 段出現相同弱點。"
            f"改版後整體淨回報變動 {diff['net_points']:+.2f} 個百分點，回撤變動 {diff['drawdown_points']:+.2f} 個百分點，"
            f"成交 {diff['trade_delta']:+d} 筆。"
            +("本次改動有改善，仍須通過全部門檻。" if diff["improved"] else "未達改版要求，撤回。")
            +"分組屬歷史相關性，原因仍待獨立驗證。")


def _science_review(audit,fit):
    from ..quant_science.catalog import ADVICE
    check=audit["crosscheck"]
    scenarios=audit["simulation"]
    alloc=audit["stock_risk"]
    def fmt(v):
        return "—" if v is None else f"{v:.4f}"
    lines=["<h3>固定版與自估版</h3>",
           table(["估計器","逐日對照天數","平均對數似然增量","獨立重算數","結論"],
                 [[esc(k),v["days"],fmt(v["mean"]),fit["verified_cells"][k],
                   "可試驗" if v["better"] else "保留固定版"] for k,v in fit["compared"].items()]),
           f'<p>獨立覆核 {check["checks"]} 項，{"一致" if check["passed"] else "未通過"}。'
           f'人工市場共 {scenarios["evaluations"]} 次，固定版本只作風險檢查。</p>',
           "<h3>證據長度與後續研究</h3>"]
    results=[]
    costs=[]
    for k,r in audit["diagnostics"].items():
        e=r["evidence"]
        sim=scenarios["versions"][k]
        results.append([esc(k),esc(ADVICE[audit["advice"][k]["action"]]),fmt(e.get("psr")),fmt(e.get("lo_t")),
                        fmt(e["minimum"]),e["remaining"] if e["remaining"] is not None else "—",
                        r["recovery"]["underwater"],fmt(sim["worst_dd"]),"通過" if sim["passed"] else "未通過"])
        for side,label in (("entry","買入"),("exit","賣出")):
            b=r["execution"][side]
            costs.append([esc(k),label,b["matched"],b["omitted"],fmt(b["shortfall_bp"]),b["window_matches"],
                          fmt(b["vwap_bp"]),fmt(b["twap_bp"])])
    lines.extend([table(["版本","下一步","PSR 對零","HAC t","最低日數","尚缺日數","最長水下日","情境最大回撤 %","情境"],results),
                  '<p class="small">最低日數基於搜尋校正後的基準及目前矩估計，不能當成到期承諾。缺資料或未超過基準時不推算。</p>',
                  "<details><summary>成交品質與組合比較</summary>",
                  table(["版本","方向","配對","略過","落差 bp","時段樣本","VWAP bp","TWAP bp"],costs),
                  '<p>正值代表成本。只計可配對成交，含模擬滑點與手續費。時段基準用成交棒起六根五分鐘棒。</p>',
                  f'<p>{esc(alloc["scope"])} 共 {alloc["blocks"]} 段，其中 {alloc["lower"]} 段低於等權波動。</p></details>'])
    return "".join(lines)


def _study(doc):
    p = doc["plan"]
    status = outcome(doc)
    tries = doc.get("attempts",[])
    verified = {v["index"]:v for v in doc.get("validations",[])}
    name = esc(_title(doc))
    receipt = doc.get("receipt",{})
    html = [f'<article id="{esc(doc["id"])}"><div class="row"><h2>{name}</h2>'
            f'<span class="tag {"pass" if status=="passed" else ""}">{esc(STATUSES.get(status,status))}</span></div>',
            f'<p>{esc(p["goal"])}</p><p class="small">{esc(mandate.scope(p))}</p>',
            '<div class="blocks">',
            f'<div><small>鎖定標的</small><strong>{len(p["symbols"])} 隻</strong></div>',
            f'<div><small>策略版本</small><strong>{len(tries)} / {p["max_rounds"]}</strong></div>',
            f'<div><small>進入獨立驗證</small><strong>{len(verified)} 版</strong></div>',
            f'<div><small>最終期</small><strong>{"已開啟" if doc.get("opened") else "未開啟"}</strong></div>',
            f'<div><small>模型費用</small><strong>US$ {receipt.get("cost_usd",0):.4f}</strong></div></div>',
            f'<p><b>樣本</b>　{esc(" · ".join(p["symbols"]))}</p>']
    if doc.get("science"):
        scientific=doc["assignment"]["science"]
        audit=doc.get("model_audit",{})
        html.extend(["<h3>自主數學研究</h3><p>"+esc(scientific["question"])+"</p>",
                     "<p>"+esc(scientific["clock"])+"</p>"])
        references=scientific["reading"]["papers"]
        if references:
            html.append(table(["研究資料","來源","版本日期上界","讀取層級"],
                 [[esc(r["title"]),esc(r["id"]),esc(r["date"]),esc(r["level"])] for r in references]))
        if audit:
            trials=audit["attempts"]
            html.append(f'<p>共登記 {trials["total"]} 次搜尋，包括公式方向 {trials["formula_directions"]}、'
                        f'條件 {trials["conditions"]}、方法復算 {trials["reproduction"]}、'
                        f'參數候選 {trials.get("calibration",0)}、策略 {trials["programs"]}。</p>')
            if audit.get("crosscheck"):
                html.append(_science_review(audit,doc["science"]["locked"]["fits"]))
            html.append('<div class="note">'+esc(audit["survivorship"]["warning"])+'</div>')
            if audit["paired"]:
                html.append(table(["開發期對照","日均差 bp","五日區塊下界 bp","上界 bp"],
                              [[esc(k),r["mean_bp"],r["lower_bp"],r["upper_bp"]] for k,r in audit["paired"].items()]))
            if audit["statistics"]:
                def statistic_row(name,r):
                    family=r["full_search"]
                    return [esc(name),esc((family.get("dsr") or {}).get("probability","不足")),
                            esc((r.get("pbo") or {}).get("probability","不足")),esc(family.get("adjusted_p")),
                            "通過" if r["admitted"] else "未通過"]
                html.append(table(["版本","全搜尋 DSR","策略 PBO","校正 p 值","統計檢驗"],
                                  [statistic_row(k,r) for k,r in audit["statistics"].items()]))
    experience=doc.get("experience",{})
    if experience.get("studies"):
        html.append(f'<p><b>失敗記憶</b>　只取用 {len(experience["studies"])} 份同題開發紀錄，'
                    f'排除 {len(experience["rejected"])} 種已否決或重複的結構。重用同一驗證時段不能視為新的獨立證據。</p>')
    reasons=(doc.get("decision") or {}).get("reasons",[])
    if reasons:
        html.append('<div class="note"><b>未採用原因</b>　'+esc(" ".join(reasons))+"</div>")
    if doc.get("writer_stop"):
        html.append("<p>"+esc(doc["writer_stop"])+"</p>")
    if doc.get("periods"):
        html += [table(["時段","日期範圍","交易日","使用範圍"],
              [[PHASES[k],esc(x["start"])+" — "+esc(x["end"]),x["days"],
                {"train":"可供改版","validation":"生成結束後比較","final":"只供鎖定版本一次使用"}[k]]
                for k in PHASES if (x:=doc["periods"].get(k))])]
    if doc.get("counts") and p["basis"]=="chan":
        c = doc["counts"]
        html.append("<h3>開發期的訊號在哪一步減少</h3>")
        html.append(table(["買點","30 分鐘已確認","加上日線方向","再要求同窗底背馳"],
                       [[{"1":"一買","2":"二買","3":"三買"}[k],c["buy"+k],c["buy"+k+"_daily"],
                        c["buy"+k+"_sync"] if k!="1" else "一買不要求"] for k in p["picks"]]))
        html.append('<p class="small">按標的累計，買點可能同時出現。買點與共用帳戶實際成交的筆數可以不同。</p>')
    if tries:
        html.append("<h3>每一版做了甚麼</h3>")
        rows = []
        for a in tries:
            m = a.get("train",{})
            v = verified.get(a["index"],{})
            rows.append([f'V{a["index"]+1}',esc(a["title"]),m.get("trades","—"),pc(m.get("return_pct")),
                        f'{m["drawdown_pct"]:.2f}%' if m else "—",pc(v.get("metrics",{}).get("return_pct")),
                        pc(v.get("stress",{}).get("return_pct")),TRIALS[a["outcome"]]])
        html.append(table(["版本","研究假設","開發成交","開發淨回報","開發回撤","驗證淨回報","驗證雙倍成本","開發判定"],rows))
        html.append('<p class="small">開發期與驗證期各自重新起算。比率是該段共用帳戶累計結果，沒有年化。破折號代表沒有該項測試。</p>')
        html.append("<h3>程式與反證紀錄</h3>")
        for a in tries:
            index = a["index"]+1
            diag = a.get("diagnosis",{})
            detail = " ".join(i["evidence"] for i in diag.get("issues",[]))
            html.extend([f'<details><summary>V{index}　{esc(a["title"])}　·　{ORIGINS.get(a["origin"],"")}</summary>',
                "<p><b>改動</b>　"+esc(a["change"])+"</p>",
                "<p><b>推翻條件</b>　"+esc(a["falsifier"])+"</p>",
                "<p><b>開發期觀察</b>　"+esc(detail or a.get("error","待檢查"))+"</p>"])
            if a.get("formula"):
                html.append("<p><b>每日模型公式</b></p><pre>"+esc(a["formula"])+"</pre>")
                html.append("<p>母公式或文獻　"+esc(" · ".join(a.get("lineage",{}).get("source_ids",[])) or "本機模型庫")+"</p>")
                if a.get("model"):
                    html.append("<p>版本指紋　"+esc(a["model"]["identity"])+"</p>")
            if comparison:=remedy_text(a):
                html.append("<p><b>虧損條件對照</b>　"+esc(comparison)+"</p>")
            if a.get("partitions"):
                tree=a["partitions"]
                html.append(f'<p>開發期比較 {tree["tested"]} 個切分，使用 {tree["horizon"]} 根後的變動做研究標籤。'
                            '這些未來標籤只在開發期學習時使用，回測時策略只能接收當下可見欄位。</p>')
            if a.get("train"):
                m = a["train"]
                html.append(f'<p class="small">同時競爭 {m["competing_bars"]:,} 根 · 最多持有 {m["peak_positions"]} 隻 · '
                            f'最低現金 US$ {m["min_cash"]:,.2f} · 估計成本 US$ {m["costs"]:,.2f}</p>')
                if diag.get("armed"):
                    html.append(f'<p class="small">啟動等待 {diag["armed"]} 次 · 明確取消 {diag["cancelled"]} 次</p>')
                val = verified.get(index-1,{})
                if val.get("metrics"):
                    v = val["metrics"]
                    html.append(f'<p><b>驗證期</b>　{v["trades"]} 筆 · 最大回撤 {v["drawdown_pct"]:.2f}% · '
                                f'同期等權持有 {pc(v["benchmark_pct"])}</p>')
                    data=json.loads(journal.read_file(doc,f"validation-v{index}.json"))
                    html.append(_spark(data["curve"],p["book"]["initial_cash"]))
            html.append("<pre><code>"+esc(a.get("source",""))+"</code></pre></details>")
    if final:=doc.get("final"):
        html.extend(["<h3>已密封的最終測試</h3>",f'<p>V{final["index"]+1}　{final["metrics"]["trades"]} 筆，淨回報 '
                     +pc(final["metrics"]["return_pct"])+"，雙倍成本 "+pc(final["stress"]["return_pct"])+"。</p>"])
    b = p["book"]
    html.extend(["<h3>可核對的設定</h3>",
        f'<p>初始資金 US$ {b["initial_cash"]:,.0f}，最多 {b["max_slots"]} 個持倉，每隻上限 {b["allocation_pct"]:g}%，'
        f'每筆計劃風險 {b["trade_risk_pct"]:g}%，固定停損 {b["risk_pct"]:g}%，最長持有 {b["max_hold"]} 根。'
        f'每邊佣金 {b["fee_bps"]:g} 基點及滑價 {b["slip_bps"]:g} 基點。'
        '按訊號收線排序，下一根開盤先賣後買，整股成交。沒有可見開盤則放棄進場。跳空可超出計劃風險。</p>'])
    meth=doc.get("method_report") or {}
    if meth:
        info=meth.get("registry",{})
        html.append(f'<p>Harness² 研究方法重播 {len(meth.get("probes",{}))} 次。'
                    +("已登記候選，仍須驗證。" if info.get("registered") else "沒有新登記的候選方法。")
                    +("有較早的候選晉升。" if info.get("promoted") else "本次沒有自動晉升研究方法。")+"</p>")
    if doc.get("sources"):
        html.append("<details><summary>行情品質與核對碼</summary>")
        html.append(table(["代號","完整交易日","五分鐘棒","缺棒","覆蓋率","指紋前 12 位"],
                          [[esc(row["symbol"]),esc(row.get("full_sessions","—")),
                            f'{row["bars"]:,}' if row.get("bars") is not None else "—",esc(row.get("missing","—")),
                            f'{row["coverage"]:.2%}' if row.get("coverage") is not None else "—",
                            esc(row.get("fingerprint","—")[:12])] for row in doc["sources"]]))
        html.append("</details>")
    html.append('<p class="small">任務 <code>'+esc(doc["id"])+"</code>　引擎 <code>"
                +esc(doc.get("engine_hash","")[:16])+"</code>　資料 <code>"+esc(doc.get("snapshot","")[:16])+"</code></p></article>")
    return "".join(html)


def _lineage(docs):
    """Make same-task iteration auditable without reopening the stored price series."""
    rows=[]
    for d in docs:
        memo=d.get("experience",{})
        before=[p for p in docs if p["id"] in memo.get("studies",[])]
        if not before:
            continue
        old=[r for p in before for r in p["attempts"] if r.get("train")]
        new=[r for r in d["attempts"] if r.get("train")]
        past={r["shape"] for r in old}
        changed=len({r["shape"] for r in new}-past)
        signals=len({r["behavior"] for r in old+new})
        rows.append([esc(d["plan"]["mode"]),esc(d["id"][-8:]),len(old),len(new),changed,signals])
    if not rows:
        return ""
    return ('<section class="note"><h2>同題重跑時，策略有沒有變？</h2>'
            +table(["模式","新任務尾碼","先前版本","本次版本","新程式結構","兩輪相異訊號組"],rows)
            +'<p class="small">只計成功回測的程式。比較結構時忽略參數數值、區域變數名稱和註解，另按所有標的逐根比較開發期的進出場。'
             '這項比較可核對改版幅度，不代表績效改善。</p></section>')


def page(documents):
    intro = ("下方有通過研究門檻的版本，仍需獨立重現。" if any(outcome(d)=="passed" for d in documents)
             else "目前沒有通過全部門檻的策略。下方保留研究過程與否決原因。")
    nav = "".join(f'<a href="#{esc(d["id"])}">{esc(_title(d))}</a>'
                  for d in documents)
    msg = ("<p>"+esc(sources.NOTICE)+"</p>"+" · ".join(f'<a href="{url}">{name}</a>' for url,name in
           zip(sources.TERMS,["使用條款","IEX 條款","資料引用","CC BY 4.0","固定資料來源"]))
           if any(d["plan"]["source"]=="academic" for d in documents) else "")
    return ("<!doctype html><html lang='zh-Hant'><meta charset='utf-8'><meta name='viewport' content='width=device-width,initial-scale=1'>"
        "<title>Winter｜自主策略研究</title><style>"+CSS+"</style><body><header><div><small>WINTER　/　A3　·　STRATEGY RESEARCH</small>"
        "<h1>美股策略研究紀錄</h1><p>"+intro+" 點選每一版可看假設、Python 原始碼及可用的驗證曲線。</p><nav>"+nav+
        "</nav></div></header><main>"+_lineage(documents)+"".join(_study(d) for d in documents)+
        "<footer><b>研究限制</b>　所有結果均為歷史模擬，未下單。纏論使用可重複計算的近似定義。多次搜尋會增加偶然發現的機會，"
        "此紀錄不能證明未來表現。樣本沒有涵蓋全市場、完整流動性、衝擊成本或實際成交排隊。"+msg+
        "</footer></main></body></html>").encode("utf8")


def bundle(doc):
    out = BytesIO()
    files = {"study.json":canonical(doc),"report.html":page([doc]),
             "events.json":canonical(journal.events(doc["id"])),"memories.json":canonical(journal.memories(doc["id"]))}
    for name in doc["files"]:
        files[name]=journal.read_file(doc,name)
    files["README.txt"]=("Winter 自主研究\n打開 report.html 查看各版本及失敗原因。study.json 保存鎖定條件、行情指紋和判定。\n"
        "program-v*.py 是由 Winter 受限執行器逐棒呼叫的函式，不能連接帳戶。train 與 validation 內有每日權益及逐筆紀錄。\n"
        "這個封存包不含原始行情或連線憑證。請保留 study.json 及 SHA256SUMS 供核對。只供本機研究。\n"
        +(sources.NOTICE+"\n"+"\n".join(sources.TERMS) if doc["plan"]["source"]=="academic" else "")).encode()
    files["SHA256SUMS.txt"]="".join(f"{digest(body)}  {path}\n" for path,body in files.items()).encode()
    with zipfile.ZipFile(out,"w",zipfile.ZIP_DEFLATED,compresslevel=5) as z:
        for path,body in files.items():
            z.writestr(path,body)
    return out.getvalue()
