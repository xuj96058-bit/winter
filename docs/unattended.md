# Winter 無人值守與復原

這套監護程序負責本機服務、告警和帳本備份。它不授予模型付費權限、策略執行權或任何券商權限。請先完成 Winter 的一般安裝。在 Winter 根目錄執行以下命令。

## Windows

### 登入時自動啟動

```powershell
.\scripts\winter_unattended.ps1 -Action Install
.\scripts\winter_unattended.ps1 -Action Status
```

登入排程以目前使用者的普通權限啟動監護程序。工作名稱依使用者及安裝目錄區分。安裝完成後在下次登入生效，不會重啟現有 Winter。請統一使用同一個安裝目錄入口。若已有舊版直接啟動 server.py 的登入排程，請先檢查是否重複。登入排程需要使用者登入。電腦關機、登出或休眠期間不能持續監察。

### 立即開始監護

```powershell
.\engine\.venv\Scripts\python.exe -I -B .\scripts\winter_supervisor.py
```

可加 `--port 8766 --workers 1`。啟動後可另開瀏覽器使用 Winter。監護程序有獨立的排他鎖，重複啟動不會建立第二個監護程序。

若需要隱藏視窗，可在 Winter 根目錄執行以下指令。

```powershell
$winter = (Get-Location).Path
Start-Process -FilePath (Join-Path $winter 'engine\.venv\Scripts\python.exe') -WindowStyle Hidden -WorkingDirectory $winter -ArgumentList '-I -B scripts\winter_supervisor.py'
```

### 狀態及停止

```powershell
.\engine\.venv\Scripts\python.exe -I -B .\scripts\winter_supervisor.py --status
.\engine\.venv\Scripts\python.exe -I -B .\scripts\winter_supervisor.py --stop
.\scripts\winter_unattended.ps1 -Action Uninstall
```

前兩行分別讀取狀態與提交停止要求。第三行取消以後的登入排程，現有程序不受影響。停止要求只對本次監護有效。停止期間等待正在執行的備份完成。

| 狀態 | 行為 |
|---|---|
| managed | 由監護程序啟動 Winter，可處理異常退出。停止監護會通知它管理的子程序正常結束。 |
| observing | 偵測到已有相同安裝的 Winter。只監察和備份，絕不終止外部程序。外部程序結束並釋放鎖後，監護也會結束。要使用自動重啟，請先正常退出舊服務，再單獨啟動監護。 |
| locked | 服務或備份鎖由其他工作持有，等待解鎖。 |
| backoff | 非預期退出，依次等待 10、30、60、120、300、600 秒重試，之後以 600 秒為上限。健康持續五分鐘後重設。 |
| stopped / offline | 監護已停止或未曾啟動。 |

每 20 秒左右查詢一次本機 127.0.0.1 健康端點，核對安裝路徑。監護只處理自己啟動的子程序。連續三次無回應且已過兩分鐘啟動寬限期，會先要求子程序正常退出，等候 30 秒後才強制結束。個別工作者出錯會告警，不會藉重啟反覆送出模型請求。整個主機停機時本機告警無法發出。

## 告警

- `data/ops/status.json` 記錄監護狀態及未解除事件。讀取時若心跳超過 90 秒，介面會標示監護失聯。
- `data/ops/alerts.jsonl` 記錄個別事件開啟和解除，約 2 MB 輪替一次。僅供本機查閱，不使用外部訊息服務。
- 檢查新聞採集漏跑、來源不完整、研究與擬單逾期、背景模型授權、宏觀行情缺口、當日結算、工作者錯誤及自動化心跳。看到阻擋時先檢查原因，不重送過期交易。
- 雲端模型連線失效或額度不足時，先檢查設定及背景授權狀態。每日新聞仍可收集和索引，既有模擬帳戶的行情及風控檢查獨立執行。請勿自動重送用量不明的模型請求。

### 宏觀研究授權

在「模擬交易執行部 → 無人值守管理 → 背景研究」可選限時或永久授權，並可隨時撤銷。永久授權在關閉分頁及重啟 Winter 後仍有效，限同一套安裝、同一 Windows 使用者及宏觀交易員的前向模擬研究。金鑰由 Windows 加密保管。原有限時授權不會自動變成永久授權。

付費請求沿用工作台共用的每日 US$5 額度和每輪預算。香港時間午夜換日。餘額不足時暫停請求，換日後按排程再檢查。若金鑰失效或預算調高超出授權，需重新檢查設定。撤銷會阻止使用這份授權發起後續請求，已送出的請求及另行授權的分頁不受影響。

## 線上備份及還原

每個香港曆日首次偵測到服務健康時自動執行，失敗 15 分鐘後重試。儲存在 `data/ops/backups` 下的七個本機輪替檔。每個資料庫分別用 SQLite 線上備份，包含已提交的 WAL 更新。逐一核對 SHA-256、SQLite 完整性及模擬帳本校驗碼，在全新目錄試還原後才發布。不同資料庫的快照時間可能不同。

只備份已存在的主要資料庫。範圍包括本機模擬帳本、宏觀研究、自動化、策略版本與審批、新聞擬單、日常新聞排程、新聞主庫及 Commander。授權憑證檔、模型、程式、外部行情、附檔與知識庫須另作管理。壓縮檔可能包含私人研究、對話及帳戶資料，請保留在受保護的位置。本機輪替不能防止整顆磁碟故障。

```powershell
$python = '.\engine\.venv\Scripts\python.exe'
& $python -I -B .\scripts\winter_supervisor.py --backup-now
$receipt = Get-Content -LiteralPath '.\data\ops\backups\latest.json' -Raw | ConvertFrom-Json
$archive = Join-Path '.\data\ops\backups' $receipt.file
if ((Get-FileHash -Algorithm SHA256 -LiteralPath $archive).Hash -ine $receipt.sha256) { throw 'Backup mismatch' }
$dest = Join-Path (Split-Path -Parent (Get-Location).Path) ('winter-restore-' + (Get-Date -Format 'yyyyMMdd-HHmmss'))
& $python -I -B .\scripts\winter_supervisor.py --restore $archive --out-dir $dest
```

試還原不會覆寫正在使用的安裝目錄。正式復原時先停機，保留現有資料副本，在隔離環境比對現金、持倉、成交與未結交易，核對不同資料庫之間的時點。複核並重新授權後才能恢復自動工作。不要直接複製舊的 WAL 或 SHM 到新快照。

## 日後搬到 Google Cloud 測試 VM

可先使用獨立 Windows CPU 測試主機，沿用既有的 Windows 背景授權流程。

1. 建立專用測試帳戶和獨立資料磁碟。只允許經認證的私人管理連線，保留本機回環位址，不對外開放工作台端口。
2. 在主機重新安裝 Winter，驗證 CPU OCR、語意搜尋及 OpenAI API 連線。先使用空白模擬帳本和合成新聞，禁止券商連線。不要將本機憑證或既有模擬授權複製到雲端。
3. 監護腳本可在具備相應依賴的環境用 Python 執行。現版 Windows 登入排程不涵蓋未登入啟動。跨平台監護也不代表整套模型與授權已在 Linux 驗證。
4. 在雲端另設主機外部監視和備份。逐項測試重開機、斷線、模型忙碌、過期授權及磁碟不足，確認能看到漏跑紀錄，且未發生重複委託或費用。
5. 任何一個測試帳戶只交由一台主機處理。請勿讓兩台主機共用正在寫入的 SQLite 檔案或相同帳戶的執行權。
