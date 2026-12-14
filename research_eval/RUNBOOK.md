# Winter 投研驗收與重算

在 Winter 根目錄使用既有虛擬環境執行下列命令。離線重算只讀取指定題庫及逐題紀錄，輸出檔案請另選空目錄。已安裝的結果預設位於 data/research_exam/evidence-exam-1。驗收證據壓縮檔解開後，responses 及 supplement 分別存放核心與補測回覆。

~~~powershell
$py = ".\engine\.venv\Scripts\python.exe"
& $py -B research_eval/verify_dataset.py
& $py -B scripts/check_research_retrieval.py --output retrieval.json
& $py -B scripts/run_research_exam.py --directory responses --supplement supplement --output grades.json
~~~

## 評分與人工覆核

- 每一題在獨立上下文中呈現。模型看得到截止時間、問題、單位和候選資料。斷線或未完成會另計。嚴格分同時要求答案合格且引用集合與標準完全相同。計算器只處理有限長度的四則算式。
- 本機重新推理需明確加入 --run-qwen，會跳過指定資料夾裡已完成的題目。如需新一輪實驗，指定另一個空資料夾。預設本機引擎逐題載入。重新推理受硬體和解碼器版本影響。重算分數則無需載入模型。
- 付費組由工作台的「研究評估」手動啟動，會使用當前分頁的 OpenAI 連線，三組共用相同研究預算。已有答案會跳過。兩組覆核共用初稿，獨立覆核，其中一組檢索固定的九份方法筆記。此對照不會開啟宏觀排程或執行交易。
- 敏感性分析需另列，保留凍結原分。前五筆檢索補測只取原題有充分證據的 85 題。資料不足題在完整文件庫中的條件可能不同。ETF 五題另計。
- 驗收證據內的 review.csv 已打散 400 份回答，隱藏模型名稱。審核者只填 decision 欄。keep 表示採用，edit 表示需修訂，reject 表示棄用。未覆核留空。建議以純文字匯入以保留時間及單位欄位。結果會分列三種判斷，整組覆核完畢才計算需修訂和棄用的合計，空白不作零處理。可用 --review-template 另建空白表。

~~~powershell
& $py -B scripts/run_research_exam.py --directory responses --reviewed review.csv --output reviewed.json
~~~

## 資料來源及擬單

「新聞收集部 → 每日事件」可檢查來源狀態。每日以香港時間 08:00 為分界，只從觀察到該來源後的完整日開始計算。來源日有紀錄包含失敗嘗試，沒有量度每個來源的準點率。公告摘要、OCR 節錄、通知與完整原文須分開判讀。滾動視窗或來源上限以外的缺口不能用後來的成功覆蓋。訂閱排程和個別來源的數量上限仍按原設定。下列指令會連接七個公開來源，寫入臨時資料庫。退出碼 2 代表有覆蓋缺口，1 代表完整性檢查失敗。

~~~powershell
& $py -B scripts/check_publisher_coverage.py --live
& $py -B engine/scripts/pit_gap_audit.py --help
& $py -B scripts/verify_research_handoff.py --help
~~~

歷史資料候選包可依包內說明重建。核對退市、調整因子及盤中行情前，不可混入原回測。交接驗證依賴原機仍保留的三份公開版本和鎖定的市場快照，任一核對失敗即停止。擬單的有效期限和正常交易時段分開顯示。

「風控部 → ETF 情境試算」接受同指數基金的期初權重百分數、每日帶正負號的目標倍數、每日指數變化百分數。假設每日達標、組合不調倉，餘款零息，不計費用和追蹤誤差。指數或任一基金單日損失達到 100% 即停止計算。此工具需手動輸入條件，沒有改寫助手回答或交易指令。
