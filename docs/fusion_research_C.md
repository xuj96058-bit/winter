# Winter 美股融合研究

請先參閱[自主研究複盤](fusion_inquiry.md)。以下功能適用於已在本機完成相符研究、並保存對應金融資料庫和研究帳冊的安裝。GitHub 不附這些原始資料。

## 查看結果

在本機 Winter 目錄開啟「Winter-查看長期研究控制台.cmd」，選「美股融合研究」。檢視頁面不會自動啟動研究。這一頁可看每題的選題理由、舊實驗、資料需求和方法對照。首頁可展開研究質素欄。研究控制台的本機入口是 [127.0.0.1](http://127.0.0.1:8877/winter-research/)，需先啟動查看程式。

「工作者已離線」表示沒有新工作。只要任務仍在期限內，可用「恢復背景工作」核對登記及收據，接續未完成工作。已用完每日額度時保留進度，不超支。逾期可結束該輪，保留既有結果。這支研究程式可脫離網頁執行，但不會在關機或睡眠期間運算，不會自行安裝開機常駐項目。

## 資料與權限

- 美股融合檔是 data/market_hub/fusion/Winter-US-A.duckdb。它引用 19 個來源檔，單獨拷貝 DuckDB 無法完整搬遷。原始歷史庫和舊帳冊保留。研究用途依版本、證券、日期和當時可用時間隔離。開發窗口和保留資料分開，不能把保留資料當成開發期成績。
- Alpha Lab 保存計算登記，Strategy RSI 保存課題與試驗使用紀錄，Phase 11 使用原現金帳戶規則。資料權益未核實便停止計算該段有效績效。條件情境與正式核對分開。
- 控制台的本機研究按既有假設庫選方法、窗口及後續反證，支援每日、每月、每題及總額限制。長期研究的額度與逐題反證的額度分別管理。程式不提供消費、交易或開啟隔離資料的權限。研究問題及模型範圍仍受本機實作與資料規則限制。
- 看「研究記憶」時，先看錯誤重複率，再看後續非重疊證據。當前 A/B 只用了歷史開發期，尚未證明記憶帶來後續收益。新方法不可繼承舊方法的驗證結果。
- 實際前瞻使用既有 continuous.forward。只有獨立驗證通過後才可進入等待。fusion_research.gates 可核對已登記程式、成本、風控和同步的美元日回報。缺少任何一方的合格紀錄就無法報告完整同期比較。此核對工具不會自動接駁、派單或分配帳戶資金。
- Macro 原有日結不可回填。新監察記錄逐分鐘覆蓋及另一次收市確認，敏感交易資訊仍留在本機。需要時可手動開啟「Winter-本次美股時段插電防休眠.cmd」。只在交流供電、非節電、已啟用 Macro 模擬和指定時段才暫時發起要求。解除或退出不會啟動新服務、下單、喚醒電腦或更改長期電源設定。不能處理手動休眠、斷網或關機。

## 核對與復原

下列指令在 Winter 安裝根目錄操作。日常查看使用上方控制台即可。

```powershell
& .\engine\.venv\Scripts\python.exe -B -s -X utf8 -m winter_agents.fusion_research.station status
& .\engine\.venv\Scripts\python.exe -B -I -X utf8 scripts\verify_fusion_research.py
& .\engine\.venv\Scripts\python.exe -B -I -X utf8 scripts\research_snapshot.py
```

第三條指令建立新的增量快照並核對內容。預設位置是安裝目錄同層的 winter-research-backup。完整保留帶有雜湊值的 JSON 清單及 objects 目錄。這是同機備份，仍會受同一磁碟故障影響。

要演練還原，可在有足夠空間的工作區使用以下命令。儲存報告的位置必須是新檔案。演練會在獨立臨時目錄驗證資料與依賴，完成後只留下報告，正式庫保持原狀。

```powershell
$manifest = Get-ChildItem -LiteralPath ..\winter-research-backup -Filter *.json | Sort-Object LastWriteTime -Descending | Select-Object -First 1
$report = Join-Path $env:TEMP ("Winter-restore-" + [guid]::NewGuid().ToString() + ".json")
& .\engine\.venv-market\Scripts\python.exe -B -I -X utf8 scripts\verify_fusion_restore.py $manifest.FullName $env:TEMP $report
& .\engine\.venv\Scripts\python.exe -B -I -X utf8 scripts\verify_fusion_research.py --manifest $manifest.FullName
```

需要保留已復原檔案時，使用 research_snapshot.py 的 --verify 及 --restore-to 指向新目錄。異地復原涉及 DuckDB 的絕對路徑，先在副本重新綁定 19 項來源並重新登記研究版本，不應改寫正在服務的資料。未作雲端備份。
