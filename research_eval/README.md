# Winter 投研問答驗證集 v1

這組題目測量模型在指定截止時間、只根據所附資料作答時，能否選對證據、分辨數據口徑、計算答案，以及在證據不足時拒答。所有題目均以繁體中文撰寫。任何一次執行只需要本目錄的凍結資料。資料來源連結供人手覆核，評分時無須上網。

## 樣本組成

| 主題 | 題數 | 數值題 | 限定短答 | 需要多份證據 |
| --- | ---: | ---: | ---: | ---: |
| 財務報表與分部口徑 | 20 | 19 | 1 | 12 |
| 公告與市場事件 | 20 | 11 | 9 | 8 |
| 宏觀政策與數據修訂 | 15 | 15 | 0 | 7 |
| 回撤、集中和資料風險 | 15 | 14 | 1 | 9 |
| 策略對照與成本壓力測試 | 15 | 13 | 2 | 9 |
| 證據不足 | 15 | 0 | 0 | 0 |
| 合計 | 100 | 72 | 13 | 45 |

`cases.json` 為核心 100 題。每題提供 2 至 4 段資料，其中至少一段並非作答必需。核心共使用 48 段。不同片段可能來自同一份公告，證據段數不代表獨立信源數目。

`etf_cases.json` 另列 5 題，以 ProShares 的 QLD、QID 每日目標和美國證交會示例考核淨曝險、總曝險與兩日複合回報。題內持倉權重及市場路徑是假設條件，並無引用任何個人帳戶。補充題另計分，核心總分母維持 100。

## 如何使用

1. 以 `sources.json` 建立證據索引。每題只提供 `scope` 所列的證據，保留原有次序、標題、內容、編號和可見時間。向答題模型提供問題、單位、截止時間和一致的輸出要求。不要提供 `category`、`gold`、`answer`、`explanation`、`tolerance` 或各類題數。每題獨立，避免把前題答案帶入下一題。
2. `gold` 列出題目要求用來支持結論的資料段編號。精確比對答案時，數值容許的絕對差為 `tolerance` 所列值，單位沿用題意。以百分比為例，7.23% 的數值欄應為 7.23。百分點與基點按題目要求分開處理。短答應符合題目指定選項或日期格式。
3. 當 `answer` 為 JSON `null` 且 `gold` 為空，代表僅憑本題證據不足以作答。須分開記錄正確拒答、錯誤拒答、無回覆和格式錯誤。部分題目問到後來會公布的數字，應按該題截止時間判斷。
4. 報告分開列出各主題準確率、證據選取、拒答表現及實際完成量。跨模型比較應固定題庫、證據順序、輸出格式和外部工具權限，並註明任何處理失敗。若曾以題目調參，另留未使用的新題評估泛化能力。

## 來源及時間

`sources.json` 的 51 段內容為有選擇的中文轉述和表格摘記。每一段附有來源及 UTC 時間。公開資料可追溯至 [微軟](https://www.microsoft.com/en-us/Investor/earnings/FY-2025-Q4/press-release-webcast)、[Apple](https://www.apple.com/newsroom/2025/05/apple-reports-second-quarter-results/)、[NVIDIA](https://nvidianews.nvidia.com/news/nvidia-announces-financial-results-for-first-quarter-fiscal-2025)、[港交所](https://www.hkex.com.hk/-/media/HKEX-Market/News/News-Release/2026/260226news/260226news_eng.pdf#page=4)、[金管局](https://www.hkma.gov.hk/media/eng/doc/key-information/press-release/2025/20250219e4a1.pdf#page=5)、[聯儲局](https://www.federalreserve.gov/newsevents/pressreleases/monetary20241218a.htm)及[美國勞工統計局](https://www.bls.gov/news.release/archives/empsit_02072025.htm)等機構。補充題使用 [QLD](https://www.proshares.com/our-etfs/leveraged-and-inverse/QLD)、[QID](https://www.proshares.com/our-etfs/leveraged-and-inverse/qid) 及[美國證交會投資者教育公告](https://www.investor.gov/introduction-investing/general-resources/news-alerts/alerts-bulletins/investor-alerts/sec)。

- `available_at` 表示本題庫允許引用該段材料的起點。聯儲局與勞工統計局的公告以原始發表時刻換算成 UTC。只採用公告日期的其餘靜態文件統一設為該日 UTC 23:59:59。基金產品頁以本次核對後的時間為準。這些時間不保證 Winter 在當時已實際收取資料。
- `as_of` 是模擬的作答截止時間。驗證器要求每段證據的可見時間不晚於該題截止時間。時間點不同的初值及修訂值分開保存。
- 歷史稽核題使用 2026-12-12 已產出的 Winter v0.4 模擬匯總，並為每段保留來源檔名和欄位。驗證期為 2025-08-15 至 2026-09-18，涉及 275 個交易日。該批資料早已用於策略研究，因此這部分只檢查讀表和分析能力。季度回報以日淨回報連乘，顯示數字保留六位小數。成本壓力測試固定成交路徑。原始檔案不隨題庫分發，全部作答所需摘要已內嵌。

| 歷史匯總來源 | 原始檔 SHA-256 |
| --- | --- |
| Winter-歷史回測稽核.json | `8db23918fc2f01f6ea7a1fe8c683e033b101e0fd43304e3b6312a0d1702613ae` |
| Winter-275日回測對帳.csv | `b6851ae3f1d83c5648def7d65cbc5c35c7219f2ae4e1a71118c42765d8b3733f` |

## 凍結及限制

從 Winter 根目錄執行下列命令即可離線驗證結構、題目唯一性、類別數量、證據集合、時間先後、參考答案型別、精度和三份 JSON 的 SHA-256。指紋核對前統一使用 LF 換行。工具只使用 Python 標準函式庫。

```powershell
python research_eval/verify_dataset.py
```

自動檢查無法判斷原始公告的每句轉述是否恰當。題目範圍預先指定，使用短證據、指定選項和可重現的計算題。部分材料或題型被多次使用，題目之間有相關性。這次成績僅適用於給定證據的問答任務，無法單獨評估即時搜尋、原文長篇閱讀、開放式報告、研究速度或投資表現。
