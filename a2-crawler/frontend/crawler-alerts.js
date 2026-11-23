const sources = {
  fed_policy: '美联储货币政策公告', ecb_press: 'ECB 快讯',
  hkma_en: '港金管局英文公告', hkma_zh: '港金管局繁中公告', fraunhofer_ipt: 'Fraunhofer IPT',
  macrovoices: 'MacroVoices 播客',
  pxs_research: 'PXS Research',
  bcg_podcast: 'BCG 官方播客',
  mckinsey_podcast: '麦肯锡官方播客', rhodium_cim: '荣鼎清洁投资报告', kuveyt_portfoy: 'Kuveyt Türk 基金公告',
  zerohedge_rss: 'ZeroHedge 文章索引',
  macro_roundup: 'Macro Roundup 每日索引',
  eia_today: 'EIA Today in Energy',
  allin_episodes: 'All-In Podcast', a16z_show: 'The a16z Show', sohu_data_elements: '数据要素社',
  haver_economy: 'Haver Economy in Brief', gartner_newsroom: 'Gartner Newsroom',
  bloomberg_odd_lots: 'Bloomberg Odd Lots', bloomberg_surveillance: 'Bloomberg Surveillance',
  meta_collison_interview: 'Meta · Patrick Collison 对谈',
  guotai_haitong: '国泰海通证券', tianfeng_securities: '天风证券', guosen_securities: '国信证券',
};
const states = {
  baseline: '建立历史基线', new_records: '已保存新记录', no_update: '暂未发现新增',
  coverage_gap: '来源窗口有缺口', not_checked: '尚未检查',
  non_public_dns: '源站域名解析不可用', dns_unavailable: '源站域名解析失败',
};
const bodyNames = {available: '正文已保存', pending: '正文待补', link_only: '提供官方链接', source_only: '请读源站正文'};
const path = '/api/v1/crawler/alerts';

function make(tag, text) {
  const n = document.createElement(tag);
  if (text !== undefined) n.textContent = text;
  return n;
}
function moment(value) {
  return new Date(value).toLocaleString('zh-CN', {hour12: false});
}
function urlLink(label, value) {
  try {
    const url = new URL(value);
    if (url.protocol !== 'https:' || url.username || url.password) return null;
    const link = make('a', label);
    link.href = url.href; link.target = '_blank'; link.rel = 'noopener noreferrer';
    return link;
  } catch { return null; }
}

export function mountCrawlerAlerts(dialog, button, request) {
  const status = dialog.querySelector('[data-status]');
  const rows = dialog.querySelector('[data-alerts]');
  const pairSummary = dialog.querySelector('[data-pairs]');
  const sourceSummary = dialog.querySelector('[data-sources]');
  const filter = dialog.querySelector('[data-source-filter]');
  const notes = new Map();
  let controller, timer, cursor, newestReceipt, lastSummary = 0;
  const stop = () => { controller?.abort(); clearTimeout(timer); };
  function draw() {
    const list = make('ul');
    for (const record of [...notes.values()].sort((a, b) =>
      Date.parse(b.first_seen_at) - Date.parse(a.first_seen_at) ||
      (b.page_date || '').localeCompare(a.page_date || '')).slice(0, 25)) {
      const li = make('li');
      const link = urlLink(record.title, record.url);
      if (link) li.append(link);
      const meta = make('p', [
        sources[record.source], record.sample_kind === 'live' ? '持续检查中新发现' :
          record.sample_kind === 'catchup' ? '补入记录' : '历史基线',
        record.published_at ? '源站标注 ' + moment(record.published_at) :
          record.page_date ? (record.source === 'pxs_research' ? '目录更新日期 ' : '源站日期 ') + record.page_date + '（无时分秒）' : '发布时间未知',
        'A2 发现 ' + moment(record.first_seen_at), bodyNames[record.body_status],
      ].filter(Boolean).join(' · '));
      meta.className = 'muted';
      li.append(meta);
      if (record.detail_path) {
        const details = make('details');
        const body = make('p');
        body.className = 'crawler-lookup-body';
        details.append(make('summary', '查看已存正文'), body);
        details.ontoggle = async () => {
          if (!details.open || body.dataset.loaded || body.dataset.loading) return;
          const signal = controller.signal;
          body.dataset.loading = 'true';
          body.textContent = '正在读取…';
          try {
            const document = await request(record.detail_path, {}, signal);
            body.textContent = document.main_text || '暂无正文';
            body.dataset.loaded = 'true';
          } catch {
            if (!signal.aborted) body.textContent = '读取失败，重新展开可重试。';
          } finally { delete body.dataset.loading; }
        };
        li.append(details);
      }
      list.append(li);
    }
    rows.replaceChildren(...(list.children.length ? [list] : [make('p', '还没有保存的公告。')]));
  }
  async function summaries(signal) {
    lastSummary = Date.now();
    const [health, data, timing] = await Promise.all([
      request(path + '/sources', {}, signal), request(path + '/pairs', {limit: 20}, signal),
      request(path + '/checks', {}, signal).catch(() => ({items: []})),
    ]);
    if (signal.aborted) return;
    const eligible = data.items.filter(row => row.status === 'live_pair');
    const example = eligible[0];
    pairSummary.textContent = example
      ? `港金管局：最近 20 项公告中有 ${eligible.length} 对有效观察。最近一对中文减英文 ${example.observed_chinese_minus_english_seconds} 秒` +
        (example.check_window_overlap ? '；两边检查窗口重叠，无法确定实际发布先后。' : '；这是本机对两个接口的观察。')
      : '港金管局：暂无有效的实时中英配对。历史基线可核对编号，不能用来算领先时间。';
    sourceSummary.replaceChildren(make('p', health.continuous_configured
      ? '已配置连续检查；检查是否运行请看各来源的最近成功时间。'
      : '当前 API 未配置连续检查；以下为已保存的结果。'));
    const measured = new Map(timing.items.map(row => [row.source, row]));
    for (const item of health.items) {
      const metric = measured.get(item.source);
      const cadence = metric?.regular_interval_samples >= 5
        ? ` · 正常检查间隔 P95 ${metric.regular_interval_p95_seconds} 秒（${metric.regular_interval_samples} 个间隔）`
        : '';
      const interruption = metric?.interrupted_intervals
        ? ` · ${metric.interrupted_intervals} 次检查中断，最长 ${Math.round(metric.longest_check_interval_seconds)} 秒`
        : '';
      const counts = metric?.checks ? ` · 最近24小时成功 ${metric.successful_checks}/${metric.checks} 次` : '';
      const schedule = item.target_interval_seconds == null ? ' · 手动核对的历史档案' : '';
      sourceSummary.append(make('p', `${sources[item.source]} · ${item.records} 条 · ` +
        (item.paused ? '已暂停' : states[item.last_outcome] || '检查失败，等待重试') +
        ` · 最近成功 ${item.last_ok_at ? moment(item.last_ok_at) : '未知'}` + schedule + counts + cadence + interruption));
    }
  }
  async function update(signal, initial = false) {
    let delay = 2000;
    try {
      if (initial || !cursor) {
        // Capture the cursor first so a concurrent arrival cannot fall between history and updates.
        cursor = (await request(path + '/state', {}, signal)).cursor;
        const history = await request(path, {limit: 35, source: filter.value}, signal);
        if (signal.aborted) return;
        notes.clear();
        for (const detail of history.items) notes.set(detail.notice_id, detail);
        draw();
        await summaries(signal);
      } else {
        const page = await request(path + '/changes', {after: cursor}, signal);
        if (signal.aborted) return;
        const visible = page.items.filter(detail => !filter.value || detail.source === filter.value);
        for (const detail of visible) notes.set(detail.notice_id, detail);
        while (notes.size > 100) notes.delete(notes.keys().next().value);
        if (visible.length) {
          draw();
          const update = visible.findLast(item => item.kind === 'notice' && item.sample_kind === 'live');
          if (update && document.visibilityState === 'visible') {
            requestAnimationFrame(() => requestAnimationFrame(() => {
              if (!signal.aborted && document.visibilityState === 'visible') {
                newestReceipt = new Date();
                status.textContent = '本页呈现新公告：' + moment(newestReceipt);
              }
            }));
          }
        }
        if (visible.length || Date.now() - lastSummary >= 30000) summaries(signal).catch(() => {});
        cursor = page.next_cursor;
        if (page.has_more) delay = 0;
      }
      if (!signal.aborted && !newestReceipt) status.textContent = '页面打开时检查新增公告。';
    } catch (error) {
      if (signal.aborted) return;
      if (initial || error.status === 409) cursor = null;
      status.textContent = error.status === 409 ? '增量历史已过期，正在重新同步。' : '暂时无法取数，稍后会重试。';
      delay = 6000;
    } finally {
      if (!signal.aborted) timer = setTimeout(() => update(signal), delay);
    }
  }
  button.onclick = () => {
    stop(); controller = new AbortController(); cursor = null; newestReceipt = null;
    status.textContent = '正在读取…'; rows.replaceChildren(); pairSummary.textContent = ''; sourceSummary.replaceChildren();
    dialog.showModal();
    update(controller.signal, true);
  };
  filter.onchange = () => {
    stop(); controller = new AbortController(); cursor = null; newestReceipt = null;
    status.textContent = '正在读取…'; rows.replaceChildren();
    update(controller.signal, true);
  };
  dialog.querySelector('[data-close]').onclick = () => dialog.close();
  dialog.addEventListener('close', stop);
}
