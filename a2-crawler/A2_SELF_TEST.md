# A2 本机自测与交接

A2 负责公开来源采集、原文保存、监控、去重及数据接口。组员可用 A2 的数据进行业务清洗、新闻分析与策略验证。

```mermaid
flowchart LR
  S["公开来源：RSS、官方 API、网页"] --> F["独立检查：规则、节流、退避"]
  F --> H["快讯：标题、官方链接、首次发现"]
  F --> W["人物原文、机构正文、统计及申报"]
  H --> D[("PostgreSQL：快讯、版本及增量位置")]
  W --> D
  D --> U["监控页面：公告快讯、采集取数"]
  D --> A["只读 HTTP API / SSE"]
  A --> C["下游清洗、新闻分析及策略"]
```

## 自测顺序

### 本机已有数据的网页检查

1. 打开本机监控页 [人物监控](http://127.0.0.1:8000/monitor/)，点「采集取数」。输入「EIA 最近爬了什么」，展开有正文的结果，确认能看到英文原文和来源链接。
2. 展开「84 项来源覆盖」，确认显示 58/84。把筛选切到「全部」，点第 42 项。预期能看到 Quinn 的原帖和账号，并提示持续采集待配置获准的 X 接口。
3. 关闭取数，打开「公告快讯」和「各来源检查状态」。查看美联储或港金管局的最近成功时间。「暂未发现新增」表示完成检查但未发现新记录。
4. 在浏览器打开 [桥水最新持仓表](http://127.0.0.1:8000/api/v1/crawler/holdings?source_number=40&limit=3) 和 [桥水上一季度持仓表](http://127.0.0.1:8000/api/v1/crawler/holdings?source_number=40&accession=0001350694-26-000003&limit=3)。两页均显示 JSON，`report.period` 分别为 2026-09-30 和 2026-06-30，`items` 显示各期前三条。报告总行数见 `report.row_count`。

### 新环境启动与增量检查

1. 按 [README.md](README.md) 准备 PostgreSQL 和项目配置。现有库升级前先备份。在项目目录运行 `python -m app.migrate` 升级到当前迁移，再用 `python -m app.stack start` 启动 API。如已运行旧版本，用 `python -m app.stack stop` 平滑停止后重启。
2. 打开本机监控页 `http://127.0.0.1:8000/monitor/` → **公告快讯**。选择「美联储货币政策」，打开官方来源和「查看已存正文」；选择「港金管局英文」和「港金管局繁中」并对照来源页编号。若自己的数据库尚无公告，先执行下面的有限采集。
3. 打开「各来源检查状态」，核对时间和状态；再打开「采集取数」，分别试问「美联储货币政策公告」「香港金融管理局中文公告」「第79项爬到了什么」「IMF 的中国 GDP 数据」。新库未运行相应采集前，显示无记录属于正常。
4. 执行历史回放与模拟增量验收。历史回放用于检查旧接口；隔离测试验证快讯后补正文、重复采集、缺口标记、游标续读和中英文时差。真实增量需要新的发布样本。
5. 如需持续计时，把本机 `.env` 的 `PQ_FAST_DISCOVERY_ENABLED` 和 `PQ_ALERT_MONITOR_ENABLED` 设为 `true`，再按 [CRAWLER_HANDOFF.md](CRAWLER_HANDOFF.md) 启动或重启。先启动模拟消费者，再等待新公告。关闭网页不影响已启动的采集进程；本机睡眠、断网会造成观察空档。

```powershell
# 在项目目录，使用项目 Python。
.\.venv\Scripts\python.exe -m app.crawler_alerts once --source fed_policy --source ecb_press --source hkma_en --source hkma_zh --source fraunhofer_ipt
.\.venv\Scripts\python.exe -m app.crawler_alerts bodies --source fed_policy
.\.venv\Scripts\python.exe -m app.crawler_imf
.\.venv\Scripts\python.exe -m app.crawler_demo --out standalone-demo.json
$env:PQ_ALERT_DB_TESTS='1'
.\.venv\Scripts\python.exe -m unittest discover -s tests -p test_crawler_alerts.py
```

第一次读到的窗口标记为 `baseline`。试着再检查一次：若还没到下一轮是 `not_due`；到期且无新增是 `no_update`。有限正文任务每轮最多两篇，并与公告发现分开。ECB、港金管局、Fraunhofer IPT 这条快讯接口只给官方链接。

## 和组员一起看什么

启动顺序是 **先取增量起点 → 拉历史 → 从起点继续消费**。把 [示例消费者](examples/a2_alert_consumer.py) 启动在本机，并用同一游标文件重启一次：

```powershell
.\.venv\Scripts\python.exe examples/a2_alert_consumer.py --state .runtime/a2.cursor --receipts .runtime/a2-receipts.jsonl --wait 120
.\.venv\Scripts\python.exe examples/a2_alert_consumer.py --state .runtime/a2.cursor --receipts .runtime/a2-receipts.jsonl --compare
```

- 正文未到时会先收到 `kind=notice`；收到 `kind=body` 后用相同 `notice_id` 更新记录。旧正文使用已有文档 ID 读取。
- 下游先确认自己成功写入，再推进游标；网络重试或崩溃可能重送同一游标，消费端以游标作为幂等键。游标失效时回拉历史，并从新起点订阅。补入记录会标成 `catchup`，不做实时计时。
- 中英配对按港金管局发布编号。两个接口只给日期；首次看见的时间由 A2 实测。两边检查窗口重叠时，即使观测出秒差，也不能据此推定源站真实发布先后。消费者可以计算「中文首次见到」与「英文实际收到」之差，须用同步时钟，并将断线后的迟到或重放与持续接收区分。
- 此版时效验收仍需真实的新发布样本。香港金管局两个官方渠道的观察不能代表所有中英文新闻渠道，也不等于交易策略验证。

汇报可以说明：A2 把官方材料接入 PostgreSQL，给网页和队友提供同一份可追溯原文；每条快讯带来源、时间精度、发现时间和游标，下游可独立去重和追踪。人物正文与机构公告按不同来源归档，模型分析无需启动。接入前先查 [84 项覆盖表](A2_COVERAGE_84.json)，以实际有保存记录的行和各接口的当前返回为准。
