# Gate D 離線 Item 7A 雙期轉包與合成重播評估（Option A Expanded）

> **範圍與零呼叫聲明**：本模組 [gate_d_sections.py](../tenseat/gate_d_sections.py) 為**純離線、零 API、零網路、零模型推論**的確定性橋接與評估工具；僅針對已保存之 **Apple（2025/2026）** 與 **Bloom Energy（2024/2025）** 兩期 **Item 7A** 靜態文字（`10k-static-v2`）建立 `gate-d-v2` 雙席隔離請求封包並以**合成 `recorded`** 回應完成重播與引用驗證。
> **不變邊界**：不改動 `tenseat/subscription.py`、`tenseat/research/*`、`tenseat/neon*` 或任何啟動器；API 路線依 `e752` 暫停（待持有人帳單），`small-v1` 維持無條件 `BLOCKED`，原 Item 47（e581）`4,730,112` + `prior 10,000` = `4,740,112`（剩餘 `259,888`）未動；固定 `2/10 REVIEW`、`revealed_in_m1: 0`、`independent_evidence: false`、`api_cash: "DISABLED"`。

---

## 1. 實測完整序列化封包大小（非字元估計）

以下數值取自安全摘要 [summary.json](../testing/gate-d-item7a/summary.json)（無任何 SEC 原始正文或引文）：

| 公司／CIK | 兩期申報期間（`reportDate` / `accession`） | Span 數 | `gpt` 封包 bytes | `gemini` 封包 bytes | 上限（bytes） | `packet_hash` 前 16 | 兩席一致？ |
| --- | --- | ---: | ---: | ---: | ---: | --- | --- |
| **Apple**（`320193`） | `2025-09-27`（`0000320193-25-000079`）<br>`2026-09-26`（`0000320193-26-000026`） | `20`（10 + 10） | **`9,493`** | **`9,492`** | `32,000` | `1fb1cc311e1a1f6a` | 是 |
| **Bloom Energy**（`1664703`） | `2024-12-31`（`0001628280-25-008747`）<br>`2025-12-31`（`0001628280-26-006516`） | `33`（18 + 15） | **`15,592`** | **`15,591`** | `32,000` | `59e9ded3831287f9` | 是 |

- 兩席完整序列化封包（含 `prompt`、`manifest`、`RISKS`、含溯源 ID 之 `spans`、`identity`、`nonce`、`deadline`）皆遠低於 `gate-d-v2` 預設 `32,000` bytes 上限，無截斷、無放寬上限。若未來封包超過 `32,000` bytes 或輸出超過 `8,000` bytes，一律 fail-closed（`INPUT_LIMIT` / `OUTPUT_LIMIT`）。
- 合成 `recorded` 輸出大小：`Apple` `245`/`247` B、`Bloom Energy` `248`/`250` B（遠低於 `8,000` B）。

---

## 2. 溯源與安全不變量

1. **端到端原檔重驗**：每次轉包皆呼叫 `download.replay(manifest)`、核對全部 **33 項 `input_inventory` SHA-256**（拒絕路徑穿越／符號連結／硬連結／reparse point）、重驗 `time_status == CROSSCHECKED_ACCEPTANCE`、重驗 `raw_range`／`heading`／`next_heading`／`omissions`／全部 `paragraphs` 位元組 SHA-256，並預設重跑 `sections.extract(raw)` 核對 `coverage['7A']` 逐欄相等。
2. **Span ID 與跨期同族**：
   - `id`：`sec:{cik}:{accession}:7A:b{idx}:{p|t}:{byte_start}-{byte_end}:{sha256[:16]}`（完整 64-hex 雜湊與 omissions 另存於 gitignored `*-lineage.json`）。
   - `family`：`issuer:cik:{cik}`（兩期同發行商共用同一 family；即使 `gpt` 引用前期、`gemini` 引用當期，`duplicate_source_family` 恆為 `true`、`independent_evidence` 恆為 `false`）。
3. **隔離與防覆寫**：拒絕既有 M1／研究庫／`tenseat-neon-*`／`paper.db`／`.env` 及既有輸出檔（一律 `O_CREAT`-style `open('x')`）。完整 DB、bundles 與 lineage JSON 僅寫入 `.sec-local/derivations/gate-d-item7a-offline-v1/`（gitignored，不入版控／公開區）。
4. **狀態誠實性**：全程保留 `PARTIAL`、`NOT_PASSED`、`historical_PIT: false`、`full_filing_covered: false`、`table_semantics_interpreted: false`、`IMPORTED_UNVERIFIED`、`tokens: null`、`api_cash: "DISABLED"`、`2/10 REVIEW`、`revealed_in_m1: 0`。

---

## 3. 限制與非授權聲明

- **非完整財報／非數值解析**：僅涵蓋 **Item 7A** 靜態文字；表格僅扁平文字（`table_blocks`: Apple `3+3`、Bloom `4+2`），無欄位／單位／會計語意或 XBRL；Item 16 缺失；仍含頁面附屬文字排除（Apple `32+32` 字元、Bloom `6+6` 字元）。
- **非真實模型評估**：所有回應均為合成 `recorded` 測試記錄（`IMPORTED_UNVERIFIED`），**不**代表 GPT／Gemini 模型表現、訂閱可用性、投資結論或交易訊號。
- **零外部授權**：本工具不執行任何網路請求、模型下載、API 呼叫或自動化訂閱操作。

---

## 4. 離線重現指令

```powershell
$env:PYTHONTZPATH='C:/Users/VisMed/miniconda3/pkgs/tzdata-2025b-h04d1e81_0/share/zoneinfo'
$env:PYTHONDONTWRITEBYTECODE='1'
.venv\Scripts\python.exe -B -m pytest -q tests/test_gate_d_sections.py
.venv\Scripts\python.exe -B -m tenseat.gate_d_sections `
  --manifest .sec-local/run-20261221T083215346603.json `
  --derivation .sec-local/derivations/sections-v2-review.json `
  --output-dir .sec-local/derivations/gate-d-item7a-offline-v2 `
  --now 2026-12-31T00:00:00Z `
  --deadline 2027-01-01T00:00:00Z
```
