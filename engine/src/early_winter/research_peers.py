"""Comparable vendor multiples, kept separate from primary-source DCF inputs."""
from .research_engine import _source_map, _time
from .research_valuation import _scalar, _jsonable, _hash
from datetime import date
import re


def compare_peers(spec, sources, as_of):
    available = _source_map(sources, as_of)
    rows = spec.get('rows', [])
    if not 2 <= len(rows) <= 20:
        raise ValueError('同行比較需要目標公司和至少一家同行。')
    if spec.get('classification') != 'vendor_reported':
        raise ValueError('目前同行表須明示為供應商報告口徑。')
    result, trace, symbols, dates = [], [], set(), set()
    for row in rows:
        ticker = row['ticker']
        if ticker in symbols:
            raise ValueError('同行公司重複。')
        symbols.add(ticker)
        observed = _time(row['observed_at'])
        if observed > _time(as_of):
            raise ValueError('同行價格時間晚於研究截止日。')
        dates.add(observed.isoformat())
        month = row.get('ttm_period_end_month', '')
        if not re.fullmatch(r'\d{4}-\d{2}', month):
            raise ValueError('同行比較需列出 TTM 期末月份。')
        if date.fromisoformat(month + '-01') > _time(as_of).date():
            raise ValueError('TTM 期末不能在未來。')
        item = {k: row.get(k) for k in ('ticker', 'company', 'ttm_period_end_month', 'accounting_basis', 'peer_rationale', 'limitations')}
        item['source_ids'] = []
        if not row.get('accounting_basis') or not row.get('peer_rationale'):
            raise ValueError('需記錄同行比較口徑與業務差異。')
        for field in ('close_price', 'trailing_pe', 'ev_sales', 'ev_ebit'):
            fact = row['metrics'][field]
            if fact.get('assumption') or fact.get('derivation'):
                raise ValueError('同行表只接受有來源的供應商已報告數值。')
            unit = 'USD/share' if field == 'close_price' else 'multiple'
            period = observed.date().isoformat() + ' close' if field == 'close_price' else 'TTM ending ' + month
            value = _scalar(fact, field=ticker + '.' + field, unit=unit, period=period,
                            sources=available, trace=trace, company=ticker)
            if value <= 0:
                raise ValueError('不支援以負倍數計算同行溢價。')
            item[field] = value
            item['source_ids'].extend(fact['source_ids'])
        item['source_ids'] = sorted(set(item['source_ids']))
        result.append(item)
    if len(dates) != 1:
        raise ValueError('同行價格需使用同一觀察時點。')
    target = next((r for r in result if r['ticker'] == spec.get('target')), None)
    if target is None:
        raise ValueError('同行比較缺少目標公司。')
    premiums = [{'peer': r['ticker'], 'metric': field, 'relative_premium': target[field] / r[field] - 1}
                for r in result if r is not target for field in ('trailing_pe', 'ev_sales', 'ev_ebit')]
    return _jsonable({'target': spec['target'], 'classification': 'vendor_reported', 'as_of': as_of,
                     'observed_at': next(iter(dates)), 'rows': result, 'relative_premiums': premiums,
                     'limitations': spec.get('limitations', []), 'trace': trace, 'input_hash': _hash(spec),
                     'source_hashes': {sid: _hash(available[sid]) for sid in sorted({sid for r in trace for sid in r['source_ids']})},
                     'snapshot_note': '收盤日期與本次取得資料的時間分開；這是現在取得的供應商快照，不能冒稱為當時已存檔的歷史研究。',
                     'interpretation': '僅比較供應商報告的歷史倍數；會計期間、盈利品質與業務組合不同，不能直接推導合理目標價。'})
