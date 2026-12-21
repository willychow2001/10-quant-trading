# Gate D 訂閱優先離線 adapter

本輪只提供離線契約、無外部副作用 stub、request bundle 與 recorded response 匯入。兩席為 GPT SEC-delta／Gemini skeptic；固定 `2/10 REVIEW`，不產生八張補票，不接 M1／研究庫、不交易、不排程、不啟用 Gate E。沒有 API fallback、憑證讀取、登入、模型／CLI 探測或購買流程。舊 USD5 是未來政策，本輪 API 現金支出禁用。

## 可執行 demo

使用既有環境，不安裝依賴：

```powershell
.venv/Scripts/python -m tenseat.subscription --db gate-d-demo.db demo --now 2026-12-21T00:00:00Z
.venv/Scripts/python -m tenseat.subscription --db gate-d-demo.db report
.venv/Scripts/python -m pytest tests/test_subscription.py -q
```

demo 為純本機 `FAKE_NOT_BILLED`，沒有模型推論。重跑只重播既存封存。空 claims 表示沒有金融結論，missing_ids 保留全部缺失證據。呼叫者應以明確、帶時區時間操作；deadline 相等仍接受，超過即 TIMEOUT。這不是實際 runtime 計時器，沒有背景工作或外部呼叫可超時。

## 分別匯出／匯入兩席

```powershell
.venv/Scripts/python -m tenseat.subscription --db gate-d-record.db prepare --nonce local-fixture-1 --deadline 2026-12-22T00:00:00Z --input-cap 32000 --output-cap 8000 --output gate-d-bundles
```

每個 JSON 只包含該席角色 prompt、同一凍結 packet、該席 manifest 與限制，不包含另一席結果。`--packet` 可提供相同 schema 的本機 fixture；預設安全 synthetic，沒有捏造 SEC／financial 結論。packet 必須保留 PARTIAL、歷史 NOT_PASSED、表格、Item16 及 LLM memory 風險。此版沒有自動轉換真實章節成完整金融證據的功能。

記錄檔 schema：`{"request_hash":"bundle 的 canonical SHA256","nonce":"local-fixture-1","output":{"status":"COMPLETE","claims":[]}}`。canonical 使用 `tenseat.research.common.digest(bundle)`；UTF-8、排序 key、緊密分隔、禁止 NaN。此 hash 是本機完整性與請求綁定，並非官方供應商簽章。引用格式是 `claims:[{"text":"描述","citations":[{"id":"synthetic:prior","quote":"Invented"}]}]`，ID 必須屬於 packet，quote 必須是該 span 原文非空子字串。沒有外部網址或 memory 補證。

```powershell
.venv/Scripts/python -m tenseat.subscription --db gate-d-record.db import --seat gpt --response gpt-record.json --now 2026-12-21T00:00:00Z
.venv/Scripts/python -m tenseat.subscription --db gate-d-record.db import --seat gemini --response gemini-record.json --now 2026-12-21T00:00:00Z
.venv/Scripts/python -m tenseat.subscription --db gate-d-record.db report
```

匯入一律標示 `IMPORTED_UNVERIFIED`，手工貼入不證明訂閱可用性／模型身份。manifest 的 provider／角色已指定，model、model_version、訂閱 capability、retention、參數均 UNVERIFIED。任何 API transport、key 設定、假稱版本已驗或其他未知設定都拒收。本輪不執行真 CLI；真正官方訂閱 runtime 能力必須另獲授權後探測。

## 持久化、恢復與限制

1. identity 綁定 nonce、packet、兩席 prompt／manifest、deadline 及大小限制；任何改動拒絕。輸入上限計算完整單席序列化 bundle bytes；輸出上限計算 output JSON bytes。檔案讀取有上限，超大檔直接拒收；已啟動 attempt 的超大輸出封存 OUTPUT_LIMIT 與原輸出 hash，不保存無界內容。
2. SQLite 使用獨立 `gd_*` schema，拒絕既有 M1／M2 研究庫。intent 先獨立提交，保存原始 intent_at；recorded 匯入同時保存原始 output 的 canonical input_hash，之後原子持久化 commitment 與 sealed payload，兩席都有 durable commitment 才 reveal。第一席 sealed 時不公開其輸出。工具不啟動任意 callback／subprocess。修正版格式為 gate-d-v2；v1 缺少可信 intent 時間，因此拒絕開啟，保留舊檔並使用新資料庫，不自動補造時間或遷移。
3. `recover --now <ISO時間>` 將 INTENT 未封存席標 UNKNOWN；PENDING 可繼續，完成席永不重跑。UNKNOWN／TIMEOUT／QUOTA／REFUSAL／INVALID／INVALID_CITATION／OUTPUT_LIMIT 全部 REVIEW，不自動 retry 或換模型。同 identity／nonce／原始 output hash 匯入冪等，即使第一次為超限／逾期，重啟重播也只返回原封存；真正改內容仍 SEALED_CONFLICT。超限只存摘要，晚開始或恢復控制狀態的 response 為 null，不能拿摘要或內部控制訊息代替原始輸入做身份比較。未知未完成呼叫若沒有原始輸入 hash，之後不能補模型輸出替換 UNKNOWN。
4. 報告保留 accepted／rejected 狀態、原始模型形狀輸出、引用、missing_ids、來源 family、nonce、request hash、時間與費用。兩席同 family 會標 duplicate_source_family，永不算獨立證據。只有 COMPLETE 且結構／引用通過才 VALID；VALID 不代表財務真實或可交易。
5. SQLite trigger 防止一般修改封存；重開讀取驗證 hash／nonce／request binding。具寫入權限者若刪除 trigger 並重算所有 hash，這不是抗惡意資料庫管理員的簽章或保密系統；sealed 表示完整性封存，不是加密。兩席盲評靠 request bundle 邊界，不是本機 OS 使用者權限隔離。

內部 UNKNOWN 恢復與「尚未執行便逾期」TIMEOUT 是 adapter 控制 metadata，獨立於模型 output cap，合法 cap=1 也保留真正原因；外部匯入即使自稱 UNKNOWN 仍受原 output cap 限制，沒有擴大 cap。所有新 seal／recover 必須滿足 sealed_at >= intent_at（按實際 UTC 時點比較），否則 INTENT_TIME_ORDER 拒收、保留原 INTENT；相等可接受，deadline 相等可接受，晚於 deadline 的外部完成結果為 TIMEOUT。重播不產生新 seal、不改寫原時點。

## 費用

逐席分開列出 subscription_fixed（固定月費）、subscription_allocated（本工作分攤）、incremental_cash（增量現金）、tokens 及 source。未提供經核實價格／計量／帳戶資料，值為 null、來源 UNKNOWN，token 不估算成 0。fake provenance 為 FAKE_NOT_BILLED；recorded 未核實其外部生成成本，不能宣稱免費。`api_cash: DISABLED` 是本輪禁用政策，並非估算帳單。訂閱不等於通用 API，paper profit 不等於實際可支配現金。本輪無收益／訂閱自給驗證。

驗證見 [驗證報告](../testing/gate-d-offline/verification-zh.md)。全新獨立 GPT 覆核由協調者另派，本實作不自我宣稱已驗收。
