# Windows 研究環境安裝與驗證

[返回工作台](../README.md) · [美股研究複盤](fusion_inquiry.md) · [市場資料](market_hub.md)

以下指令適用於全新解壓或複製的 Windows x64 版本。在 Winter 根目錄開啟 PowerShell。已有 Winter 的電腦請保留原資料夾及備份，勿把新的虛擬環境直接蓋到原本的環境。安裝套件時需要網路。請逐段執行，若有錯誤先停止並核對當段的安裝。

| 想用的功能 | 要準備的環境 |
|---|---|
| 工作台、助手介面、查看本機紀錄、數學模型庫 | 基礎安裝，含 Yahoo MCP 與公開因子定義 |
| 美股自主研究與模型比對 | 基礎安裝、Alpha Lab、獨立數值核對與 Qlib |
| 新聞模擬流程的交易日曆、外部因子計算 | Vibe 工作環境 |
| 美股、港股資料接入 | 市場資料工作環境。AKShare 另用 Vibe |
| 掃描 PDF、簡報圖片、私人知識庫語意搜尋 | 文件辨識與本機語意搜尋 |

## 基礎安裝

使用 64 位元 CPython 3.14。選配的數值工具另需 64 位元 CPython 3.12。命令中的 `py` 是 Windows Python 啟動器。以下變數沿用至同一個 PowerShell 視窗結束。

```powershell
py -3.14 -B bootstrap.py --setup-only --background
$winter = '.\engine\.venv\Scripts\python.exe'
& $winter -B scripts\step8_check_install.py
& $winter -B -c "from winter_agents.quant_science import catalog; print(len(catalog.zoo()))"
```

最後一行應顯示 **478**。安裝器只會寫入已通過指定 SHA-256 的公開公式資料。已有符合版本的本機目錄時直接沿用。若顯示 0，請確認解壓時保留了 `tests/fixtures/phase7-public-catalog.json.gz`，並檢查啟動器提示。請保留原有快取。

## 美股研究與數值核對

只在新環境首次安裝時執行下列準備步驟。Alpha Lab 的原生套件放在 `engine/alpha_runtime`，不會替換主環境的 NumPy。Qlib 和數值核對使用各自的 Python 3.12 環境。

```powershell
if (Test-Path -LiteralPath .\engine\alpha_runtime) { throw 'Use a fresh copy or verify the existing bundle.' }
& $winter -I -m pip install --only-binary=:all: --no-deps --require-hashes --target engine/alpha_runtime -r engine/requirements-alpha-win-py314.lock
py -3.12 -m venv engine/.venv-gsquant
& .\engine\.venv-gsquant\Scripts\python.exe -m pip install -r engine/requirements-gsquant.txt statsmodels==0.15.0 patsy==1.0.3
py -3.12 -m venv engine/.venv-qlib
& .\engine\.venv-qlib\Scripts\python.exe -m pip install -r engine/requirements-qlib.txt
```

安裝後可用合成資料和公開公式檢查研究方法與執行路徑。

```powershell
& $winter -B scripts\step0_isolated_baseline_tests.py --suite focused --case-results
& $winter -B scripts\step0_isolated_baseline_tests.py --suite us_research --case-results
```

## 交易日曆與市場資料

Vibe 安裝程式需要 Git、Node.js 22.22 或以上版本及 npm。它會核對前端版本。市場資料工具另建 `.venv-market`，可使用下方指定的 Python 3.12 獨立安裝。

```powershell
py -3.12 -B engine/scripts/setup_vibe.py
py -3.12 -B engine/scripts/setup_vibe.py --check
$python312 = py -3.12 -c "import sys; print(sys.executable)"
.\scripts\setup_market_hub.ps1 -BasePython $python312
```

若交易日曆無法驗證，新聞研究可能顯示部分完成。請先核對 Vibe 安裝與行情可用範圍，再檢查新聞來源。行情與歷史成分的準備方法見[市場資料手冊](market_hub.md)。需要接入自己的 OpenD 時才安裝 [Futu 選配套件](../engine/requirements-broker.txt)。安裝 SDK 不會建立交易授權。

## 文件辨識與本機語意搜尋

```powershell
py -3.14 -B engine/scripts/setup_document_parser.py
py -3.14 -B engine/scripts/setup_document_parser.py --verify-only
& $winter -m pip install -c requirements-winter-win-py314.lock -r engine/requirements-rag.txt
& $winter -m pip check
```

啟動工作台一次以建立自己的知識庫，再關閉服務。選用語意搜尋時，以下指令會下載公開模型，在本機準備索引。已有模型與索引時可只查詢狀態。

```powershell
& $winter -B engine/scripts/prepare_rag_index.py --download-model
& $winter -B engine/scripts/prepare_rag_index.py --status
```

## 安裝後的資料與權限

雙擊 `winter.cmd` 啟動工作台。查看既有實驗請使用 `Winter-查看長期研究控制台.cmd`。若只想核對安裝，無須啟動長期研究或背景模擬。

GitHub 版包含研究和模擬程式。行情、融合資料庫、研究計劃與收據、知識庫、帳戶、API 金鑰及授權分別由每部電腦管理。空白安裝不會顯示另一部電腦的歷史結果。使用既有資料時，請按[備份與還原手冊](fusion_research_C.md)核對版本。公共測試的通過只說明程式在指定條件下運作，無法據此認定策略已通過獨立驗證。
