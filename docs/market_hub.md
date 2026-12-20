# Winter 金融數據中心

這是本機的美股與港股研究資料庫。所有研究部門可讀取同一份 DuckDB / Parquet 版本。資料匯入和回測都不會送出委託，原有模擬帳戶沿用各自的資料和成交規則。

## 從介面開始

從 **設定 → 金融數據中心** 開啟。若原本的 Winter 程序仍載入舊版程式，請在下一次正常啟動後開啟此頁。

### 統一目錄與本機研究

「統一目錄」在執行時合併原有表格、公開市場證據、港交所公告、新聞、已核對的 Yahoo 快照及 QQQ 持倉。已有研究資料原地讀取，不重新下載。筆數、代號數、資料日期及取得日各有不同意義。資料表可能重疊，最新日期不保證每隻股票都有當日資料。未收錄或不可讀不能視為零值。

「本機研究」輸入 NVDA、QQQ 或 2252.HK，先查研究總覽，再選所需明細。單次搜尋新聞或公告最多看最近 1,500 筆本機標題和摘錄。逐字稿、基金投資信及公告全文搜尋結果最多看最近 40 份已存快照，每份取第一處命中。只搜尋已保存的文字。對話須啟用自主研究，使用「數據中心」開頭的指令，這條查詢路徑永遠不觸發 Firecrawl。

```text
數據中心 資料目錄
數據中心 NVDA 研究總覽
數據中心 NVDA 2026-12-15 沽空成交量
數據中心 NVDA 借券
數據中心 NVDA 盈利預期
數據中心 NVDA Yahoo 盈利預期
數據中心 NVDA 業績日曆
數據中心 QQQ 持倉
數據中心 NVDA QQQ 權重
數據中心 2252.HK 公告「MEDBOT」
數據中心 NVDA 新聞「revenue」
數據中心 NVDA 逐字稿「outlook」
數據中心 NVDA 未平倉淡倉
數據中心 NVDA 暗池
數據中心 NVDA 評級共識
數據中心 NVDA 基金投資信
數據中心 NVDA 指引核對
```

現有研究部門可經 `WorkbenchSources.market_data` 查詢，例如 `sources.market_data("off_exchange", cutoff, symbol="NVDA", limit=10)`。本機 Python 使用 `client.query("source_catalog")`、`client.query("research_overview", symbol="NVDA")` 或 `client.query("hk_announcements", symbol="2252.HK", keyword="MEDBOT")`。延伸資料統一使用 UTC 截止時間與實際取得時間。目錄僅提供目前覆蓋。單一截止日查詢不接受 SQL、URL、外部選項或金鑰。舊的市場資料工作程序與命令列只負責原有表格。新資料只供研究，不用來回填歷史交易。

### 補查缺項

只有「補查缺項」的表單會聯絡 Firecrawl。選擇代號及項目後先看本機資料。相同逐字稿按交易所、代號、財季重用。未平倉淡倉、ATS 和基金信在 7 天內重用。港股關鍵字及券商共識在 1 天內重用。本機公告摘錄已命中或已有 24 小時內的 Yahoo 目標價快照時，直接顯示相符資料。全文搜尋僅代表提及該股，仍須核實公告發行人。場外沽空成交量不能代替未平倉空倉，ATS 場地統計也不代表買賣方向。

1. 如需外部資料，使用 [Firecrawl](https://www.firecrawl.dev/) 的 Free 團隊，確認已開通 Alexandria，無綁卡、增購或超額收費。若被要求升級，請停止。切勿把 API 金鑰貼到對話、程式碼、日誌或研究文件。
2. 金鑰只填入本機表單的密碼欄。按「僅核對額度與接口」會查官方團隊餘額及免費工具目錄，沒有資料請求。供應商可能要求額外權限或自行閱讀條款，Winter 不代為接受。
3. 正式補查前核對供應商儲存條款，該次使用完畢會清空表單。查詢只傳送工具指定的公開條件。每次最多一個計點資料請求。結果及來源保存在本機 `data/market_hub/supplement.sqlite3`，只供本機研究。請按供應商條款使用。
4. 每次會核對 planCredits 為 1,000、實際剩餘點數、工具及選項、固定單價、非逐筆收費。官方餘額接口不保證回傳方案名稱或付費開關，仍須本人確認。帳戶額度與其他外掛共用，另設此安裝最近 31 天合計最多 1,000 點。若回傳不明、失敗或逾時，保留預留額度，不自動重試。30 分鐘內拒絕重複發送相同請求。這是上限保護，並非供應商實際扣點帳單。

依次可查 [Fiscal.ai](https://alexandria.firecrawl.dev/providers/fiscal-ai) 逐字稿及基金信、[FINRA](https://alexandria.firecrawl.dev/providers/finra-org) 未平倉淡倉及 ATS 週報、[披露易](https://alexandria.firecrawl.dev/providers/hkexnews-hk) 全文、[Benzinga](https://alexandria.firecrawl.dev/providers/benzinga) 券商共識。詳見 [方案](https://www.firecrawl.dev/pricing)、[使用量接口](https://docs.firecrawl.dev/api-reference/endpoint/credit-usage) 和 [工具定價及權限](https://docs.firecrawl.dev/features/alexandria)。權限不足或單價改變會停止，沒有升級或充值功能。

### 指引核對及持倉對照

在「指引核對」選擇已收錄的逐字稿。逐字複製含數值的管理層原文，指定目標財季末及單季 GAAP 指標。金額換算為美元原值，每股數字為美元每股。單點預測請填兩個相同數值。系統確認原文存在，再核對相同財季及單位的 SEC 實績。口徑、金額換算及發言人須由人核實。資料不足或有衝突會標記待核對。指引紀錄保存在 `data/market_hub/guidance_review.sqlite3`，不會更改財報或交易資料。

「本機研究 → 基金投資信中的公司觀點」可輸入機構 CIK，透過唯一 CUSIP 對照查 13F 申報。例子為 AAPL、0001067983。無投資信仍可使用。請核對公司、基金、申報人、修訂及日期，避免將同名機構視作同一持有人。

- **資料查詢** 可選美股、港股、歷史成分、分時、公司財報、內部人及機構。先試「各來源最新觀察及距截止日天數」，輸入 `AAPL` 或 `0700.HK`。每行有各自日期，報價與復權收市分開。
- **覆蓋與核對** 顯示股票池範圍、不同來源同日比較、缺口和資料版本。可完整核對檔案或另存覆蓋統計。
- **更新來源** 可重讀本機已存快照，或按需要向 AKShare 和騰訊財經查詢一至三十二個代號。港股的騰訊更新限對照名單，每次最多一年。美股僅查已結束的紐約日期，港股即日資料在香港時間 17 時後才可用。資料供應商可能稍後才發布。
- CSV 只收錄目前顯示的查詢結果。下載查詢憑證可保留條件、版本、金額口徑和查詢指紋。超出顯示上限時請分段查詢。

在「美股各代號的最新核對結果」中，`recent_flags` 指最近 20 次共同收市價有多少次相差超過 0.1%。`persistent_ratio` 只使用當日及前兩次新浪報價，三筆必須在七個曆日內都有對照，價差均至少 1%，最大與最小價格比例相差不超過 0.1%。這可以提示拆股、分拆或其他口徑差異，原因仍須查公司公告。兩邊原價均保留。

## 從研究助手開始

選擇自動路由並啟用自主研究。每次輸入一行。若只想查資料，設定頁也能直接使用，無須雲端模型授權。

```text
數據中心 AAPL 最新報價
數據中心 0700.HK
數據中心 9988.HK 新浪比較
數據中心 0388.HK 覆蓋
數據中心 AAPL 季度營收
數據中心 SNDK Form 4 代號對照
數據中心 SNDK~201605 Form 4
數據中心 13F 機構 Berkshire Hathaway
數據中心 13F 0001067983 持股變化
數據中心 2025-07-16 NDX 成分覆蓋
數據中心 2025-07-16 SPX 成分收市
數據中心 ADBE 雙源覆核
```

一般文字查詢會摘要少量結果。需要明確篩選時可傳入 JSON，每次最多 100 筆。直接查詢介面與命令列另有上限。

```text
數據中心 {"table":"roster_prices","symbol":"SNDK","index":"SPX","provider":"auto","start":"2016-05-11","end":"2016-05-11"}
數據中心 {"table":"insiders","issuer_cik":"0001000180","limit":10}
數據中心 {"table":"holdings13f","symbol":"0001067983","cusip":"037833100","limit":5}
```

## 回測範圍與限制

研究實驗室須明確指定「數據中心行情」與日期。一般回測的預設來源保持原狀。

```text
研究實驗室 數據中心行情 歷史成分 auto:NDX 多空動能 AAPL MSFT 從 2025-01-02 至 2025-05-30
研究實驗室 數據中心行情 雙源覆核 5分鐘 多空動能 ADBE MRVL 從 2026-06-30 至 2026-07-06
研究實驗室 數據中心行情 歷史成分 auto:SPX 多空動能 SNDK~201605 MSFT 從 2016-02-01 至 2016-05-11
```

1. 美股日、週、月線使用獨立保存的歷史復權行情，首版截至 2026-09-30。美股 1、5、30 分鐘線只用常規時段，按紐約市場日曆判斷完整性。港股回測採有復權收市價的歷史庫，首版截至 2026-07-27。近期日線及其他來源可單獨研究，不會在回測中混合不同復權基準。
2. `auto:NDX`、`auto:SPX`、`th:NDX`、`th:SPX` 只限制所選股票在歷史成分區間內的資格。若需要完整母體，先查 `roster_prices` 和 `roster_coverage`。歷史成分為事後重建，兩庫可能沿用相同上游。不能藉此宣稱已消除倖存者偏差。
3. 一分鐘資料必須在同一個時段內，且恰有五個不同的有效分鐘才產生五分鐘線。整日覆核另檢查開收時間、根數、供應商標記與日線收市差。半日市會使用當日應有的根數。
4. 「雙源覆核」僅適用於美股五分鐘線，要求富途與 SIP 常規時段每根都有對應，開收價和開收變幅各自相差不超過 10 基點。復權換算使用當天收市因子，僅供事後品質檢查。排除不完整交易日會改變樣本，不能把此條件當作盤中訊號。
5. 舊公司以精確識別碼取價。`SNDK~201605` 與 `SNDK` 是分開的證券。股票池不能同時使用同代號的不同發行人。遇到停牌、退市、未上市或其他缺價時，回測會停止。未估算退市對價、現金回收或停牌期間成交。
6. 回測會產生 `dataset_id`、來源雜湊、版本和覆蓋資料。以 `lab_data.load({"dataset_id": id})` 即可重播已保存的樣本。功能測試和單一回測結果不能證明策略有效或保證真實成交。

## 財務資料怎樣讀

- `fundamentals` 按 Company Facts 的實際報告期取截至指定日期可用的最新申報。`sec_metrics` 保留 SEC 原始標準表的月底口徑。`xbrl_checks` 依相同 CIK、申報編號、指標、單位與期間交叉核對。兩表會重疊，請勿加總。參考 [SEC Financial Statement Data Sets 說明](https://www.sec.gov/files/financial-statement-data-sets.pdf)。
- `quarters` 等於 0 表示時點數值。期間指標保留原始起訖日，分別以 80–101、170–196、255–287、350–380 天歸為一至四季。短期或非常規期間可查 `companyfacts`。不自行推算第四季，不換算幣別。每股與總金額應分別處理。
- `month_rounding` 表示金額吻合但月底日期不同。`multiple_periods` 表示同一標準月份對應多個實際期間。`different_tag` 表示標籤不同。`no_pair` 代表缺乏可比標準表記錄。相同標籤及唯一期間下的金額衝突會使一般指標留空。
- Form 4 依發行人 CIK 及申報代號查詢。若需同公司歷年使用過的不同代號，請只填 CIK。可用 `issuer_lookup` 查同名代號的歷任發行人。`form4_date_review` 保留有日期問題的記錄。授予、行權、賣出、修訂、共同申報與衍生品的意義不同。
- 13F 按機構 CIK 查詢。`manager_lookup` 可依名稱尋找 CIK。`checks13f` 核對申報筆數、總值及單位。`manager_changes` 只比對符合條件的相鄰季、非期權且單位為股數的明細。機密省略、加列修訂、模糊單位與合計不一致等情形會阻止比較。股數變化可能源於拆股或重分類。管理人季末持股並不等同於當季成交。早於 2013 年的原始報告期可能來自補報或日期異常，持股變化查詢已排除這些舊期間。
- Form 25 通知有時涉及其他股類。`former_issuers` 的 `corroborated` 代表最後行情附近有發行人層級證據，仍需查證具體證券和結算條件。

## 開發與查詢

從 Winter 根目錄開啟 PowerShell。一般查詢只讀取本機，不接受自訂 SQL、遠端路徑或券商指令。

```powershell
$worker = '.\engine\.venv-market\Scripts\python.exe'
$cli = '.\scripts\market_hub.py'
& $worker -I -B -X utf8 $cli profile
& $worker -I -B -X utf8 $cli verify
'{"table":"price_sources","symbol":"AAPL"}' | & $worker -I -B -X utf8 $cli query --stdin
'{"table":"fundamentals","symbol":"AAPL","metric":"revenue","quarters":1,"limit":4}' | & $worker -I -B -X utf8 $cli query --stdin
'{"table":"hk_prices","symbol":"0700.HK","limit":10}' | & $worker -I -B -X utf8 $cli query --stdin
```

從現有 Winter 應用或研究部門呼叫共用的唯讀橋接層。每次結果會帶上查詢條件、資料版本、口徑、截斷狀態與指紋。單次最多 10,000 行。

```python
from winter_agents.market_hub import client
q = client.query("price_sources", symbol="0700.HK")
r = client.query("roster_coverage", provider="auto", index="NDX", end="2025-07-16", limit=1)
```

- `start` 和 `end` 是紀錄日期，`cutoff` 是研究可用日期，未指定時採用 `end` 或今日。法定財報及所有權資料通常從申報翌日或更晚日期才可用。`end` 可以早於 `cutoff`，例如後來才發布的上一季財報。
- 對 `roster` 或 `roster_diff`，請以 `end` 指定單一截面。需要期間資料可使用 `roster_prices`。對 `manager_changes`，`start` 和 `end` 限制較新一季的報告期，`cutoff` 限制兩期申報何時已能讀取。上一季可早於 `start`。
- `known_at` 必須帶時區，會沿本機版本紀錄尋找當時已完整入庫的快照。安裝前的日期沒有已知快照，嚴格查詢會拒絕。只設定 `cutoff` 的事後重建，無法證明當時真的收到該批數據。
- 研究部門還可以使用 `WorkbenchSources.market_data(table, cutoff, historical=True, **filters)`。來源讀取不需要模型金鑰。`execution_approved` 與 `point_in_time_verified` 保持關閉。

## 更新與重建

```powershell
& $worker -I -B -X utf8 $cli local
'{"market":"US","preview":true}' | & $worker -I -B -X utf8 $cli sync --stdin
'{"market":"HK","preview":true}' | & $worker -I -B -X utf8 $cli sync --stdin
```

`local` 重新讀入 Winter 已存的本機快照和財務證據，不會呼叫報價 API。`sync` 預覽只列出預計處理數量。手動更新時，把 `preview` 改為 `false`，港股可另填已收市的交易日 `end`。美股預設跟隨本機最新日線，港股預設跟隨已保存的騰訊報價，不會自行建立排程。資料表有各自的供應商截止日，請查閱 `profile`。

- 整批同步逐一讀取公開股票池的公開代號，可能需時數十分鐘。暫停後以原條件重新執行會利用已完整落盤的批次。遇到限流請稍後再執行。若當日尚無新價，報價會保留實際日期。已完成的同步會回傳 `pending_at_end`，表示仍未到所選日期的代號數。重試會重新檢查這些代號。若要更新港股兩個來源，可先在介面選騰訊財經更新指定代號，再更新 AKShare。
- `data/market_hub/catalog.json` 指向目前發布的資料表。每組資料透過寫入鎖和原子替換獨立發布。`tables` 保存有內容雜湊的 Parquet，`receipts` 保存每批輸入和版本，`history` 保存日後版本的舊目錄。更新單一來源不會改寫其他來源的價格。來源版本變更後，若核對表尚未刷新，介面會提示。
- 安裝環境採用獨立 Python 3.12。`scripts/setup_market_hub.ps1` 在環境已存在時只驗證套件和執行離線測試。全新安裝才需下載 `engine/requirements-market.lock` 所列套件。AKShare 沿用 Winter 的 `engine/.venv-vibe`。`scripts/market_hub_selftest.py` 使用隔離的測試資料。
- `download` 和 `build` 用於進階重建。請使用另外的 `--store` 和 `--raw` 路徑，並保留足夠空間。`group` 可指定 `base`、`us`、`pub`、`bars`、`sec`、`facts`、`hongkong` 分批下載。建表使用 `group=all`，另需 Winter 原有本機資料和固定版本的輸入檔。兩個公開日線補充組 `ak_seed` 和 `sina_seed` 只供空庫使用。首次重建若要包含已存日線，先複製 `incoming` 下的 `us_sina`、`ak_hk`、`ak_hk_updates` 及 `hk_final` 到所選原始檔目錄。公開封存為指定版本，重建同一版本不會取得更新季度。下載內含大型資料，有限流的來源可能無法一次完成。
- 備份請連同 `catalog.json`、`tables`、`receipts`、`history` 與 `incoming` 一起保留。診斷報告和程式包都不包含完整行情檔。第三方程式的開源授權與底層數據的使用權分開，資料留在本機研究，重新分發前應逐項核對來源條款。

## 主要公開來源

- [Auto-Index Constituents Tracker](https://github.com/floyds1995/Auto-Index-Constituents-Tracker/tree/78010247997057145e1d39f39ce53663d180fd73) 與 [sp500nq100](https://github.com/thuningxu/sp500nq100/tree/1cc1de2770874293597a418b41b079e5337b260c) 提供歷史成分。兩庫原始名單、差異和版本分開保存。
- [Liang 歷史價格、識別碼與分時封存](https://huggingface.co/datasets/Liangzhi-Li/quant-papers-vs-baselines-data/tree/79458172fb5190d72ab539e658e428c6810772f7/r3_data) 包含 SIP 歷史樣本。覆蓋有限，與其他供應商可能存在共同校準。
- [SEC 公開鏡像](https://huggingface.co/datasets/syncster-data/economic-data/tree/10990903244941e14a354db9882057f32968a2a7/sec) 提供財報、申報索引、Form 4 與 13F。EdgarTools 提供本機參照表和可選的 XML 解析。
- [香港市場歷史庫](https://github.com/alo54/hong-kong-equity-analysis/tree/542c0e4073048a03fedab7bdd30fe4a67728e21c) 配合 [AKShare](https://github.com/akfamily/akshare) 及騰訊行情。2525.HK 有[拆股公告](https://www1.hkexnews.hk/listedco/listconews/sehk/2026/0710/2026071000019.pdf)，不同基準的資料不會直接串接。

## 留待下一步

如需直接連接，[Alpaca Paper](https://docs.alpaca.markets/us/docs/paper-trading) 需電郵和本機市場資料金鑰。金鑰欄位是 `APCA_API_KEY_ID`、`APCA_API_SECRET_KEY`。即時 IEX 為單一交易所，短時取樣不等同全市場即時 SIP，詳見 [市場資料說明](https://docs.alpaca.markets/us/docs/market-data-faq)。

[SEC 開發者說明](https://www.sec.gov/about/developer-resources) 要求識別請求者。日後可在本機設定 `SEC_USER_AGENT`，包含可供 SEC 聯絡的真實電郵。無須為公開查詢註冊 EDGAR 帳戶。請勿將密碼、驗證碼或金鑰貼到聊天、研究問題或公開倉庫。
