# ShelfLife Server API 規格

> 版本：v2
> Server 使用**地端 LLM**（Ollama + qwen3:8b，使用 RTX 3060），資料不會送到外部公司。

## 基本資訊

| 項目 | 內容 |
|---|---|
| 網址 | `http://<Server 的 IP>:8000` |
| 格式 | 送出與回傳都是 JSON（UTF-8） |
| 驗證 | 每個請求都要帶 header：`X-API-Key: <自訂金鑰>` |
| 逾時 | **Nano 端最多等 10 秒**，超過就當作 Server 沒回應 |
| 隱私 | 只送文字，**不送照片、不送 Telegram 帳號或使用者 ID** |

## Server 掛掉時

Server 沒回應或回傳錯誤時，**Nano 照常運作**，只用本地結果：

| 功能 | Server 失敗時 Nano 怎麼做 |
|---|---|
| OCR 修正 | 請使用者手動確認或輸入日期 |
| 禁忌判斷 | 只顯示本地規則表的結果 |
| 自然語言查詢 | 直接列出 SQLite 查詢結果 |

---

## 0. `GET /health`：Server 是否在線

```json
{ "status": "ok", "model": "qwen3:8b", "ollama": "ok", "model_ready": true, "tfda": { "drugs": 19379, "updated": "2026-12-15" } }
```
`model_ready` 是 `true` 時，代表模型已經載入，可以開始使用。

---

## 1. `POST /v1/ocr/refine`：中信心 OCR → 結構化資料

**何時呼叫**：Confidence Gate 判斷為「中信心」時（平均信心 0.40 以上、但未達高信心，或是藥品、寫有「開封後」的包裝）。

**Nano 送出**

| 欄位 | 型別 | 必填 | 說明 |
|---|---|---|---|
| `ocr_text` | 字串 | 是 | OCR 原始文字，最多 2000 字 |
| `ocr_confidence` | 數字 0–1 | 是 | OCR 信心值 |
| `item_type` | `"food"` / `"drug"` | 否 | 預設 `"food"` |
| `nano_guess` | 物件 | 否 | Regex 已抓到的結果：`product_name`、`expiry_date`、`quantity`（都可以省略） |

```json
{
  "ocr_text": "光泉鮮乳 936ml 有效日期 2O26.12.2O 開封後請冷藏並於4天內飲用完畢",
  "ocr_confidence": 0.62,
  "item_type": "food",
  "nano_guess": { "quantity": "936ml" }
}
```

**Server 回傳**

| 欄位 | 型別 | 說明 |
|---|---|---|
| `product_name` | 字串或 `null` | 品名 |
| `expiry_date` | `YYYY-MM-DD` 或 `null` | 包裝上的有效期限 |
| `after_open_days` | 整數或 `null` | **開封後幾天內要用完**。Nano 計算：開封日 + N 天 |
| `quantity` | 字串或 `null` | 容量或數量 |
| `license_no` | 字串或 `null` | 藥品許可證字號，例如 `衛署藥製字第039277號`（程式擷取，「製」讀成「裂」會自動修正） |
| `tfda` | 物件或 `null` | 食藥署登記資料：`license_no`、`name`（官方品名）、`name_en`、`ingredients`、`indication`、`usage`、`category`、`form`、`leaflet_url`（官方仿單網址，可能是空字串） |
| `tfda_note` | 字串 | 怎麼比對到的；`tfda` 是 `null` 時，說明為什麼沒有（例如字號讀錯）。食品是空字串 |
| `corrected_text` | 字串 | OCR 原文，**只有日期**換成修正後的西元日期；其他錯字（含成分、劑量）保持原樣 |
| `confidence` | 數字 0–1 | 由程式依日期的依據計算：包裝上找得到 0.9、用製造日期推算 0.8、需要確認 0.6、沒有效期 0 |
| `source` | `"llm"` | 結果來源 |

```json
{
  "product_name": "光泉鮮乳", "expiry_date": "2026-12-20", "after_open_days": 4,
  "quantity": "936ml", "corrected_text": "光泉鮮乳 936ml 有效日期 2026-12-20 ...",
  "confidence": 0.9, "source": "llm"
}
```

> **實際效期** = `expiry_date` 和「開封日 + `after_open_days`」兩者中**比較早**的那天。
> `confidence` < 0.7 時，**請使用者按按鈕確認**。例如 OCR 把 `2030.4` 拆成 `2030`、`4` 兩行時，日期是程式拼回來的，`confidence` 最多 0.6。
> **請把 `corrected_text` 存進資料庫的 `label_text` 欄位**，使用者之後才能查詢成分和用法（見第 3 節）。
> ⚠️ **劑量不要另外存成「已確認」的欄位**，除非使用者核對過：實測藥盒上的 Caffeine 150mg 被讀成 50mg，Server 無法從文字發現這種錯誤。

---

## 2. `POST /v1/restriction/check`：補充判斷禁忌

**何時呼叫**：Nano 先用本地 JSON 規則表比對，**再**把命中結果和成分表一起送來。規則表是主要判斷，**不會被推翻**。過敏和素食由程式查表，LLM 只在只有食物名稱，或包裝有警語時回答「是／否」。

**Nano 送出**

| 欄位 | 型別 | 必填 | 說明 |
|---|---|---|---|
| `item_name` | 字串 | 是 | 品名 |
| `ingredients` | 字串 | 否 | OCR 讀到的成分表，最多 2000 字 |
| `user_restrictions` | 字串陣列 | 是 | 使用者的禁忌，例如 `["堅果過敏", "奶素", "服用 warfarin"]`，最多 20 項。**用藥請寫成「服用 藥名」** |
| `rule_hits` | 字串陣列 | 否 | 本地規則表命中的結果，最多 20 項 |
| `rule_verdict` | `"ok"` / `"caution"` / `"avoid"` | 否 | **本地規則表自己的判斷**。Server 的結果一定不會比它寬鬆 |

```json
{
  "item_name": "高蛋白燕麥棒",
  "ingredients": "燕麥、乳清蛋白、杏仁、明膠、果糖",
  "user_restrictions": ["堅果過敏", "奶素"],
  "rule_hits": ["杏仁：屬於堅果，堅果過敏者應避免"],
  "rule_verdict": "avoid"
}
```

**Server 回傳**

| 欄位 | 型別 | 說明 |
|---|---|---|
| `verdict` | `"ok"` / `"caution"` / `"avoid"` / `"unknown"` | 判斷結果 |
| `reasons` | 字串陣列 | 原因，最多 3 項；`rule_verdict` 已經是 `avoid` 時可能是空的（請顯示規則表的原因） |
| `disclaimer` | 字串 | 固定提醒文字，**請顯示給使用者** |
| `source` | `"llm"` | 結果來源 |

```json
{
  "verdict": "avoid",
  "reasons": ["成分含有杏仁（堅果過敏）", "成分含有明膠，不符合奶素"],
  "disclaimer": "此為 AI 補充說明，僅供參考，用藥與過敏問題請諮詢醫師或藥師。",
  "source": "llm"
}
```

**Server 保證的三條規則**（寫在程式裡，不是靠 LLM 自覺）：
1. `verdict` 一定不會比 `rule_verdict` 寬鬆（例如規則表說 `avoid`，結果就是 `avoid`）。
2. `rule_hits` 不是空的時，`verdict` 不會是 `"ok"`。
3. 使用者有用藥禁忌或疾病、規則表卻沒有資料時，不會回答 `"ok"`，而是 `"unknown"` 並提醒諮詢醫師或藥師。交互作用不問 LLM。
   → 所以**規則表一定要放常見的藥食交互作用**（例如 warfarin 與菠菜等高維生素 K 食物）。

---

## 3. `POST /v1/chat`：自然語言查詢（Tool Calling）

資料庫在 Nano 上，所以 **LLM 只決定「要查什麼」，Nano 自己查 SQLite**。庫存資料不用整份傳給 Server。

```
使用者：「我還有什麼快過期？」
   │
   ▼  第 1 步  Nano → Server：{ "message": "我還有什麼快過期？" }
   │           Server → Nano：{ "type": "tool_call", "tool": "list_expiring", "args": { "days": 7 } }
   ▼
Nano 查 SQLite（7 天內到期的品項）
   │
   ▼  第 2 步  Nano → Server：{ "message": ..., "tool_result": { "tool": ..., "args": ..., "result": [查詢結果] } }
   │           Server → Nano：{ "type": "answer", "text": "・鮮乳　2026-12-17（剩 5 天）　1瓶" }
   ▼
Telegram 回覆使用者
```

**Nano 要實作的 5 個工具**（`shelflife_bot.py` 的 `run_tool()`）

| 工具 | 參數 | 要回傳的資料 |
|---|---|---|
| `list_expiring` | `days`（1–365） | `days` 天內到期（含已過期）的品項：名稱、效期、數量 |
| `search_item` | `name` | 名稱**或包裝文字**相符的品項：名稱、效期、開封日、`after_open_days`、數量、**`label_text`** |
| `list_all` | 無 | 列出全部庫存。Nano 收到後直接顯示 `/list` 的畫面，不用再送第 2 步 |
| `list_low_stock` | 無 | 數量偏低的品項：名稱、數量 |
| `list_medications_today` | 無 | 今天的服藥時間與是否已服用 |

**Nano 送出**

| 欄位 | 型別 | 必填 | 說明 |
|---|---|---|---|
| `message` | 字串 | 是 | 使用者的問題，最多 300 字 |
| `today` | `YYYY-MM-DD` | 否 | Nano 的今天日期 |
| `tool_result` | 物件 | 第 2 步才填 | `tool`、`args`（照第 1 步回傳的填）、`result`（查詢結果，最多約 50 筆，JSON 不超過 20000 字） |

**Server 回傳**

| 欄位 | 說明 |
|---|---|
| `type` | `"tool_call"`：請 Nano 查資料庫；`"answer"`：直接顯示 `text` |
| `tool`、`args` | `type` 是 `tool_call` 時才有 |
| `text` | `type` 是 `answer` 時才有，繁體中文 |
| `source` | `"llm"` |

### 食藥署資料（`tfda_license`）

`search_item` 的結果可以加上 `tfda_license`（`refine` 回傳的 `tfda.license_no`）。問用法用量、適應症、主成分時，
Server 會用字號查食藥署資料，**照官方原文回答，不經過 LLM**。官方資料沒有的（副作用、禁忌）才看 `label_text`。

### 查詢成分、用法（`label_text`）

`search_item` 的結果有 `label_text` 時，Server 會根據包裝文字回答，例如「止咳錠一天吃幾次？」。

- 回答最後**一定**會有「可能有誤，請以實際包裝或醫師、藥師的說明為準」，這句是程式加的。
- 問「我可以吃嗎」時，Server **不會判斷可不可以**，只列出包裝上的禁忌原文和用法，並請使用者諮詢醫師或藥師。
- 只問庫存、效期時，不會用到 `label_text`。
- **沒有送 `label_text` 時，Server 會回答「這個品項沒有存包裝文字」**，不會讓 LLM 自己回答劑量。

> 與庫存無關的問題（例如「你好」），第 1 步就會直接回 `"type": "answer"`。

---

## 錯誤代碼

| 代碼 | 意思 | Nano 該怎麼做 |
|---|---|---|
| `401` | API key 錯誤 | 檢查設定 |
| `422` | 送出的欄位格式不對，或資料太大 | 看回傳的 `detail` 修正 |
| `503` | LLM 沒回應或回答格式錯誤 | 只用本地結果 |
| 逾時／連不上 | Server 沒開或網路不通 | 只用本地結果 |
