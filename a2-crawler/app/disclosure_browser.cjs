const os = require('node:os');
const path = require('node:path');

function playwright() {
  const bundled = path.join(os.homedir(), '.cache', 'codex-runtimes', 'codex-primary-runtime',
    'dependencies', 'node', 'node_modules', 'playwright');
  for (const name of [process.env.PQ_PLAYWRIGHT_MODULE, 'playwright', bundled].filter(Boolean)) {
    try { return require(name); } catch (error) { if (error.code !== 'MODULE_NOT_FOUND') throw error; }
  }
  throw new Error('browser_runtime_missing');
}

async function collect() {
  const index = new URL(process.argv[2]);
  const code = process.argv[3];
  const cninfo = index.hostname === 'www.cninfo.com.cn';
  if (index.protocol !== 'https:' || !/^\d{6}$/.test(code) ||
      !['www.cninfo.com.cn', 'www.sse.com.cn'].includes(index.hostname)) throw new Error('browser_data_unavailable');
  const hosts = new Set(cninfo ? [index.hostname, 'static.cninfo.com.cn'] : [index.hostname, 'query.sse.com.cn']);
  const { chromium } = playwright();
  const network = process.argv[4] ? {proxy: {server: process.argv[4]}} : {args: ['--no-proxy-server']};
  const browser = await chromium.launch({headless: true, timeout: 10000,
    ...(process.platform === 'win32' ? {channel: 'msedge'} : {}), ...network});
  try {
    const page = await browser.newPage({serviceWorkers: 'block'});
    let requests = 0;
    let blockedStatus;
    await page.route('**/*', route => {
      const req = route.request();
      const url = new URL(req.url());
      const type = req.resourceType();
      const isListQuery = (cninfo && url.hostname === index.hostname &&
        url.pathname === '/new/hisAnnouncement/query' && ['xhr', 'fetch'].includes(type));
      if (url.protocol !== 'https:' || !hosts.has(url.hostname) || url.port ||
          !['document', 'script', 'stylesheet', 'xhr', 'fetch'].includes(type) ||
          (type === 'document' && url.href !== index.href) ||
          (req.method() !== 'GET' && !(req.method() === 'POST' && isListQuery))) return route.abort();
      if (++requests > 100) return route.abort();
      return route.continue();
    });
    page.on('response', response => {
      const url = new URL(response.url());
      if ((url.pathname === '/new/hisAnnouncement/query' || url.hostname === 'query.sse.com.cn') &&
          [401, 403, 429].includes(response.status())) blockedStatus = response.status();
    });
    const entry = await page.goto(index.href, {waitUntil: 'domcontentloaded', timeout: 14000});
    if (!entry?.ok()) throw new Error('browser_http_' + (entry?.status() ?? 503));
    const selector = cninfo ? `tr.el-table__row:has(a[data-seccode="${code}"])` :
      `tr.modal_pdf_list:has(td[data-seecode="${code}"])`;
    const rows = page.locator(selector);
    try {
      await rows.first().waitFor({state: 'visible', timeout: 7000});
    } catch (error) {
      if (requests > 100) throw new Error('browser_request_budget');
      if (blockedStatus) throw new Error('browser_http_' + blockedStatus);
      throw new Error('browser_data_unavailable');
    }
    if (requests > 100) throw new Error('browser_request_budget');
    const result = await rows.evaluateAll((nodes, cninfo) => nodes.slice(0, 30).flatMap(row => {
      const link = row.querySelector(cninfo ? 'a[data-seccode][href]' : 'a.pdf-first[href]');
      const date = row.cells[row.cells.length - 1]?.innerText.trim();
      if (!link || !date) return [];
      return [{code: cninfo ? link.dataset.seccode : row.cells[0].innerText.trim(),
        organization: cninfo ? link.dataset.orgid : null,
        date, title: link.innerText.trim().replace(/\s+/g, ' '), url: link.getAttribute('href')}];
    }), cninfo);
    process.stdout.write(JSON.stringify(result));
  } finally {
    await browser.close();
  }
}

collect().catch(error => {
  const known = /^(browser_runtime_missing|browser_data_unavailable|browser_request_budget|browser_http_\d{3})$/;
  process.stderr.write(known.test(error.message) ? error.message :
    error.name === 'TimeoutError' ? 'browser_timeout' : 'browser_launch_failed');
  process.exitCode = 1;
});
