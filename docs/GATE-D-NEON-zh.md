# Gate D 單次 Neon API（預設關閉）

只限 synthetic fixture 的 Gemini skeptic 席。原 [訂閱離線流程](GATE-D-OFFLINE-zh.md) 不會呼叫本模組，GPT 席仍只匯入 recorded。兩席封存後才揭示，固定 **2/10 REVIEW**，不接 M1、交易、回測、排程或 Gate E。API 回應只有本機綁定，無供應商簽章。不得向模型提供帳戶、金鑰或個人資料。正式試跑須等獨立覆核及授權。

## 核價與預算

2026-12-23 凍結 [neon-standard-20261223-v1](../tenseat/neon-v1.json)，canonical SHA256 為 `8ae417f4bef3e502454cb599d71b8f07d480043d96a5988afde6d99aac1c8036`。三項依據如下。

1. [Google 標準價格](https://aistudio.google.com/docs/pricing#gemini-4-neon) 每百萬輸入 USD 3、輸出含推理 USD 15。按全價保守計算，不預扣快取折扣或贈額。
2. [Neon 模型規格](https://docs.cloud.google.com/gemini/platform/models/guides/gemini-4-neon?hl=en) 統一上下文 1,048,576 tokens 含推理及答案。支援 LOW / MEDIUM / HIGH / XHIGH，預設 HIGH。這裡固定 LOW，無 thinkingBudget，maxOutputTokens 固定 512。送出前限制 JSON 為 32,000 bytes，直接預留整個模型上限作輸入，連同輸出另加 512，故不依賴字元估算、不需 countTokens 或其他預先付費呼叫。
3. [GenerateContent REST](https://aistudio.google.com/api-reference/generate-content) 固定 HTTPS POST 至 generativelanguage.googleapis.com/v1beta/models/gemini-4-neon:generateContent，預設 standard，單一候選、無工具、搜尋、續寫、重導、重試或背景工作。讀取最多 65,536 bytes，socket 操作逾時 30 秒，不保證整段執行時間。只接受 STOP 單一文字 JSON，解碼後 canonical 上限 8,000 bytes。總數須等於 prompt + thoughts + candidates，只計一次。缺欄或非預期回應保留預算，超限、模型或費率層異常等 BREACH 阻止新預留。

所有金額以整數微美元記錄。USD 5 = 5,000,000。持有人先前手動兩次合計輸入 78、推理 83、答案 2，稅前估算 1,509 微美元，未核實扣款。**至少預留 10,000**，若先前費用或其他共用支出上界更高須向上調整。固定 run 為 gate-d-owner-20261223。每次最壞稅前 3,153,408，加本機選定的 50% 緩衝後預留 **4,730,112**。緩衝並非 Google 收費規則。

每次送出前須人工核實官方定價、適用專案、帳戶幣別、稅、匯兌、最低扣款、四捨五入、預付自動增值及其他費用。必須能證明每次最終額外美元現金上界不超過上述預留，且無其他未涵蓋用途。無法確定、價格有變、共用帳戶仍在消費或要保證供應商全帳戶封頂時，**停止，不傳確認旗標**。本機無法讀取即時價格或限制其他終端、帳戶、主機或帳單。凍結檔缺失或內容變更會阻擋。價格更新須另行覆核並保留原預算歷史。

## PowerShell 操作

1. 首次才可 setup。確認沒有舊帳本，先核實歷史上界。下例只適用於 10,000 足夠時。帳本固定於目前使用者家目錄 `.tenseat-neon-v1.sqlite`，所有工作目錄及席位 DB 共用。僅用同一使用者、本機磁碟及可信環境。遺失、損毀或還原舊備份必須停用並人工查帳，不可重建以繞過上限。SQLite 不防擁有檔案權限的人竄改或複製。

```powershell
$py = '.venv/Scripts/python.exe'
& $py -m tenseat.neon setup --confirmed-prior-micro 10000
& $py -m tenseat.neon balance
```

2. 建立獨立席位 DB，使用公開且唯一的識別字。檢閱兩份 bundle，只交付各席自己的內容。不要用任何 M1 或研究庫。

```powershell
$id = 'neon-synthetic-01'
$db = 'neon-synthetic-01.db'
$deadline = [DateTime]::UtcNow.AddHours(1).ToString('o')
& $py -m tenseat.neon prepare --db $db --identity $id --nonce ([guid]::NewGuid().ToString()) --deadline $deadline
```

3. 完成所有人工核實後，在持有人同一 PowerShell 視窗執行一次。若已有環境變數可略過輸入。不要把值貼到聊天、參數、檔案、命令歷史或除錯工具。停用 HTTP 追蹤、程序監控記錄和第三方 Python audit hooks，避免攔截標頭。請求只用 x-goog-api-key。下例結束時會移除該視窗的環境變數。

```powershell
try {
  if (-not $env:GEMINI_API_KEY) {
    $secret = Read-Host 'Gemini API key' -AsSecureString
    $env:GEMINI_API_KEY = [System.Net.NetworkCredential]::new('', $secret).Password
    $secret.Dispose()
  }
  & $py -m tenseat.neon send --db $db --identity $id --enable-neon-api --verified-price neon-standard-20261223-v1 --verified-cash-bound
} finally {
  Remove-Item Env:GEMINI_API_KEY -ErrorAction SilentlyContinue
}
& $py -m tenseat.neon balance
```

4. 由 [原流程](GATE-D-OFFLINE-zh.md) 製作 GPT 記錄。確認 send 程序已結束才可 recover 中斷的 INTENT。任何失敗先查 balance 和席位狀態，禁止換 ID 重送同一工作。席位 INTENT 先落盤，再以 BEGIN IMMEDIATE 檢查全局累計和唯一 identity、寫入預留及請求雜湊，提交後才送出。兩庫非同一交易，中斷可造成無扣款的 UNKNOWN 或多留預算。未完成預留結算的請求一律保留全額，沒有自動釋放。

```powershell
& $py -m tenseat.subscription --db $db --identity $id import --seat gpt --response gpt-record.json --now ([DateTime]::UtcNow.ToString('o'))
& $py -m tenseat.subscription --db $db --identity $id report
```

5. balance 的 used 包含歷史預留、已核實現金及全部未結預留。gross 是稅前用量估算，billed_gross、verified_credits、actual_cash 以持有人逐筆核實的最終帳單為準。只有 METERED 且可確切歸因時才填三個整數，依次為最終原價、已核實抵扣、包含所有費用的美元現金。沒有最終帳單就保持空白，不得以估算填入。原價不符、抵扣超額、現金低於淨額或超出原價加緩衝會永久記錄 BREACH。UNKNOWN 不可透過此命令釋放。核實後只計實付，不能再次結算。

```powershell
& $py -m tenseat.neon invoice --identity $id --verified-final-gross-credit-cash $grossMicro $creditMicro $cashMicro
& $py -m tenseat.neon balance
```

## 離線驗證（2026-12-23）

基線 1ebd43b37ed471aec80439226cddc007890ce1b2，既有 tests/conftest.py 阻擋 DNS 和 socket。原 390 項獨立通過（99.64 秒），合跑 419 項通過（131.22 秒），含新增 29 項。凍結 input_inventory 33 項全部吻合。另以臨時目錄、假環境與假 POST 走 CLI main，setup → prepare → send → balance → invoice → balance，used 從 4,740,112 變為 10,410（模擬原價 432、抵扣 32、實付 410）。沒有執行真模型、查詢帳戶、核實供應商帳單或獨立覆核。

```powershell
$env:PYTHONTZPATH='C:/Users/VisMed/miniconda3/pkgs/tzdata-2025b-h04d1e81_0/share/zoneinfo'
.venv/Scripts/python -m pytest -q --ignore=tests/test_neon.py
.venv/Scripts/python -m pytest -q
.venv/Scripts/python -c "import hashlib,json,pathlib;d=json.load(open('testing/sections-v2/summary.json',encoding='utf8'))['input_inventory'];print(len(d),[k for k,v in d.items() if hashlib.sha256((pathlib.Path('.sec-local')/k).read_bytes()).hexdigest()!=v])"
```
