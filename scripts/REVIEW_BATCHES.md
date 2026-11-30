# 可續跑的優惠分批檢驗

固定使用 **GPT-6.1 Sol / Medium**。這是離線檢驗工作佇列，不會呼叫模型 API、修改候選／公開資料或部署。模型判讀由執行檢驗的 Codex 對話負責；CLI 會檢查結果是否聲明正確模型與 Effort，但不把聲明當作服務端執行證明。使用前在模型選單選擇 Sol / Medium；CLI 新工作可用 `codex -m gpt-6.1-sol -c 'model_reasoning_effort="medium"'`。

## 建立固定版本的工作清單

在專案根目錄執行，所有路徑均可改用絕對路徑：

```sh
python3 scripts/review_batches.py --state analysis/2026-11-15-batch-review/state.json status
python3 scripts/review_batches.py --state analysis/2026-11-15-batch-review/state.json verify
```

上述是已存在的本輪狀態。只有新一輪才初始化，使用另一個目錄：

```sh
python3 scripts/review_batches.py --state analysis/NEW-ROUND/state.json init --candidate reports/v2-linepay/candidate.json
python3 scripts/review_batches.py --state analysis/NEW-ROUND/state.json next --bank chb --issue spend_period_unknown --limit 20
```

初始化從全部活動列舉每個不重複 `(活動 ID, 問題類型)`，未知消費期間即使漏列問題標籤也會納入；需覆核但沒有問題標籤者使用 `unspecified_review`。不排除生命週期未知項目，也不只取抽樣。總問題數可大於唯一方案數。

`next` 每次只取同銀行、同問題類型，硬性上限20；有未完成批次時會回傳同批剩餘 ID，不會再領一批。不同組別會拒絕。省略銀行與問題時依固定排序取下一組。首批完成後執行 `next` 才會領第二批；`status` 與 `verify` 不領取工作。

## 逐筆檢驗與保存

選定批次的完整輸入封存在 `batches/batch-NNNN/input.json`。只讀一筆：

```sh
python3 scripts/review_batches.py --state analysis/NEW-ROUND/state.json show --id OFFER-ID
```

核對對應 `data/source_documents/<content_hash>.json` 官方原文，不把候選抽出的文字當成充分證明。每筆結果 JSON 格式：

```json
{
  "id": "OFFER-ID",
  "issue": "spend_period_unknown",
  "model": "gpt-6.1-sol",
  "effort": "medium",
  "reviewer": "Codex chat ID or reviewer name",
  "scope": "archived_official_snapshot",
  "outcome": "needs_fix",
  "reason": "具體欄位判定與原因",
  "next_action": "要修改哪種解析或取得何種缺失證據",
  "remaining_restrictions": ["保留日期未知與覆核限制"],
  "evidence": [{
    "document_sha256": "64-character SHA256",
    "quote": "足夠判斷該主張的完整官方引文",
    "supports": "此引文支持什麼判斷"
  }]
}
```

```sh
python3 scripts/review_batches.py --state analysis/NEW-ROUND/state.json record --result analysis/NEW-ROUND/decisions/OFFER-ID.json
python3 scripts/review_batches.py --state analysis/NEW-ROUND/state.json verify
```

每筆成功後立即原子保存，使用檔案鎖避免兩個 CLI 同時修改狀態。同一結果重送為無操作；不同結果不能覆蓋既有紀錄。失敗結果不會推進狀態。中斷後重送該筆或執行 `next`，即可只處理尚未保存的 ID。批次輸入先保存、state 最後提交；若兩者間中斷，只會留下可重建的未提交輸入。

四種判定：`supported`（只確認本問題的主張）、`needs_fix`、`insufficient_evidence`、`official_conflict`。**reviewed 表示已做判定，不表示已修正、清除覆核或核准發布。** 未解結果必須保存限制與下一步。批次完成後，修復工作仍按 `outcome`／`next_action` 追蹤；不得以 reviewed 數下降當作品質改善。

## 版本、安全與續跑限制

- 固定候選完整 SHA256、每筆輸入 SHA256、`src/`、`config/` 及批次工具實作指紋。候選或實作變動會拒絕沿用本輪；新建一輪，依修正影響範圍重新檢驗。舊紀錄作歷史證據，不能直接複製成新版本的核准。
- 紀錄前核對封存文件內容雜湊、HTTP成功回應、來源URL及引文確實存在於官方HTML可讀文字；無此證據不能保存成完成結果。結果包含來源抓取時間、原文雜湊、條款雜湊及檢查時間。
- 支援有官方HTML封存的檢驗，以及下述明確綁定的國泰AEM model API。圖片OCR與其他API格式仍不支援；不把JSON整包當HTML解析，也不把舊快照描述為即時名額或最新條款。
- `verify` 重核全佇列覆蓋、唯一性、批次大小、同組限制、批次雜湊、逐筆證據及完成狀態。狀態含全部待辦，不依對話記憶續跑。
- 建議工具輸出只列本批；大型來源留在檔案。五小時額度80%後縮小下一批，90%後優先保存收尾。CLI未接用量API，不會宣稱可自動偵測額度；新對話與壓縮不重設額度。
- 本批只跑相關測試。修改共用解析器時補受影響銀行回歸；全量重產、完整驗收與ICS遷移留在整合階段，不逐筆重建全站。

下一輪可直接使用此工作指令：

> 使用 GPT-6.1 Sol / Medium。先讀指定 state.json 的 status，再用 next 領取或恢復同銀行、同問題類型最多20個方案。逐筆查核官方封存、保存引文、判定、限制及下一步，用 record 立即保存。每完成一批執行 verify。只做本批，不自動領下一批；不部署。候選或實作變動時新建一輪，不沿用舊核准。

## 國泰AEM API：相關快照證據（2026-11-16）

新一輪範例：`analysis/2026-11-16-cathay-aem-review/state.json`。舊輪與舊工具保存在原路徑及新輪的`legacy-tool/`；不得改寫原state或複製舊核准。

原候選沒有HTML收據時，在**另存的新候選**中加入`review_sources`，保持原`source_document`、條款、日期、品質標籤與`generated_at`原樣。補入的資料不能冒充原候選同次擷取的來源：

```json
{
  "kind": "cathay_aem_model",
  "activity_url": "https://www.cathay-cube.com.tw/content/cub-aem-cs/zh-tw/cathaybk/personal/event/overview/credit-card/.../offer.html",
  "binding": "related_snapshot_not_original_provenance",
  "document": {"requested_url": ".../offer.model.json", "url": ".../offer.model.json", "status_code": 200, "content_type": "application/json", "content_hash": "...", "fetched_at": "原封存時間"}
}
```

證據各自提供`kind: "aem_html_field"`、`document_sha256`、完整`json_path`與`quote`。檢查器會核對：

- 僅接受cathay、指定HTTPS官方網域及信用卡活動路徑，model網址須精確由活動`.html`對應為`.model.json`，不接受跨站或未知redirect。
- 收據與原封存的HTTP 200、JSON類型、內容SHA256、網址與抓取時間相符。
- JSON路徑必須在原生`cub_main`主容器下，僅選`text`、`title`、`cpNotice`或`campaignContent`文字欄位；包含分頁中的精確路徑。只解析該字串的HTML，引文須存在於指定欄位，不能借用另一欄或將JSON整包解析為HTML。
- 此種相關快照**不能record為supported**，只能保存待修、證據不足或矛盾等未解判定，並保留限制及下一步；它不證明舊條款與新封存完全同版。

補收據會改變候選及13列的指紋，工具擴充也會改變實作指紋，因此必須另建一輪。新輪保留全480項覆蓋但不自動帶入舊結果；實際只領取指定13筆，不領下一批。參見新輪`round-transition.json`與`source-receipt-mapping.json`。
