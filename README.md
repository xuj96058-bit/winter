# Winter 研究工作台

Winter 是在自己電腦上運行的投資研究工作台。你在同一段對話提問，A5 判斷應由 A1 做投資研究、由 A3 做歷史回測，或直接查閱已有結果。介面提供市場研究、AI 對話、策略與回測、行情與執行、知識庫五個入口。

## Windows 快速啟動

1. 安裝 **64 位元 Python 3.12 或以上版本**。本專案的 Windows 驗收使用 Python 3.14。安裝後在新的終端輸入 `py -3 --version` 可查看版本。[Python 官方 Windows 下載頁](https://www.python.org/downloads/windows/)
2. 使用有權限的 GitHub 帳戶開啟本倉庫，選 **Code → Download ZIP**，將 ZIP **完整解壓**到自己的資料夾。也可以使用下方的 Git 指令下載。[下載 main 分支 ZIP](https://github.com/xuj96058-bit/prisquant-winter/archive/refs/heads/main.zip)
3. 雙擊解壓後根目錄的 **`winter.cmd`**。第一次需要網路，啟動器會建立專案的 Python 環境，安裝工作台和 Yahoo Finance MCP 的依賴，然後打開瀏覽器。以後在**同一個資料夾**雙擊同一個檔案即可。

工作台入口是 [http://127.0.0.1:8766/](http://127.0.0.1:8766/)。使用期間保留啟動視窗。要停止服務，在該視窗按 **Ctrl+C**。每位組員各自在自己的電腦啟動，本機網址會連到該組員自己的服務。

如果使用 Git，在 PowerShell 執行以下三行即可下載並啟動。

```powershell
git clone https://github.com/xuj96058-bit/prisquant-winter.git
cd prisquant-winter
.\winter.cmd
```

## 第一次打開後可以做什麼

| 想使用的功能 | 操作 |
|---|---|
| 確認桌面與 A5 可用 | 進入 **AI 對話 → A5 協作對話**，輸入「你可以聯絡新聞 Agent 嗎？」。這個能力查詢可直接在本機完成。 |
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

- 若顯示**找不到 Python**，安裝上方的 64 位元 Python，重新開啟終端，再執行 `.\winter.cmd`。
- 若**第一次下載中斷**，確認能連到 Python 的套件來源，重新執行 `.\winter.cmd`。只想預先安裝依賴，可執行 `.\winter.cmd --setup-only`。
- 若 **8766 已被另一個服務使用**，在 PowerShell 執行 `.\winter.cmd --port 8876`，從瀏覽器開啟 [http://127.0.0.1:8876/](http://127.0.0.1:8876/)。

## 專案來源

Winter 使用 Earlywinter 的投資研究與回測能力。A5 的 `AgentMessage` 訊息格式移植自組員的 PrismQuant A5 Commander，用於將 Agent 回覆配對到原請求。研究技能的上游版本與授權隨原始碼附上。[PrismQuant A5 Commander 的原始訊息格式](https://github.com/user139930/prismquant-a5-commander/blob/1690d111e1ba672ed023b6d3083be72f1d88dfd3/app/bus.py) · [研究技能來源與授權](engine/vendor/investment_skill_sources/NOTICE.md)
