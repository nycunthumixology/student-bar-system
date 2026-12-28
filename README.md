# 學生酒吧點餐與庫存管理系統

[點單、出酒與管理員交接手冊](docs/staff-and-bar-guide.md)（帳號版，含首次升級與救援步驟）

作者：Jeff Lin

Python + FastAPI + PostgreSQL 後端，原生 HTML/CSS/JavaScript 前端，WebSocket 即時更新。
部署於 Railway。

## 專案結構

```
Procfile           # Railway/Heroku 啟動指令
railway.toml       # Railway 部署設定
init_db.py         # 部署後手動執行的資料表初始化腳本
cleanup_test_orders.py   # 一次性：清除測試訂單與歷史資料，依庫存異動紀錄加回庫存（預設只盤點，--execute 才刪）
backfill_history_notes.py # 一次性：把已結算日子的備註補回 historical_orders.notes
set_drink_prices.py      # 一次性：批次設定酒單價格
export_recipes.py        # 唯讀：把酒單／酒譜／原料匯出成 CSV 到 exports/（只做 SELECT）
check_business_day_shift.py # 唯讀：列出改成凌晨 5 點換日後，營業日會變的訂單
backend/
  main.py          # FastAPI 進入點（含 WebSocket 端點、靜態檔掛載）
  database.py      # SQLAlchemy 連線（讀 DATABASE_URL）與資料表初始化
  schema.sql       # 資料表結構（PostgreSQL）
  models.py        # Pydantic 模型
  seed_data.py     # 酒吧真實菜單（飲品/原料/配方），會先清空再寫入
  update_recipes.py # 只更新原料與配方，保留訂單（營運中改配方用這支）
  inventory.py     # 配方庫存連動（下單扣料/取消退料/補貨警示），寫庫存異動紀錄
  substitutions.py # 換酒：可替換群組的規則、點單驗證、每杯換酒紀錄
  summary.py       # 每日結算：彙總寫進 daily_summary，原始訂單存 historical_orders
  revenue.py       # 營業額：後台「今日營業額」與每日結算共用的算法
  reorder.py       # 補貨計算：每晚用量、安全庫存、補貨點、EOQ
  stock_moves.py   # 非營業使用／進貨／盤點調整（庫存異動登錄與原料編輯共用的唯一入口）
  purge.py         # 刪除一批訂單（可選加回庫存）；後台刪除營業日與 cleanup 腳本共用
  day_delete.py    # 後台「刪除營業日」：預覽、檢查、刪除、刪除紀錄
  delays.py        # 延後出酒，以及扣掉延後之後的逾時計時基準
  order_log.py     # 訂單事件紀錄（誰在什麼時候按了什麼）
  scheduler.py     # 每天 05:01 結算前一個營業夜的排程
  business_day.py  # 營業日（凌晨 5 點換日）的唯一定義，全系統共用
  ws.py            # WebSocket 連線管理
  routers/
    drinks.py      # 飲料 API
    ingredients.py # 原料庫存 API
    orders.py      # 訂單 API
    recipes.py     # 配方 API
    stats.py       # 後台儀表板統計 API
    history.py     # 歷史數據 API
    substitutes.py # 換酒：可替換群組管理、各飲品可換的選項
    reorder.py     # 補貨建議 API（唯讀）
    staff.py       # 工作人員名單 API
    stock_movements.py # 庫存異動登錄 API
frontend/
  index.html       # 角色選擇首頁
  waiter.html      # 服務生：待送達佇列（置頂）、購物車式點餐、標記付款、修改／取消
  bar.html         # 吧台：新訂單／製作中兩欄佇列（可展開分項處理）、Andon 超時
  manager.html     # 後台：今日 KPI、熱門品項、超時訂單、訂單總覽、
                   #       庫存警示，以及飲品／原料／配方管理
  history.html     # 歷史數據：每個營業日一列，點開看明細並下載原始 CSV
  css/style.css
  js/common.js     # 共用 API / WebSocket 工具
  js/waiter.js  js/bar.js  js/manager.js
```

## 環境變數

所有設定都從環境變數讀取，程式碼裡不含任何密碼或連線字串。

| 變數 | 必填 | 說明 |
|---|---|---|
| `DATABASE_URL` | ✅ | PostgreSQL 連線字串。Railway 的 Postgres 服務會自動提供 |
| `PORT` | — | 由 Railway 注入；本機不設定時 uvicorn 用預設埠 |
| `APP_TIMEZONE` | — | 顯示用時區，預設 `Asia/Taipei` |
| `SQL_ECHO` | — | 設為 `1` 會把實際送出的 SQL 印到 log，除錯用 |

## 本機開發

需要一個本機或遠端的 PostgreSQL（不再支援 SQLite）。

```bash
pip install -r requirements.txt
createdb studentbar
export DATABASE_URL=postgresql://postgres@127.0.0.1:5432/studentbar
python init_db.py --seed        # 建立資料表並寫入菜單資料
uvicorn backend.main:app --reload
```

Windows 的 `set` 和 bash 的 `export` 不一樣，環境變數要這樣設（和後面的
指令要在**同一個視窗**執行，關掉視窗就失效）：

```bat
REM 命令提示字元 (cmd)
set DATABASE_URL=postgresql://postgres@127.0.0.1:5432/studentbar
```

```powershell
# PowerShell
$env:DATABASE_URL = "postgresql://postgres@127.0.0.1:5432/studentbar"
```

cmd 的 `set` 前後不要有空白、不要加引號，密碼裡若有 `%` 要寫成 `%%`。

### 從自己的電腦連 Railway 的資料庫

要對線上資料庫跑 `init_db.py` 或 `update_recipes` 時，`DATABASE_URL` 要填
Railway Postgres 服務的**公開**連線字串 `DATABASE_PUBLIC_URL`（主機長得像
`xxx.proxy.rlwy.net`）。`postgres.railway.internal` 只有在 Railway 的容器
內部才解析得到，從自己的電腦連會失敗。

打開 http://localhost:8000 選擇角色頁面。API 文件在 http://localhost:8000/docs。

### 跑測試

測試需要一個**可以整個清空**的資料庫，用另一個環境變數指定，和
`DATABASE_URL` 分開，避免誤刪平常在用的資料。資料庫名稱一定要含有 `test`，
不然測試會直接拒絕執行。沒設定這個變數就整批跳過。

```bash
pip install -r requirements-dev.txt
createdb studentbar_test
export TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/studentbar_test
python -m pytest
```

```bat
REM 命令提示字元 (cmd)
set TEST_DATABASE_URL=postgresql://postgres@127.0.0.1:5432/studentbar_test
python -m pytest
```

`tests/test_live_update.py` 是「畫面不用按 F5 也會自己更新」的復發防護，會開真的
瀏覽器去看吧台頁與服務生頁，所以第一次要多裝一個瀏覽器（只需要做一次）：

```bash
python -m playwright install chromium
python -m pytest tests/test_live_update.py -v    # 約一分半鐘
```

動到連線、輪詢、畫面更新的程式之前與之後都要跑這一份，規則寫在 `CLAUDE.md`。
結果裡出現 `skipped` 代表沒有測到（沒設 `TEST_DATABASE_URL` 或沒裝 Playwright），不算通過。

## 部署到 Railway

1. 在 Railway 專案裡新增一個 **PostgreSQL** 服務。
2. 在應用服務的 Variables 加上 `DATABASE_URL`，值填 `${{Postgres.DATABASE_URL}}`
   （參照 Postgres 服務，不要自己貼連線字串）。需要別的時區再加 `APP_TIMEZONE`。
3. 推上 GitHub 後 Railway 會依 `railway.toml` / `Procfile` 建置並啟動。
4. **第一次部署後手動初始化資料表**（資料表不會在啟動時自動建立）：

   ```bash
   railway run python init_db.py --seed   # 只要建表不寫菜單就拿掉 --seed
   ```

   也可以在 Railway 的 Shell 直接執行同一行指令。

## 菜單資料

`backend/seed_data.py` 存的是酒吧的真實菜單：26 款調酒（依基酒分成 GIN／
WHISKEY／VODKA／RUM／TEQUILA BASE、OTHERS、SIGNATURE）、41 項原料、95 筆配方。

```bash
python -m backend.seed_data           # 重置菜單
python -m backend.seed_data --force   # 連同既有訂單一起清除
```

⚠️ 這是**重置**而非補資料：執行時會先清空 `recipes`、`drinks`、`ingredients`
再寫入。因為 `order_items` 參照 `drinks`，資料庫裡若已有訂單，腳本會中止並要求加
`--force`，避免不小心刪掉營業資料。

### 營運中更新配方

已經在收單、只是要改配方或原料時**不要**跑 `seed_data`，改用：

```bash
python -m backend.update_recipes --dry-run   # 先看會做哪些變更
python -m backend.update_recipes             # 實際更新
```

它只動 `ingredients` 與 `recipes`，訂單與歷史紀錄都保留，而且可以重複執行。

### 單位

液體一律以 **ml** 記錄用量與庫存，不換算成瓶數。進貨時用
`1 瓶 = 700 ml`、`1 罐 = 330 ml`、`1 顆蛋白 = 30 ml`（`seed_data.py` 的
`BOTTLE_ML` / `CAN_ML` / `EGG_WHITE_ML`）把數量換成 ml 填進庫存即可。
非液體維持原本單位：薄荷／紫蘇以「束」、檸檬以「顆」、奶蓋粉以「包」、
冰塊以「公斤」。

「顆」沒有通用換算（檸檬 1 顆不是 30 ml），所以 `update_recipes.py` 的
`PER_INGREDIENT_ML` 是逐項指定的，不要把它改成「顆 → ml」的通用規則。

### 換算估值

酒譜寫「1 吧匙」「7 dash」「3 drop」「top」這類非 ml 的量法時，存進資料庫的
ml 只是估值。這種列在 `MENU` 裡用 `est("1 吧匙")` 標記，會寫進
`recipes.note`，經理後台的配方管理有一欄「備註」顯示它。日後要校正份量，
先看有這個註記的幾列就好。

經理在後台改動某一列的用量後，那列的註記會自動清掉（數字已經不是換算來的了）；
沒動到的列註記保留。

配方數字來自吧台實際出杯量。其中 Boston Sour 與兩款 SIGNATURE 特調還沒拿到
實際配方，`MENU` 裡標了 `TODO`，數字是舊的假設值換算成 ml，
拿到配方後直接改 `MENU` 再跑一次 `update_recipes` 即可。

售價寫在 `MENU` 裡但**尚未進資料庫**（`drinks` 表沒有 `price` 欄位），
之後要加價格／營收功能時可直接取用。

店內桌號為 1–13，設定在 `frontend/js/common.js` 的 `TABLE_COUNT`。

部署注意事項：

- `railway.toml` 固定 `numReplicas = 1`。WebSocket 的連線清單放在單一程序的記憶體中，
  開多副本會讓推播只送到其中一台；要水平擴充得改用 Redis pub/sub 之類的外部通道。
- 健康檢查指向 `/api/health`。
- 時間欄位在資料庫一律以 `TIMESTAMPTZ` 存 UTC，API 回傳帶時區位移的 ISO-8601
  字串（例如 `2026-08-14T20:05:00+08:00`），前端據此計算 Andon 超時，
  因此瀏覽器在哪個時區都不會算錯。

## 資料表

| 資料表 | 欄位 |
|---|---|
| drinks | id, name, category, is_available |
| ingredients | id, name, unit, current_stock, reorder_point（手動補貨點，已停用、保留不刪）, is_unlimited, substitute_group_id |
| substitute_groups | id, name（換酒的可替換群組） |
| order_item_substitutions | order_item_id, from/to_ingredient_id, from_name, to_name, quantity, unit（每杯換了什麼，名稱是快照） |
| stock_movements | ingredient_id, ingredient_name, unit, quantity（正加負減）, kind, group_id, order_item_id, note, created_at, purpose（庫存異動紀錄） |
| recipes | drink_id, ingredient_id, quantity_needed |
| daily_summary | business_date, total_orders, drinks_sold, avg_prep_minutes, max_wait_minutes, overdue_orders, edit_rate, unpaid_orders, top_drinks |
| historical_orders | business_date, order_id, table_number, items, item_count, quantity, status, placed_at, started_at, completed_at, delivered_at, payment_status, payment_completed_at, is_modified, modify_count |
| order_groups | id, table_number, status, payment_status, payment_completed_at, edit_count, placed_at, started_at, completed_at, delivered_at |
| order_items | id, group_id, drink_id, quantity, special_request, status, unit_price, stock_logged |

`edit_count` 記錄服務生修改該筆訂單的次數，作為輸入錯誤率的量測依據。
新增欄位時要同時登記到 `database.py` 的 `_MIGRATIONS`，既有的資料庫執行
`python init_db.py` 才會一起升級。

## 一張訂單多品項

一張訂單（`order_groups`）可以包含多個品項（`order_items`），同一桌點不同飲料
只要送出一張訂單。

- **服務生**：選好桌號後**先選基酒分類、再選該分類的飲料**（GIN BASE → Gin Tonic），
  逐項「加入訂單」，清單裡可改數量、改特殊需求或移除，
  確認後整張送出。同一款飲料且特殊需求相同會自動合併數量。
  分類來自 `drinks.category`，顯示順序定在 `common.js` 的 `CATEGORY_ORDER`
  （API 是字母序，點單時依基酒排比較好找）；不在清單裡的分類照字母接在後面，
  所以後台新增分類也不會漏掉。
  數量用 −／＋ 加減器（最小 1），「送出訂單」要車內有品項才可點，
  且與「加入訂單」分置上下兩端、顏色不同，降低誤觸。
  版面是左邊點餐、右欄上為**待送達佇列**（送酒是服務生的工作）、下為本場訂單；
  手機單欄時待送達排最前面。吧台一標記完成，待送達就即時出現，送到桌邊後按
  「已送出」切成已送達，標題徽章顯示待送達張數。
  本場訂單：未付款排最上面並有藍色標示條，已付款且已送達的
  縮成一行，點一下才展開品項。
- **吧台**：兩欄佇列（新訂單、製作中），一張訂單一張卡片，卡片內列出所有品項。
  點按鈕推進整張訂單；需要分開做時展開卡片，對個別品項單獨切換狀態。
  吧台做到「完成製作」為止，之後就離開吧台畫面。
- **狀態與時間戳記在訂單層級**。訂單狀態一律取**最落後的品項**：三杯裡有一杯
  還沒開始做，整張訂單就還是新單，全部做完才算完成。這樣 Andon 計時不會虛報。
- 庫存以整張訂單為單位結算：任一品項的原料不足就整張拒收，不會只扣一半。

### 桌號

桌號在資料庫裡是**文字**不是數字，因為除了「1」~「13」還要能存
「吧台」「站位」「外帶」（三者依序排在桌 1 之前）。顯示時用 `common.js` 的
`tableLabel()`：純數字加「桌」字，其餘原樣輸出。要增減選項改 `common.js` 的
`TABLE_COUNT` 與 `NON_TABLE_SEATS` 即可，後端只檢查非空與長度，不寫死允許清單。

`daily_summary` 沒有桌號欄位（只存當日彙總），不受影響。

⚠️ 程式更新後**一定要跑 `python init_db.py`**：資料庫的 `table_number` 還停在
INTEGER 時，送出文字桌號會在 INSERT 時拋 `InvalidTextRepresentation` 變成 500。
沒跑遷移的話，服務啟動時會在 log 印出「資料庫結構待升級」警告。

訂單狀態流：`new → preparing → completed → delivered`（可 `cancelled`）；付款：`unpaid → paid`。
訂單只有在 `new` 階段可以修改或取消，取消時食材會退回庫存。

## 每日結算與歷史數據

**營業日是凌晨 5 點換日**（`APP_TIMEZONE` 當地時間，定義在 `backend/business_day.py`，
全系統共用）：週五 19:00 開店、收尾拖到週六 01:30 的單，都算週五那個營業日。
服務生頁的清單、後台 KPI、每日結算、`cleanup_test_orders.py --date` 都用這一個定義。

每天 **05:01** 排程會結算剛結束的那個營業夜，寫進 `daily_summary`。
當天沒有任何訂單就跳過不存，不會留下空白紀錄。歷史數據頁的「立刻結算」
則是結算目前這個營業日（重複執行會覆蓋同一天）。

儲存的欄位：日期、總訂單數、總售出杯數、營業額、平均製作時間、最長等待時間（下單到
送達）、超時訂單數、訂單修改率、未付款數、各飲品售出數量。

**營業額**（`daily_summary.revenue`，也是後台最上方的「今日營業額」）兩邊用同一個
函式（`backend/revenue.py`），數字一定一致：
- 只算該營業日、**已付款**的訂單；整張取消的不算，單杯取消的那杯也不算
- 金額 = 每杯下單當下的售價快照 × 杯數。修改訂單會整組換成新內容並重抓售價，
  所以補收或找零後的金額就反映在裡面
- 沒定價的杯算不進去，後台會另外顯示「另有 N 杯未定價未計入」
- 這個欄位出現之前結算的日子是空的（歷史頁顯示「－」），不回頭重算

後台原本的「未付款」格改成「今日營業額」；未付款筆數仍顯示在訂單總覽上方的
統計列，每筆訂單的付款欄也標著已付款／未付款。最多保留 **90 個
營業日**，寫入新紀錄後會把超出的最舊紀錄刪掉。

結算不會刪除任何訂單，原始紀錄完整保留。儀表板的「訂單總覽」與 KPI 只統計
**本營業日**的訂單（`GET /api/orders?today=true`），所以跨過午夜後畫面自然歸零。
吧台與服務生頁面不加這個條件，跨夜還沒做完的訂單才不會從佇列消失。

### 原始訂單紀錄

彙總統計之外，結算時也會把當日**每一筆訂單**另存一份到 `historical_orders`，
供事後自行計算彙總統計沒有涵蓋的指標（90 百分位等待時間、每小時訂單量等）。
欄位：日期、訂單 id、桌號、品項清單（`items`，例如 `Negroni x2 | Gin Tonic x1`）、
品項數、總杯數、狀態、四個階段時間戳、付款狀態與付款時間、是否曾被修改、修改次數。
一張訂單一列，品項寫在同一筆記錄的 `items` 欄位裡。

`status` 不在原始需求裡，但少了它就分不出「已取消」和「結算當下還沒做完」，
算平均等待時間時會把取消的單算進去，所以一併保留。

`historical_orders` 與 `daily_summary` 保留同樣的 90 個營業日，裁切時同步刪除，
不會出現有原始紀錄卻沒有彙總的孤兒資料。

在歷史數據頁展開任一天，點「下載 CSV」即可取得該日原始紀錄。CSV 的時間欄位是
`APP_TIMEZONE` 當地時間的 `YYYY-MM-DD HH:MM:SS`，並帶 UTF-8 BOM，Excel 開啟
中文品名不會亂碼，pandas 也能直接解析。

相關 API：

```
GET  /api/history                    所有歷史營業日（新的在前）
GET  /api/history/{date}             單一營業日
GET  /api/history/{date}/orders.csv  該日原始訂單紀錄（CSV 下載）
POST /api/history/settle             立刻結算今天（重複執行會覆蓋同一天）
```

後台儀表板右上角的「查看歷史數據」進入 `/history.html`，點任一營業日可展開
當日明細與熱門飲品前三名。

服務若在 05:01 前後重啟就會錯過排程，因此**啟動時會自動補結算**兩種情況的過去日期：

- 有訂單但沒有彙總紀錄（錯過排程）
- 有彙總但沒有原始訂單紀錄（那天是加入 `historical_orders` 之前結算的）

原始訂單一直留在 `order_groups` / `order_items` 裡，所以重跑一次就能補齊。
若該日的訂單已不在資料庫（例如當初就沒有留存），則無法還原，歷史頁會標示那天不提供 CSV 下載。

### 刪除營業日

歷史數據頁每個營業日右邊有「刪除」按鈕，刪除**那個營業日（凌晨 5 點換日）的全部資料**。
會動到的資料表：

| 資料表 | 動什麼 |
|---|---|
| `order_groups`、`order_items`、`order_events` | 刪掉那天的訂單、品項、事件紀錄 |
| `order_delays` | 刪掉那些訂單的延後出酒紀錄 |
| `order_item_substitutions` | 刪掉那些訂單的換酒紀錄 |
| `stock_movements` | 刪掉那些訂單的庫存異動紀錄（之後補貨計算就不含那一天） |
| `historical_orders`、`daily_summary` | 刪掉那天的結算紀錄 |
| `ingredients` | **只有選「加回庫存」時**，依紀錄把淨扣除量加回 `current_stock` |
| `business_day_deletions` | 新增一筆刪除紀錄（歷史數據頁下方可以查看） |

防誤刪：
- 確認視窗先列出訂單數、杯數、營業額，以及選加回時會加回哪些原料、各多少。
- 一定要自己選「測試資料：刪除並把這些訂單用掉的庫存加回」或
  「真實營業資料：只刪紀錄，庫存不變」，沒有預設。
- 要手動輸入那天的日期才按得下「確定刪除」；後端也會再比對一次。
- 視窗裡有「下載這天的資料（CSV）」可以先備份。
- 這天還有未完成的訂單（新訂單、製作中、待送達），或是目前正在營業的營業日，不能刪。
- 全部在同一個 transaction，任何一步失敗就整個不算。

刪除與加回庫存的實作在 `backend/purge.py`，和 `cleanup_test_orders.py` 共用同一套。

⚠ **後台沒有登入或權限控管**：任何人打開後台或歷史數據的網址就能刪除營業日。

## 主檔管理（後台儀表板）

飲品、原料、配方都可以在後台儀表板直接新增／編輯／刪除，改動會透過 WebSocket
即時同步到其他頁面（例如新增飲品後，服務生的點餐選單會自動更新）。

刪除的連帶影響：

- 刪除飲品或原料時，`recipes` 設了 `ON DELETE CASCADE`，關聯的配方會一併移除。
- **已有訂單紀錄的飲品無法刪除**（回 409），以免破壞既有訂單；請改用「停售」下架。

### 無限制供應的原料

當天現買、不會缺貨的原料（柳橙汁、檸檬、薄荷、蛋白…）可以在原料管理勾選
**無限制供應**（`ingredients.is_unlimited`）。勾選後：

- 下單**不扣庫存**，也不會因為庫存不足擋下訂單
- 不進庫存警示，不會讓任何飲品變成缺料
- 配方照舊保留，`recipes` 的資料完全不動
- 原料列表顯示「無限制」徽章，庫存顯示「—」，並集中放在列表下方

實作上在 `inventory.py` 計算用量時（`usage_for`，以及舊訂單退料用的 `_RECIPE_SQL`）
跳過 `is_unlimited` 的原料，扣料、退料、缺料檢查三件事一起生效；換酒換上的牌子
如果是無限制供應，一樣不扣。

`current_stock` 的數字**仍然留在資料庫裡**，編輯時只是把輸入框
停用。取消勾選就接回原本的值，並提示「無限制期間沒有記錄扣庫存，請重新盤點」
——那段期間的消耗沒有被記錄，數字一定是舊的。

之後做補貨點／EOQ 分析時**預設排除** `is_unlimited` 的原料（它們沒有有意義的
消耗紀錄）。`GET /api/ingredients` 是 `SELECT *`，回傳已經包含這個欄位。
歷史結算與 CSV 匯出只處理訂單、不輸出原料，格式不受影響。

### 換酒（可替換群組）

客人點 Gin Fizz 想指定 Bombay，就把配方裡的「琴酒」換成「Bombay」。
配方照舊指向通稱「琴酒」，不用改名、不用改配方；各牌子另外建成原料，
再和通稱放進同一個**可替換群組**。

**怎麼新增牌子並加入群組**（後台儀表板 → 原料管理）：

1. 「可替換群組（換酒）」區塊輸入群組名稱（例：琴酒類）→ 新增群組。
2. 在原料新增表單填牌子（例：Bombay，單位 ml，庫存），右邊的下拉選「琴酒類」→ 新增原料。
3. 通稱「琴酒」本身也要放進群組：在它那一列按「編輯」，下拉選「琴酒類」→ 儲存。
4. 完成後群組區塊會列出成員：琴酒類　Bombay（ml）、琴酒（ml）。

規則（前後端共用 `substitutions.py` 的同一條查詢）：

- 配方裡的原料 X 屬於某個群組，就能換成**同群組、同單位**、而且**不在這杯配方裡**的其他原料。
- 用量照原酒譜（琴酒 50 ml → Bombay 50 ml），不處理價差，售價不變。
- 缺貨的牌子在換酒選單裡照樣列出、標「（缺貨）」，但不能選；真的不夠時下單回 409。
- 不合規則的換酒（不同群組、不同單位、同一原料換兩次…）後端一律 400，不相信前端。

點單流程：服務生選好飲料，配方裡有可換的原料時會出現「🔁 換酒」鈕，展開後每個
可換的原料一個下拉，第一項是「原酒譜」。加入購物車後，換過的那一杯在購物車裡
仍可改選別支或改回原酒譜。吧台卡片、服務生的訂單、後台訂單總覽都會用藍色的
「🔁 換酒：琴酒 → Bombay」標出來。

- **下單時選的換酒不算修改**；下單後用「修改訂單」改了換酒（含改回原酒譜）才算，
  `edit_count` +1，計入訂單修改率。
- 結算寫進 `historical_orders.notes`，和備註接在一起，例如
  `Gin Fizz：少冰；換 琴酒→Bombay`、`Gin Fizz：換 琴酒→Bombay`。品名後面用全形冒號；
  改版前已經結算的日子仍是半形「:」，沒有回頭改寫。
- 換酒紀錄存的是名稱快照：之後刪掉群組或原料，已成立的訂單仍顯示當初換了什麼。
  刪除群組不會刪掉裡面的原料，只是它們不能再互相替換。

### 庫存異動紀錄

每一次庫存數字的變動都會在 `stock_movements` 記一筆：原料、數量（負數扣、正數加）、
類型、關聯的訂單（`group_id`）與杯（`order_item_id`）、時間、備註：

| kind | 意思 | 誰寫的 |
|---|---|---|
| `sale_deduct` | 營業扣除（下單、修改訂單後重扣） | 下單時自動 |
| `cancel_return` | 取消加回（取消訂單、單杯取消、修改訂單前先退回舊品項） | 取消／修改時自動 |
| `non_sale_use` | 非營業使用（`purpose`：`after_service` 營業後社員用酒／`other` 社課／其他時段使用） | 後台登記 |
| `purchase` | 進貨 | 後台登記 |
| `stock_adjust` | 盤點調整（記的是「盤點數字 − 原本庫存」的差額，沒差也記一筆 0） | 後台登記 |

#### 後台登記：非營業使用、進貨、盤點調整

後台最上方的「庫存異動登錄」：選原料 → 選類型 → 輸入數量 → 備註（選填）→ 送出，
按鈕做大，收店後、社課後用手機登記也好按。

- **非營業使用**：輸入用掉多少，庫存扣掉這個量。一定要選用途（不預設）：
  「營業後社員用酒」或「社課／其他時段使用」。系統還沒有任何營業夜時不能選前者。
  用量超過目前庫存會擋下，請先用盤點調整修正。
  - 也可以改填**剩下多少**（和「用掉多少」二選一，填了一欄另一欄就不能填；單位一樣可選 ml 或瓶）。
    送出前畫面會顯示換算，例如「系統目前 715 ml，剩 500 ml → 記為用掉 215 ml」。
    後端用送出那一刻的系統庫存重新算（用掉 = 系統庫存 − 剩下），存成一般的非營業使用，
    備註自動加上「剩餘 500 ml 換算」。剩下的大於或等於系統庫存時擋下，請改用盤點調整或進貨。
- **進貨**：輸入買了多少（原料的單位；有填每瓶容量的可以選「瓶」），庫存加上這個量。
- **盤點調整**：輸入盤點後的實際數量，系統算出差額並記錄。

原料管理的「編輯」也可以直接改庫存數字，但改了就一定要選原因（不預設，沒選不能存），
非營業使用還要選用途。兩個入口在後端都呼叫 `backend/stock_moves.py` 的同一個函式，
規則與寫進異動紀錄的內容完全一樣。改版前沒有紀錄、也沒有畫面在用的
`PATCH /api/ingredients/{id}/stock` 已經拿掉，現在改庫存一定會留下紀錄。
（新增原料時填的初始庫存不算異動，不記。）

**取消和修改時，加回的量照這張表記下的實際扣除量**，不拿現在的配方重算：
下單後改了配方、或這杯換過酒，加回的都是當初真正扣掉的那支、那個量。
每杯只加回「扣除 − 已加回」的淨額，所以單杯取消後再整張取消，料只會加回一次。

紀錄上線之前成立的舊訂單（`order_items.stock_logged` 是空的）沒有扣料紀錄可查，
退料時退回依目前配方計算，但已經取消過的杯子會跳過，同樣不會加回兩次。

結算不會刪除 `stock_movements`、`order_item_substitutions`，也不會刪除訂單；
`cleanup_test_orders.py` 刪測試訂單時，會先依庫存異動紀錄把這些訂單淨扣的料
加回庫存，再一起刪掉它們的庫存異動紀錄與換酒紀錄，全部在同一個 transaction 裡。
升級前的舊訂單沒有扣料紀錄，不會加回（盤點時會列出杯數）。

## 補貨建議

後台「補貨建議」區塊每個原料一列，算出安全庫存、補貨點與建議一次買幾瓶。
目前是骨架：要累積夠多個營業夜的紀錄才會真正有用。

**每晚用量 = 營業扣除 − 取消加回 + 非營業使用**（庫存異動紀錄 `stock_movements`），
進貨與盤點調整不算用量。「營業夜」是有營業扣料紀錄的營業日（凌晨 5 點換日）。

- 營業扣除、取消加回依發生時間歸到營業夜。
- 非營業使用依登記時選的用途歸類：
  - **營業後社員用酒**：算進最近一次已經過去的營業夜。週五營業後的用酒，
    不論週六凌晨登記，還是週一、週二才補登，都算在那個週五。
  - **社課／其他時段使用**：算進**下一個營業夜**（兩次營業之間的社課算進下一次營業）。
    下一晚還沒營業之前先不算進去。
  - ⚠ **學期最後一次營業之後的非營業使用**（例如寒假前的社課），會算進**下學期第一個營業夜**，
    讓那一晚的用量看起來偏高。
- 沒在「庫存異動登錄」登記的非營業用量（試酒、打翻沒登記）算不到，數字會偏低。
- 只看有營業紀錄的晚上；沒開店的日子（例如只有社課）不算成用量 0 的一晚。
- 每個原料從它**第一次出現用量的那晚**才開始算，之後沒用到的晚上記 0
  （後來才加的牌子不會被之前的晚上拉低平均）。
- 少於 6 晚（預設，頁面上「至少幾晚才計算」可以調）顯示「資料不足（已累積 X 晚，需 6 晚）」。
- 建議每次營業前兩三天查看一次。
- 無限制供應的原料不扣庫存，不列在補貨建議裡。

**公式**（數量單位同原料，酒類是 ml）：d、σ 是最近 N 晚（預設 12，頁面可調）每晚用量的
平均與樣本標準差；L 是前置時間（營業夜）；z 依服務水準 90%／95%／99% 取 1.28／1.65／2.33。

| 項目 | 公式 |
|---|---|
| 安全庫存 SS | z × σ × √L |
| 補貨點 ROP | d × L + SS（目前庫存 ≤ ROP 就標「建議補貨」） |
| 年需求 D | d × 每年營業夜數（預設 16，頁面可調） |
| 每瓶每年持有成本 H | 每瓶單價 × 年持有成本率 |
| 經濟訂購量 EOQ | √(2 × D_瓶 × 每次訂購成本 ÷ H)，D_瓶 = D ÷ 每瓶容量 |
| 建議一次買幾瓶 | EOQ 無條件進位，至少 1 瓶 |

**要先填哪些參數**（後台 → 原料管理 → 該原料「編輯」，原料列下方的「補貨計算參數」）：

- 什麼都不填：累積滿 6 晚後就會顯示每晚用量、安全庫存、補貨點、是否該補貨
  （持有成本率 20%、前置時間 1 晚、服務水準 95% 都有預設值）。
- 要看「建議一次買幾瓶」：再填**每瓶容量、每瓶單價、每次訂購成本**三項，
  缺任何一項那欄就顯示「缺少參數」。
- 年持有成本率、前置時間、服務水準有需要再改。

計算本身是 `backend/reorder.py` 的 `compute()`，純函式，`tests/test_reorder.py` 用固定的
每晚用量驗算。

### 庫存警示（只用自動補貨點）

補貨點只有一種：上面補貨建議自動算出來的。原料管理已經沒有手動填的「補貨點」；
資料庫的 `ingredients.reorder_point` 欄位保留不刪（不動既有資料），但不再讀取、顯示或匯出。

- **目前庫存 ≤ 自動補貨點**：出現在後台「庫存警示」，原料管理該列標色；
  庫存一有變動，後端推播的 `stock_alert` 也改用同一個判斷（`inventory.stock_alerts()`）。
- **只警示，不擋訂單**。只有庫存不夠做這杯酒譜時才拒收（原本的規則，沒有改）。
- **資料不足**（營業夜不夠、算不出補貨點）的原料不警示；庫存警示下方用一行字說明有幾個。
- **無限制供應**的原料不警示、不擋單。
- 後台畫面上的庫存警示跟著補貨建議目前的設定（最近幾晚、至少幾晚）算；
  後端推播與 `GET /api/ingredients/alerts` 用預設設定（12 晚、6 晚、一年 16 晚）。
- 服務生頁與吧台頁本來就沒有「低於補貨點」的提醒，這次也沒有新增；
  服務生下單時唯一會跳出的是庫存不夠做這杯時的「庫存不足」拒收訊息。

## 認領的調酒師與延後出酒

### 認領的調酒師

後台「工作人員名單」新增名字（可停用、刪除；停用的不出現在選單，歷史紀錄存的是名字快照）。
吧台頁上方顯示「目前：○○（更換）」，名字存在那台裝置上；還沒選就按「開始製作」會先跳出
選名字的視窗。系統沒有登入，這只是「這台裝置現在誰在用」。

- 按「開始製作」時記下認領人（`order_groups.claimed_by`），卡片顯示「👤 ○○」，
  服務生頁的本場訂單、後台訂單總覽也看得到。
- 製作中的卡片有「改由我做」：把認領人換成這台裝置的人。
- 退回到新訂單時清掉認領人（卡片回到新訂單欄）；是誰做過、誰按退回，事件紀錄都查得到。

### 事件紀錄（`order_events`）

開始製作、完成、送達、取消、退回、改由別人做、延後、延後結束都會記一筆：時間、動作、誰按的、說明。
後台訂單總覽每列的「操作紀錄 → 查看」可以展開。吧台頁記那台裝置選的名字，
服務生頁沒有選名字，一律記「服務生」。認領功能之前的退回紀錄顯示「吧台（未記錄名字）」。

### 延後出酒

服務生頁的新訂單（本場訂單）和待送達卡片有「延後」：選「預計送酒給客人的時間」
（+20／+30／+45 分鐘，或自己選時間）。規則在 `backend/delays.py`：

| | 新訂單 | 待送達 |
|---|---|---|
| 可以選的時間 | 20 分鐘以後 | 任何未來的時間 |
| 自動恢復 | 預計送酒前 20 分鐘 | 預計送酒時間到 |
| 上限 | 這個營業日（凌晨 5 點換日） | 同左 |

- 延後期間卡片顯示「⏸ 延後至 21:30 出酒」，逾時計時與變紅都暫停；服務生頁另有「⏩ 繼續」可以提前結束。
  吧台頁只顯示標籤，延後中的新訂單排到新訂單最後面。
- 吧台可以照常「開始製作」延後中的單（客人提早回來），延後自動結束；
  待送達按「已送出」、或訂單取消，也會自動結束。
- 恢復之後逾時**從 0 重新計時**：延後期間、以及延後前已經等的時間都不算。
- 延後標籤消失時，預計出酒時間會**寫進備註**，例如「藍衣服外國人」→「藍衣服外國人 (21:30出酒)」
  （沒有備註就是「(21:30出酒)」）。開始製作、送達、取消、以及時間到自動恢復時寫入；
  按「⏩ 繼續」代表客人回來了，不寫。系統寫入的不算服務生修改訂單。
- **誤按後退回會接回延後**：延後中的新訂單被誤按「開始製作」、或延後中的待送達被誤按「已送出」，
  退回時延後會接回去（同一個出酒時間，新訂單一樣在出酒前 20 分鐘才恢復計時），
  剛寫進備註的出酒時間也會拿掉。恢復計時的時間已經過了就不接回，照常計時。
- 下單、開始製作、完成、送達的時間戳**一律不改**，報表與 CSV 用的都是原始時間。
- 每次延後與恢復都寫進事件紀錄；時間到自動恢復的那一筆由排程每分鐘補記（記成實際恢復的時間）。

**哪些統計扣掉了延後**：

| 項目 | 扣掉延後？ |
|---|---|
| 吧台／服務生卡片的「已等 N 分」與變紅、吧台的超時提示卡 | 扣 |
| 後台 KPI「超時訂單」、超時訂單清單、訂單總覽整列標紅 | 扣 |
| 每日結算 `daily_summary.overdue_orders`（新訂單、待送達兩站） | 扣（只影響改版後結算的日子，已存的不重算） |
| 平均製作時間（開始→完成；製作中不能延後） | 不扣，本來就不受影響 |
| 最長等待時間（下單→送達）、卡片上的「總等 N 分」 | 不扣，用原始時間戳 |
| `historical_orders` 與 CSV 的各階段時間 | 不扣，原始時間戳 |

## Andon 超時門檻

| 狀態 | 計時起點 | 預設門檻 | 在哪一頁警示 |
|---|---|---|---|
| 新訂單（未開始製作） | `placed_at` | 20 分鐘 | 吧台 |
| 製作中 | `started_at` | 10 分鐘 | 吧台 |
| 待送達（完成未送出） | `completed_at` | 10 分鐘 | 服務生 |

警示跟著負責的人走：做酒的兩段在吧台頁，送酒的那一段在服務生頁。

超時的卡片會變紅，吧台頁另外會在角落跳出小提示卡（沒有聲音）；後台儀表板的訂單總覽也會把該列整列標紅。
要調整門檻請同時改 `frontend/js/common.js` 的 `ANDON_THRESHOLDS` 與
`backend/routers/stats.py` 的 `ANDON_THRESHOLDS`（前者管前端標示，後者管
後台儀表板的超時清單與 KPI）。

## 統計口徑變更

會讓報表數字前後不可直接比較的改動記在這裡。**歷史資料一律不修改**：
`historical_orders`、`daily_summary` 與 CSV 欄位都維持原樣，
變更只影響生效日之後新建立的資料。

| 生效日 | 變更內容 | 提出者 | 影響的統計口徑 |
|---|---|---|---|
| 2026-10-29（部署日） | 服務生端移除數量選擇，**一杯酒就是一張訂單**，新單的 `quantity` 恆為 1；同一桌點多杯會建立多張單 | 現場工作人員 | `total_orders` 變多；`drinks_sold`（總杯數）不變；`avg_prep_minutes`、`max_wait_minutes`、`edit_rate` 的分母變大，與 10/16 之前的資料不可直接比較 |
| 部署日（待補） | **延後出酒**：超時判斷扣掉延後（恢復後從 0 重新計時） | 吧台問卷 | `daily_summary.overdue_orders` 不再把延後中的等待算成超時，筆數可能下降；時間戳與其他欄位不變 |
| 部署日（待補） | **全系統統一營業日**：每日結算、後台 KPI、`cleanup_test_orders.py --date` 都改用凌晨 5 點換日（台北時間，`backend/business_day.py`）；結算排程由 23:59 改為 05:01 結算前一個營業夜 | 店主 | 只影響 00:00–08:00（台北）下的單：以前依連線時區被分到 UTC 或台北的日曆日，現在歸到前一個營業夜。19:00–22:00 營業時段的單分桶不變。**已存的結算與歷史訂單不重算**；部署前先跑 `check_business_day_shift.py` 確認哪些訂單會變 |
| 部署日（待補） | 服務生頁改以**營業日**（凌晨 5 點換日）篩選顯示，前一營業日的單不再長期停留在畫面上 | 店主 | **只影響畫面，不影響任何統計**：每日結算仍用自然日 `placed_at::date`，`daily_summary` 與 `historical_orders` 的口徑完全不變。兩者在 00:00–05:00 會不一致，但那段時間不營業 |
| 部署日（待補） | 訂單**建立時就是已付款**（客人在櫃檯付完錢才點單），建單與標記付款在同一個 transaction；吧台只顯示已付款的單 | 店主 | 新資料的 `payment_completed_at` 與 `placed_at` 幾乎相同，兩者差值（客人多久後才結帳）**不再具有分析意義**；`daily_summary.unpaid_orders` 新資料恆為 0。舊資料的付款時間仍晚於下單時間，差值照舊有意義。CSV 欄位沒有變動 |
| 2026-10-27 | 吧台／外帶／站位的訂單可由吧台一鍵「完成並送出」 | 現場工作人員 | 這類訂單的 `completed_at` 與 `delivered_at` 幾乎同時；CSV 新增推導欄 `delivered_by`（不是資料表欄位） |
| 2026-10-21 | 只改桌號不再計入修改次數（`edit_count`） | 店主 | `edit_rate` 會略為下降，因為換位子不再算服務生輸入錯誤 |
| 2026-10-21 | 結算時把各品項備註存進 `historical_orders.notes` | 店主 | 新欄位，這天之前結算的日子一律是 `NULL`；其餘欄位與數字沒有變動 |
| 2026-10-16 | Andon 門檻調整為待接單 20 分、製作中 10 分、待送達 10 分 | 店主 | `overdue_orders` 的認定標準改變，門檻放寬後超時筆數會下降 |

**未修改歷史資料**：以上每一項都沒有回頭改寫任何已結算的資料。
10/16 當天及更早的訂單保持原樣（可能是一張單多品項、`quantity` 大於 1），
系統照常讀取、顯示與匯出。唯一一支會寫入歷史表的腳本是
`backfill_history_notes.py`，它只填補原本就是 `NULL` 的 `notes` 欄，
不改動任何既有數值。

### 已修正：結算的分桶日期曾經實際上是 UTC 日期

`database.py` 在建立連線時用 `SET TIME ZONE` 把連線時區設成 `APP_TIMEZONE`，
但那是**交易型指令**：連線還回連線池時的 rollback 會把它還原成伺服器預設的
UTC。改版前每日結算用 `placed_at::date` 分桶，所以實際上大多是以 UTC 日期分桶，
台北 00:00–07:59 下的單會被歸到前一天。

改版後結算、KPI、`cleanup_test_orders.py` 全部改用 `backend/business_day.py`，
SQL 自己帶 `AT TIME ZONE`，不再依賴連線的 session 時區。改版前已經結算的資料
沒有重算，口徑差異見上方「統計口徑變更」。

## 開發順序

1. 資料庫結構 + FastAPI 骨架
2. 基本 CRUD API
3. 三個角色的前端頁面
4. WebSocket 即時更新
5. Andon 超時邏輯（吧台佇列超時變紅）
6. 配方庫存連動 + Reorder Point 警示
7. 後台儀表板
