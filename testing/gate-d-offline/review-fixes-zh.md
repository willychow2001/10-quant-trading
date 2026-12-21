# Gate D 三項 P2 修正與再覆核交接

原獨立報告：`C:/Users/VisMed/AppData/Local/Temp/gate-d-review-4877ce6/review-zh.md`，已完整閱讀。
原 HEAD：`4877ce68ee33351fc1e2999f0546c74d7740a40d`。
修正實作 commit：`86ef780c1a5eafbdc36614c4184a007018e9c17a`。
分支沿用 `feat/gate-d-subscription-offline`；後續 evidence commit 僅保存報告及執行紀錄。

## 失敗前後

先新增十項參數化回歸並在原實作執行，**10 failed**，完整短 traceback 保存於 `review-before.txt`：相同 oversized／late import 產生 SEALED_CONFLICT、cap=1/10 將控制原因轉為 OUTPUT_LIMIT、早於 intent 的 seal／recover 未拒絕、payload 缺少 durable intent 時間。時間邊界測試同時要求原時點可查核，並非單靠最終 REVIEW 掩蓋錯誤。

修正後 adapter 共 **42 passed**（原 28＋新增 14）。最終凍結實作的全 M1／M2／sections／adapter blocked-sockets 回歸為 **390 passed in 188.71s**，零失敗／跳過，完整結果見 `review-after.txt`；git diff --check 通過。開發中一次較早版本的全套執行因補強 bound-intent 內容衝突檢查而中止，未當作完成證據；本結果是在最終實作 commit 86ef780 上重新完整執行。

1. **P2 冪等：** durable intent 現保存 import 原始 output 的 canonical hash；seal 亦保存 input_hash，輸出超限時保留摘要仍以原 hash 比較。晚開始 TIMEOUT 綁定該次原始輸入，不再拿控制訊息與重播原文比較。原內容在本次與重啟後重播均只返回既存封存；改內容拒絕 SEALED_CONFLICT。中斷但未封存的 bound intent 如改內容，拒絕 INTENT_INPUT_CONFLICT；同內容只能恢復 UNKNOWN，不能補跑／改成 VALID。
2. **P2 UNKNOWN 優先序：** adapter 控制狀態獨立於模型輸出資料，以 control=UNKNOWN/TIMEOUT、response=null 保存，不受模型 output cap 影響。cap=1/10 的中斷恢復與晚開始仍保留原控制原因；沒有放寬 cap，外部自稱 UNKNOWN 的輸出仍受原 cap 限制，測試確認超限為 OUTPUT_LIMIT。recover 晚於 deadline 仍 UNKNOWN，不假稱知道先前呼叫是否完成。
3. **P2 因果時間：** BEGIN IMMEDIATE 中將原始 intent_at 與 identity 一起持久化；trigger 禁止改 intent_at/input_hash。新 seal／recover 要求實際 UTC 時點 sealed_at >= intent_at，否則 INTENT_TIME_ORDER 且保持未完成 intent，不造新時間。相等邊界、deadline 相等、超出一微秒、等價 UTC offset 與 offset 掩飾的倒序均有回歸；report 再檢查 sealed intent 綁定與時間次序。冪等重播不改原 intent_at/sealed_at。

## 格式與保留

新獨立研究格式為 `gate-d-v2`。舊 v1 沒有可信 intent 時間，拒絕開啟並保持檔案不變，不做推測時間遷移；請保留舊檔另建新 Gate D DB。M1／M2 隔離、commit/reveal 兩席齊全才揭露、UNKNOWN no-retry 及固定 2/10 REVIEW 均保留。

`review-inventory.json`：33/33 原 input_inventory hash 相符，0 mismatch，歷史 NOT_PASSED 保留；沒有寫 raw/cache/shared M1DB。已重建 `demo-output.json`，反映新 metadata；demo 仍完全 synthetic、IMPORTED_UNVERIFIED，可關閉重開重播。真 subscription runtime／provider version／retention／帳戶權益仍 UNVERIFIED。

## 重現

使用既有依賴與已驗本機 IANA 檔案，不安裝套件。全套使用原 reviewer `sitecustomize.py` 封鎖 Python 主／子程序 sockets（既有 conftest 同時封鎖）；只允許既有測試的本機 fake Python 子程序，不執行 provider CLI。

```powershell
$env:PYTHONDONTWRITEBYTECODE='1'
$env:PYTHONPATH='C:/Users/VisMed/AppData/Local/Temp/gate-d-review-4877ce6'
$env:PYTHONTZPATH='C:/Users/VisMed/miniconda3/pkgs/tzdata-2025b-h04d1e81_0/share/zoneinfo'
.venv/Scripts/python -m pytest -q -p no:cacheprovider
.venv/Scripts/python testing/gate-d-offline/demo.py
```

全程零 API／真模型／providerCLI／auth／網路／依賴安裝，沒有讀憑證、push、PR 或 merge。原覆核附帶的 JSON 重複 key 解析觀察仍是非阻擋的已知限制，本輪限定修復三項 P2，沒有宣稱該 JSON 強化已完成。

下一步由協調者交原獨立 GPT reviewer 再覆核；本報告不自稱獨立 PASS，也不授權真 subscription 探測、Gate E 或交易。
