# A5 指揮官（PrismQuant）· 給 Winter 的說明

這個目錄是 **A5 的完整實作**，獨立可跑，不依賴 Winter 的任何檔案。
放在這裡是為了讓你能直接讀代碼、挑需要的部分，不會跟 Winter 的 `winter_agents/` 打架。

## 它是什麼

A5 負責「匯總 → 交叉驗證 → 調解分歧 → 出晨報 → 留證據」，不選股、不下單、不管風控。
和 Winter 的 A5（調度器）是兩種形態，不衝突：

| | Winter A5 | 這裡的 A5 |
|---|---|---|
| 角色 | 調度員：聽懂你要什麼，派給 A1 研究 / A3 回測 | 分析師：把新聞與政策壓成一份可追問的晨報 |
| 輸出 | 任務結果 | 晨報 + 證據鏈 + 置信度 + 分歧裁決 |
| 特色 | 端到端跑通 | 每句話能追到證據 ID；合規層；分歧由使用者拍板 |

## 怎麼跑（不用改任何東西）

```
a5-commander/start.cmd        # 雙擊，自動建 venv、裝依賴、開瀏覽器
```

需要 Python 3.11+。不需要 `.env`，不需要 key（沒有 key 會走規則引擎，頁面會標明）。
有 key 就填在 `大腦拓撲 → 大模型連線`，或用 `PQ_LLM_API_KEY`。

跑起來之後看左欄的「智能體基建」頁——那頁是回答「多代理系統有沒有底座」那五個問題。

## 你可以怎麼取用（四種，成本從低到高）

### 1. 只調 API（5 分鐘，最輕，推薦先做）

```
POST http://127.0.0.1:8130/api/v1/guard
```

寫入訊息前 POST 一次，拿回清洗後的文本。不用合併代碼、不改你的結構，
失敗就跳過（範例附降級處理）。完整格式與 Python 範例見 `docs/GUARD-API.md`。

### 2. 拿合規層代碼（30 分鐘，不用起服務）

```
a5-commander/app/compliance.py     # 一個檔案，零依賴
```

它做三件事：違規措辭改寫、證據引用校驗、A4 未接入時不給倉位。
接法：在 `Coordinator._message` 寫入前呼叫 `_guard.apply(content, evidence=evidence_pool(artifact))`。
好處是不用多跑一個進程；代價是改詞表要重新部署。

### 3. 對接資料（改環境變數即可）

A5 讀的是這三個介面，你那邊如果有的話，改 `.env` 就能接上，不用改代碼：

```
PQ_A1_API_URL   GET  /api/v1/news/events?limit=N
PQ_A2_API_URL   GET  /api/v1/analyses?limit=N
PQ_A3_API_URL   GET  /api/v1/intents?limit=N        ← 這個還沒有，等你
```

A3 的契約我按 `{intents:[{instrument, direction, size_range, horizon, logic, evidence_ids}]}` 寫好了，
欄位名你定，我改適配器就行。

### 4. 整塊當子服務跑（最重）

A5 是獨立服務（預設 8130），Winter 是 8766。兩個進程可以並存，
A5 的晨報可以用 `GET /api/v1/runs?kind=brief&limit=1` 取，嵌進 Winter 的頁面。

## 幾個你大概會問的

**Q：為什麼不用你的 AgentMessage 而是自己又寫一套？**
用了。`app/bus.py` 裡的 `AgentMessage` 就是移植你的格式（README 有署名），
只是我這邊多了一層 SQLite durable log 和 trace 回放。

**Q：83 還是 85 個測試？**
85。跑 `python -m unittest discover -s tests`，另外 `python -m app.evaluate` 是 41 項離線驗收。

**Q：合規層會不會誤殺正常文本？**
會。之前把「衝（首當其衝）」「唯一（唯一入口）」「第一（第一季度）」也列進禁語，
驗收直接掉了 4 項，已經移掉。現在寧可少抓一個，不亂改一份晨報。

---

有問題直接群裡問，或者開 issue 到 `user139930/prismquant-a5-commander`。
