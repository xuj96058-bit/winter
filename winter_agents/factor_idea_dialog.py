"""Route natural-language factor ideas to proposals. Chat never grants consent or runs a backtest."""
import json
import re
import unicodedata
from .output_language import wording

DAY = re.compile(r"day[\s-]*trad(?:e|ing)|intra[\s-]*day|日[內内](?:交易|策略|操作|短[線线])?|當[沖冲]|当冲|即日(?:交易|短[線线])|不(?:留倉|留仓)過夜")
IDEA = re.compile(r"策略|草稿|想法|因子|組合|组合|每[周週月日天]|strategy|blend|draft|factor")
WANT = re.compile(r"我想|我希望|(?:請|请|幫我|帮我)|打造|設計|设计|構建|构建|建[立構构]|組[合建]|组[合建]|生成|提供|擬[定訂]|拟|[选選挑].{0,3}因子|用|want|design|build|draft|propose")
BLEND = re.compile(r"多因子|因子[组組]合|[组組]合.{0,5}因子|[配挑选選].{0,5}因子|因子配[置搭]|factor blend|multi.factor")
INFO = re.compile(r"(?:什[麼么]是|甚麼是|介紹一下|介绍一下|解釋一下|解释一下|列出.{0,6}已保存|查[看詢询].{0,6}(?:已存|已保存|結果|结果)|what is|explain|show saved)")
STYLE = [re.compile(x) for x in (r"動能|动能|momentum",r"波動|波动|volatility",r"反[轉转]|reversal",r"高[位點点]|52\s*[周週]",r"[kＫ]\s*[线線]|蠟燭|蜡烛",r"成交量|量價|量价")]
OPEN = re.compile(r"(?:好[，, ]*)?(?:(?:我已|我|請|请|幫我|帮我|現在|现在)?\s*(?:確認|确认|同意|執行|执行|打開|打开|查看|修改|回[測测]|接受|核對|核对|confirm|review|open|run)(?:並|并|及|再|後|后|這份|这份|這個|这个|呢個|這|这|回[測测]|策略|草稿|一下|吧|[\s。.!！])*)",re.I)
STOP = re.compile(r"(?:不要|唔好|暫時不|暂时不|毋須|无需|不需|不用|不想|停止|取消)\s*(?:再|幫我|帮我)?\s*(?:生成|建立|設計|设计|製作|制作|打造|改寫|改写)(?:這份|此|这份)?(?:.{0,5})?(?:草稿|策略|組合|组合)")
ORDER = re.compile(r"(?:請|请|幫我|帮我|立即|直接)(?:現在|现在)?(?:買入|买入|賣出|卖出)|啟動實盤|启动实盘|place (?:a |an )?order|下[單单]|落[單单]|提交委[託托]")

ROSTER = re.compile(r"qqq\s*(?:的\s*)?(?:成[分份]股|持股|持[倉仓]股)", re.I)
TICKER = r"(?!(?i:day\s*trad|winter|top\s*\d))[A-Za-z]{1,6}(?:[.-][A-Za-z])?(?![a-zA-Z0-9_.-])"
POOL = re.compile(r"(?:自[訂订定]義?|自定义)?(?:股票池|美股代[碼码]|代[碼码])\s*[:=]\s*("
                  + TICKER + r"(?:[\s,、]+" + TICKER + r")*)")

def _pool(question):
    text=unicodedata.normalize("NFKC",question)
    codes=POOL.search(text)
    if codes:
        return (text[:codes.start()]+text[codes.end():]).strip(" ,;。"),dict(pool_kind="custom",symbols=codes[1])
    if ROSTER.search(text) or (DAY.search(text.lower()) and not re.search(r"ETF|板[塊块]|行[業业]", text,re.I)):
        return question,dict(pool_kind="qqq_holdings")
    return question,{}

def dispatch(db,cid,question,route,options,*,as_of=None):
    if route not in ("auto","chat","a3") or as_of or any(options.get(k) for k in ("confirm_draft_id","report_id")):
        return None
    text=unicodedata.normalize("NFKC",question).lower().strip()
    scrub=re.sub(r"(?:不要|暫時不要|暂时不要|請勿|请勿|不會|不会|不|唔好)\s*(?:自動|自动)?\s*(?:下[單单]|落[單单])","",text)
    if ORDER.search(scrub) or STOP.search(text):return None
    if OPEN.fullmatch(text):
        last=db.execute("SELECT role,artifact FROM messages WHERE conversation_id=? ORDER BY id DESC LIMIT 1",(cid,)).fetchone()
        if last and last['role']=='assistant' and last['artifact']:
            a=json.loads(last['artifact'])
            if a.get('type')=='blend_idea_draft':
                return dict(source="rule",intent="scenario_lookup",blend_idea=True,open_draft_id=a['draft_id'])
        return None
    if INFO.search(text):return None
    if (ROSTER.search(text) or POOL.search(text)) and (DAY.search(text) or IDEA.search(text)):
        return dict(source="rule",intent="scenario_lookup",blend_idea=True)
    # A complete shorthand specification is common in chat as well as the form.
    # Require day-trade intent plus an actionable rule before handling verb-free text.
    if DAY.search(text) and any(x.search(text) for x in STYLE) and re.search(
            r"(?:%|成|[選选買买持]\s*[零〇一二兩两三四五六七八九十\d]|(?:09|15|16):\d{2})",text):
        return dict(source="rule",intent="scenario_lookup",blend_idea=True)
    if not WANT.search(text) and not re.search(r"每[週周日月].*[选選買买]",text):return None
    if (DAY.search(text) and IDEA.search(text)) or BLEND.search(text) or (
            sum(bool(x.search(text)) for x in STYLE)>=2 and IDEA.search(text)):
        return dict(source="rule",intent="scenario_lookup",blend_idea=True)
    return None

def reply(question,language,open_id=None,*,autonomous=False):
    from . import factor_idea_drafts as drafts
    t=wording(language)
    if open_id:
        d=drafts.load(open_id)
    else:
        idea,universe=_pool(question)
        try:
            d=drafts.propose(idea,**universe)
        except (OSError,ValueError,RuntimeError) as err:
            if not universe:raise
            msg=t("未能建立股票池草稿。到策略開發部核對代碼和行情後可再試。","Couldn't prepare the stock pool. Review symbols and data in Strategy Development.")+" "+str(err)
            return dict(type="blend_pool_input",idea=idea,universe=universe,markdown=msg,summary=msg,output_language=language)
    spec=d['spec']; lines=[]
    if open_id:
        lines.append(t("先核對這個版本。在策略開發部確認和執行歷史回測，這句對話不會代你確認。",
                       "Review this version in Strategy Development. Chat does not confirm the draft or run its historical test."))
    if d['questions']:
        lines.append(t("有條件需要釐清，這份草稿不能確認。","Some conditions require clarification before confirmation."))
        lines.extend("• "+q for q in d['questions'])
    else:
        lines.append(t("這是按你想法提出的因子草稿。","Here is the proposed factor blend for your idea."))
    for f in spec['factors']:
        dr=t("高分優先","high scores first") if f['direction']=='strongest' else t("低分優先","low scores first")
        lines.append(f"• {f['name']} (`{f['id']}`) · {f['weight_pct']:g}% · {dr}")
    freq={'daily':t('每日','daily'),'weekly':t('每週','weekly'),'monthly':t('每月','monthly')}.get(spec.get('frequency'),'—')
    if spec.get("pool_kind")=="qqq_holdings":
        asof=spec["pool_info"]["as_of"]
        lines.append(t(f"全期固定使用 Invesco {asof} 的 QQQ 成分股，共 {len(spec['universe'])} 個代碼。未還原歷史成分變動。",
                       f"Fixed Invesco QQQ holdings as of {asof}, {len(spec['universe'])} tickers. Historical membership is not reconstructed."))
    elif spec.get("pool_kind")=="custom":
        lines.append(t("自訂股票池","Custom pool")+" · "+", ".join(spec["universe"]))
    elif spec.get("mode")=="day_trade":
        lines.append(t("使用原有 11 隻板塊 ETF。","Uses the original 11 sector ETFs."))
    lines.append(t(f"按前一交易日收市資料計分，{freq}選 {spec['top_k']} 隻等權配置。",
                   f"Rank with data through the previous session close and allocate equally to {spec['top_k']} instruments, {freq}."))
    if spec.get('mode')=='day_trade':
        start=drafts.ENTRY_CLOCKS[spec['entry']]
        end="15:55" if spec['exit']=='close_minus_5m' else "16:00"
        lines.append(t(f"常規交易日按紐約時間 {start} 入場、{end} 清倉，每晚持現金。盤中成交以歷史 5 分鐘行情估算。",
                       f"On a regular session enter at {start} New York and exit at {end}, with no overnight positions. Fills use historical five-minute bars."))
    if autonomous and not d["questions"]:
        lines.append(t("策略開發部會按這版因子及成本執行歷史驗證。", "Strategy Development will test this version and its costs against historical data."))
    elif not autonomous:
        lines.append(t("打開草稿可核對每個因子的理由、資料及成本，修改後需重新確認。研究不會開立帳戶。",
                       "Open the draft to check factor rationales, data and costs. Edits require a fresh confirmation. Research cannot open an account."))
    answer="\n\n".join(lines)
    return dict(type="blend_idea_draft",draft_id=d["id"],idea=d["idea"],status=d["state"],markdown=answer,
                summary=answer,output_language=language)
