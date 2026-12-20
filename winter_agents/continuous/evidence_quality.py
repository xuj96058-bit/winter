"""Development-only direction evidence. Sealed evaluation is never a planning feature."""
from collections import Counter
from ..strategy_rsi.judge import RULES

ROUTES={
 'data_gap':('request_data','資料不足，等待有時間戳的新增資料。'),
 'implementation':('repair_once','修復並按原條件重現，保留失敗紀錄。'),
 'duplicate':('change_logic','只改參數或同樣的訊號不重試。'),
 'no_prediction':('counterexample','另設反例比較同一批候選。'),
 'cost':('turnover','固定訊號，先檢查換手與成交成本。'),
 'concentration':('remove_leader','剔除最大貢獻股票，重做配對。'),
 'conditional':('regime','預先指定市況分組，再以後段日期覆核。'),
 'fragile':('simplify','降低自由度，在後續任務覆核。'),
 'insufficient':('await_evidence','等候新證據，不把個別正回報視為成功。'),
 'credible_dev':('challenge','只通過開發篩選，仍需挑戰。'),
 'independent_failure':('seal','只供人手稽核。封存已使用的驗證樣本。')}
def diagnose(item):
    m=item.get('train') or {}
    issues={a['code'] for a in (item.get('diagnosis') or {}).get('issues',[]) if 'code' in a}
    if item.get('outcome')=='invalid':return 'implementation'
    if item.get('duplicate') or item.get('outcome')=='duplicate':return 'duplicate'
    if not m or m.get('missing_held') or m.get('unresolved') or 'missing' in issues:return 'data_gap'
    if m.get('trades',0)<RULES['min_dev_trades']:return 'insufficient'
    if m.get('gross_pct',0)>0>=m.get('return_pct',0) or 'cost' in issues:return 'cost'
    if ('concentration' in issues or (m.get('largest_symbol_share') or 0)>RULES['max_symbol_share']
            or (m.get('best_day_share') or 0)>RULES['max_day_share']):return 'concentration'
    if m.get('return_pct',0)<=0:return 'no_prediction'
    if m.get('positive_blocks',0)<RULES['min_positive_blocks'] or 'unstable' in issues:return 'conditional'
    if item.get('outcome')=='shortlist' and not item.get('dev_reasons'):return 'credible_dev'
    return 'fragile'

def direction(attempts):
    """Prevent one profitable experiment from wiping out an adverse history."""
    tally=Counter(map(diagnose,attempts))
    evaluated=sum(tally.values())-sum(tally[k] for k in ('implementation','duplicate','data_gap'))
    passed=tally['credible_dev']
    distinct=len({a.get('behavior') or a.get('shape') for a in attempts if
                  diagnose(a)=='credible_dev' and (a.get('behavior') or a.get('shape'))})
    strong=bool(distinct>=2 and passed*2>=evaluated and passed*2>=len(attempts))
    if strong:
        code='credible_dev'
    elif passed:
        code='fragile' if evaluated>2 else 'insufficient'
    else:
        code=tally.most_common(1)[0][0] if tally else 'data_gap'
    return dict(classification=code,classes=dict(tally),evaluated=evaluated,
                unique_supported=distinct,supported=passed,credible_development=strong,
                verdict='challenge' if strong else 'pause' if not evaluated else 'weak',route=ROUTES[code][0],
                data_only='development',version=1)

def consecutive(memory,lookup,same):
    """Newest first. A recognised development reset ends the previous sequence for that anchor."""
    completed=set()
    counts=Counter()
    for item in memory:
        rid=item['run']
        if rid not in lookup or rid not in same:continue
        name=lookup[rid]['anchor']
        if name in completed:continue
        ev=item.get('development',{})
        if ev.get('credible_development') is True and ev.get('unique_supported',0)>=2:
            completed.add(name)
        else:
            # For legacy summaries a positive count alone is insufficient to establish evidence.
            counts[name]+=1
    return counts
