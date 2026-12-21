# 離線 10-K 章節抽取與兩期文字比較：修訂 v2

本次修復獨立覆核提出的四項有效發現：正文遺漏、inline 標記造成假文字差異、非表格目錄被誤認為章節，以及繁中報告損壞。來源維持原四份 Apple／Bloom 10-K，未發出網路請求、安裝套件或呼叫模型。

## 正文修復與完整覆蓋矩陣

新增支援可驗證的懸掛縮排（左 padding 至少補償負縮排）、一至四值非負 padding、固定淺色背景與黑／藍文字、黑色實線／雙線邊框，以及 inline span 四點以內的基線位移。未知樣式仍排除；hidden、script、關閉的 details／dialog、popover、具名 details 與 summary 的排除規則保持不變。未更動舊 visible 摘錄器。

下表 P 表示已取得唯一相鄰邊界並輸出正文，仍有明確頁面附屬文字排除，故狀態為 PARTIAL。STATIC_TEXT_EXTRACTED 表示來源文字無排除，仍不包含表格數值語意。U 表示沒有可靠終止邊界；UNSUPPORTED_EMPTY_OR_TOC 表示正文為空或僅數字（包括 Apple 的保留 Item 6），不猜測內容。四檔全部 23 個 Item 均列出。

| Item | Apple 2026 | Apple 2025 | Bloom 2025 | Bloom 2024 |
|---|---|---|---|---|
| 1 | P | P | P | P |
| 1A | P | P | P | P |
| 1B | STATIC_TEXT_EXTRACTED | STATIC_TEXT_EXTRACTED | STATIC_TEXT_EXTRACTED | STATIC_TEXT_EXTRACTED |
| 1C | STATIC_TEXT_EXTRACTED | STATIC_TEXT_EXTRACTED | P | P |
| 2 | STATIC_TEXT_EXTRACTED | P | STATIC_TEXT_EXTRACTED | STATIC_TEXT_EXTRACTED |
| 3 | P | STATIC_TEXT_EXTRACTED | STATIC_TEXT_EXTRACTED | STATIC_TEXT_EXTRACTED |
| 4 | P | P | P | P |
| 5 | P | P | P | P |
| 6 | UNSUPPORTED_EMPTY_OR_TOC | UNSUPPORTED_EMPTY_OR_TOC | P | P |
| 7 | P | P | P | P |
| 7A | P | P | P | P |
| 8 | P | P | P | P |
| 9 | STATIC_TEXT_EXTRACTED | STATIC_TEXT_EXTRACTED | STATIC_TEXT_EXTRACTED | STATIC_TEXT_EXTRACTED |
| 9A | P | P | STATIC_TEXT_EXTRACTED | STATIC_TEXT_EXTRACTED |
| 9B | STATIC_TEXT_EXTRACTED | STATIC_TEXT_EXTRACTED | P | P |
| 9C | STATIC_TEXT_EXTRACTED | STATIC_TEXT_EXTRACTED | P | P |
| 10 | STATIC_TEXT_EXTRACTED | STATIC_TEXT_EXTRACTED | STATIC_TEXT_EXTRACTED | STATIC_TEXT_EXTRACTED |
| 11 | STATIC_TEXT_EXTRACTED | STATIC_TEXT_EXTRACTED | STATIC_TEXT_EXTRACTED | STATIC_TEXT_EXTRACTED |
| 12 | STATIC_TEXT_EXTRACTED | STATIC_TEXT_EXTRACTED | STATIC_TEXT_EXTRACTED | STATIC_TEXT_EXTRACTED |
| 13 | STATIC_TEXT_EXTRACTED | STATIC_TEXT_EXTRACTED | STATIC_TEXT_EXTRACTED | P |
| 14 | P | P | P | P |
| 15 | P | P | P | P |
| 16 | U | U | U | U |

## 二十個重點章節的文字量核算

字數為 raw HTML 文字節點解碼 entity 後、空白正規化前的 Unicode 字元數，包含起始標題；不是可見畫面百分比。舊版亦以同一原始範圍、相同 entity 解碼口徑重算，而非直接混用 reviewer 的未解碼字串長度。獨立 HTMLParser 計數須等於納入加排除。正文區塊另依 block 邊界整理，表格依列分塊、儲存格間加空格，inline 節點直接相接後才壓縮空白。

| 公司／期間 | Item | 舊版排除字元 | v2 納入字元 | v2 排除字元 | 來源總字元 | 表格列區塊 |
|---|---|---:|---:|---:|---:|---:|
| Apple 2026-09-26 | 1 | 163 | 20562 | 124 | 20686 | 0 |
| Apple 2026-09-26 | 1A | 476 | 85945 | 475 | 86420 | 0 |
| Apple 2026-09-26 | 7 | 1857 | 17175 | 192 | 17367 | 33 |
| Apple 2026-09-26 | 7A | 287 | 2965 | 32 | 2997 | 3 |
| Apple 2026-09-26 | 8 | 20791 | 61474 | 832 | 62306 | 422 |
| Apple 2025-09-27 | 1 | 160 | 15818 | 124 | 15942 | 0 |
| Apple 2025-09-27 | 1A | 380 | 67548 | 379 | 67927 | 0 |
| Apple 2025-09-27 | 7 | 1847 | 17544 | 192 | 17736 | 34 |
| Apple 2025-09-27 | 7A | 288 | 2966 | 32 | 2998 | 3 |
| Apple 2025-09-27 | 8 | 20022 | 58820 | 768 | 59588 | 376 |
| Bloom Energy 2025-12-31 | 1 | 19104 | 77896 | 40 | 77936 | 30 |
| Bloom Energy 2025-12-31 | 1A | 23529 | 146696 | 81 | 146777 | 54 |
| Bloom Energy 2025-12-31 | 7 | 4066 | 103868 | 72 | 103940 | 124 |
| Bloom Energy 2025-12-31 | 7A | 52 | 5201 | 6 | 5207 | 2 |
| Bloom Energy 2025-12-31 | 8 | 35940 | 255741 | 250 | 255991 | 767 |
| Bloom Energy 2024-12-31 | 1 | 15369 | 68783 | 34 | 68817 | 26 |
| Bloom Energy 2024-12-31 | 1A | 19969 | 132148 | 75 | 132223 | 50 |
| Bloom Energy 2024-12-31 | 7 | 6688 | 114562 | 75 | 114637 | 126 |
| Bloom Energy 2024-12-31 | 7A | 98 | 5207 | 6 | 5213 | 4 |
| Bloom Energy 2024-12-31 | 8 | 31575 | 241915 | 223 | 242138 | 654 |

二十節原先排除 202,661 字元，現在恢復 198,649 字元；剩餘 4,012 字元逐筆比對 raw byte，僅為 Apple「Apple Inc. | 年份 Form 10-K | 頁碼」或 Bloom 數字頁碼。不是以 PARTIAL 聲明取代遺漏修復：回歸測試強制拒絕任何其他被排除正文。Bloom 2025 byte 421220 的 AI compute environments、byte 814123 的關稅風險段落，以及 Apple 2026 byte 1481338 的審計程序文字已確認位於輸出區塊內。

原始 byte span／SHA256、heading／next heading／section range、每段及雙方 diff 引用均保留。每節 omissions 另列原因、字數、raw byte span／hash，不輸出被排除隱藏文字。byte end 為 exclusive；raw 範圍可包含標籤或被排除子樹，不可把整段 raw 當成正規化文本。

## 兩期差異數量

| 公司 | Item | 修改群組 | 新增群組 | 刪除群組 | 結果 |
|---|---|---:|---:|---:|---|
| Apple | 1 | 9 | 1 | 0 | TEXT_DIFF_COMPLETE |
| Apple | 1A | 23 | 0 | 0 | TEXT_DIFF_COMPLETE |
| Apple | 7 | 35 | 0 | 1 | TEXT_DIFF_COMPLETE |
| Apple | 7A | 2 | 0 | 0 | TEXT_DIFF_COMPLETE |
| Apple | 8 | 81 | 2 | 1 | TEXT_DIFF_COMPLETE |
| Bloom Energy | 1 | 22 | 2 | 1 | TEXT_DIFF_COMPLETE |
| Bloom Energy | 1A | 60 | 12 | 8 | TEXT_DIFF_COMPLETE |
| Bloom Energy | 7 | 72 | 4 | 1 | TEXT_DIFF_COMPLETE |
| Bloom Energy | 7A | 4 | 0 | 1 | TEXT_DIFF_COMPLETE |
| Bloom Energy | 8 | 163 | 7 | 5 | TEXT_DIFF_COMPLETE |

TEXT_DIFF_COMPLETE 僅表示所抽出的完整區塊序列比較未達截斷限制，不代表財務結論。SequenceMatcher replace 是一組舊／新區塊，並非逐段一對一對應。USD 1,000、risks、A&B、所有格、百分比、inline 巢狀與連結等價標記均測試不產生假差異；實際文字變動仍會報告。

## 邊界、安全與限制

僅接受 div 或 h1–h3 容器中的已列支援完整 Item 標題；一般段落或清單內引用、帶頁碼或敘述尾句的引用均不作邊界。table、nav、anchor、header、footer 中的標題不可作邊界。重複標題、非相鄰 Item、無正文或僅數字的目錄、缺失結束標題均 fail-closed。這是有界靜態來源解析，沒有執行瀏覽器排版；任意新模板仍須逐檔驗證，不能宣稱支援所有 10-K。

Item 16 四檔均缺少可靠下一個 Item 邊界，列為 unsupported。表格文字與審計正文已納入，但合併儲存格、欄列關係、單位、數值與會計口徑均未解析；逐段 kind=table_row 可定位表格文字。Item 8 僅供文字來源，沒有 XBRL 或財務數值解析。交叉引用未追蹤，引用其他文件的內容不在本檔範圍。

來源仍由原 replay 核對 cache hash、URL／CIK／form／accession／submissions row 與 cutoff；兩期同 CIK、原始 10-K、reportDate 相距 300–430 日且接受時間遞增。保留 33 個原始輸入 hash、歷史 NOT_PASSED、historical_PIT=false 及原 cutoff；不把事後下載資料冒充歷史可用資訊。

資源限制保持：raw 4 MB、150000 nodes、depth 128、CLI 512 MiB、diff 4000000 block pairs、20000 change groups、32 MB output。達限為 PARTIAL 或明確拒絕發布，不回報完整 PASS。沒有牆鐘 deadline，外部終止不保證寫出狀態檔。

## 重現與覆核交接

完整本機輸出 `.sec-local/derivations/sections-v2-review.json`；安全摘要 `testing/sections-v2/summary.json`。v1 衍生輸出、原始 raw/cache/run 與歷史摘要均未覆寫。SOUL、sharedM1DB、帳本、交易及排程不在範圍。

修復前已重現：同文字 USD 1,000 與 risks 因 inline 標記被報 modified；nav 目錄被當 PARTIAL 章節。修復後新增組 28 tests 通過，包含四真檔完整文字量核算、具體遺漏 raw 位置、逐筆排除只允許頁碼、tamper 與未來 cutoff 拒收。第一輪全套曾因過嚴正文判斷拒收單字母所有格測例而出現 1 failed／344 passed，已修復並保留該測例；最終版本執行 `.venv/Scripts/python -m pytest -q -p no:cacheprovider`，結果 **348 passed in 72.90s**，無 skip，涵蓋 blocked-sockets M1／M2／collector／derivation。CLI 實跑輸出 `PARTIAL 4 10`，`git diff --check` 通過。

此報告已以 UTF-8 寫入並核讀繁體中文實際內容，不以可 decode 取代文字驗收。獨立 GPT 再覆核仍待協調者安排；只有取得其 PASS 後才由協調者依 owner 新授權處理推送與 main 整合。
