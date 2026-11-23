# PrismQuant A2 离线数据交接

此包供组内清洗、研究和接口联调。解压后可直接读取 UTF-8 JSONL，每一行是一条 JSON 记录。导出时的来源覆盖为 **58/84 项**，快照时间和文件校验值见 `manifest.json`。覆盖数按目录来源计算，一项来源可对应多条公告、申报或持仓。

## 数据文件

| 文件 | 记录数 |
| --- | ---: |
| `announcements.jsonl` | 1,074 |
| `public_records.jsonl` | 249 |
| `institutional_documents.jsonl` | 54 |
| `sec_filings.jsonl` | 1,119 |
| `sec_13f_reports.jsonl` | 5 |
| `sec_13f_holdings.jsonl` | 18,552 |
| `imf_series.jsonl` | 32 |

`coverage_84.json` 列出全部 84 项及实际覆盖状态。快讯还含有部分目录外的常用监控来源，其 `catalog_number` 可为空。

## 读取和去重

```python
import json
from pathlib import Path

with Path("announcements.jsonl").open(encoding="utf-8") as source:
    for line in source:
        record = json.loads(line)
        print(record["notice_id"], record["page_date"], record["url"])
        break
```

- 快讯按 `notice_id` 去重，按 `document_id` 关联机构文档。机构文档中共有 53 条可用正文。其余机构文档提供来源链接。媒体、节目与第三方档案提供索引，需正文时查来源页。
- 人物记录按 `record_id` 去重。使用 `original_url` 和 `retrieved_url` 保留出处。第三方档案保留链接、时间及归属状态。
- SEC 申报以 `cik` 和 `accession` 为共同键。13F 持仓明细再以 `row` 标识原表行。同一证券可能出现多行，应保留；报告期用 `period`，金额 `value_usd` 以美元计。修订版按各自的申报编号保存。Form 4 覆盖对应申报索引，具体交易字段可从原始申报读取。
- IMF 统计以 `snapshot_id` 标识快照。`payload.observations` 包含年度值，读值时保留国家、指标、单位、数据版本和预测期。来源标注为 International Monetary Fund, World Economic Outlook Database。

## 对齐行情与历史回放

保留 `published_at`、`page_date`、`precision` 和 `first_seen_at`。公告与申报表中的带时区时间戳统一输出为 UTC，`first_seen_at` 记录 A2 首次读到资料的时刻。只有发布日期的记录保留空的精确发布时间。和美股日线合并时，先把可信的精确发布时间换成纽约时间，再应用团队约定的信息可用时间与交易日规则。宏观公告可以保留空股票代码。

这是一次离线快照。持续接收新增可改用已部署的 A2 接口。代码和部署说明随独立整合包交付。本包提供公开采集数据、来源和清洗说明，运行配置与个人研究资料留在部署环境。

## 来源署名

- [Federal Reserve Board](https://www.federalreserve.gov/disclaimer.htm) 与 [U.S. Energy Information Administration](https://www.eia.gov/about/copyrights_reuse.php) 的文本保留发布方、日期及原始链接。
- 持仓与申报来自 [SEC EDGAR](https://www.sec.gov/data-research/sec-markets-data/form-13f-data-sets)，使用时保留申报号和原文链接。
- IMF 统计使用 [World Economic Outlook Database](https://www.imf.org/en/Publications/WEO/weo-database)，保留数据来源、版本与原始数值。再分发按 [IMF 统计数据使用条件](https://www.imf.org/en/about/copyright-and-terms) 附署名和数据出处。
