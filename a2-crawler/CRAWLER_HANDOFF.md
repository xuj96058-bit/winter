# A2 采集、监控与取数交接

A2 向下游提供公开人物发言、机构正文和公司申报记录。采集层负责正文提取、基础字段标准化、去重、来源与历史版本。业务清洗、主题判断、市场影响和交易分析由下游处理。现有分析与问答模块保留，以下接口均可独立使用，无需模型额度。

本机实测、架构及逐步验收见 [A2_SELF_TEST.md](A2_SELF_TEST.md) 和 [A2_ACCEPTANCE.md](A2_ACCEPTANCE.md)。

## 首次接入与验收

### 选择部署方式

| 方式 | 调用方如何取数 |
| --- | --- |
| 各自部署 | 按 [安装与启动](README.md#安装与启动) 配置 Python 和 PostgreSQL，使用本机地址 `http://127.0.0.1:8000`。新库从空状态开始，执行采集后即可查询。 |
| 共用服务 | 由部署人员提供调用方可访问的 A2 服务地址，调用方通过 HTTP API 或增量订阅读取同一数据库中的记录。当前包默认本机部署，共用地址由团队部署时配置。 |

[84 项覆盖表](A2_COVERAGE_84.json)记录了交付环境中已入库的 58 项及其覆盖范围。包内提供代码、迁移、配置模板和接口示例。部署时使用各自的数据库和凭证，覆盖和记录数量取决于实际采集结果。

### 首次取数

完成安装与数据库迁移，并启动 API 后，在项目目录执行一次有限采集。以 EIA 为例，此步骤使用公开订阅。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m app.crawler_alerts once --source eia_today
$notices = Invoke-RestMethod -Uri 'http://127.0.0.1:8000/api/v1/crawler/alerts?source=eia_today&limit=1'
$notices.items | Select-Object title, url, first_seen_at, body_status
```

返回记录的标题、来源链接和首次发现时间即通过基础取数验收。快讯先入库，正文可由后台补齐。如需单独试读正文，执行 `python -m app.crawler_alerts bodies --source eia_today`，再查询有 `detail_path` 的记录。

EIA 的基础取数使用公开订阅，向量索引、模型 API Key、INVESTAT 订阅和 SEC 邮箱可留到相应功能启用时再配置。使用 Playwright 的券商公告入口另见 [验收方式](#验收方式)。

### 新增与历史资料

- **新增。** 在 `.env` 设置 `PQ_FAST_DISCOVERY_ENABLED=true` 与 `PQ_ALERT_MONITOR_ENABLED=true`，再用 `deploy.ps1 -Action Start -Collector` 启动 API 和采集进程。已有进程时先用 `deploy.ps1 -Action Stop -Collector` 重启以读取配置。采集进程按各来源设置检查、去重并入库。SEC 定时索引另需 `PQ_SEC_DISCOVERY_ENABLED=true` 和项目联系邮箱。调用方通过增量接口读取并保留游标。
- **历史。** 首轮采集保存源站当前提供的一批历史记录。支持档案回补的来源可另跑有限采集命令，例如 [SEC 年报、季报和 13F 档案](#sec-本机启动)。可回补的时间范围取决于源站保留窗口。调用方需要交付环境中原先保存的历史数据时，应访问指向该数据库的 A2 服务。

### 常见运行结果

| 现象 | 检查方式 |
| --- | --- |
| 监控页面打不开 | 在项目目录运行 `deploy.ps1 -Action Status` 检查 API。默认地址为 `http://127.0.0.1:8000`，端口有修改时使用实际端口。 |
| 采集取数暂无记录 | 先运行该来源的有限采集，再检查接口的 `items`。`A2_COVERAGE_84.json` 是交付环境快照，当前库以 `/api/v1/crawler/coverage` 返回值为准。 |
| 一次采集返回 `not_due` 或 `no_update` | `not_due` 表示还没到下一次检查时间。`no_update` 表示已完成检查且没有新增。可在「公告快讯 → 各来源检查状态」查看最近成功时间。 |
| SEC 返回 `contact_required` | 检查运行采集的主机是否在本机 `.env` 填写了有效的 `PQ_SEC_CONTACT_EMAIL`。 |
| 有标题和链接，正文还未就绪 | `pending` 表示正文待补，后续可能收到同一个 `notice_id` 的正文更新。`link_only` 表示该来源提供索引，调用方可用链接查看原文。 |
| 调用增量接口返回 HTTP 409 | 重新取增量起点并同步历史，再用新游标续读。旧游标应沿用于原部署和原过滤范围。 |

## 待接入来源与所需条件

本次交付有 58 项保存了记录，以下 26 项还未入库。编号对应 [84 项覆盖表](A2_COVERAGE_84.json)。覆盖表同时提供发布方入口、候选证据或已核对的使用条件。

| 编号及来源 | 当前情况和接入条件 |
| --- | --- |
| 6 HKEX DI | 已找到港交所权益披露入口。需要获准的 DI 数据接口或可用于本项目的授权导出。 |
| 9 FUNDA | 发布方对系统化采集要求书面许可。 |
| 10 SemiWiki | 有公开 RSS，仍需确认发布方允许本项目存储和使用哪些内容。 |
| 15 Damnang、19 Omer Cheema、30 Fireside Alpha、36 Michael Howell／Capital Wars、46 Bison Insights | 五项均由 Substack 托管，需核实平台允许的采集方式或取得发布方提供的获准供数入口。 |
| 23 Jim Bianco／Bianco Research | 研究入口要求登录。公开播客的托管规则入口跳转到网页，待找到可采集的官方订阅。 |
| 24 Peter Berezin | 已找到 BCA 官方作者页。研究材料需要发布方许可。 |
| 32 SemiAnalysis | 发布方限制系统化采集，需要获准的接口或数据导出。 |
| 74 Bernstein | 官网限制未经许可的自动抓取，需要获准的研究供数渠道。 |
| 75 Seeking Alpha | 自动下载和索引受限，需要获准的数据渠道。 |
| 7 Serenity、8 パウロ（Paul）、17 Jukan、20 Diligent Plane、42 Quinn政经瞭望、43 Invest with Uncle Scrooge、72 Wall St Engine | 七项均待配置获准的 X 官方接口。Quinn 和 Uncle Scrooge 可从覆盖表打开已核对署名的原帖。 |
| 39 Mark Minervini | 实时评论和交易资讯属于 Private Access 会员服务。存储和团队分发仍需符合授权范围。 |
| 76 TS Lombard | 研究服务由 GlobalData 提供，待取得适用于本项目的客户数据权限。 |
| 29 Jeff Pu | 已有海通署名报告作为候选线索。需确认与 INVESTAT 原文的对应关系，并核对研报存储和分发许可。 |
| 53 KGI Private Wealth | 找到 KGI 香港和新加坡的官方财富管理入口。需靠原文标题、栏目或页眉地区确认所指来源。 |
| 63 财报tracker | 缺可核实的作者或来源网址。可用一篇站内文章的标题和署名继续追查。 |
| 71 Florian | 名称不足以确定对应作者。需补完整姓名、机构或原发账号。 |

## 来源和工具

| 渠道 | 数据与状态 |
| --- | --- |
| ECB、Fed、特朗普归档 | 复用现有官方索引、RSS、事件版本及增量订阅。归档与官方署名分别标记。 |
| INVESTAT 第49项 EIA | 官方 Today in Energy RSS 按 30 分钟目标间隔发现更新，再用现有 Trafilatura 补正文。订阅键 `eia_today`。机构正文仍由 `source=eia` 和独立文档 ID 交付。 |
| INVESTAT 第28项 IMF | 已保存中国、美国、香港、日本、英国、德国、法国和印度的实际 GDP 增长率、平均通胀率、失业率和一般政府总债务占 GDP 比重。前两类来自 DataMapper v2 JSON，后两类来自 IMF 官方 WEO 工作簿。 |
| INVESTAT 的24项公司来源 | SEC EDGAR 申报元数据适配，提供申报类型、日期、原始链接与采集证据。包括台积电、ASML、英伟达、Meta、Tesla、IBM、KKR、联博控股、野村控股和 SpaceX。原 BK 代码仍可查询纽约梅隆银行，结果使用 BNY。 |
| INVESTAT 的11项机构与人物 | 按 SEC 的 CIK 及申报主体名称核对身份。8 项机构申报索引和 3 项个人权益申报索引按目录编号和主体类型区分。13F-NT 是申报通知；它不包含完整持仓。第 27 项是 Atreides 机构资料，第 65 项是 Citadel Advisors 机构资料；两项都不能当作目录人物的个人持仓或发言。 |
| INVESTAT 第31项 Scion | 33 条历史 13F 申报索引，可按 `source_number=31&window=history` 查询。Michael Burry 代表机构签署了申报。 |
| INVESTAT 第16项 ZeroHedge | 从官网公开 RSS 保存标题、订阅时间戳和来源链接。来源键 `zerohedge_rss`，目标检查间隔 15 分钟。 |
| INVESTAT 第18项 Macro Roundup | 官方每日 RSS 的短标题、期次日期和编选目录链接。来源键 `macro_roundup`，目标检查间隔 1 小时。发布时间留空，日期精度为日。 |
| INVESTAT 第3、62项 Haver 与 Gartner | Haver 公开经济评论索引 `haver_economy`，Gartner 新闻室公开公告及新闻稿索引 `gartner_newsroom`。两项定时读取标题、日期和链接。Haver 宏观数据库与 Gartner 订阅研究各自需要许可。 |
| INVESTAT 第11、12、22项播客 | All-In 官网节目目录 `allin_episodes`，Bloomberg 的 `bloomberg_odd_lots` 和 `bloomberg_surveillance`，以及 `a16z_show`。节目索引各自检查，保存标题、发布时间或标注日期和播放页链接。Bloomberg 两档合并历史可用 `source=bloomberg_podcasts`。 |
| INVESTAT 第81项数据要素社 | `sohu_data_elements` 只读已核对的发布方搜狐主页，按作者 ID 和文章 ID 校验，保留标题、源站日期和链接。 |
| INVESTAT 第84项 Meta / Patrick Collison | `meta_collison_interview` 收录 Meta Newsroom 在 2019-11-25 发布的三人访谈索引。按编号或姓名查询可打开原发布页及官方文字稿 PDF。属于有限历史采集。 |
| INVESTAT 第60项 MacroVoices | 从发布方订阅源保存节目标题、日期和节目页链接，不采音频或转录。 |
| INVESTAT 第44项 BCG 播客 | 复用公开 RSS 采集。保存节目标题、日期和节目链接。来源键 `bcg_podcast`，目标检查间隔 4 小时。 |
| INVESTAT 第45项荣鼎报告 | 清洁投资监测项目的报告索引。保留含 Rhodium Group 署名的报告标题、日期和来源链接。来源键 `rhodium_cim`。ClimateDeck 数据下载需要登录。 |
| INVESTAT 第52项 Kuveyt Türk | 基金管理人官网公告索引，含土耳其语标题、公告日期和链接。来源键 `kuveyt_portfoy`。KAP 申报接口另行接入。 |
| INVESTAT 第78项麦肯锡播客 | 发布方订阅源的节目标题、日期和节目页链接。来源键 `mckinsey_podcast`。麦肯锡网站研报需取得采集许可。 |
| INVESTAT 第80项 PXS Research | 每小时检查一次公开首页的近期活动区。查询 `GET /api/v1/crawler/alerts?source=pxs_research` 可读标题、目录更新日期和链接。以链接去重，`published_at` 留空。 |
| INVESTAT 第61、73、77项券商公告 | 用 Playwright 打开巨潮资讯或上交所的公开公告列表。校验证券代码和公告编号，保存标题、公告日期和披露入口。 |
| INVESTAT 第2项 SEC Form 4 | 从上述已配置发行人中筛选，范围为发行人近期申报中的 Form 4。 |
| 其余目录项 | 列入覆盖表。只有主页、缺少地址、访问受限等条目需单独核查，目录里的链接并不自动启动采集。 |

SearXNG 可用于本机候选链接发现。已接的动态券商公告用 Playwright 渲染，其余入口沿用各自的官方 API、订阅源或静态正文读取。SEC 电子申报入口可参阅 [EDGAR API](https://www.sec.gov/search-filings/edgar-application-programming-interfaces) 及 [访问指南](https://www.sec.gov/search-filings/edgar-search-assistance/accessing-edgar-data)。

若本机网络代理为已核对的公开来源域名提供代理专用 DNS 地址，可在服务端本机配置 `PQ_PUBLIC_WEB_USE_SYSTEM_PROXY=true`，使用本机已有的回环 HTTPS 请求代理。配置默认关闭。采集仍核对目标域名、TLS 和 robots.txt。

## 下游调用

| 目的 | 接口 |
| --- | --- |
| 人物目录与发言 | `GET /api/v1/people`，`GET /api/v1/public-records` |
| 按版本读取原文 | `GET /api/v1/events/{event_id}/versions/{version_id}` |
| 人物新增和修订 | 先取 `GET /api/v1/content-stream/state` 的 cursor，再拉取历史并从该 cursor 订阅 `GET /api/v1/content-stream?after=...`。断线用已处理的游标续读，收到 reset 重新同步。 |
| 按问题检索人物证据 | `POST /api/v1/knowledge/search` 已提供原文检索。上层把自然语言转成问题、人物和日期范围等参数。精确时间需求优先使用结构化筛选。 |
| 机构正文 | `GET /api/v1/crawler/institutional-documents?source=eia` 或 `source=treasury`，用返回的 document_id 请求 `GET /api/v1/crawler/institutional-documents/{document_id}` 读取 main_text。列表为最近快照，轮询时按 document_id 去重。 |
| IMF 统计 | `GET /api/v1/crawler/macro-series` 读取各序列最近快照，可加 `country=CHN&indicator=NGDP_RPCH`。通过 `GET /api/v1/crawler/macro-series/{snapshot_id}` 读取特定版本。 |
| 申报查询与增量 | `GET /api/v1/crawler/filings?ticker=NVDA&after=0&limit=50`，可用 `form=4` 或 `filed_from=2023-01-01&filed_to=2023-12-31` 过滤。日期上下界含当天，按 SEC 申报日期处理。默认只列上市公司；机构和个人可按 `source_number=40` 等目录编号查询，也可用 `scope=all` 读取所有类型。提交下游成功后保存 next_cursor。同一游标沿用同一组过滤条件。has_more 为 true 时继续取下一页。 |
| SEC 历史和健康 | `/filings?window=history` 仅取历史回补；只接常规采集的消费者用 `window=regular`，首次新建该过滤的游标后按同一组过滤续读。 `/sec-status` 返回本机计划及定时、手动和历史轮次各自的最近结果。 |
| 13F 持仓明细 | `GET /api/v1/crawler/holdings?source_number=40` 返回已保存的报告及首批持仓行。用返回的 `report.accession` 和 `next_offset` 读取同一版报告后续行。 |
| 84 项来源覆盖 | `GET /api/v1/crawler/coverage` 返回每项的适配状态、记录数和可用的检查证据。 |
| 公告历史与原文 | `GET /api/v1/crawler/alerts?source=fed_policy` 支持按来源筛选及 `before` 分页；按 `notice_id` 可查最新正文状态，`detail_path` 存在时可读已存正文。 |
| 公告增量 | `GET /api/v1/crawler/alerts/state` 取得起点，`GET /api/v1/crawler/alerts/stream?after=…` 订阅 `event: alert`，或用 `/alerts/changes?after=…` 分页查询。 |
| 中英语种配对 | `GET /api/v1/crawler/alerts/pairs` 返回港金管局同编号两端首见时间、前一次成功检查、是否实时样本及观测时差。 |
| 连续检查质量 | `GET /api/v1/crawler/alerts/checks` 返回最近 24 小时的成功次数、覆盖断档、实际成功检查间隔及请求解析耗时。与源站发布至下游收讫的延迟分开。 |

机构文档和人物事件各有独立身份字段。SEC 的 evidence_kind 为 filing_metadata，primary_url 指向原始申报或 accession 索引，接口返回的是元数据。accepted_at 记录 SEC 接收时刻，filed_on 是申报日期，first_seen_at 是采集首次看到的时刻。以 cik 和 accession 作为申报去重键。历史回补与本轮新增在运行状态中区分。

通信使用 HTTP JSON 和人物内容 SSE。采集状态保存在 PostgreSQL，包含已有采集进度、版本、SEC 最新检查与增量位置。组员可在调用侧将任务 trace_id 与 A2 返回的事件、文档或申报标识关联。已有人物 RAG 可查相关原文片段，SEC 申报采用结构化查询。机器取数无需提示词，面向用户的自然语言入口可以由上游 Agent 统一解释参数。

## 独立采集取数

下游清洗应保留原文链接、稳定记录标识、源站标注发布时间或日期、时间精度和 A2 首次发现时间。快讯以 `notice_id` 对齐后补正文，申报以 `cik` 和 `accession` 去重。按美股交易日合并行情时，将精确的发布时间转换到纽约时区，再应用团队的交易日和信息可用时点规则。只有日期的来源保留日期精度。宏观公告允许股票代码为空。时间点与来源链接保留在交付记录中，可在后续分析时追溯。

在本机监控网页顶部点击「采集取数」。可以输入「EIA 最近爬了什么？」「Barr 最近的发言原文」「英伟达有哪些 SEC 申报？」「Bloomberg 最近爬了什么？」或「第 81 项爬到了什么？」。结果带有来源链接和已知日期，入库正文可直接展开。SEC 按申报日期查，新增的公开索引按来源标注日期查。「84 项来源覆盖」展示每项的收录范围和未入库原因。

Agent 也可调用 `POST /api/v1/crawler/lookup`，例如提交 `{"question":"EIA 最近爬了什么？","limit":3}`。正文使用结果中的 `detail_path` 读取。此查询仅访问本机数据，无需模型额度。目录登记、缺少网址和暂无入库会返回各自的状态。未入库条目的 `review_links` 提供身份核对链接，可用 `items` 判断是否已有下游可读记录。

## SEC 本机启动

先运行 `python -m app.migrate` 应用当前版本的全部数据库迁移。

- **独立部署。** 运行 SEC 采集的人员在服务端本机 `.env` 设置 `PQ_SEC_CONTACT_EMAIL`。填写有权用作项目联系人的真实邮箱，可以是部署人员本人邮箱，也可以是团队统一邮箱。邮箱会随请求作为 `User-Agent` 的联系信息发给 SEC，采集结果由 A2 写进数据库。
- **共用服务。** 由运行 SEC 采集的部署人员配置一次。只通过 A2 接口取数的调用方无需另外填写邮箱。
- 包内 `.env.example` 留空。实际邮箱保存在部署主机的 `.env`，上传仓库时保留配置模板。

做有限试采时无需开启定时任务。

```powershell
.\.venv\Scripts\python.exe -X utf8 -m alembic upgrade head
.\.venv\Scripts\python.exe -X utf8 -m app.crawler_sec --ticker NVDA --ticker TSM --dry-run
.\.venv\Scripts\python.exe -X utf8 -m app.crawler_sec --ticker NVDA --ticker TSM
```

不带来源参数时检查 35 个已核对的 SEC 申报主体（24 家上市公司和 11 个机构或个人来源）。可以使用 `--ticker NVDA` 选公司，或用 `--source-number 40` 等目录编号选择来源。首次每个主体保存最多 25 条近期符合条件的申报，之后检查新增。发现近期窗口无法与本地记录衔接时报告 coverage_gap。连续采集使用 `PQ_FAST_DISCOVERY_ENABLED=true` 与 `PQ_SEC_DISCOVERY_ENABLED=true`，每 15 分钟最多发起一轮。沿用请求节流、robots 检查、条件缓存和退避。缺少邮箱时报 contact_required。

确认来源已有首轮记录后，执行 `python -m app.crawler_sec --ticker NVDA --history-days 1826`，可回补 SEC 当前 recent 窗口里符合条件的旧年报和季报。上限为 1,826 天和每家 60 条，实际深度取决于 SEC 当前窗口。输出为申报元数据及原文链接。可问「英伟达 2023 年提交的年报」或「英伟达回补 SEC 申报」。前者按申报日期过滤，后者查历史回补记录。

Scion 的存档可单独使用 `python -m app.crawler_sec --source-number 31` 抓取。此档案每次读取 SEC 当前公开窗口中的最多 100 条 13F 索引，入库归到 `history` 窗口。

Scion 的已保存持仓表可用 `GET /api/v1/crawler/holdings?source_number=31` 查询，目前覆盖 2025-09-30 报告期。

历史持仓表可指定本机索引中已有的申报号。例：`python -m app.crawler_holdings --source-number 40 --accession 0001350694-26-000003` 采集桥水 2026-06-30 报告期。下游查询时在 `/api/v1/crawler/holdings?source_number=40` 加上 `accession=0001350694-26-000003`，可按同一版报告分页。默认仍返回最新已保存报告。报告期和 SEC 申报日期分别使用 `period` 与 `filed_on`。

持仓表为独立的有限采集。迁移完成并先获取对应申报索引后，运行 `python -m app.crawler_holdings --source-number 40`。同一编号可重复检查：按当前本机最新存档的 13F-HR 或 13F-HR/A 读取公开 XML，已保存的申报会直接跳过。桥水为第 40 项、Atreides 为第 27 项、Citadel Advisors 为第 65 项。持仓接口保留报告期、申报号、报告类型、原表链接、金额（美元）、数量及期权标记。行数经封面校验，`value_total_matches` 记录价值汇总是否一致。采集范围为 2023-01-03 起提交的持仓报告。报告按各自申报版本交付，修订合并及持仓分析由下游处理。申报索引沿用定时采集，持仓明细按上述命令更新。 [SEC 表单与计价说明](https://www.sec.gov/rules-regulations/staff-guidance/frequently-asked-questions-about-form-13f)

## 验收方式

IMF 使用 `0029_crawler_imf`。DataMapper 的有限采集命令为 `.\.venv\Scripts\python.exe -X utf8 -m app.crawler_imf`。`--dry-run` 校验解析，`--indicator NGDP_RPCH` 只查实际 GDP 增速。运行 `python -m app.crawler_imf_workbook` 可从已核对的 2026 年 10 月官方工作簿读入 `LUR`（失业率）和 `GGXWDG_NGDP`（一般政府总债务占 GDP 比重）。保存 2023–2031 年中源文件有值的年份。工作簿的 `latest_actual_period` 是源文件字段，财政年度按起始年对应表中年度列。之后的值为 IMF 估算或预测。工作簿下载固定在已核对的发布批次，后续批次需更新下载入口。 [IMF DataMapper API](https://www.imf.org/external/datamapper/api/help) · [官方工作簿入口](https://data.imf.org/datasets/WEO)

PXS 使用 `0034_pxs_research_alerts`，可执行 `python -m app.crawler_alerts once --source pxs_research` 有限检查。首页已有链接再次出现时复用已存记录。页面显示的编辑日期用于查询和追溯。

第 3、11、12、22、62、81 项使用 `0041_catalog_public_indexes`。七路目标检查间隔都是 4 小时。每条索引保存 `notice_id`、标题、链接、标注日期及 A2 首次读到时间。正文状态为 `link_only`。首次保存的记录可查历史，后续补收可用快讯增量读取并按 `notice_id` 去重。

券商公告使用 `0035_broker_disclosures`。采集进程需可运行 Node.js。安装 Playwright，或用 `PQ_PLAYWRIGHT_MODULE` 指定已安装模块。Windows 使用 Microsoft Edge。首次可以运行 `python -m app.crawler_alerts once --source guosen_securities`。另两个来源键是 `guotai_haitong` 和 `tianfeng_securities`。上交所与巨潮资讯各自仅打开已核对的公开入口，每轮保存首个窗口最多 30 条。默认相隔 4 小时检查。`/api/v1/crawler/alerts?source=guosen_securities` 返回 `evidence_kind=issuer_disclosure_index`。`page_date` 是公告页标注日期，`first_seen_at` 是本机首次读到的时刻，`published_at` 留空。使用原链接阅读披露全文。

后端在本机启动后，可以独立生成验收记录：

```powershell
.\.venv\Scripts\python.exe -X utf8 -m app.crawler_demo --out standalone-demo.json
```

默认只读本机接口。加 `--check-now` 可按已有采集开关、节流和暂停状态检查一轮。每次选择新输出文件名。脚本核对已存原文版本，并用本机客户端重放一条已提交的历史增量，再按 ID 读回原文。该重放验证接口与游标，真实发布延迟需要观察到带可信发布时间的新增记录。

2026-11-18 本机验收通过人物版本及增量游标读取，EIA 实际提取3篇正文，其中2篇新入库、1篇已存在，按文档 ID 读回正文并校验一致。SEC 的解析、去重、游标与限流退避已通过模拟和隔离 PostgreSQL 验证，当前本机未配置联系邮箱，官方实时采集及本地 SEC 入库尚待验证。已验证来源覆盖表含20项 SEC 公司适配、1项有限 Form 4 路径、1项 EIA 正文和62项待核查来源。

同日的独立演示读回了 ECB、美联储和特朗普档案的已存版本，并成功重放一条历史增量。现场调度记录显示美联储完成检查，特朗普档案有待复核和暂不支持的内容，ECB 处于先前的暂停状态。真实发布延迟及组员系统首次消费留待后续验收。

## 公告快讯运行与接口语义

运行 `python -m app.migrate` 升级到当前版本后，设置本机 `.env` 的 `PQ_FAST_DISCOVERY_ENABLED=true` 与 `PQ_ALERT_MONITOR_ENABLED=true`。先用 `python -m app.service_guard stop` 协作停止已有采集，确认 `python -m app.scheduler_service status` 退出后运行 `python -m app.service_guard start`。如 API 已在运行，平滑重启 API 以读取相同开关，打开「公告快讯 → 各来源检查状态」核对最近成功时间。安装后这两个开关默认关闭。有限采集命令和下游样例见 [A2_SELF_TEST.md](A2_SELF_TEST.md)。

快讯是独立流，不能使用人物流的游标。先保存 `/alerts/state` 的游标，再拉历史，最后从已保存位置订阅；历史及流用 `notice_id` 对齐。首次历史基线不广播；发现窗口断档或来源旧消息后仍可随流交付，明确标记 `catchup`。每个流事件携带历史快照和稳定游标。收到 SSE `reset` 或 JSON 增量 409，按新的起点重拉历史。目标轮询 60 秒（Fraunhofer 15 分钟），实际节奏受缓存、网络、退避、定时工作器节奏限制。保留近 10000 条增量供恢复。

发布时间是源站标注，`precision` 区分日、分、秒和未知。 `first_seen_at` 是 A2 读取来源时的时间，`queued_at` 是消息写入同一事务的时间，下游需自记实际收到时间；三者不能混用。美联储与 EIA 的快讯可先返回 `pending`，正文独立读取并通过同一个编号更新。其他索引根据来源返回 `link_only`。快讯当前按固定来源链接去重，同一链接的正文修订仍由已有的人物版本接口处理（适用于已监控人物），快讯不承诺跟踪机构公告正文修订。使用法见 [本机自测](A2_SELF_TEST.md)。
