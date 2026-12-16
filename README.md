# ShelfLife 藥食管家

在 Telegram 傳一張食品或藥品的包裝照片，就能記錄庫存與效期、收到吃藥提醒，並檢查過敏與藥物交互作用。

OCR 在 Jetson Nano 上執行，只有需要理解語意時，才把**文字**交給區域網路內的地端 LLM。照片不會傳到 Server，也不使用雲端 AI 服務（照片仍會經過 Telegram）；Server 斷線時，Nano 仍能以規則表提出警示。

## 系統架構

```mermaid
flowchart LR
    U["使用者<br/>Telegram"] <-->|Bot API| B
    subgraph E["Edge：Jetson Nano"]
        B["Telegram Bot"] --> O["PaddleOCR"]
        O --> G{"信心分流"}
        G --> R["過敏與交互作用規則表"]
        R --> D[("庫存 SQLite")]
    end
    subgraph S["Server：RTX 3060"]
        F["FastAPI"] --> L["Ollama<br/>qwen3:8b"]
        F --> T[("食藥署藥品資料庫")]
    end
    G <-->|"只送文字<br/>REST API"| F
```

## 特色

- **依信心值分流**：看得清楚就在 Nano 完成；需要理解語意或查詢藥品資料時，才送文字到 Server；太模糊就請使用者重拍。
- **程式負責計算，LLM 負責理解**：民國年換算、過敏比對與劑量都由程式和官方資料處理，不採用 LLM 自己產生的用藥建議。
- **資料不足就說「無法確認」**：成分或過敏原警語沒有讀清楚時，不會回答「沒有發現衝突」。
- **使用者確認後才存入**：辨識結果可以先修改。

## 測試結果

| 項目 | 結果 |
|---|---|
| 日期整理正確率 | 16/16 |
| Server 延遲 | P50 0.49 秒、P95 0.96 秒 |
| 上傳量（36 張照片） | 8.7 MB → 31 KB，減少約 99.6% |
| 官方外盒圖比對（第二批 100 張） | 正確 55、拒答 45、配錯 0 |
| Nano OCR 時間（6 張） | P50 60.2 秒、P95 84.4 秒 |
| Nano 記憶體峰值 | 3,881/3,956 MB |
| Nano 整機功耗 | 閒置 1.1 W，OCR 時平均 3.4 W |

目前最大的限制是 Nano 的 OCR：只用 CPU 執行，每張照片約需 1 分鐘，記憶體也幾乎用完。量測原定 15 張，第 7 張時 OCR 服務因記憶體不足中斷，所以只有 6 張的結果。

## 檔案說明

| 路徑 | 內容 |
|---|---|
| `src/edge/telegram_ocr.py` | Nano 主程式：接收 Telegram 訊息、呼叫 OCR |
| `src/edge/shelflife_bot.py` | 信心分流、庫存、禁忌檢查、查詢、提醒 |
| `src/edge/medicine_ocr.py`、`ingredient_ocr.py` | PaddleOCR 辨識、欄位擷取、英文辨識 |
| `src/edge/ocr_service.py` | 本機 OCR 服務：接收 Bot 傳來的照片，回傳辨識結果 |
| `src/edge/restriction_rules.json` | 過敏原與交互作用規則表，必須和 `shelflife_bot.py` 放在同一個資料夾 |
| `src/edge/run-paddle.sh` | 以 Python 3.7 環境執行 PaddleOCR |
| `src/edge/models/` | 英文辨識模型 |
| `src/server/app.py` | Server API |
| `src/server/tfda.py` | 建立與查詢食藥署藥品資料庫 |
| `src/server/API.md` | API 規格 |
| `config/` | 環境變數範本，以及 Bot（`medicine-ocr.service`）與 OCR（`medicine-paddle.service`）的 systemd 服務檔。金鑰欄位為空白，請自行填寫 |
| `data/TFDA.json`、`TFDA_leaflet.json` | 食藥署開放資料（data.gov.tw/dataset/9123、9117） |
| `results/edge_bench/` | Nano 的推論時間、記憶體與功耗紀錄，`summary.txt` 為摘要 |
| `results/server_eval/` | Server 正確率、延遲、一致性，以及字號雜訊與換句話說測試 |
| `results/tfda_box/` | 官方外盒 200 張與實拍照片 36 張的測試結果；官方圖檔沒有附上，網址在 `sample.json` |
| `scripts/` | 評估、測試與量測腳本 |
| `requirements.txt` | Server 與評估腳本的 Python 套件 |

為了保護隱私，測試用的實拍照片沒有公開，只保留辨識結果。

## 環境需求

| | Server | Edge |
|---|---|---|
| 硬體 | NVIDIA 顯示卡（實測 RTX 3060 12 GB） | Jetson Nano 4 GB |
| 系統 | Windows 11 | JetPack 4.6 |
| Python | 3.11 以上（實測 3.14） | Bot 用系統內建 3.6；OCR 用獨立的 3.7 |
| 其他 | Ollama、qwen3:8b | PaddleOCR（PP-OCRv3 繁中模型、PP-OCRv4 英文模型）、Tesseract |

兩台機器要在同一個區域網路。另外需要一組向 Telegram BotFather 申請的 Bot Token。

## 安裝與啟動 Server

以下指令在 PowerShell 執行，起點是這個 repository 的根目錄。

1. 安裝 [Ollama](https://ollama.com/download)，並下載模型：

   ```powershell
   ollama pull qwen3:8b
   ```

2. 安裝套件：

   ```powershell
   python -m venv .venv
   .\.venv\Scripts\python.exe -m pip install -r requirements.txt
   ```

3. 建立食藥署資料庫（19,379 種藥品，只需執行一次）：

   ```powershell
   cd src\server
   ..\..\.venv\Scripts\python.exe tfda.py ..\..\data\TFDA.json ..\..\data\TFDA_leaflet.json
   ```

4. 設定金鑰並啟動。金鑰自訂，Nano 端要填相同的值：

   ```powershell
   $env:SHELFLIFE_API_KEY = "自訂金鑰"
   ..\..\.venv\Scripts\python.exe -m uvicorn app:app --host 0.0.0.0 --port 8000
   ```

5. 開啟 http://127.0.0.1:8000/health ，看到 `"model_ready": true` 就可以使用。如果 Windows 防火牆跳出詢問，請允許私人網路，Nano 才連得到。

其他可調整的設定列在 `config/server.env.example`。

## 安裝與啟動 Edge（Jetson Nano）

以下指令在 Nano 的終端機執行。

1. 把 `src/edge/` 的所有檔案放到 Nano 的 `~/medicine-ocr/`，並安裝 Tesseract（輔助讀取效期）：

   ```bash
   sudo apt-get install tesseract-ocr tesseract-ocr-eng
   chmod +x ~/medicine-ocr/run-paddle.sh
   ```

2. 準備 OCR 環境。檔案約 450 MB，沒有附在這裡。`run-paddle.sh` 會使用以下位置：

   | 位置（在 `~/medicine-ocr/runtime/`） | 內容 |
   |---|---|
   | `python/usr/` | Python 3.7（aarch64） |
   | `packages/`、`ocr-packages/` | PaddlePaddle（aarch64）、PaddleOCR 與相依套件，例如 NumPy 1.21.6、OpenCV 4.6.0 |
   | `home/` | PaddleOCR 下載的模型 |

   電腦端測試使用 PaddleOCR 2.7.3。第一次使用前，先連網下載中文模型（英文模型已附在 `models/`）：

   ```bash
   cd ~/medicine-ocr
   ./run-paddle.sh -c 'from paddleocr import PaddleOCR; PaddleOCR(lang="chinese_cht", ocr_version="PP-OCRv3", use_angle_cls=True, use_gpu=False)'
   ```

3. 複製 `config/jetson.env.example` 為 `~/medicine-ocr/jetson.env`，填入：

   | 設定 | 說明 |
   |---|---|
   | `TELEGRAM_BOT_TOKEN` | BotFather 給的 Token |
   | `TELEGRAM_CHAT_IDS`、`TELEGRAM_GROUP_IDS` | 允許使用的私人聊天與群組 ID，多筆用逗號分隔，至少填一項 |
   | `OCR_SHARED_KEY` | 自訂，和 `paddle.env` 相同 |
   | `SHELFLIFE_SERVER` | Server 網址，例如 `http://192.168.137.1:8000` |
   | `SHELFLIFE_API_KEY` | 和 Server 相同的金鑰 |

   查詢 ID：在啟動 Bot 之前，先傳一則訊息給 Bot（群組請傳 `/help`），再用瀏覽器開啟 `https://api.telegram.org/bot<Token>/getUpdates`，`chat` 裡的 `id` 就是。群組 ID 是負數。

4. 複製 `config/paddle.env.example` 為 `~/medicine-ocr/paddle.env`，填入相同的 `OCR_SHARED_KEY`。
5. 把 `config/` 的 `medicine-paddle.service`（OCR）與 `medicine-ocr.service`（Bot）放到 `~/.config/systemd/user/`。限制設定檔的權限，再啟動兩個服務：

   ```bash
   chmod 600 ~/medicine-ocr/jetson.env ~/medicine-ocr/paddle.env
   systemctl --user daemon-reload
   systemctl --user enable --now medicine-paddle.service medicine-ocr.service
   ```

6. 查看 OCR 服務的紀錄，看到 `OCR ready on 127.0.0.1:8765` 就是啟動成功：

   ```bash
   journalctl --user -u medicine-paddle.service -n 20
   ```

   如果啟動失敗，可以先停止服務，改用手動方式查看錯誤訊息：

   ```bash
   systemctl --user stop medicine-paddle.service
   cd ~/medicine-ocr
   set -a; . ./paddle.env; set +a
   ./run-paddle.sh ocr_service.py
   ```

7. 在 Telegram 傳 `/help` 給 Bot，有回覆指令說明就完成了。

## 操作方式

每次使用前，先啟動 Server，並確認 Nano 上的兩個服務都在執行：

```bash
systemctl --user status medicine-paddle.service medicine-ocr.service
```

1. 用 `/diet` 設定過敏與正在服用的藥，例如「大豆過敏」。
2. 建立庫存：私人聊天直接傳包裝照片；群組先傳 `/ocr`，再回覆 Bot 的訊息並附上照片。Nano 辨識一張約需 1 分鐘。
3. 核對 Bot 回覆的品名、效期、成分與警告。正確就按「存入」，有錯就按「修改」，不要就按「取消」。
4. 用 `/list` 查看庫存，用 `/ask` 打字提問，用 `/med` 設定吃藥提醒。到時間收到提醒後，按「已服用」打卡。

| 指令 | 功能 |
|---|---|
| `/ocr` | 拍照辨識，確認後按「存入」 |
| `/list` | 查看、修改、刪除庫存 |
| `/expiring` | 已過期、14 天內過期與快用完的品項 |
| `/ask` | 打字提問，例如「庫存內有什麼不能吃的」 |
| `/diet` | 設定過敏、飲食禁忌與正在服用的藥 |
| `/med` | 設定吃藥提醒，例如「08:00 降血壓藥」 |
| `/today` | 今天的藥與補打卡 |
| `/clear` | 清空庫存 |
| `/help` | 使用說明 |

## 重現實驗

除了量測 Nano 的部分，以下指令都在根目錄執行。

| 實驗 | 指令 |
|---|---|
| Server 正確率、延遲、一致性（先啟動 Server，並設定相同的 `SHELFLIFE_API_KEY`） | `.\.venv\Scripts\python.exe scripts\eval.py` |
| 換句話問（同樣要先啟動 Server） | `.\.venv\Scripts\python.exe scripts\paraphrase_eval.py output.json` |
| 過敏原、提醒與斷線的自動測試（不需要 Server） | `.\.venv\Scripts\python.exe scripts\test_safety_rules.py` |
| 許可證字號雜訊測試 | `.\.venv\Scripts\python.exe scripts\license_noise_eval.py output.json` |
| 官方外盒圖比對（第一批） | `.\.venv\Scripts\python.exe scripts\score_box.py results\tfda_box` |
| 官方外盒圖比對（第二批） | `.\.venv\Scripts\python.exe scripts\score_box.py results\tfda_box\round2` |
| 實拍照片的信心分流 | `.\.venv\Scripts\python.exe scripts\score_photos.py results\tfda_box\photos` |
| 整理 Nano 量測結果 | `.\.venv\Scripts\python.exe scripts\edge-bench\parse_bench.py results\edge_bench results\edge_bench\tegrastats.log` |

在 Nano 上重新量測：把 `scripts/edge-bench/` 放到 `~/medicine-ocr/edge-bench/`，把自己的測試照片（`.jpg`）放到其中的 `bench_photos/`，再執行 `sh ~/medicine-ocr/edge-bench/edge_bench.sh`。

## 常見問題

| 情況 | 處理方式 |
|---|---|
| Bot 沒有回應 | 用 `systemctl --user status medicine-ocr.service` 查看狀態，並確認聊天室 ID 已填入 `jetson.env` |
| 拍照後顯示無法處理圖片，或等待很久 | 用 `free -h` 查看記憶體，不足時執行 `systemctl --user restart medicine-paddle.service` |
| OCR 服務顯示 `Missing installed PaddleOCR model` | 中文模型還沒下載，請執行「安裝與啟動 Edge」步驟 2 的指令 |
| Nano 連不到 Server | 確認兩台在同一個網路、`SHELFLIFE_SERVER` 的 IP 正確，以及防火牆已允許 |
| Server 回傳 401 | 兩端的 `SHELFLIFE_API_KEY` 不同 |
| `model_ready` 是 `false` | 確認 Ollama 已啟動，並執行過 `ollama pull qwen3:8b`，再重新啟動 Server |

## 注意事項

- 本系統只供學習與展示，不能取代醫師或藥師的建議。規則表尚未經藥師審核。
- 不要公開 `jetson.env`、`paddle.env` 與 Server 金鑰。
- 藥品資料來自食藥署開放資料（[9123](https://data.gov.tw/dataset/9123)、[9117](https://data.gov.tw/dataset/9117)），英文辨識模型來自 [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR)。
