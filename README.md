# Winter 研究工作台

Winter 是在自己電腦上運行的投資研究工作台。你可以從首頁的助手提出問題，也可以直接進入新聞收集部、市場研究部、策略開發部、風控部或模擬執行部。策略開發部可設定歷史回測，研究成果和知識庫可用來查閱已保存的資料。

## Windows 快速啟動

1. 安裝 **64 位元 Python 3.12 或以上版本**。本專案的 Windows 驗收使用 Python 3.14。安裝後在新的終端輸入 `py -3 --version` 可查看版本。[Python 官方 Windows 下載頁](https://www.python.org/downloads/windows/)
2. [下載 main 分支 ZIP](https://github.com/xuj96058-bit/winter/archive/refs/heads/main.zip)，完整解壓到新的資料夾。也可以使用下方的 Git 指令。舊版使用者請先停機備份，保留原本的工作資料夾。
3. 雙擊解壓後根目錄的 **`winter.cmd`**。第一次需要網路，啟動器會建立專案的 Python 環境，安裝工作台和 Yahoo Finance MCP 的依賴，然後打開瀏覽器。以後在**同一個資料夾**雙擊同一個檔案即可。

工作台入口是 [http://127.0.0.1:8766/](http://127.0.0.1:8766/)。使用期間保留啟動視窗。要停止服務，在該視窗按 **Ctrl+C**。每位組員各自在自己的電腦啟動，本機網址會連到該組員自己的服務。

如果使用 Git，在 PowerShell 執行以下三行即可下載並啟動。

```powershell
git clone --branch main --single-branch https://github.com/xuj96058-bit/winter.git winter
Set-Location winter
.\winter.cmd
```

## 第一次打開後可以做什麼

| 想使用的功能 | 操作 |
|---|---|
| 確認桌面與助手可用 | 在首頁的 **助手** 輸入「你可以聯絡新聞 Agent 嗎？」。這個能力查詢可直接在本機完成。 |
| 語意派工、A1 完整投資研判 | 在 **設定 → 模型與預算** 選 OpenAI 並套用自己的 API Key。回到助手，勾選允許本次問題使用付費模型，再送出問題。A5 的模型派工與 A1 研究共用該輪費用上限。 |
| 第一次做 A3 回測 | 在專案根目錄執行下方行情下載指令，成功後在 A5 輸入「回測 XLE 相對 SPY 的十日動能」。這條已接通的規則使用行業 ETF 和 SPY 的日線，結果包含含成本回報及比較基準。 |
| 建立自己的第一份週報 | 在專案根目錄執行下方週報指令，完成後到 **市場研究** 查看。 |

首次使用的對話、知識庫與週報資料庫從空白建立。下載的行情以及之後匯入的文件、對話和研究都存放在你的工作副本中。更新程式時請保留該資料夾。

**下載回測行情**

```powershell
.\engine\.venv\Scripts\python.exe .\prepare_market_data.py
```

**生成最近一個已完成市場週的基礎週報**

```powershell
.\engine\.venv\Scripts\python.exe .\engine\scripts\run_weekly_research.py
```

**選用的股票名錄**可用 `.\engine\.venv\Scripts\python.exe .\refresh_reference_data.py hk` 從港交所更新。美股名錄使用同一指令的 `us` 參數，需要先設定含有應用程式名稱和聯絡電郵的 `SEC_USER_AGENT`。更新名錄後重新啟動 Winter。

## 美股自主研究與複盤

在新電腦上，首次啟動會校驗並載入 **478 個公開因子定義**。完整的模型運算、交易日曆、市場資料、文件辨識與語意搜尋另有獨立依賴。請依[Windows 研究環境安裝與驗證](docs/windows_research_setup.md)選擇需要的功能。已有相符因子目錄時，安裝器會沿用原件。

完成首次安裝後，雙擊 **Winter-查看長期研究控制台.cmd** 或進入「策略開發部 → 長期研究」。在「美股融合研究」可查看本機的歷史實驗、資料限制和方法對照。查看入口不會啟動新實驗。另一個「啟動美股長期研究」入口會依已有授權啟動研究。

| 可查看的內容 | 使用方式 |
|---|---|
| 預測與執行的差異 | 分開核對選股增益、持倉、回撤、交易成本和交收完整性。 |
| 研究方法有沒有進步 | 比較只換模型的 A、只換交易規則的 B、綜合選擇的 C 和固定基準，逐段查看事前選擇。 |
| 失敗後的下一題 | 查閱有條件支持、未獲支持及尚待查證的觀察，以及重開要求和未執行提案。 |

GitHub 提供程式、公開測試素材與說明。個人金融資料庫、付費授權、研究收據、帳戶和備份留在各自電腦。「自主研究複盤」只在本機有相符的已核對研究紀錄時顯示。全新安裝可先執行[離線測試](docs/fusion_inquiry.md)，無需任何帳戶或市場快照。

[研究控制台](docs/continuous_research.md) · [市場資料](docs/market_hub.md) · [數學研究](docs/quant_science.md) · [融合資料與備份](docs/fusion_research_C.md) · [實驗與查證](docs/fusion_inquiry.md)

## 模型授權與預算

助手與一般對話的授權按次確認。只填入金鑰不會為助手啟用付費派工。跨文件複核由顯示金額的確認按鈕授權。已啟動的宏觀研究排程還需要在「設定 → 模型與預算」開啟本分頁的背景付費授權。撤銷後會向本機工作者取消登記，分頁中斷後未續期的連線最長存續三分鐘。撤銷不會取消已送出的請求。

工作台預設每項任務 US$3，每個香港曆日共用 US$5。可在設定查看已結算、保留與可用額度。生成式對話、圖表解讀和模型研究使用已設定的 OpenAI API。助手問題和宏觀交易員背景研究分開授權。沒有連線、授權或可用預算時，相關模型工作會暫停。舊版模型紀錄僅供查閱。

一般主機無須安裝推論伺服器或 GPU。保留 CPU OCR 及 MiniLM 私人知識庫語意搜尋。簡報及圖片預設擷取原文與圖中文字，單次合計上限 100 頁，可指定範圍。新聞下載、逐段索引、規則分類及例行回測無須模型費用。宏觀交易員以具來源和時間戳的新聞進行雲端研究。NDXBots 仍依行情、既有策略及模擬授權運行。新聞研究帳戶與兩名交易員分開管理。

預算帳本以程式內設定的單價估算。沒有設定單價的模型，預設每百萬輸入及輸出 token 分別以 US$10 和 US$40 估算。可用環境變數 `WINTER_MODEL_RATES_JSON` 為共用請求層設定單價，例如 `{"example-model":[10,40]}`。收到用量時按用量換算。串流沒有用量、逾時或傳送後狀態不明時按預留額估算。長報告可能縮短輸出或在餘額不足時暫停。價格差異與外部工具費可能令供應商帳單有別於本機估算。

## 啟動時遇到問題

- 若顯示**找不到 Python**，安裝上方的 64 位元 Python（實測驗收版本為 **Python 3.14.7**），重新開啟終端，再執行 `.\winter.cmd`。
- 若**第一次下載中斷**，確認能連到 Python 的套件來源，重新執行 `.\winter.cmd`。只想預先安裝依賴，可執行 `.\winter.cmd --setup-only`。
- 若 **8766 已被另一個服務使用**，在 PowerShell 執行 `.\winter.cmd --port 8876`，從瀏覽器開啟 [http://127.0.0.1:8876/](http://127.0.0.1:8876/)。
- 使用 `.\winter.cmd --background` 可在不開瀏覽器的情況下啟動。若失敗，程式會傳回非零結束碼。
- 預設啟動一個 Commander 工作者。若要並行處理不同對話，可用 `.\winter.cmd --workers 3`。數量可選 1 至 3，同一對話按提交次序處理。變更工作者數量前請先停止舊服務。

## 日誌、資料庫位置與備份還原

- **應用日誌**：`data/winter.log`（每 10 MB 輪替、保留 5 份；工作台子程序日誌在 `engine/.local/winter-workbench.log`）。模組匯入失敗與啟動例外皆會寫入 traceback。
- **主要本機資料庫**：
  - 新聞主庫：`engine/modules/news/data/news.sqlite3`（WAL 模式，`busy_timeout=30000`）
  - 桌面事件日誌：`data/events.sqlite3` 與 `data/examples.sqlite3`
  - Commander 對話與預算帳本：`data/commander/winter_a5.sqlite3`
  - 知識庫與模擬執行帳本：`engine/memory_training/private/knowledge.db`、`vibe_paper_desk.sqlite3`、`weekly_market.sqlite3`、`research.sqlite3`
  - 工作台對話：`engine/.local/workbench.sqlite3`
- **SQLite 線上備份與獨立目錄試還原**：

```powershell
.\engine\.venv\Scripts\python.exe -B .\scripts\step0_backup_and_verify.py
```

備份前請停止 Winter 及獨立新聞服務。工具會檢查正在使用的鎖、逐庫備份、記錄 SHA-256 並在新目錄試還原。若要再次核對既有備份，請把路徑改成實際備份資料夾和一個尚未存在的目的地。

```powershell
.\engine\.venv\Scripts\python.exe -B .\scripts\step0_backup_and_verify.py --restore-from ..\winter-backup-YYYYMMDD-HHMMSS --out-dir ..\winter-restore-check
```

備份涵蓋工具列明的本機 SQLite 資料庫。另行保存原始上傳文件、外部行情、模型及其他檔案。只在了解跨庫時間可能不一致時使用 `--allow-active-locks`。

## 離線驗證與研究重現

- Windows x64 的 CPython 3.14 啟動器會使用 `requirements-winter-win-py314.lock` 約束核心套件版本。其他 Python 版本和選配工具沿用各自的安裝環境。
- [知識庫評估](docs/step5_kb_eval.md) 使用唯讀 SQLite 快照和指定的可見來源。缺少實際回答時，拒答表現標示為未評分。
- [歷史成分重播與前瞻紀錄](docs/step6_pit.md) 說明資料格式、凍結參數、交易時點、成本、配對抽樣及帳本驗證。合成資料測試只驗證程式行為。
- GitHub Actions 在全新 Windows 環境驗證安裝、第二次啟動、Yahoo MCP 本機交握、工作台、新聞頁與核心回歸，再建立獨立的數值核對和 Qlib 環境，驗證美股研究。原生連結檢查要求可以建立 Windows Junction 和符號連結，少跑一項便會回報失敗。

```powershell
.\winter.cmd --setup-only --background
.\engine\.venv\Scripts\python.exe -B .\scripts\step8_check_install.py
.\engine\.venv\Scripts\python.exe -B .\scripts\step0_isolated_baseline_tests.py --suite focused
.\engine\.venv\Scripts\python.exe -B .\scripts\step0_isolated_baseline_tests.py --suite windows_paths
```

### 重跑需要歷史封存的測試

Git 不包含原始行情、策略結果或使用者資料庫。在只有原始碼的電腦上，可先跑上面的 `--suite focused`。完整回歸需要一份具有對應封存版本的本機安裝。將下方的 `$reference` 改為該安裝的根目錄，並從目前分支的根目錄執行。請只指定可信任的 Python 執行檔。

```powershell
$reference = 'D:\Winter'
.\engine\.venv\Scripts\python.exe -B .\scripts\step0_isolated_baseline_tests.py `
  --market-data "$reference\data" `
  --price-panel "$reference\engine\data\panel\daily.parquet" `
  --research-runs "$reference\engine\runs" `
  --development-data "$reference\engine\research_history" `
  --qlib-python "$reference\engine\.venv-qlib\Scripts\python.exe" `
  --vibe-python "$reference\engine\.venv-vibe\Scripts\python.exe" `
  --vibe-research-dir "$reference\engine\memory_training\private" `
  --case-results --report ..\winter-case-results.json
```

- 每套測試各用一份臨時副本。根目錄測試按 [行情清單](scripts/test_market_inputs.json) 及固定指紋的行情索引載入資料。引擎和舊介面只會載入 [指定研究檔案](scripts/stage_research_inputs.py)。缺少指定檔案或 SHA-256 不符時，請核對來源版本。不要修改指紋來接受另一份資料。
- QQQ 測試從行情重播後比對完整結果指紋。草稿與確認只在測試中模擬。策略對話用合成行情檢查草稿及派發。舊介面直接讀取四版原始研究結果，未重新訓練策略。
- `--vibe-research-dir` 選用唯讀方式查詢三份指定歷史研究，核對完整 VF 指紋及十二個行情檔，並在臨時目錄重建只含三份報告的資料庫。不複製原始資料庫、帳戶或交易紀錄。未指定此路徑時，相關舊版驗收可能略過。
- `--case-results` 會在本機 JSON 分開記錄通過、子案例、略過和未通過的識別碼。部分選配套件的測試必須在自己的 Python 環境執行。報告含電腦路徑，請保留在本機。
- CPU 功能驗收使用已配置 OCR、MiniLM、FastEmbed 及 Qdrant 的可信任安裝。可加上 `--only ocr` 或 `--only embeddings`，只驗證指定項目。

```powershell
& "$reference\engine\.venv\Scripts\python.exe" -I -B .\scripts\verify_local_models.py --installation "$reference" --logs ..\winter-model-checks
```

## 依賴分離與舊入口

- **基礎工作台與選配工具**在 `pyproject.toml` 分開列出：基礎工作台使用 `requirements-winter.txt`（對應 `engine\.venv`）；`qlib`、`gsquant`、`documents`、`vibe`、`yahoo-mcp` 各自維護獨立虛擬環境，互不污染。
- **保留的論文重現腳本**：`engine/run.py`、`engine/train.py`、`engine/train_v3.py`、`engine/train_v4.py`、`engine/replay_v4.py`。
- **工作台單一入口**：`/` 固定開啟 `engine/winter_app.py`，`/news` 保留新聞頁；舊 `engine/workbench_app.py` 僅暫留以相容 `engine/ui_tests/` 既有 UI 測試遷移。
- **更新桌面捷徑與註冊登入排程（選用，由使用者審閱後手動執行）**：見 `scripts/step2_update_shortcut.ps1` 與 `scripts/step4_register_login_task.ps1`。

## 專案來源

Winter 使用 Earlywinter 的投資研究與回測能力。A5 的 `AgentMessage` 訊息格式移植自組員的 PrismQuant A5 Commander，用於將 Agent 回覆配對到原請求。研究技能的上游版本與授權隨原始碼附上。[PrismQuant A5 Commander 的原始訊息格式](https://github.com/user139930/prismquant-a5-commander/blob/1690d111e1ba672ed023b6d3083be72f1d88dfd3/app/bus.py) · [研究技能來源與授權](engine/vendor/investment_skill_sources/NOTICE.md)
