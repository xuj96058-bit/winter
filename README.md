# Winter 研究工作台

Winter 是在自己電腦上運行的投資研究工作台。你可以從首頁的助手提出問題，也可以直接進入新聞收集部、市場研究部、策略開發部、風控部或模擬執行部。策略開發部可設定歷史回測，研究成果和知識庫可用來查閱已保存的資料。

## Windows 快速啟動

1. 安裝 **64 位元 Python 3.12 或以上版本**。本專案的 Windows 驗收使用 Python 3.14。安裝後在新的終端輸入 `py -3 --version` 可查看版本。[Python 官方 Windows 下載頁](https://www.python.org/downloads/windows/)
2. 使用有權限的 GitHub 帳戶開啟本倉庫，選 **Code → Download ZIP**，將 ZIP **完整解壓**到自己的資料夾。也可以使用下方的 Git 指令下載。[下載 main 分支 ZIP](https://github.com/xuj96058-bit/winter/archive/refs/heads/main.zip)
3. 雙擊解壓後根目錄的 **`winter.cmd`**。第一次需要網路，啟動器會建立專案的 Python 環境，安裝工作台和 Yahoo Finance MCP 的依賴，然後打開瀏覽器。以後在**同一個資料夾**雙擊同一個檔案即可。

工作台入口是 [http://127.0.0.1:8766/](http://127.0.0.1:8766/)。使用期間保留啟動視窗。要停止服務，在該視窗按 **Ctrl+C**。每位組員各自在自己的電腦啟動，本機網址會連到該組員自己的服務。

如果使用 Git，在 PowerShell 執行以下三行即可下載並啟動。

```powershell
git clone https://github.com/xuj96058-bit/winter.git
cd winter
.\winter.cmd
```

## 第一次打開後可以做什麼

| 想使用的功能 | 操作 |
|---|---|
| 確認桌面與助手可用 | 在首頁的 **助手** 輸入「你可以聯絡新聞 Agent 嗎？」。這個能力查詢可直接在本機完成。 |
| 語意派工、A1 完整投資研判 | 在 **設定 → AI 與研究** 選 OpenAI，輸入並套用**自己的** API Key，再回到同一分頁。可問「每個月用一筆錢買指數基金，現在開始合適嗎？」。A5 的模型派工與 A1 研究共用該輪費用上限。 |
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

## 啟動時遇到問題

- 若顯示**找不到 Python**，安裝上方的 64 位元 Python（實測驗收版本為 **Python 3.14.7**），重新開啟終端，再執行 `.\winter.cmd`。
- 若**第一次下載中斷**，確認能連到 Python 的套件來源，重新執行 `.\winter.cmd`。只想預先安裝依賴，可執行 `.\winter.cmd --setup-only`。
- 若 **8766 已被另一個服務使用**，在 PowerShell 執行 `.\winter.cmd --port 8876`，從瀏覽器開啟 [http://127.0.0.1:8876/](http://127.0.0.1:8876/)。
- 若使用背景／排程模式啟動（不開瀏覽器、失敗不暫停並傳回非零碼）：`.\winter.cmd --background`。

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

## 依賴分離、統一測試與舊入口盤點

- **基礎工作台與選配工具**在 `pyproject.toml` 分開列出：基礎工作台使用 `requirements-winter.txt`（對應 `engine\.venv`）；`qlib`、`gsquant`、`documents`、`vibe`、`yahoo-mcp` 各自維護獨立虛擬環境，互不污染。
- **統一隔離測試（不碰本機正式資料庫）**：

```powershell
$env:WINTER_ISOLATED_TEST = "1"
.\engine\.venv\Scripts\python.exe -B -m unittest tests/test_step1_news_merge_regression.py tests/test_step2_launcher_and_logging.py tests/test_step3_budget_and_real_guard.py tests/test_step4_retry_cas_and_sqlite.py tests/test_step5_news_report_kb_fixes.py tests/test_step7_dispatch_and_workers.py -v
```

- **保留的論文重現腳本**：`engine/run.py`、`engine/train.py`、`engine/train_v3.py`、`engine/train_v4.py`、`engine/replay_v4.py`。
- **工作台單一入口**：`/` 固定開啟 `engine/winter_app.py`，`/news` 保留新聞頁；舊 `engine/workbench_app.py` 僅暫留以相容 `engine/ui_tests/` 既有 UI 測試遷移。
- **更新桌面捷徑與註冊登入排程（選用，由使用者審閱後手動執行）**：見 `scripts/step2_update_shortcut.ps1` 與 `scripts/step4_register_login_task.ps1`。

## 專案來源

Winter 使用 Earlywinter 的投資研究與回測能力。A5 的 `AgentMessage` 訊息格式移植自組員的 PrismQuant A5 Commander，用於將 Agent 回覆配對到原請求。研究技能的上游版本與授權隨原始碼附上。[PrismQuant A5 Commander 的原始訊息格式](https://github.com/user139930/prismquant-a5-commander/blob/1690d111e1ba672ed023b6d3083be72f1d88dfd3/app/bus.py) · [研究技能來源與授權](engine/vendor/investment_skill_sources/NOTICE.md)
