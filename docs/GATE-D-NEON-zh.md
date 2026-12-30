# Gate D 單次 Neon API（預設關閉）

只限 synthetic fixture 的 Gemini skeptic 席。原 [訂閱離線流程](GATE-D-OFFLINE-zh.md) 不會呼叫本模組，GPT 席仍只匯入 recorded。兩席封存後才揭示，固定 **2/10 REVIEW**，不接 M1、交易、回測、排程或 Gate E。API 回應只有本機綁定，無供應商簽章。不得向模型提供帳戶、金鑰或個人資料。正式試跑須等獨立覆核及授權。

## 核價與預算

2026-12-23 凍結 [neon-standard-20261223-v1](../tenseat/neon-v1.json)，canonical SHA256 為 `8ae417f4bef3e502454cb599d71b8f07d480043d96a5988afde6d99aac1c8036`。三項依據如下。

1. [Google 標準價格](https://aistudio.google.com/docs/pricing#gemini-4-neon) 每百萬輸入 USD 3、輸出含推理 USD 15。按全價保守計算，不預扣快取折扣或贈額。
2. [Neon 模型規格](https://docs.cloud.google.com/gemini/platform/models/guides/gemini-4-neon?hl=en) 統一上下文 1,048,576 tokens 含推理及答案。支援 LOW / MEDIUM / HIGH / XHIGH，預設 HIGH。這裡固定 LOW，無 thinkingBudget，maxOutputTokens 固定 512。送出前限制 JSON 為 32,000 bytes，直接預留整個模型上限作輸入，連同輸出另加 512，故不依賴字元估算、不需 countTokens 或其他預先付費呼叫。
3. [GenerateContent REST](https://aistudio.google.com/api-reference/generate-content) 固定 HTTPS POST 至 generativelanguage.googleapis.com/v1beta/models/gemini-4-neon:generateContent，預設 standard，單一候選、無工具、搜尋、續寫、重導、重試或背景工作。讀取最多 65,536 bytes，socket 操作逾時 30 秒，不保證整段執行時間。只接受 STOP 單一文字 JSON，解碼後 canonical 上限 8,000 bytes。總數須等於 prompt + thoughts + candidates，只計一次。缺欄或非預期回應保留預算，超限、模型或費率層異常等 BREACH 阻止新預留。

所有金額以整數微美元記錄。USD 5 = 5,000,000。持有人先前手動兩次合計輸入 78、推理 83、答案 2，稅前估算 1,509 微美元，未核實扣款。**至少預留 10,000**，若先前費用或其他共用支出上界更高須向上調整。固定 run 為 gate-d-owner-20261223。每次最壞稅前 3,153,408，加本機選定的 50% 緩衝後預留 **4,730,112**。緩衝並非 Google 收費規則。

每次送出前須人工核實官方定價、適用專案、帳戶幣別、稅、匯兌、最低扣款、四捨五入、預付自動增值及其他費用。必須能證明每次最終額外美元現金上界不超過上述預留，且無其他未涵蓋用途。無法確定、價格有變、共用帳戶仍在消費或要保證供應商全帳戶封頂時，**停止，不傳確認旗標**。本機無法讀取即時價格或限制其他終端、帳戶、主機或帳單。凍結檔缺失或內容變更會阻擋。價格更新須另行覆核並保留原預算歷史。

### 預留後還能做甚麼

歷史額為 10,000 時，首筆送出後只餘 259,888 微美元。**一次 Neon 加一份已錄 GPT**（假設 GPT 無新增現金）可以完成兩席流程。取得並核實首筆最終帳單之前，無法再送第二筆 Neon。UNKNOWN 可能永久占用預留。歷史額超過 269,888 時連第一筆也不能送。512 tokens 是否足以產出有用答案仍待驗。

### 啟用及復原界線

1. 固定 Windows 持有人帳本為 `C:/Users/VisMed/.tenseat-neon-v1.sqlite`，獨立歷史錨點為 `C:/Users/VisMed/AppData/Local/tenseat-neon-activation-v1.sqlite`。兩者不依賴 USERPROFILE、工作目錄或席位 DB。
2. 首次啟用與日常 CLI 分離。只限持有人已審計確認從未啟用此 run，並在外部留存 run、歷史費用上界、所有未結風險、日期與核准證據時，由維護人員單獨調用 `tenseat.neon_budget.activate_once(run, prior, audit_sha256)`。最後一項是該外部紀錄的 SHA256 小寫十六進位摘要，用於追查，無法自行驗證核准人的身份。任何一檔已存在均拒絕啟用。本輪沒有建立真實帳本或啟用紀錄。
3. 每次交易先鎖帳本再鎖錨點，核對啟用識別碼、審計摘要、序號及四表內容摘要。更新時先以 FULL 提交獨立歷史快照摘要，再提交帳本，兩步完成才可送出。兩次提交間中斷會使兩檔不一致，後續流程即停。只回退一檔、半完成啟用、舊版無錨帳本或缺檔均不得重建或自動遷移。
4. **缺失、不一致或來源不明即停用**。保存兩檔及外部證據，逐筆對照席位意圖、供應商帳單與歷史預留，未解決項目仍按全額保留。復原須獨立審計原 run 並保存完整累計風險，沒有自動復原或重設預算命令。兩檔全失也不得推定是首次啟用。相同權限者刻意刪除所有證據、同時還原兩份一致的舊備份或改寫程式，無法只靠本機檔案防止。

## PowerShell 操作

1. setup 只檢查已啟用的帳本及歷史金額。下例只適用於原先已核定 10,000 時。任何錯誤立即停止。

```powershell
$py = '.venv/Scripts/python.exe'
& $py -m tenseat.neon setup --confirmed-prior-micro 10000
if ($LASTEXITCODE -ne 0) { throw '停止並審計原帳本' }
& $py -m tenseat.neon balance
if ($LASTEXITCODE -ne 0) { throw '停止並審計原帳本' }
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

## 回應與核帳限制

本機 HTTPS 傳輸只接受單次 HTTP/1.1 200 回應。以標準庫 HTTPResponse 子類在 `_read_status` 限讀原始狀態列，最多 8,192 bytes（含 CRLF）。固定版本和狀態碼間用一個空格，200 後也須一個空格，允許空白原因文字。拒絕帶正號或前置零的狀態碼、畸形版本、單 LF、控制字元、過長狀態列及中間回應。未通過原始驗證的已解析物件一律拒絕。未來更換 Python 版本須重測這個標準庫內部方法。

只處理一個 STOP 候選，一個最終文字 part。content 只接受 parts 和可省略的 model 角色。part 只接受字串 text、可省略的布林 thought=false 及可省略的字串 thoughtSignature。簽章僅視為不透明中繼資料，不儲存或回送。推理片段、函式呼叫或回應、程式碼或執行結果、內嵌或檔案資料及其他未知 part 欄位，即使伴隨合法 text 也一律拒絕。這些異常均封存 UNKNOWN，保留全額，不得核帳，不會執行內容或自動重送。

只收單一有效 Content-Length 且實收相符的內容，或有完整結尾的標準 chunked 傳輸。拒絕長度衝突、截斷、未指明邊界、壓縮、分塊擴充及尾欄位。可選用量須為非負整數，排除布林及浮點，快取不得超過輸入，工具用量必須為零。若提供明細，僅接受與對應總量相符的純文字明細。未知用量來源或矛盾資料保留全額，不可核帳。

## 原版 f6a049d 離線驗證（2026-12-23）

基線 1ebd43b37ed471aec80439226cddc007890ce1b2，既有 tests/conftest.py 阻擋 DNS 和 socket。原 390 項獨立通過（99.64 秒），合跑 419 項通過（131.22 秒），含新增 29 項。凍結 input_inventory 33 項全部吻合。另以臨時目錄、假環境與假 POST 走 CLI main，setup → prepare → send → balance → invoice → balance，used 從 4,740,112 變為 10,410（模擬原價 432、抵扣 32、實付 410）。沒有執行真模型、查詢帳戶、核實供應商帳單或獨立覆核。

```powershell
$env:PYTHONTZPATH='C:/Users/VisMed/miniconda3/pkgs/tzdata-2025b-h04d1e81_0/share/zoneinfo'
.venv/Scripts/python -m pytest -q --ignore=tests/test_neon.py --ignore=tests/test_neon_review.py
.venv/Scripts/python -m pytest -q
.venv/Scripts/python -c "import hashlib,json,pathlib;d=json.load(open('testing/sections-v2/summary.json',encoding='utf8'))['input_inventory'];print(len(d),[k for k,v in d.items() if hashlib.sha256((pathlib.Path('.sec-local')/k).read_bytes()).hexdigest()!=v])"
```

## 獨立覆核後修正（2026-12-23）

以 f6a049d9899ca4bd947937516b979f25b5f69eb9 及覆核者的 probe.py、sitecustomize.py 暫存副本先重現。修正後的副本只調整臨時錨點、首次啟用和預期拒絕的例外處理。下表的數字均為離線假請求及微美元風險，沒有實扣。

| 情境 | 修正前 | 修正後 |
| --- | --- | --- |
| 逾時後移走帳本，再 setup 並換 ID | 兩次 POST，風險 9,470,224 | setup、再啟用及新派送均拒絕，僅原一次 POST，風險 4,740,112 |
| HTTP 200 完整 JSON 但宣告多 100 bytes | METERED，核帳 VERIFIED | UNKNOWN，核帳拒絕，保留 4,740,112 |
| 輸入 500、快取 501、工具 false | METERED，核帳 VERIFIED | UNKNOWN，核帳拒絕，保留 4,740,112 |
| 同名輸入單價 999 後接 3 | 通過 | 拒絕重複鍵 |

六程序同時預留仍然一勝五拒。合法回應仍先封存，匯入 GPT 後 VALID、2/10 REVIEW、M1 0。模擬核帳 2,625 後合計 12,625。凍結價格檔及 4,730,112 預留公式均未變更。

按上節 PYTHONTZPATH 設定執行 `.venv/Scripts/python -m pytest -q tests/test_neon.py tests/test_neon_review.py` 得 67 passed（3.25 秒）。新增 38 項含原探針情境、真 HTTPResponse 記憶體串流、三程序啟用、兩次提交之間模擬中斷、單檔回退及缺失。全套 `.venv/Scripts/python -m pytest -q` 在 tests/conftest.py 封鎖 socket 下得 457 passed（76.89 秒），包含原有 419 項。重算 33 個歷史 SHA256，全數一致。未測實際斷電、供應商傳輸、真實帳單或同權限全面還原。

## 第二輪 P2 修正驗證（2026-12-23）

在乾淨基線 8dc2ba3579ef5792e356e81453aa69d76c1892d7 以覆核者 probe.py 和 sitecustomize.py 暫存副本重現。所有金額均為假請求的微美元測試值，包含歷史預留 10,000。

| 探針 | 修正前揭示及核帳 | 修正後揭示及核帳 |
| --- | --- | --- |
| HTTP/1.1 +200 OK 或 HTTP/1.nonsense 200 OK | VALID，VERIFIED，12,625 | UNKNOWN，拒絕，4,740,112 |
| text 混入 functionResponse 或 codeExecutionResult | VALID，VERIFIED，12,625 | UNKNOWN，拒絕，4,740,112 |
| 正常含引用文字，另以訂閱 Adapter 匯入 GPT | VALID，VERIFIED，12,625 | VALID，VERIFIED，12,625 |

原探針的假連線直接建立標準 HTTPResponse，跳過實際 HTTPSConnection 的 response_class。原樣重跑時即使合法回應也因缺少原始驗證被拒。上表修正後結果來自只將探針副本的 `r=http.client.HTTPResponse(...)` 改為 `r=self.response_class(...)`，其餘位元流及帳本檢查不變。合法回應在另一席封存前不揭示，之後維持 2/10 REVIEW、M1 0。六程序競爭啟用和預留各一勝五拒，提交中斷與單檔回退仍封鎖。帳本、定價和每次 USD 4.730112 預留不變。

新增 26 項測試沿用真實 HTTPSConnection 的 request/getresponse 路徑，僅以記憶體 socket 及假 TLS context 隔離傳輸。按上節 PYTHONTZPATH 執行 `.venv/Scripts/python -m pytest -q tests/test_neon_review.py tests/test_neon.py` 得 93 passed（3.86 秒）。封鎖 socket 全套 `.venv/Scripts/python -m pytest -q` 得 483 passed（74.61 秒），含原 457 項。歷史 SHA256 33/33 一致。未測供應商實際傳輸、模型或帳單。

## 金鑰句點相容修正（2026-12-23）

在基線 d15df81707956d6f3b5facd43e9502728eb478d6 查核 `tenseat/neon.py` 與外部啟動腳本 v2，發現兩處金鑰白名單皆為 `[A-Za-z0-9_-]{20,256}`，會拒絕包含句點（`.`）的金鑰。公開 Google Cloud [API 金鑰與授權金鑰文件](https://cloud.google.com/docs/authentication/api-keys) 指出現代服務帳戶綁定授權金鑰（authorization keys）支援 Gemini API；公開資訊顯示 Google AI Studio 新授權金鑰（如 `AQ.` 前綴）含句點並透過 `x-goog-api-key` 標頭傳送。核心驗證不假定金鑰前綴或提供格式保證，僅放寬為標頭安全、不透明、有界的 ASCII 白名單 `[A-Za-z0-9._-]{20,256}`，持續拒絕換行、CRLF、空白、控制字元、引號、注入符號、非 ASCII、超長與過短值，且不執行內容。

本次於新分支 `feat/gate-d-neon-key-period` 僅修改 `tenseat/neon.py` 第 219 行一字元（`_-` → `._-`），未更動價格檔、預留公式 4,730,112、帳本/錨點、HTTP 狀態列或 part 驗證。新增 29 項假金鑰回歸測試（含 `AQ.` 假句點金鑰、無前綴不透明句點金鑰、邊界長度 20/256、傳統格式經真實 `HTTPSConnection` 假 socket 傳輸並核對 `x-goog-api-key` 標頭、回應回顯假句點金鑰拒絕、22 種畸形/控制/空白/注入/非 ASCII/越界值零 POST 且無預留）。未讀取或修改真實 `.env`，未呼叫真實 API。

按上節 PYTHONTZPATH 執行 `.venv/Scripts/python -m pytest -q tests/test_neon.py tests/test_neon_review.py` 得 122 passed（5.61 秒）。封鎖 socket 全套 `.venv/Scripts/python -m pytest -q` 得 512 passed（82.32 秒），含原 483 項。歷史 SHA256 33/33 一致。待獨立 GPT 覆核及外部 v3 腳本審計通過後，方得由持有人決定後續單次試跑。

## 安全持久診斷紀錄（Item 50，2026-12-28）

針對 Item 47（e581）單次 `UNKNOWN` 無法由本地證據區分失敗階段與是否送達的缺口，於新分支 `feat/gate-d-neon-diagnostics`（基線 `aba79089af22feaa91926b060e3f805bf8174eee`）實作有界、無秘密、原子化、不破壞原架構的持久診斷紀錄。**原 e581 仍維持結案 `UNKNOWN`，`4,730,112` 微美元預留全額鎖定（`used=4,740,112` 含 `prior=10,000`、`remaining=259,888`），無追溯診斷資料、無重設或釋放。**

### 儲存與安全界線

- **獨立旁檔（不改三庫結構）**：對檔案型 `seat.db` 寫入同目錄 `<seat_db>.neon-diag-<identity_hash16>.json`（`:memory:` 僅存 `store.last_diag`，除非顯式傳入 `diag_path`）；完全不動 `seat.db`、`ledger`、`anchor` 的資料表、trigger、價格檔或預算語意。
- **有界與白名單（`neon-diag-v1`，上限 `1,024` bytes）**：僅允許列舉與驗證過型別的欄位：`stage`、`error`、`transport`（`NOT_SENT` / `UNKNOWN_0_OR_1` / `RESPONSE_RECEIVED`）、原始狀態列解析之 `http_version`（`HTTP/1.0` / `HTTP/1.1`）與 `http_status`（`100..599` 整數）、`finish_reason`（固定白名單或 `UNRECOGNIZED`，含非字串 `finishReason`）、驗證後非負整數 `usage`（上限 `10^12`，超過時設 `usage_overflow=true`，排除布林/浮點/負值）、布林旗標（`model_match`、`service_tier_ok`、`content_encoding_present`、`has_thought_part`、`usage_overflow`）、整數計數（`extra_usage_field_count`、`unknown_part_field_count`、`candidate_count`、`part_count`、`response_bytes`）與內部字面代碼（`missing_field`、`framing_code`）。`attempt_utc` / `recorded_utc` 須符合 ASCII ISO-8601（長度 `<= 40`），否則設為 `null`；省略值為 `null` 的可選欄位與 `content_encoding_present=false` 以保留充足空間避免正常完整回應觸發截斷。若仍超限則退回最小截斷核心紀錄（`truncated: true`）且永遠保留 `identity_hash`。
- **錯誤分類精細化**：
  - 遠端未送回任何位元組即關閉連線（0-byte EOF）獨立記為 `EOF_BEFORE_STATUS`（`transport="UNKNOWN_0_OR_1"`、`http_status=null`），與畸形狀態列 `HTTP_STATUS_INVALID` 區分；無尾隨空白之狀態列（如 `HTTP/1.1 429\r\n`）依嚴格正則政策記為 `HTTP_STATUS_INVALID`（`http_status=null`、`transport="RESPONSE_RECEIVED"`）。
  - `BREACH` 依實際原因區分 `MODEL_OR_TIER_BREACH`、`USAGE_LIMIT_BREACH`（上下文/輸出/合計上限）與 `USAGE_BREACH`（加總不符、工具用量非零或零輸入/零答案）；`usageMetadata: null` 記為 `USAGE_MISSING`、非物件記為 `USAGE_INVALID`。
- **絕不記錄秘密或供應商自由文字**：不記錄例外訊息（僅依例外型別與內部代碼分類）、HTTP 原因片語、標頭值、prompt、原始回應、金鑰或環境變數。`identity` 僅存 SHA256。
- **排他鎖、防覆寫、連結防護與不遮蔽權威狀態**：
  1. `budget.reserve` 提交後立即寫入 `phase="IN_PROGRESS"`、`transport="UNKNOWN_0_OR_1"`；若在送出期間崩潰（如 `KeyboardInterrupt`），`recover()` 後仍保留該不確定紀錄與全額預留。
  2. `CONNECT`（含 TLS）失敗誠實標記 `NOT_SENT`；`REQUEST` 起及未讀到狀態列的 `STATUS` 逾時/EOF 一律標記 `UNKNOWN_0_OR_1`；讀到非空原始回應列後標記 `RESPONSE_RECEIVED`。
  3. 寫入以同目錄專屬 `.lock` 檔搭配作業系統核心排他鎖（Windows `msvcrt.locking(..., LK_NBLCK, 1)`／POSIX `fcntl.flock(..., LOCK_EX|LOCK_NB)`）並**全程保持 `fd` 開啟直到釋放**進行跨執行緒與跨程序互斥序列化；**不使用依賴檔案年齡（mtime）之 `unlink` 搶鎖**，崩潰復原仰賴 OS 核心自動釋放鎖與句柄，鎖取得失敗、`fstat` 失敗、硬連結、符號連結或 inode 不一致一律 fail-closed（`O_EXCL` 新建失敗時安全清除孤兒 `.lock`）。並以 `O_CREAT|O_EXCL` 暫存檔、`flush` + `os.fsync` + `os.replace` 原子更新；鎖內重驗既有檔案僅在「不存在」或「同 `identity_hash` 且合法 `IN_PROGRESS`」時允許覆蓋。任何暫時性讀取失敗（如 `PermissionError`）、損毀/非 schema 檔案、不同 `identity_hash`、或已存在的 `FINAL` 一律拒絕寫入。
  4. **Windows ACL 限制**：Windows NTFS 上 `os.open(..., 0o600)` 不會建立 POSIX 僅限擁有者 ACL，實際權限沿用父目錄 ACL；持有人須自行保護 `seat.db` 所在目錄之 Windows ACL。
  5. **連結與身份綁定防護**：`read_diag`、`_write_diag` 與 CLI `diag` 一律拒絕符號連結（symlink）、Windows NTFS Directory Junction / reparse point（含父目錄）與硬連結（`st_nlink != 1`），並檢查 `lstat`/`fstat` 裝置與 inode 一致；CLI `diag` 改用詞法 `os.path.abspath`（與 SQLite `PRAGMA database_list` 一致，不以 `.resolve()` 隱性穿透連結）。`read_diag` 驗證嚴格白名單、拒絕未知鍵與非 printable ASCII 字元（含 C1 控制與雙向覆寫字元），且 CLI `diag` 強制核對 `identity_hash == sha256(identity)`。
  6. 診斷輔助函式（`diag_path`、`now`、`time.monotonic`、`persist_in_progress`、`finalize`、`_write_diag`）全部獨立捕捉隔離，且依已提交之 `recorded_state` 維護一致性，**絕不遮蔽權威 `UNKNOWN` / `BREACH` / `SEALED_AWAITING_INVOICE`、不遺留未封存 `INTENT`、不釋放預留、不重試、不捏造帳務**。
- **唯讀查詢 CLI**：`.venv/Scripts/python -m tenseat.neon diag --db <seat.db> --identity <id>`（不建立空庫、不修改任何檔案；無檔、連結、身份不符或格式異常均回傳 `null`）。
- **相容性**：保留 `_post(data, key)` 兩參數簽章（改以 `contextvars.ContextVar` 傳遞診斷內容）並於模組匯入時保存 `_SSL_ERROR = ssl.SSLError`；所有原有嚴格回應拒收邏輯不變（不將畸形或不完整輸出轉為 `VALID`）。

### 離線驗證結果

- 定向測試（`tests/test_neon.py tests/test_neon_review.py tests/test_neon_diagnostics.py`）：`156 passed in 24.38s`（新增 34 項診斷測試，涵蓋網路/TLS/逾時/EOF、兩參數 monkeypatch `_post`、`deadline` 過期、HTTP 400/401/403/429/500/503 與畸形/HTTP/1.0 狀態列、`Content-Encoding` 偽標頭、外層與內層 JSON 解析、`MAX_TOKENS` 與含控制字元/金絲雀 `finishReason`、缺 `thoughtsTokenCount`、額外金絲雀 usage 欄與布林排除、`modelVersion`/`serviceTier` `BREACH`、雙 part/混合 part/回顯假金鑰、崩潰恢復、診斷目錄與 `os.replace` 失敗不遮蔽、`FINAL` 一次寫入、CLI `diag` 與超限截斷）。
- 全套封鎖 socket 執行：首輪 `537 passed`，其餘 2 failed + 7 errors 均為高負載下無關模組 `tenseat/research/parser.py` 子程序 5 秒 `subprocess.TimeoutExpired`；單獨重跑 `tests/test_research.py` 得 `79 passed in 81.80s`（合計 546/546 通過）。
- 歷史 `input_inventory` 雜湊：`33/33` 一致。
- 未讀取或修改真實 `.env`、真實金鑰或正式帳本/錨點/輸出；零網路/API/模型呼叫。待協調者指派獨立 Neon 覆核。

### 獨立 Neon 覆核後修正驗證（基線 `4f7e65e`，2026-12-28）

針對獨立 Neon 覆核報告（3 項 P1、3 項 P2、1 項 P3）完成離線最小修補與回歸驗證（未動 `tenseat/neon_budget.py`、`tenseat/subscription.py`、`tenseat/neon-v1.json` 或外部腳本；原 Item 47 e581 維持結案 `UNKNOWN`、`4,730,112` 微美元鎖定、`used=4,740,112`）：

- **P1-1（`FINAL` 併發覆寫與暫時性讀取失敗/損毀覆蓋）**：改用同目錄 `.lock`（`O_CREAT|O_EXCL`，含過期偵測與 `(st_dev, st_ino)` 核對釋放）序列化寫入，鎖內僅允許在「不存在」或「同 `identity_hash` 且合法 `IN_PROGRESS`」時覆蓋；任何 `PermissionError`、損毀/非 schema、不同 `identity_hash` 或已存在 `FINAL` 一律拒寫。
- **P1-2（診斷輔助函式遮蔽與遺留 `INTENT`）**：將 `diag_path`、`now`、`time.monotonic`、`_new_diag`、`persist_in_progress`、`finalize` 全部隔離捕捉並追蹤已提交之 `recorded_state`，確保診斷失敗永不遮蔽 `SEALED_AWAITING_INVOICE` / `BREACH` / `UNKNOWN`、永不遺留未封存 `INTENT`、且旁檔狀態不與權威帳本矛盾。
- **P1-3（`read_diag` / CLI `diag` 身份綁定、嚴格驗證與連結防護）**：`read_diag(path, expected_identity=None)` 拒未知鍵、非 printable ASCII（含 C1 控制與雙向覆寫字元）、型別錯誤與錯位 `identity_hash`；CLI `diag` 改採詞法 `os.path.abspath`（與 `PRAGMA database_list` 一致）並必傳 `expected_identity`；讀寫全面拒 symlink、NTFS junction / link reparse point（含父目錄）與硬連結（`st_nlink != 1`），並核對 `lstat`/`fstat` 一致。
- **P2-1 / P2-2（時間戳驗證與 1,024-byte 餘裕）**：`_opt_utc` 嚴格驗證 ASCII ISO-8601（`<= 40` 字元），無效字串一律置 `null`；省略值為 `null` 的可選欄位與 `content_encoding_present=false`，使含完整可選 usage 的正常回應穩定低於 `1,024` bytes 且不截斷；`truncated: true` 保底永遠保留 `identity_hash`。
- **P2-3（錯誤分類精細化與超界 usage 保留）**：區分 `MODEL_OR_TIER_BREACH`、`USAGE_LIMIT_BREACH`、`USAGE_BREACH`；usage 整數上限提高至 `10^12` 並設 `usage_overflow=true`；`usageMetadata: null` 記 `USAGE_MISSING`、非物件記 `USAGE_INVALID`；非字串 `finishReason` 記 `UNRECOGNIZED` / `FINISH_REASON`。
- **P3-1（空 EOF 與 Windows ACL 誠實度）**：0-byte EOF 獨立記 `EOF_BEFORE_STATUS`；已於本節明列 Windows NTFS `0o600` 不強制 POSIX 僅限擁有者 ACL 與 `HTTP/1.1 429\r\n` 嚴格拒收策略。

**離線驗證（封鎖 socket、`PYTHONDONTWRITEBYTECODE=1`、外部快取/暫存）**：
- `tests/test_neon_diagnostics.py`：**60 passed in 12.66s**（含多執行緒、4 程序跨程序競爭、`PermissionError` / 損毀 / 錯 identity、5 類 `finalize`/`diag_path` 隔離、hardlink / junction / mock symlink、`usage_overflow`、`EOF_BEFORE_STATUS` 等新增回歸測試）。
- 獨立對抗探針重跑（`adversarial_probes.py` + `adversarial_probes_2.py`）：14/14 金絲雀零外洩且全部鎖定 `4,740,112`（封包大小由 `855–954` bytes 降至 `565–869` bytes），`tenseat.subscription` 未匯入 `tenseat.neon`。
- 歷史 `input_inventory` SHA-256：**33/33 一致**。
- 單次全套回歸：`571 passed, 1 failed in 214.68s`（唯一失敗為無關模組 `tenseat/research/download.py:171` 於 Windows NTFS 之暫時性 `PermissionError: [WinError 5]`）；單獨重跑 `tests/test_download.py` 得 **24 passed in 7.17s**；未修改任何 timeout。待原獨立 Neon 覆核。

### 過期鎖 TOCTOU 與 P3-A/B/C 強化修正（基線 `11f24c9`，2026-12-28）

針對獨立 Neon 再驗報告所列之 P3-A（`R1c` 過期 `.lock` 併發復原 TOCTOU 可致 `FINAL 503` 被覆寫為 `429`）、P3-B（`R1d` `fstat` 失敗遺留孤兒 `.lock`）與 P3-C（`R3` 雙層 `..` 穿越連結檢查）完成最小修補（未動 `tenseat/neon_budget.py`、`tenseat/subscription.py`、`tenseat/neon-v1.json` 或外部腳本；Item 47 e581 維持結案 `UNKNOWN`、`4,730,112` 微美元鎖定、`used=4,740,112`）：

- **P3-A（移除年齡搶鎖，改採 OS 核心排他鎖並全程持有 `fd`）**：刪除 `_LOCK_STALE_SEC` 與依 `mtime` 之 `unlink` 搶鎖邏輯。改以 Windows `msvcrt.locking(..., LK_NBLCK, 1)`／POSIX `fcntl.flock(..., LOCK_EX|LOCK_NB)` 搭配全程開啟的鎖 `fd`，鎖定後重驗 `lstat` 與 `fstat` `(st_dev, st_ino)` 一致（POSIX 先 `unlink` 再解鎖關檔；Windows 先解鎖關檔再核對 inode `unlink`，開啟期間核心阻擋他方刪除）。行程硬崩潰由 OS 核心自動釋放鎖與句柄；若鎖介面不可用、回傳異常、遇連結/硬連結或 inode 不符一律 fail-closed（寧可留鎖也不冒險覆寫 `FINAL`）。另於 `_write_diag` `finally` 隔離 `_release_diag_lock` 非預期例外。
- **P3-B（`O_EXCL` 建鎖後 `fstat`/鎖失敗清除孤兒 `.lock`）**：`_cleanup_failed_create` 於確認 `lstat` 為同 inode 一般單連結檔後安全移除本次新建之鎖檔（絕不刪除既有的他方鎖檔）。
- **P3-C（POSIX 雙層 `..` 連結前綴檢查）**：`_has_link_component` 移除遇首個 `..` 即 `break` 之行為，改逐段檢查所有累積詞法前綴，同時攔截單層與雙層 `..` 穿越 junction / symlink。

**離線驗證（封鎖 socket、`PYTHONDONTWRITEBYTECODE=1`、外部快取/暫存）**：
- 歷史 `input_inventory` SHA-256：**33/33 一致**。
- 單次乾淨全套回歸：**578 passed in 83.36s**（0 failed, 0 errors；含新增硬崩潰復原、多執行緒與 4 程序併發過期鎖復原、鎖不可用/異常 fail-closed、`fstat` 失敗無孤兒鎖、硬連結過期鎖保護與雙層 `..` junction 測試，共 188 項 Neon 測試；未修改任何 timeout）。
- 重跑 Neon 再驗對抗腳本副本（`R1`–`R6`）：`r1a_6proc_race` `final_wins=1` 零殘留；`r1c_stale_lock_toctou` `both_succeeded_overwrote_final=false` 零覆寫；`r1d_fstat_fail_orphan_lock` `orphaned_lock_left_behind=false`；`r1e` `read_ok=79, read_none=0`；`R2` `17/17` 拒收；`R3` `single_dot_rejected=true, double_dot_rejected=true` 且硬連結/ADS/裝置路徑全擋；`R4`–`R6` 全數通過。待原獨立 Neon 覆核。

### `CONTENDED` 建鎖者重試與 POSIX 無鎖禁刪修正（基線 `f0426d9`，2026-12-28）

針對獨立 Neon 再覆核發現之 P2（`K1`/`K2`）最小修補：
- `_acquire_diag_lock` 於 `_try_lock_fd(fd)` 回傳 `"CONTENDED"` 時，無論 `created` 為 `True` 或 `False`，皆禁止呼叫 `_cleanup_failed_create`；一律關閉 `fd` 並於 `deadline` 內重試，避免 Windows 建鎖者丟失 `FINAL` 與 POSIX 刪除活躍持有者鎖檔。
- `_cleanup_failed_create` 於 POSIX（`_msvcrt is None`）且 `locked=False` 時絕不無鎖呼叫 `unlink`（僅關閉 `fd`；真正孤兒鎖檔由下一位寫入者取得 `flock` 後於持鎖期間安全回收）。
- 非阻擋觀察（P3-1）：Windows 極端多執行緒高頻讀取風暴下，`os.replace` 可能因 NTFS 共享衝突回傳 `PermissionError` 而安全 fail-closed（`store.last_diag` 保留完整、不遮蔽權威狀態、零殘留）。未擴充重試範圍。

## 小額信封閘門與獨立第二次試跑腳本（Item 52，**BLOCKED 離線原型**，待獨立 Neon 再覆核）

> **強制阻塞與禁止執行聲明**：經獨立 Neon 覆核（`CHANGES REQUESTED`）確認離線環境無法提供供應商級輸入／輸出 token 上界證明，本模組之 `small-v1` 已改為**硬性 `FAIL CLOSED` 阻塞離線原型（BLOCKED offline prototype）**。**所有 `small-v1` 進入點（`reserve()`、`small_preflight_existing()`、`dispatch()`、CLI `send`、`scripts/Neon-Small-Once-v1.ps1`）一律在預留與派送前拒絕（`SMALL_TOKEN_BOUND_UNPROVEN` / `BLOCKED_TOKEN_BOUND_UNPROVEN`），零預留、零 POST。** **`64,512` 微美元僅為假設性離線估算，並非保證之現金上界，亦不構成實盤核准。** 無任何操作員確認碼、字串標籤、緩衝倍率、自簽 JSON 或事後 `BREACH` 可豁免此閘門。原 Item 47（e581）`UNKNOWN` 維持全額鎖定 `4,730,112` 微美元（含 `prior=10,000`，`used=4,740,112`，`remaining=259,888`，`actual_cash=null`）。其他裝置一律 **OFFLINE ONLY**。

### 假設性估算推導（非供應商證明、不可派送）

| 項目 | 數值 | 說明 |
| --- | ---: | --- |
| 凍結單價（標準層，含推理） | `3` / `15` 微美元/token | 引用未更動之 `neon-v1.json`（canonical SHA256 `8ae417f4...`） |
| 凍結規格檔 | `neon-small-v1.json` | canonical SHA256 `384b68cdebc326b897f4e215fb427f9b841260e7c80ec569fc69d37ccdaa4474` |
| `SMALL_MAX_WIRE_BYTES` | `2,048` bytes | 僅允許固定 synthetic 純 7-bit printable ASCII JSON（實測 `neon-synthetic-small-01` 約 `1,990` bytes；最長 48 字元 ID 約 `2,015` bytes） |
| 假設性輸入上界 | `8,192` tokens | `2,048 × 1 + 6,144`（**無官方 tokenizer / `countTokens` 證明，故硬性阻塞**） |
| 假設性輸出上界（推理＋答案） | `512` tokens | `maxOutputTokens=512`、`thinkingLevel="LOW"`（**離線無硬計費保證，故硬性阻塞**） |
| 假設性稅前總額（無浮點） | `32,256` 微美元 | `8,192 × 3 + 512 × 15` |
| 假設性本機緩衝 | `2/1`（`+100%`） | 本機假設，**非 Google 收費規則** |
| **假設性 `SMALL_HOLD` 估算** | **`64,512` 微美元** | USD `0.064512`（**僅作離線原型估算，非保證現金上限**） |

### 獨立 Neon 覆核後修補摘要（P0 / P1 / P2 / P3）

- **P0（未證明 token 上界硬性 fail-closed）**：新增無條件拒絕之 `require_small_token_bound_proof(spec)`（無旁路狀態列舉、無自簽 JSON 路線、無測試開關），於 `reserve()`、`small_preflight_existing()`、`_dispatch()`、`Neon-Small-Once-v1.ps1`（`check` 與 `send`）全數強制拒絕。未來解鎖必須另案執行經核准之外部證據工作流（含免費性確認與固定 payload 之供應商 token 證明）並重新修改程式碼與覆核。
- **P1（`BLOCKED_OR_UNKNOWN` 誤報 `post: 0`）**：`scripts/Neon-Small-Once-v1.ps1` 改以證據優先 `_classify_post()`；只要 `transport == 'RESPONSE_RECEIVED'` 一律回報 `1`，凡 `BLOCKED_OR_UNKNOWN`、`used_after != used_before` 或 `transport == 'UNKNOWN_0_OR_1'` 一律 conservative 回報 `'UNKNOWN_0_OR_1'`。
- **P1（MSIX 虛擬化命名空間與 NTFS junction／硬連結防護）**：新增 `inspect_runtime_namespace()` / `require_expected_msix_namespace()`（以純合成路徑核對 `EXPECTED_MSIX_PFN = PythonSoftwareFoundation.Python.3.13_qbz5n2kfra8p0`，不讀取或遷移正式 DB）；`neon_budget._locked()` 與操作腳本全面阻擋 symlink、NTFS directory junction（含父目錄與 `out.parent`）與硬連結（`st_nlink != 1`）。
- **P2（封鎖 `SSL_CERT_FILE`/`SSL_CERT_DIR` 與不安全信任／代理覆寫）**：PowerShell `Assert-TrialContext` 與內嵌 Python（於讀取金鑰前）同步阻擋 `PYTHONPATH`、`PYTHONHOME`、`PYTHONSTARTUP`、`PYTHONINSPECT`、`SSLKEYLOGFILE`、`SSL_CERT_FILE`、`SSL_CERT_DIR`、`REQUESTS_CA_BUNDLE`、`CURL_CA_BUNDLE`、`NODE_EXTRA_CA_CERTS`、`HTTPS_PROXY`、`HTTP_PROXY`、`ALL_PROXY`、`NO_PROXY`（大小寫），PowerShell 另於啟動前阻擋外部注入之 `PYTHONUSERBASE`（註：MSIX Python 3.13 啟動器會自行於內部程序注入 `PYTHONUSERBASE`，且 `-I -S` 已忽略之），全程不讀取或記錄任何值。
- **P2（`reconcile()` 用量欄位一致性）**：`reconcile()` 改用共用 `_valid_usage_for_spec()` 驗證 `prompt, thoughts, answer, gross`，違規列（如 `prompt=8193, gross=24609`）強制記錄永久 `BREACH` 而非矛盾之 `VERIFIED`。
- **P3（腳本硬化）**：記錄非秘密 `key_source`（`ENV` / `DOTENV`）、核對 `pre["attempts_count"] == 1`、保留無秘密 `STOP <stage> NO RETRY` 階段碼。

> 註：未經獨立 Neon 再覆核 PASS 與外部 token 上界證據工作流完成前，嚴禁執行任何實盤呼叫。

## 獨立單次 `:countTokens` 量測契約（Item 52 e681，離線實作，預設停用）

> **零呼叫與隔離聲明**：新增獨立模組 [neon_count_tokens.py](../tenseat/neon_count_tokens.py)，**預設停用（`mode="disabled"`）**、完全不匯入或不修改 `LEDGER`/`ANCHOR`/`seat.db`，**不**啟用 `generateContent`、**不**解鎖 `small-v1`（維持硬阻塞）、**不**釋放原 e581 `4,730,112` + `10,000`（`used=4,740,112`，`remaining=259,888`）。量測所得 token 數**非**供應商保證計費輸入上界，AI Studio 免費條文僅載於舊名 `GetTokens`（非已確立之 `:countTokens` 定價保證）。待獨立 Neon 覆核通過及持有人另行明確執行授權前，嚴禁呼叫真實端點。

- **固定無秘密合成指紋（對齊規劃 v2）**：
  - `identity`: `neon-synthetic-small-01`
  - `nonce`: `7c9e6679-7425-40de-944b-e07fc1f90ae7`（UUIDv4）
  - `deadline`: `2026-12-28T19:00:00.123456+00:00`（32 字元微秒 UTC ISO-8601）
  - `request_hash`: `0721a69047045830cc356b8dbc3430ef1f760b7e7ad3777b0f48bb9139780d24`
  - `wire`: `1,990` bytes（SHA256 `87fbc2469e83461f27bc78ea851c0d93824279c3d52234b3fce834995b7f1143`）
  - `ct_bytes`: `2,048` bytes（獨立外殼上限 `2,560` bytes；SHA256 `e5e8a018caf50d289ae26b8d841073a69fbd8851037588e577f0a088043706d2`）
- **認證與傳輸界線**：僅限 `POST /v1beta/models/gemini-4-neon:countTokens` ＋ `x-goog-api-key` 標頭（嚴禁 `?key=` URL 查詢參數與金鑰回顯，退出即清除）；復用 `neon._NeonResponse` 與 `neon._body` 嚴格 framing（單次 `HTTP/1.1 200`、回應體 `<= 8,192` bytes、禁壓縮、30s 逾時、零重導／重試）；`live` 模式額外要求顯式旗標、`budget.assert_safe_env_overrides()` 與 `budget.require_expected_msix_namespace()`。
- **官方 4 欄校驗與高值獨立旗標**：僅允 `totalTokens`、`cachedContentTokenCount`、`promptTokensDetails`、`cacheTokensDetails`（拒未知／重複鍵；選填細部檢核為本機嚴格規則）。合法高值完整留存（`measurement_valid: true`），獨立輸出 `meets_or_exceeds_current_cache_floor_4096`（`>= 4096`）與 `exceeds_prototype_input_assumption_8192`（`> 8192`），並強制標記 `measurement_only: true`、`billing_guarantee: false`、`authorizes_generation: false`。
- **獨立持久化單次防重**：透過獨立量測狀態檔（禁與 `LEDGER`/`ANCHOR` 及其 SQLite／鎖旁檔共用路徑，於 `abspath` 前先驗原始路徑以拒 `..` 穿越 NTFS junction，並拒 ADS `:`、`\\?\`/`\\.\`、保留裝置名、尾隨空白／句點、symlink 與硬連結）先以 `O_CREAT|O_EXCL` 寫入 `IN_PROGRESS`（`OSError` 回傳 `BLOCKED`/`STATE_CREATE_FAILED`），再以 OS 核心鎖原子更新為 `FINAL`；崩潰、失敗或併發競爭皆永久封鎖重試。`read_state()` 強制逐欄驗證型別、不變安全旗標（`measurement_only=true`、`billing_guarantee=false`、`authorizes_generation=false`）、固定常數綁定與跨欄一致性；`totalTokens` 設上界 `10^12`，截斷降級永不回報 `MEASURED`。
- **受 pin 檔案 diff 邊界**：`scripts/Neon-Small-Once-v1.ps1` 與 `tests/test_neon_small_runner.py` 改對 8 個受 pin 檔案本身執行 `git diff --quiet <code_head> HEAD -- <8 pinned files>`（維持 8 檔 LF SHA256 完整綁定，避免新增無關獨立模組 `neon_count_tokens.py` 導致已提交 HEAD 誤報失敗）。

### 獨立 `:countTokens` 隔離啟動器（`scripts/CountTokens-Once-v1.ps1`，待獨立 Neon 覆核，禁止執行真實呼叫）

- **最小範圍與零核心異動**：新增 [CountTokens-Once-v1.ps1](../scripts/CountTokens-Once-v1.ps1)（不變動 `neon.py`、`neon_budget.py`、`neon_count_tokens.py`、`neon-v1.json`、`neon-small-v1.json`、`subscription.py` 或 `Neon-Small-Once-v1.ps1`）。
- **9 檔來源釘選與記憶體隔離載入**：綁定基線 `467ef3057bf6eae219b9b7033e56c489025d5041`、分支 `feat/gate-d-counttokens-launcher` 與 9 個 LF-SHA256 pins（含 `neon_count_tokens.py` 及其全部依賴），於 `-I -B -S` 記憶體載入（無專案路徑於 `sys.path`，免疫陳舊／毒化 `.pyc`），並於互動確認後重驗。
- **預設離線預檢**：預設 `-Mode Preflight` 零請求、不讀取 `.env`／金鑰、不建標記檔；僅於顯式 `-Mode MeasureOnce` 且手動輸入 **`COUNT_TOKENS e5e8a018caf50d28`** 後才進入量測流程。若顯式傳入 `-PromptKey`，一律採 `PROMPT_ONLY` 模式強制以隱藏輸入（`-AsSecureString`）取得金鑰：**無論環境是否殘留 `GEMINI_API_KEY` 皆會提示**，且留空／空白／取消／畸形立即 `STOP`（不回退環境變數或 `.env`、不建目錄或標記、不送請求），輸入後並重呼 `Assert-LauncherContext`。所有退出路徑（含 Preflight 與取消）一律**清除（clear，不還原）** `Env:GEMINI_API_KEY`；另註本腳本硬綁定功能分支 `feat/gate-d-counttokens-launcher`（於 `main` 執行會 fail-closed）。
- **環境、命名空間與路徑隔離**：雙層封鎖 TLS／proxy／Python 覆寫（PowerShell 另於啟動前封鎖 `PYTHONUSERBASE`），驗證預期 MSIX PFN（`PythonSoftwareFoundation.Python.3.13_qbz5n2kfra8p0`），拒 UNC `\\`/`//` 與 NTFS junction／symlink；專用目錄 `C:/Users/VisMed/AppData/Local/gate-d-counttokens-v2-once` 完全獨立於 `LEDGER`/`ANCHOR`/`seat.db`。
- **誠實結果回報**：明確回報 `state_finalized`（讀回磁碟 `read_state` 核實是否完成 `FINAL`）與 `request_outcome`（`CONFIRMED_RESPONSE_RECEIVED` / `NOT_SENT` / `UNKNOWN_0_OR_1`），並保留 `measurement_only=true`、`billing_guarantee=false`、`authorizes_generation=false`、`small_v1_unlocked=false`、`old_unknown_hold_untouched=true`。待獨立 Neon 覆核 PASS 與持有人另行單獨執行授權前，禁止執行任何真實量測。

