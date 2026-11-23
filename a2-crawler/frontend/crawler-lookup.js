function node(tag, text) {
  const element = document.createElement(tag);
  if (text) element.textContent = text;
  return element;
}

function sourceLink(label, value) {
  if (!value) return null;
  try {
    const url = new URL(value);
    if (!['http:', 'https:'].includes(url.protocol) || url.username || url.password) return null;
    const link = node('a', label);
    link.href = url.href;
    link.target = '_blank';
    link.rel = 'noopener noreferrer';
    return link;
  } catch {
    return null;
  }
}

function displayDate(value) {
  if (/^\d{4}-\d{2}-\d{2}$/.test(value ?? '')) return value;
  const date = new Date(value || NaN);
  return Number.isNaN(date.getTime()) ? '' : date.toLocaleString();
}

function renderMacroSeries(container, payload) {
  const isAnnualPercent = payload.unit.toLowerCase() === 'annual percent change';
  const unit = isAnnualPercent ? '同比变化（%）' : ({'Percent': '百分比（%）', 'Percent of GDP': '占 GDP 比重（%）'}[payload.unit] || payload.unit);
  const isPercent = isAnnualPercent || payload.unit.startsWith('Percent');
  const isWorkbook = payload.source_format === 'weo_workbook';
  const table = node('table');
  table.className = 'crawler-lookup-series';
  table.append(node('caption', '单位：' + unit));
  const head = table.createTHead().insertRow();
  for (const label of ['年份', '数值', isWorkbook ? '数据状态' : '预测期']) {
    const cell = node('th', label);
    cell.scope = 'col';
    head.append(cell);
  }
  const body = table.createTBody();
  for (const [year, value] of Object.entries(payload.observations)) {
    const row = body.insertRow();
    const yearHeader = node('th', year);
    yearHeader.scope = 'row';
    row.append(yearHeader, node('td', isPercent ? value + '%' : String(value)),
      node('td', Number(year) >= payload.projection_start ? (isWorkbook ? 'IMF 估算或预测' : 'IMF 预测期') : '—'));
  }
  const description = payload.latest_actual_period ? node('p', 'IMF 标注的最后实际数据期 · ' + payload.latest_actual_period) : null;
  container.replaceChildren(...(description ? [description, table] : [table]));
}

function resultRow(item, request, signal) {
  const row = node('li');
  const times = [(item.source_name || ''),
    item.provenance_type === 'third_party_archive' && '第三方档案',
    item.kind === 'filing_metadata' && (item.form_label || '申报索引'),
    item.collection_kind === 'history' && !item.archive_only && '历史回补',
    item.archive_only && '机构历史档案',
    item.kind === 'feed_notice' && (item.body_status === 'available' ? '正文已保存' :
      item.body_status === 'pending' ? '正文待补' : '仅来源链接'),
    item.page_date && ((item.kind==='filing_metadata' ? '申报日期 ' :
      item.editorial_date ? '目录更新日期 ' : item.evidence_kind === 'issuer_disclosure_index' ?
        '公告日期 ' : '页面日期 ') + displayDate(item.page_date)),
    item.published_at && ('发布时间 ' + displayDate(item.published_at)),
    item.first_seen_at && ('首次采集 ' + displayDate(item.first_seen_at))];
  const meta = node('p', times.filter(Boolean).join(' · '));
  meta.className = 'muted';
  row.append(node('strong', item.title || '未提供标题'), meta);
  const archive = item.archive_url === item.source_url;
  const links = (item.kind === 'macro_series'
    ? [sourceLink('在 IMF 官网看图表', item.display_url),
      sourceLink(item.source_format === 'weo_workbook' ? '下载 IMF 原始工作簿' : '查看原始数据（JSON）', item.source_url)]
    : [sourceLink(archive ? '查看档案页' : '打开来源页面', item.source_url),
      sourceLink('打开官方文字稿（PDF）', item.transcript_url),
      sourceLink(item.evidence_kind === 'publisher_episode_notice' ? '查看节目官方目录' : '查看官方公告列表', item.source_index_url),
      archive ? null : sourceLink('查看档案页', item.archive_url)]).filter(Boolean);
  if (links.length) {
    const actions = node('p');
    actions.className = 'crawler-lookup-links';
    actions.append(...links);
    row.append(actions);
  }
  if (item.detail_path) {
    const details = node('details');
    const fullText = node('div');
    fullText.className = 'crawler-lookup-body';
    details.append(node('summary', item.kind === 'macro_series' ? '查看已存数据' : '查看已存原文'), fullText);
    let loading = false;
    let loaded = false;
    details.addEventListener('toggle', async () => {
      if (!details.open || loading || loaded || signal.aborted) return;
      loading = true;
      fullText.textContent = '正在读取已存原文…';
      try {
        const record = await request(item.detail_path, {}, signal);
        if (item.kind === 'macro_series') {
          renderMacroSeries(fullText, record.payload);
        } else {
          fullText.textContent = record.main_text || record.body_text || '这条记录暂无可显示正文。';
        }
        loaded = true;
      } catch (error) {
        if (!signal.aborted) fullText.textContent = error.message + '。收起并重新展开可重试。';
      } finally {
        loading = false;
      }
    });
    row.append(details);
  }
  return row;
}

const coverageLabels = {
  sec_metadata: '上市公司申报索引', sec_institution_metadata: '机构申报索引',
  sec_institution_archive: '机构历史申报索引',
  sec_person_metadata: '个人权益申报索引', limited_form_4: '上市公司 Form 4 筛选',
  official_statistics: '官方统计数据', html_body: '已存原文', official_notice_links: '公告链接',
  publisher_episode_links: '节目链接', sec_adapter_ready: '已接通，暂无记录',
  publisher_research_links: '研究目录链接', publisher_article_links: '媒体文章链接',
  publisher_interview_links: '公开访谈档案',
  probe_failed: '入口试读未通过',
  issuer_disclosure_links: '上市公司公告索引',
  candidate: '待核对', source_url_missing: '缺少来源网址', permission_required: '需要许可',
  account_required: '下载需登录',
  candidate_needs_confirmation: '找到可能的原始入口',
  official_api_required: '待配官方接口', client_access_required: '需获准的客户接口',
  access_denied: '入口访问受限', no_active_feed: '订阅无记录',
  statistics_adapter_ready: '统计接口已接，暂无记录', feed_adapter_ready: '订阅已接，暂无记录',
  html_adapter_ready: '正文入口已接，暂无记录',
};

export function mountCoverage(dialog, request, query) {
  const section=dialog.querySelector('[data-coverage]');
  if (!section) return;
  const summary=section.querySelector('[data-coverage-status]');
  const list=section.querySelector('[data-coverage-list]');
  const filter=section.querySelector('[data-coverage-filter]');
  let data, task;
  const render=()=>{
    if (!data) return;
    const items=data.items.filter(x => filter.value==='all' || Boolean(x.records)===(filter.value==='saved'));
    const ul=node('ul');
    for (const item of items) {
      const row=node('li');
      const button=node('button',`第${item.number}项 · ${item.name}`);
      button.type='button';
      button.addEventListener('click',()=>query(item.number));
      const info=[coverageLabels[item.coverage] || '状态待核对',
        ['dns_unavailable','non_public_dns'].includes(item.evidence?.last_outcome) ? '最近一次检查未能解析源站' : null,
        item.records ? `${item.records} 条` : null,
        item.notice_records ? `${item.notice_records} 条订阅索引` : null,item.reason,item.scope_note].filter(Boolean);
      const text=node('p',info.join(' · '));
      text.className='muted';
      row.append(button,text);
      ul.append(row);
    }
    list.replaceChildren(ul);
    summary.textContent=`${data.entries_with_records}/${data.catalog_entries} 项已有记录 · 当前显示 ${items.length} 项`;
  };
  section.addEventListener('toggle',async()=>{
    task?.abort();
    if (!section.open) return;
    const controller=task=new AbortController();
    summary.textContent='正在读取本机覆盖情况…';
    try {
      data=await request('/api/v1/crawler/coverage',{},controller.signal);
      if (!controller.signal.aborted) render();
    } catch {
      if (!controller.signal.aborted) summary.textContent='暂时无法读取。收起后再展开重试。';
    }
  });
  filter.addEventListener('change',render);
  dialog.addEventListener('close',()=>{
    task?.abort(); data=null; section.open=false; list.replaceChildren();
  });
}

export function mountCrawlerLookup(dialog, openButton, request) {
  const form = dialog.querySelector('form');
  const input = form.elements.question;
  const results = dialog.querySelector('[data-results]');
  const status = dialog.querySelector('[data-status]');
  const submit = form.querySelector('button');
  let active;
  mountCoverage(dialog,request,(number)=>{
    input.value=`第${number}项爬到了什么？`;
    form.requestSubmit();
  });
  openButton.onclick = () => {
    dialog.showModal();
    input.focus();
  };
  dialog.querySelector('[data-close]').onclick = () => dialog.close();
  dialog.addEventListener('close', () => {
    active?.abort();
    submit.disabled = false;
    results.replaceChildren();
    status.textContent = '';
  });
  form.onsubmit = async event => {
    event.preventDefault();
    const question = input.value.trim();
    if (!question) {
      status.textContent = '请输入要查的来源或人物。';
      return;
    }
    active?.abort();
    const controller = active = new AbortController();
    submit.disabled = true;
    status.textContent = '正在查询已采集资料…';
    results.replaceChildren();
    try {
      const data = await request('/api/v1/crawler/lookup', {}, controller.signal, { body: { question } });
      if (controller.signal.aborted) return;
      const count = data.has_more ? ' 还有更早的记录。' : '';
      status.textContent = [data.scope, data.message + count].filter(Boolean).join(' · ');
      if (data.items.length) {
        const list = node('ul');
        for (const item of data.items) list.append(resultRow(item, request, controller.signal));
        results.append(list);
      } else {
        const references = data.review_links?.length ? data.review_links :
          [{label: '打开原网站', url: data.reference_url}];
        const links = references.map(({label, url}) => sourceLink(label, url)).filter(Boolean);
        if (links.length) {
          const actions = node('p');
          actions.className = 'crawler-lookup-links';
          actions.append(...links);
          results.append(actions);
        }
      }
    } catch (error) {
      if (!controller.signal.aborted) {
        status.textContent = error.status === 405
          ? '页面使用的请求方式与后端不匹配。请刷新监控页面后再查询。'
          : error.message;
      }
    } finally {
      if (active === controller) submit.disabled = false;
    }
  };
}
