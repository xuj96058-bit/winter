# 第 5 步　離線評估知識庫

使用已完成備份且不再寫入的單檔 SQLite 知識庫快照，保留原本的表格與來源識別碼。請勿直接複製仍有未合併 WAL 的資料庫。題目和報告可能包含私人研究內容，建議放在 Git 已忽略的 `.local/` 目錄。

在 Winter 根目錄執行以下指令。

```powershell
python -B scripts/step5_kb_qa_eval.py --db .local/kb/knowledge.db --cases .local/kb/cases.json --out .local/kb/report.json --k 8
```

`cases.json` 是 UTF-8 JSON 陣列。請把下面的 `book-a` 和 `book-b` 換成快照內的實際來源 ID。

```json
[
  {
    "id": "q1",
    "question": "吞噬形態需要甚麼前提？",
    "source_ids": ["book-a", "book-b"],
    "as_of": "2026-12-01T00:00:00+08:00",
    "answerable": true,
    "gold_source_ids": ["book-a"]
  },
  {
    "id": "q2",
    "question": "明天的收市價是多少？",
    "source_ids": ["book-a", "book-b"],
    "answerable": false,
    "gold_source_ids": [],
    "answer": "現有資料不足，無法回答。"
  }
]
```

每題先選定獨立的檢索範圍 `source_ids`，最多八個來源。標註的 `gold_source_ids` 只用於評分，必須在範圍內。有答案的題目需標出至少一個來源。沒有答案的題目可省略標註。選填的 `as_of` 需含時區，會排除當時尚未匯入或其後才更新的內容，無法復原已被覆寫的舊版本。

評估工具以唯讀方式使用工作台的 `build_knowledge_context` 與本機 BM25，預設每題最多取八條記憶，`--k` 可填 1 到 50。工具會比對執行前後的資料庫 SHA-256，不發送模型請求。報告保留問題與來源 ID，不複製原文或答案。

- `retrieval_recall` 先計算每題找回多少比例的標註來源，再對可回答的題目取平均。若標註兩個來源而只找回一個，該題是 0.5。
- `retrieval_hit_rate` 計算可回答題目中，至少找回一個標註來源的比例。命中一本書仍有可能選錯段落。
- `abstention_accuracy` 只針對無法回答且有記錄答案的題目，以中英文關鍵詞辨認拒答。請在 `answer` 填入實際回答。缺失、空白或 `null` 的答案列入 `abstention_unscored`，無可評答案時準確率為 `null`。關鍵詞可能誤判，重要個案仍需人工覆核。
