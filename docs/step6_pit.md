# Step 6 歷史成分重播與前瞻紀錄

以下命令在儲存庫根目錄執行，使用本機已備妥的資料。每次重播請指定新的輸出目錄。這些命令不會下載行情、訓練新模型、連線券商或替換既有研究報告。

## 1. 建立可追溯的歷史快照

```powershell
python engine/scripts/step6_rebuild_pit_inputs.py --membership inputs/ndx.csv inputs/sp500.csv --prices inputs/prices.parquet --renames inputs/renames.csv --halts inputs/halts.csv --signals inputs/releases.csv --spot-check US.AAPL --out-dir outputs/pit-01
```

| 檔案 | 必要欄位與規則 |
| --- | --- |
| 歷史成分 CSV，可提供多份 | `code,start,end`。起訖日均計入，空白結束日表示延續到資料末日。多份名單按每日聯集去重。 |
| 交易日價量 CSV 或 Parquet | 快照需要 `date,code,close`。重播要另備 `open,high,low`，市場狀態計算亦需要 `volume` 或 `turnover`。包含 `US.QQQ`、個股和足夠的暖身歷史，代碼與交易日組合須唯一。 |
| 更名 CSV，可省略 | `old_code,new_code,effective_date`。由生效日開始改用新代碼。舊代碼與新代碼的價格歷史由資料提供者核對，系統不會自行換算持倉。 |
| 全日停牌 CSV，可省略 | `code,date`。停牌日不進入選股排名。若前一天的指令在停牌日產生成交，重播會停止，避免把該成交列入績效。 |
| 已公布訊號 CSV，可省略 | `date,first_available_at`。如要篩選個股，須另有 `code`。時間需含 `Z` 或 UTC 時差，可提供較早的 `decision_at`。 |

交易日用 `YYYY-MM-DD`。訊號最遲須在紐約當日 16:00 前或該刻公開。重播會再按交易曆的實際收盤時間篩選，包含提早收市日。快照捨棄未標作 `_pit` 的 FINRA 欄，重播停用已修訂的 FINRA 槓桿資料。資料供應者仍須核實首次公布時間、成分生效日、企業行動和價格調整方式。

輸出包括 `pit_input_manifest.json`、`daily_eligible_universe.csv`、`pit_prices.csv`，另按輸入建立 `pit_halts.csv` 和 `pit_signals.csv`。清單記錄輸入、輸出與建置程式的 SHA-256，也列出缺價、停牌和訊號篩除數。各輸入檔名須互異。

## 2. 重播原有 v0.4 與固定半倉

若原封存缺少個別五分鐘交易日，而你有另一份同一標的、相同計價與調整方式的原生行情，可以先執行下方命令。先核對兩個供應來源的價格基準與交易日曆。這個工具不會用日線代替五分鐘成交，也不會用其他來源補齊同一日內的斷點。

```powershell
python engine/scripts/step6_supplement_intraday.py --source inputs/intraday --extra inputs/bars --additional inputs/raw --target outputs/combined-k5
```

原資料為 `kline/US_SYMBOL.parquet`，使用帶時區的 `bar_end`。第二份為 `US_SYMBOL_5m.parquet`，可選第三份為 `US_SYMBOL.parquet`，兩者使用帶時區的 `ts`。時間均為五分鐘結束時間，並需要 `code,open,high,low,close,volume,turnover`。工具逐日按上述順序取用資料，記錄檔案 SHA-256。只有 `sources.json` 出現後才可使用新目錄。下方兩個命令的 `--intraday-dir` 必須指向同一份資料。

```powershell
python engine/scripts/step6_replay_pit.py --pit-dir outputs/pit-01 --frozen-dir inputs/frozen-v04 --intraday-dir inputs/intraday --risk-free inputs/DGS3MO.csv --out-dir outputs/replay-01
```

- 凍結目錄須包含原始 v0.4 的 `protocol.json`、`summary.json`、`selected_parameters.json`。重播核對協定雜湊、候選、設定、分段日期、交易日數和主方案選參。保留原設定的 10 bps 執行路徑。
- 日內目錄須有 `calendar.parquet`，欄位為 `date,close_minute`，收市分鐘為 780 或 960。另備 `kline/US_AAPL.parquet` 等逐股檔案，包含五分鐘結束時間 `bar_end` 或 `time_key`，及 `open,high,low,close,volume,turnover`。
- 預設使用價量策略。加上 `--require-signal` 才會限定當日已公布訊號的個股，這會改變候選池。訊號只用於准入，數值不會加入評分。
- 系統從價量重建因子，先按歷史成分、停牌與價格篩選，再計算橫截面排名與持倉規則。原生模擬器重播基準、主方案與固定半倉，三者須在共同暖身期結束時有相同交易及帳戶紀錄。各方案調整後的指令在下一交易日模擬執行。
- `pit_replay_report.json` 是成功完成的標誌。其餘檔案包含各方案的持倉、指令、模擬成交與稽核資料。每份 `curve.csv` 包括暖身期，`validation_curve.csv` 則只含比較期。

### 驗證日期、費用及截斷前後的選股

```powershell
python engine/scripts/step6_audit_replay.py --pit-dir outputs/pit-01 --replay-dir outputs/replay-01 --intraday-dir inputs/intraday --out outputs/verified-01.json
```

工具核對快照和重播輸出的雜湊、逐筆與每日費用、交易日、成分資格及利率時點。它會在第一個驗證區間之前截斷行情，重新建立此前的排名，按日期與股票逐欄比對。若有差異則中止。結果會列出缺價的成分股交易日。排名一致仍可能受到資料供應商的事後價格修訂、缺少已退市股票、成分起訖日或停牌資料不完整等影響。評估新策略需要另行保留未曾看過的期間。

## 3. 解讀成本敏感度

重播報告已包括成本比較。也可用下列命令對相同交易日的驗證曲線重新取樣。

```powershell
python engine/scripts/step6_compare_v04_bootstrap.py --v04-csv outputs/replay-01/primary/validation_curve.csv --fixed-half-csv outputs/replay-01/fixed_half/validation_curve.csv --risk-free inputs/DGS3MO.csv --n-boot 2000 --out outputs/comparison-02.json
```

按原始毛報酬及單邊成交總額除以前日淨值重新估算交易成本，避免重扣原有費用。基準假設為佣金 2 bps、滑點 8 bps、按收盤空倉比例估算的年借券費 50 bps。1、2、3 倍情境均沿用相同交易路徑，沒有重新模擬因成本改變而產生的後續選股、倉位與資金限制。

兩個命令都可省略 `--risk-free`，此時報告會標示零利率假設。提供 DGS3MO 日期及年利率百分比時，沿用既有的滯後對齊方法計算夏普比率。區塊長度為 5、10、20 個交易日，同一輪抽樣使用相同日期及其對應利率。差值為主方案減固定半倉，水下期日數差為正代表主方案復原較慢。`p_v04_gt_half` 表示有效抽樣中差值大於零的比例，不能當作統計檢定的 p 值。

本流程沿用已看過歷史資料的選參，適合核查資料偏差與成本敏感度。合成測試只能確認程序行為，無法證明真實策略績效。

## 4. 凍結新策略並記錄前瞻決定

```powershell
python engine/scripts/step6_forward_ledger.py freeze --directory outputs/forward --spec inputs/spec.json
python engine/scripts/step6_forward_ledger.py append --ledger outputs/forward/log.jsonl --decision inputs/decision.json
python engine/scripts/step6_forward_ledger.py verify --ledger outputs/forward/log.jsonl
```

`spec.json` 需有 `version_id`、`git_commit`，以及四個非空的 JSON 物件 `strategy_spec`、`benchmark_spec`、`cost_spec`、`eval_criteria`。調參後另開版本，同一版本禁止覆寫。

`decision.json` 需填 `version_id`、`trading_date`、`input_sha256`、`signal`。另擇一填寫模擬成交物件陣列 `simulated_fills` 或不交易原因 `no_trade_reason`。首次紀錄只接受紐約當日的平日，交易所假期須由使用者核對。更正時填入 `supersedes_record_id` 指向同版本、同日最新一筆的 `record_id`，保留原紀錄。

每次附加會輸出末筆 `record_sha256`。將最新值獨立存放，核對時以 `verify --ledger outputs/forward/log.jsonl --expected-head <最新雜湊>` 檢查。只靠本機雜湊串連無法發現整段尾端被移除或整條紀錄被重新計算，也無法證明本機時鐘與原始資料的真實性。
