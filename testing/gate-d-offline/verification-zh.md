# Gate D 離線驗證

後續三項 P2 已修正，最新驗證及再覆核交接見 [修正報告](review-fixes-zh.md)；下方保留原 4877ce6 階段紀錄。

日期：2026-12-21。baseline main：`3bea96265a89e33a4d8158adaa37245d6cd37089`。
分支：`feat/gate-d-subscription-offline`。實作凍結 commit：`d06e9b866c5d6840f48d2147c67301e0ab99fe71`；後續 commit 僅保存本驗證報告與測試紀錄。

## 範圍與現況

已讀 item43 最終 brief，並依本輪新授權限制為零網路、零 API、零真模型、零真 provider CLI／認證探測。item43 的 USD5／credit 政策只適用未來另授權情況。採用安全 synthetic fixture，保留 PARTIAL、歷史 NOT_PASSED、表格未解讀、Item16 缺失與 LLM memory/lookahead 風險。沒有金融結論、交易、排程、Gate E 或 M1 橋接。

實作包含：兩席獨立 request bundle／角色 prompt；UNVERIFIED model/version/capability/retention/參數 manifest；fake stub 與綁定 request hash／nonce 的 recorded 匯入；獨立 SQLite durable intent、commitment、sealed payload 及 reveal round；重啟只處理 PENDING，已啟動未封存轉 UNKNOWN。兩席 sealed 前不 reveal 結果。所有完成／異常狀態均為 `2/10 REVIEW`。相同 family 永不視為兩獨立證據。

記錄費用固定／分攤／增量現金／token／UNKNOWN 來源分欄，未知數值 null，API 現金禁用。FAKE_NOT_BILLED 與 IMPORTED_UNVERIFIED 明確分開；人工匯入不證明官方 subscription runtime、身份、retention 或模型版本。

## 驗證證據

1. 最終新增測試：`python -m pytest tests/test_subscription.py -q`，28 passed。測試在 blocked-sockets 共用 fixture 下執行，另阻擋 subprocess.Popen/run、os.system 及 os.getenv；涵蓋完整／部分完成重啟、零重跑、intent 中斷、晚恢復 UNKNOWN、manifest/API 設定拒收、輸入輸出大小、nonce/identity 衝突、越界／非原文引用、同 family、timeout/quota/refusal、SQLite 隔離、seal/run/reveal 篡改及 CLI prepare/import/report。
2. 全既有回歸第一次：365 passed，7 failed（169.04 秒）；七項皆為 `tests/test_visible_offline.py::test_real_iana_boundaries`，缺少預設 Windows ZoneInfo 資料。未安裝套件；使用 README 既有本機 IANA 路徑重跑，最終 **376 passed in 169.48s**，完整結果記於 `pytest.txt`。最終包含全部原有 348 項及新增 28 項。既有 IANA New_York 檔案 hash 與先前驗收一致。全套包含既有 fake multiprocessing 測試；本輪新 adapter 本身沒有 subprocess／網路／憑證存取。
3. `python testing/gate-d-offline/demo.py`：在額外 socket/subprocess 阻擋下建立兩份 recorded fixture，兩席回應封存、關閉重開並斷言報告一致。可重播輸出與 bundles 保存於 `demo-output.json`；明確 IMPORTED_UNVERIFIED、同來源 family、REVIEW、沒有 M1 reveal。
4. 依 `testing/sections-v2/summary.json` 的 input_inventory 重算 `.sec-local` 原始／cache／歷史清單：33 hashes，0 mismatch。沒有更改 raw/cache 或歷史 NOT_PASSED。M1／研究庫隔離測試逐 byte 確認拒絕既有資料庫時不修改內容。
5. `git diff --check` 通過；沒有依賴安裝、push、PR 或 merge。既有 Python／pytest／SQLite 環境沿用。

全套重現（PowerShell）：

```powershell
$env:PYTHONTZPATH='C:/Users/VisMed/miniconda3/pkgs/tzdata-2025b-h04d1e81_0/share/zoneinfo'
.venv/Scripts/python -m pytest -q
.venv/Scripts/python testing/gate-d-offline/demo.py
```

## 限制與下一閘

未連接任何真實訂閱介面，因此真正 capability／模型版本／retention／價格與 token 計量仍 UNVERIFIED。recorded 原文只保存本機所供內容，不是供應商簽章。封存防意外改動，並不抵抗有完整資料庫修改權限者重算全部 hash；兩席盲評由 request boundary 實作，沒有 OS sandbox。大小以 JSON UTF-8 bytes 計，沒有假稱已驗 tokenizer。

全新獨立 GPT reviewer 尚待協調者指派；本報告不代表獨立驗收通過。reviewer 應重新驗證凍結 commit、全部測試與上述限制；本輪禁止任何真 runtime 探測。
