# Earlywinter investment_v2 操作說明

`investment_v2` 用於美股板塊與主題的 30–180 日研究建議。它比較候選、給出排序與具體行動，並把投資方向、論點狀態、工具匹配和配置行動分開記錄。最終決策由同一個研究流程綜合；各技能提供專項分析，不按不同技能的 BUY 標籤投票，也不把固定分數直接轉成買入。

建議行動包括開始分階段配置、開始／增加／維持／減少配置、退出、迴避，以及等待指定條件。缺少一項次要資料不會自動抹去有證據支持的方向；缺少有效價格、工具不匹配或入場條件未滿足時，系統保存方向與具體等待理由。它不產生個人倉位百分比或券商訂單。

**技能組合與衝突處理**

適配版正文位於 `skills/investment/`，由 `src/early_winter/investment_skills.py` 實際讀取及按階段選用。

| 類別 | Skill ID | 用途 |
| --- | --- | --- |
| 核心 | `market-news-analyst` | 識別新消息與預期的變化 |
| 核心 | `scenario-analyzer` | 主情境、替代情境和可證偽條件 |
| 核心 | `idea-generation` | 發現可研究的板塊／主題機會 |
| 核心 | `industry-map` | 產業鏈、利潤轉移與受益範圍 |
| 核心 | `estimate-analysis` | 有資料時分析盈利預期及修訂 |
| 核心 | `compare` | 比較候選、排序並解釋取捨 |
| 核心 | `etf-analysis` | 核對工具與論點的曝險匹配 |
| 核心 | `catalyst-calendar` | 催化事件、條件與覆核日期 |
| 核心 | `thesis-tracker` | 跟蹤原論點與版本變化 |
| 核心 | `trade-postmortem` | 到期決策、等待與流程修正復盤 |
| 按需 | `earnings-call-analysis` | 有電話會議或逐字稿證據時使用 |
| 按需 | `company-valuation` | 有財務／估值資料或明確研究需要時使用 |
| 按需 | `stock-correlation` | 有報酬序列／相關性資料或明確需要時使用 |
| 按需 | `stock-liquidity` | 有成交／報價資料或明確需要時使用 |
| 按需 | `buffett-investment-framework` | 公司會計、資本配置或明確基本面覆核需要 |

10 個核心能力不等於每輪全部載入；發現、重評、比較、復盤的組合不同。到期結果會啟用復盤。專項輸出使用共同證據 ID 和帳本，不能建立自己的決策記憶庫。市場數字、共識、機率和目標價不得由模型記憶或上游範例補造。

原始來源、固定 commit、文件 SHA-256 和授權記錄在 `vendor/investment_skill_sources/MANIFEST.json`。InvestSkill、finance-skills、finterm 及已存在的 tradermonty 文件保留 MIT 聲明；FinRobot 保留根目錄 Apache-2.0 授權及其上游 attribution。FinRobot 歷史衍生來源的授權差異詳見同目錄 `NOTICE.md`，沒有將未驗證歷史授權視為已確認。原始文件供來源核對，執行時只載入適配版，不執行第三方腳本。適配文件或授權雜湊不符會拒絕建立提示。

**介面與啟動方式**

工作台「板塊機會」中的「啟動研究」已使用 `investment_v2`。「機會與追蹤」顯示排序、工具、投資方向、行動理由、取捨、條件檢查與修訂歷史。畫面載入本身不會調用模型；按下掃描才開始一輪。啟動控制需要已配置的 OpenAI gpt-6.1-sol、方法知識庫，以及本地新聞／研報或可用的新聞查詢來源。

在專案根目錄執行以下 PowerShell 命令。單輪掃描會使用既有模型設定、公開日線行情和指定的模型費用上限：

```powershell
.\.venv\Scripts\python.exe scripts/run_sector_opportunities.py --max-usd 1
```

CLI 的 `--research-profile` 預設也是 `investment_v2`；`baseline` 和 `skills_v1` 保留供舊流程重現。完整參數可由 `--help` 查閱。明確啟動有限輪詢：

```powershell
.\.venv\Scripts\python.exe scripts/run_sector_opportunities.py --watch --poll-seconds 60 --max-polls 120 --max-usd 1
```

條件追蹤要在下一次掃描或上述輪詢發生時才會檢查。整合沒有註冊常駐服務；關閉輪詢程序後不會自行檢查。新資料、已到覆核日期、條件狀態變化、待處理到期結果或月度覆核需要才會觸發研究；資料未變且沒有待辦時不調用模型。每次輪詢仍可能檢查本地檔案或更新行情。

`--state-dir` 保存預算與請求收據；相同目錄會沿用已用預算。`--database` 指定決策 SQLite。預設分別是 `memory_training/private/sector_service` 和 `memory_training/private/sector_opportunities.sqlite3`。輪詢可用 Ctrl+C 停止，也會在 state 目錄出現 `stop` 檔案時停止。失敗或未解決的模型請求保留收據並停止自動重試，應先檢查該輪紀錄。

**Yahoo 與新聞搜尋的共用入口**

「板塊機會 → 啟動研究」可填本輪主題及最多兩個股票／ETF 代號，並切換「需要時使用 Yahoo 財經與新聞搜尋」。按下掃描後，系統整合本機新聞／帶日期的封存、Yahoo Finance MCP 及已配置的 xAI 新聞搜尋；研究中仍可按具體缺口補查。每輪板塊研究最多一次 xAI 搜尋，初始查詢與後續補證共用這次額度，後續查詢最多兩次。Yahoo MCP 在獨立環境執行，沒有 xAI Key 仍可讀 Yahoo 與本機資料。

「Agent 對話 → 對話」的「需要時查詢金融新聞」預設開啟。近期新聞、查證、投資判斷及展望問題由當前所選模型決定是否呼叫新聞工具，沒有切換到另一個研究模型；一般書籍討論、翻譯及金融基礎解釋不增加搜尋規劃請求。每輪對話最多一個工具查詢，查詢最多兩個代號及六則來源。需要查詢時增加一次模型規劃請求，之後沿用原有書籍／圖片／實驗上下文完成回答。新聞開關與投資條件登記分開：關閉新聞不會取消已開啟的結構化投資回答，明確提及的工具仍可取得公開行情及基本面。「研究任務」也提供同一新聞工具，與原有補證搜尋共享可設定的 0–2 次搜尋上限及任務請求預算；預設上限為兩次，並非每次都會用滿。

板塊及一般對話的「新聞搜尋連線（選填）」、研究任務的「補證搜尋設定」均可填入同一工作階段共用的 xAI Key。欄位以密碼方式顯示，切換頁面仍保留，但不寫入設定檔、研究帳本或對話記錄；不需要把目前的 OpenAI 研究模型改成 xAI。有效搜尋 Key 依序採用本次手動填入值、目前選用的 xAI 連線 Key、已配置的 `XAI_API_KEY`；不會將 OpenAI 或其他服務商 Key 用於 xAI 搜尋。留空且沒有 xAI 設定時，Yahoo 與本機資料仍可使用。

這些入口只在送出問題或明確啟動研究後取資料。載入頁面、重繪、切換選項、閱讀已保存回答／任務不發送新聞或模型請求。相同新聞查詢在 15 分鐘快取有效期內重用原收據，不重付搜尋費；輪詢的每輪仍會檢查資料，所以單輪搜尋上限不是整段常駐輪詢的總費用上限。板塊畫面的美元上限用於研究模型，xAI 搜尋依自身實際用量另計；可關閉新聞查詢或使用下列離線新聞參數控制。

```powershell
.\.venv\Scripts\python.exe scripts/run_sector_opportunities.py --news-query "半導體的盈利與現金流催化" --news-symbol NVDA --news-symbol SMH --max-usd 1
.\.venv\Scripts\python.exe scripts/run_sector_opportunities.py --offline-news --max-usd 1
```

`--offline-news` 只關閉線上新聞查詢；明確啟動的研究模型與公開價格更新仍按原流程執行。工具記錄來源 ID、URL、原文發布時間、實際取得時間及資料類型，並保存帶日期的封存供兩個入口共用。摘要／片段不當成已讀全文；搜尋結果原文日期不明時，畫面明示未知，不把摘要取得時間冒稱發布日期。歷史截止時間只允許當時已可見的封存，超過即時容忍窗口的歷史查詢不啟動線上來源。回答使用新聞引用並保留連結；查詢失敗、未配置或上下文放不下資料時保留缺口，不自動重送或編造新聞。

**帶日期的工具與證據**

預設工具目錄是 `config/investment_instruments.json`。每項包含 symbol、sector、scope、theme、來源 URL、核對日期和首次可用日期。板塊工具與窄主題工具分開匹配；跨產業主題的 sector 只用於路由，不代表集中曝險。目錄沒有提供即時持倉權重。歷史研究須透過 `--instrument-catalog` 提供自己的當時可用目錄；不能把本次核對日期改早以通過歷史測試。

每份研究來源至少需要明確的 ID、文字、發布時間、可用時間及來源定位。時間須包含時區。`available_at`、擷取時間和發布時間共同限制可見性；未來內容不會進入當時的研究。今天抓取的共識快照或今天匯入的舊報告，不會因為標題很舊而變成當年已取得的資料。不同來源重用同一 ID 卻提供不同內容會被拒絕。

收件匣沒有板塊標籤時，模型可用 `breadth.coverage` 提供逐字原文及受益範圍判斷；程式核對原文確實存在，並另存推論紀錄，保留來源分類不變。跨板塊傳導需要至少兩個獨立來源家族及兩個實體。原文存在不等於經濟推論已獲獨立驗證，收據會明確保留這個區別。

**匯入研報與盈利預期**

研報支援 UTF-8 TXT／MD 和有文字層的 PDF。下列檔名、發布時間與 URL 是操作模板，執行前應換成實際文件資料：

```powershell
.\.venv\Scripts\python.exe scripts/import_investment_report.py --file ".\work\reports\industrial-estimates.pdf" --archive ".\memory_training\private\investment_reports" --published-at "2026-11-14T09:00:00+08:00" --source-url "https://publisher.example/report" --title "Industrial earnings estimates" --sector industrials
```

可重複傳入 `--sector` 和 `--entity`；公司報告例如加入 `--entity CAT`。匯入保存原文件雜湊、頁碼、摘錄位置和實際匯入時間。PDF 流程沒有 OCR；純圖片頁會記入 `empty_pages`。文字擷取不代表財務主張已獨立驗證。提供可核對的原始 URL 有助於後續證據檢查。

預設掃描會讀取 `memory_training/private/investment_reports` 的 JSON 封存；其他路徑可由 `--research-archive` 指定。具有 `kind: estimates` 的合規來源，或正文中有明確 consensus／盈利預期內容的研報，會觸發預期分析。自有供應商資料亦可放入同一封存目錄，使用 `sources` 陣列及上述帶日期欄位；若要計算條件，另提供有來源 ID、metric、subject、value、unit、as_of、available_at 的實際 observations。文字中的數字不會自動成為可信的機器條件觀察值。

另有選配的當前 Yahoo 盈利預期擷取入口：

```powershell
.\.venv\Scripts\python.exe scripts/capture_investment_estimates.py --symbol NVDA --archive ".\memory_training\private\investment_reports"
```

上述為舊的選配擷取入口；目前對話及追蹤服務使用 `investment_fundamentals`，經 Yahoo MCP 與隔離的 `.venv-yahoo-mcp` 補充讀取器取得盈利預期、估值及 ETF 成分持倉，主應用環境不需安裝同一套依賴。來源不可用時返回明確缺口。擷取的是實際當前時間的快照；表內 7／30／60／90 日趨勢欄不等於獨立保存的歷史共識快照。Yahoo 原生 forward EPS 與 normalized 預估表的預測期間、調整項目不應自行假設相同。ETF 穿透估值以實際取得成分的權重及盈利收益率計算，保留覆蓋率；不是整隻基金的官方估值，也不是個人帳戶持倉。

**條件、版本與復盤保存**

一般 Agent 對話的投資回答可同時產生正文及原生結構化建議。OpenAI 的這個提交步驟使用 Responses 工具輸出；一般文字回答保留原有流程。只有模型明確提交的條件才可登記，不從回答文字猜測數值門檻。儲存實際助理訊息後，程式核對工具身分、來源 ID、日期、單位與支援的觀測資料，再把建議存入同一 OpportunityStore；origin 保留原對話與訊息 ID，同一訊息重繪不重複登記。介面顯示登記收據、目前條件值及修訂歷史。

股票、ETF、指數及期貨均可形成研究判斷。對話明確要求而目錄尚未收錄的交易代號，需先由 Yahoo 的實際 symbol、quoteType、名稱與幣種核對，再加入帶日期的工具快照；未知或非支援幣種保留資料缺口。指數是方向參考；連續期貨報價沒有經核對的到期合約、乘數或交易單位時，不會變成可執行訂單。

條件按 entry、invalidation、catalyst 分組，預設分別為全部成立、任一成立、任一成立。資料不足與門檻未達分開記錄；必需入場條件未成立時不把正向建議記為已可進場，已觸發失效條件則標記論點失效。缺少數字資料流的質性催化或反證列為需要新證據重評的項目；新相關新聞可自動要求模型重評，但不直接證明定性條件已滿足，也不一律否定所有正向投資判斷。模型意向與條件核對後行動不同時，登記收據明示兩者和原因。

已登記的對話及板塊建議可用以下統一入口追蹤，共用一份日預算。它只處理已有案件的條件、新證據與覆核日期，略過收件匣新題目及月度全面掃描。市場事實使用公開來源；板塊重評沿用已核准的 strict-asof K575–K585 方法卡程序，不帶入不相關私人個案、個人倉位或整本內容。若只需對話追蹤，可把 `--all-tracking` 換成 `--chat-tracking`，該路徑完全不載入私人知識庫。

```powershell
.\.venv\Scripts\python.exe scripts/run_sector_opportunities.py --all-tracking --refresh-fundamentals --refresh-news --budget-period day --max-usd 1 --max-model-requests 4 --state-dir memory_training/private/chat_tracking_service --database memory_training/private/sector_opportunities.sqlite3 --research-archive memory_training/private/chat_tracking_service/market_archive
```

這是可交給排程每六小時執行一次的單次命令；也可明確加上 `--watch --poll-seconds 21600` 使用常駐輪詢。日預算依 UTC 日期共用，重啟不重置已用金額。新聞更新每批最多兩個仍有證據缺口的標的、十二則來源，使用 Yahoo 與封存，不啟用付費搜尋。相同內容重新取得不觸發重複付費重評。公司原始公告本次接受已核對並匯入的指定發行人來源；這不代表已實作所有 IR 網站的自動爬取。是否已排程及其執行時間，以排程服務與 `last_check.json` 實際紀錄為準。

初次取得所需實際觀測值、有效條件狀態改變、取得相關新公開證據或到達覆核日期，會產生待重評要求；模型重新比較論點、行動與條件，再寫入同一 case 的下一版本。新證據只要求重評，不會由程式直接把質性條件標為已成立。行動可以保持不變，必須保存新證據造成的判斷變化，不強迫模型買入。已處理的同一觸發及舊版本不重複付費重評；已送出請求的失敗或未知結果保留收據，阻止自動重試。只有模型通道能證明請求尚未送出、因預算不足而延後時，才記為 `deferred_budget`：同一預算期間不反覆嘗試，下個已配置預算期間可續做待重評條件，原收據不覆寫。登記與背景服務是兩件事：程式沒有運行時仍可閱讀歷史，但不會產生新觀測或重評。這些操作都不下單。

同一 SQLite 保存 `sector_cycles`、`sector_cycle_results`、`sector_revisions`、`sector_reviews` 和 `sector_condition_checks`。條件檢查包括來源是否可見、數據是否過期、單位／主體匹配、條件期限與觸發狀態；觸發要求新研究決策，不執行交易。舊建議不可覆寫，每次改變另建版本。

輪詢會更新所追蹤股票、ETF、指數及期貨的公開日線；價格觀測時間與取得時間分開，指數點數及商品報價單位不當成美元股價。啟用基本面更新時，Yahoo MCP 與隔離的補充讀取器提供實際盈利預期修訂、遠期估值及 ETF 持倉覆蓋資料。ETF 的穿透估算保留覆蓋率與持倉數限制，不把成分股 EPS 相加成 ETF EPS；指數／期貨不套用公司盈利指標。事件／營運 KPI 條件仍依賴來源提供的帶日期結構化 observations；純文字新聞不會自動轉成已驗證的數字資料流。缺少觀測時保留資料不足，初次取得有效觀測後可觸發重評。

到期價格結果由凍結工具與期限計算；價格結果不能證明業務因果。`investment_v2` 的等待案例也會登記結果。模型須對本輪提供的每份到期 review 給出一份 assessment 和 process_correction，引用相應結果證據；結果以 `postmortems` 保存於完成的 cycle。下一輪收到既有流程修正，但不能把它當成市場事實。已完成的 review 不會反覆要求重做；漏回應的 review 保持待處理。

**驗證與解讀結果**

離線測試使用受控模型回應、本地臨時資料庫和合成資料，不產生模型 API 費用：

```powershell
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -p "test_investment*.py" -v
.\.venv\Scripts\python.exe -B -m unittest discover -s tests -p "test_sector_conditions.py" -v
```

涵蓋適配文件完整性、按需路由、未來來源隔離、缺少估值時保留方向、工具匹配、條件觸發後重評、觀望結果、到期復盤保存與後續修正重用。`test_investment_learning_flow.py` 另外驗證只有到期結果也能派發研究、相同 review 不重做、無變化輪詢零模型呼叫，以及未來 cycle 不會抑制歷史待處理來源。以實際執行結果判定通過情況，不以文件中的固定測試數作判準。

真實模型行為演示是另一個明確收費的入口，最多三次請求、共用 US$1 保守預算上限，使用獨立輸出帳本：

```powershell
.\.venv\Scripts\python.exe scripts/validate_investment_v2.py --live --case lifecycle --output ".\work\investment-v2-demo"
```

該演示提供明確標示的合成新聞、價格、訂單指標與模擬配置限制，檢查等待、條件滿足、論點惡化時的實際模型行為。另有 `--case raw-inbox`，使用沒有預先板塊標籤的合成來源，最多一次請求、US$0.68 保守上限，應使用另一個輸出目錄。兩者沿用真實方法載入、技能、模型適配器、不可變帳本和條件引擎；結果寫入輸出目錄的 `result.json`。**這是合成案例的行為驗證，不能解讀為盈利回測、歷史命中率或真實交易績效。** 歷史績效仍需獨立的時間點資料、凍結決策、交易成本與完整結果評估。
