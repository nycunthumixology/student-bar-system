-- 學生酒吧點餐與庫存管理系統 資料庫結構（PostgreSQL）

-- 酒單
CREATE TABLE IF NOT EXISTS drinks (
    id           SERIAL  PRIMARY KEY,
    name         TEXT    NOT NULL UNIQUE,
    category     TEXT    NOT NULL,
    is_available BOOLEAN NOT NULL DEFAULT TRUE,
    price        INTEGER          -- 售價（NT$，整數）。未定價為 NULL
);

-- 可替換群組（換酒用）：同一群組裡的原料可以互相替換，例如「琴酒」群組裡
-- 有好幾個牌子。配方用到群組裡的任何一支，點單時就能換成同群組、同單位的
-- 其他支，用量照原酒譜。必須排在 ingredients 前面（ingredients 會參照它）。
CREATE TABLE IF NOT EXISTS substitute_groups (
    id   SERIAL PRIMARY KEY,
    name TEXT   NOT NULL UNIQUE
);

-- 原料
CREATE TABLE IF NOT EXISTS ingredients (
    id            SERIAL           PRIMARY KEY,
    name          TEXT             NOT NULL UNIQUE,
    unit          TEXT             NOT NULL,          -- 例: ml, 顆, 片
    current_stock DOUBLE PRECISION NOT NULL DEFAULT 0,
    reorder_point DOUBLE PRECISION NOT NULL DEFAULT 0, -- 低於此量觸發補貨警示
    -- 當天現買、不會缺貨的原料（柳橙汁、檸檬、薄荷、蛋白…）：
    -- 不扣庫存、不擋下單、不進補貨警示。庫存與補貨點的數字仍然保留著，
    -- 取消勾選後可以接回原本的值（但那段期間沒有記錄，需要重新盤點）
    is_unlimited  BOOLEAN          NOT NULL DEFAULT FALSE,
    -- 屬於哪個可替換群組；不屬於任何群組就是 NULL。群組被刪掉時自動變回 NULL
    substitute_group_id INTEGER REFERENCES substitute_groups (id) ON DELETE SET NULL,
    -- 補貨計算（backend/reorder.py）的參數，全部可以留空；空的用程式裡的預設值，
    -- 或視為「缺少參數」。單位：容量同 unit（酒類是 ml），金額是元
    bottle_ml        DOUBLE PRECISION,  -- 每瓶容量
    bottle_price     DOUBLE PRECISION,  -- 每瓶單價
    order_cost       DOUBLE PRECISION,  -- 每次訂購成本（運費、跑一趟的成本）
    holding_rate     DOUBLE PRECISION,  -- 年持有成本率（%），空白 = 20
    lead_time_nights INTEGER,           -- 前置時間（營業夜），空白 = 1
    service_level    INTEGER            -- 服務水準 90／95／99（%），空白 = 95
);

-- 配方：一杯飲料需要哪些原料、各多少量
CREATE TABLE IF NOT EXISTS recipes (
    drink_id        INTEGER          NOT NULL REFERENCES drinks (id) ON DELETE CASCADE,
    ingredient_id   INTEGER          NOT NULL REFERENCES ingredients (id) ON DELETE CASCADE,
    quantity_needed DOUBLE PRECISION NOT NULL,
    -- 這個數字的來源。酒譜本來就寫 ml 的留空；由吧匙／dash／drop／top 之類
    -- 非 ml 的寫法換算來的，標成「換算估值（原酒譜：1 吧匙）」，
    -- 日後要校正份量時才知道哪些數字本來就不精確
    note            TEXT,
    PRIMARY KEY (drink_id, ingredient_id)
);

-- 訂單（一張訂單 = 一個 order_group，可包含多個品項）
-- 狀態與時間戳都記在訂單層級；各品項可以單獨切換狀態，
-- 訂單狀態一律取「最落後的品項」，全部做完才算完成。
CREATE TABLE IF NOT EXISTS order_groups (
    id              SERIAL      PRIMARY KEY,
    -- 文字而非數字：除了「1」~「13」，還要能存「吧台」「站位」
    table_number    TEXT        NOT NULL,
    status          TEXT        NOT NULL DEFAULT 'new'
                    CHECK (status IN ('new', 'preparing', 'completed', 'delivered', 'cancelled')),
    payment_status  TEXT        NOT NULL DEFAULT 'unpaid'
                    CHECK (payment_status IN ('unpaid', 'paid')),
    payment_completed_at TIMESTAMPTZ,             -- 標記為已付款的時間
    edit_count      INTEGER     NOT NULL DEFAULT 0,  -- 服務生修改次數（輸入錯誤率量測）
    -- 時間一律以 TIMESTAMPTZ 存 UTC；顯示時再轉成 APP_TIMEZONE
    placed_at       TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    started_at      TIMESTAMPTZ,  -- 所有品項都開始製作
    completed_at    TIMESTAMPTZ,  -- 所有品項都製作完成
    delivered_at    TIMESTAMPTZ,  -- 整張訂單送達桌邊
    -- 認領這張單的調酒師（按「開始製作」或「改由我做」那台裝置選的名字，存快照）
    claimed_by      TEXT,
    claimed_at      TIMESTAMPTZ
);

-- 訂單品項
CREATE TABLE IF NOT EXISTS order_items (
    id              SERIAL  PRIMARY KEY,
    group_id        INTEGER NOT NULL REFERENCES order_groups (id) ON DELETE CASCADE,
    drink_id        INTEGER NOT NULL REFERENCES drinks (id),
    quantity        INTEGER NOT NULL DEFAULT 1,
    special_request TEXT,
    -- 下單當下的 drinks.price 快照。之後改售價不影響已成立的訂單；
    -- 這個欄位加進來之前的舊訂單一律是 NULL
    unit_price      INTEGER,
    status          TEXT    NOT NULL DEFAULT 'new'
                    CHECK (status IN ('new', 'preparing', 'completed', 'delivered', 'cancelled')),
    -- 這一杯扣的料有沒有記進 stock_movements。TRUE：取消／修改時照紀錄加回；
    -- NULL：庫存異動紀錄上線之前的舊訂單，沒有紀錄可查，只能依配方加回
    stock_logged    BOOLEAN
);

-- 換酒紀錄：這一杯把配方裡的哪個原料換成了哪個（用量照原酒譜）。
-- 名稱與用量都存快照：之後原料改名或被刪掉，舊訂單仍看得出當時換了什麼。
CREATE TABLE IF NOT EXISTS order_item_substitutions (
    id                 SERIAL           PRIMARY KEY,
    order_item_id      INTEGER          NOT NULL REFERENCES order_items (id) ON DELETE CASCADE,
    from_ingredient_id INTEGER          REFERENCES ingredients (id) ON DELETE SET NULL,
    to_ingredient_id   INTEGER          REFERENCES ingredients (id) ON DELETE SET NULL,
    from_name          TEXT             NOT NULL,
    to_name            TEXT             NOT NULL,
    quantity           DOUBLE PRECISION NOT NULL,  -- 每杯用量
    unit               TEXT             NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_substitutions_item ON order_item_substitutions (order_item_id);

-- 庫存異動紀錄：每一次庫存數字的增減都記一筆，數量正數是增加、負數是減少。
-- 取消與修改訂單時，依這裡記下的實際扣除量加回，不用目前的配方重算——
-- 中間改過配方或換過酒，加回的量也不會錯。
--   sale_deduct    營業扣除（下單）
--   cancel_return  取消加回（取消訂單、單杯取消、修改訂單時退回舊品項）
--   non_sale_use   非營業使用（後台「庫存異動登錄」，收店後社員用酒、社課等）
--   purchase       進貨
--   stock_adjust   盤點調整（記的是盤點數字和原本庫存的差額）
-- 和 order_events 一樣不設外鍵：訂單或原料刪掉了，紀錄仍然留著，名稱存快照。
CREATE TABLE IF NOT EXISTS stock_movements (
    id              SERIAL           PRIMARY KEY,
    ingredient_id   INTEGER,                   -- ingredients.id
    ingredient_name TEXT             NOT NULL,
    unit            TEXT             NOT NULL,
    quantity        DOUBLE PRECISION NOT NULL, -- 正數＝庫存增加，負數＝庫存減少
    kind            TEXT             NOT NULL
                    CHECK (kind IN ('sale_deduct', 'cancel_return', 'non_sale_use',
                                    'purchase', 'stock_adjust')),
    group_id        INTEGER,                   -- order_groups.id，與訂單無關時為 NULL
    order_item_id   INTEGER,                   -- order_items.id，與某一杯無關時為 NULL
    note            TEXT,
    created_at      TIMESTAMPTZ      NOT NULL DEFAULT NOW(),
    -- 非營業使用的用途，決定補貨計算把它算進哪一個營業夜：
    --   after_service  營業後社員用酒 → 最近一次已經過去的營業夜
    --   other          社課／其他時段使用 → 下一個營業夜
    -- 其他類型是 NULL
    purpose         TEXT
);

CREATE INDEX IF NOT EXISTS idx_movements_item ON stock_movements (order_item_id);
CREATE INDEX IF NOT EXISTS idx_movements_created ON stock_movements (created_at);

CREATE INDEX IF NOT EXISTS idx_groups_status ON order_groups (status);
CREATE INDEX IF NOT EXISTS idx_groups_placed_at ON order_groups (placed_at);
CREATE INDEX IF NOT EXISTS idx_items_group ON order_items (group_id);

-- 狀態退回紀錄（誤觸追蹤）。
-- 只記錄「退回上一個狀態」這個動作，用來之後算吧台的誤觸率。
-- 和 order_groups.edit_count 是兩回事：那個算的是服務生輸入錯誤率，
-- 兩者不要混在一起。
-- 這張表不參與每日結算，也不影響庫存。
CREATE TABLE IF NOT EXISTS order_events (
    id                SERIAL      PRIMARY KEY,
    group_id          INTEGER     NOT NULL,  -- order_groups.id（不設外鍵，訂單刪了紀錄仍留著）
    item_id           INTEGER,               -- 單一品項退回時才有；整張退回為 NULL
    event_type        TEXT        NOT NULL DEFAULT 'revert',
    from_status       TEXT        NOT NULL,
    to_status         TEXT        NOT NULL,
    -- 退回前訂單上的時間戳，退回時會被清掉，留在這裡才查得回來
    prev_started_at   TIMESTAMPTZ,
    prev_completed_at TIMESTAMPTZ,
    prev_delivered_at TIMESTAMPTZ,
    -- 誰按的：吧台頁是那台裝置選的名字，服務生頁一律是「服務生」；
    -- 這個欄位出現認領功能之前的紀錄是 'bar'（只知道是吧台頁送出的）
    actor             TEXT        NOT NULL DEFAULT 'bar',
    created_at        TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    -- event_type：revert 退回／start 開始製作／complete 完成／deliver 送達／
    -- cancel 取消／takeover 改由別人做／delay 延後／resume 延後結束。
    -- detail 是給人看的補充說明，例如「延後至 21：30（35 分鐘）」
    detail            TEXT
);

CREATE INDEX IF NOT EXISTS idx_events_group ON order_events (group_id);
CREATE INDEX IF NOT EXISTS idx_events_created ON order_events (created_at);

-- 每日結算：每天 05：01 把前一個營業夜的營運數字存成一筆歷史紀錄
-- 以 business_date 為主鍵，重跑同一天會覆蓋而不是新增
CREATE TABLE IF NOT EXISTS daily_summary (
    business_date    DATE             PRIMARY KEY,
    total_orders     INTEGER          NOT NULL,
    drinks_sold      INTEGER          NOT NULL,
    avg_prep_minutes DOUBLE PRECISION,           -- 當天沒有完成的訂單時為 NULL
    max_wait_minutes DOUBLE PRECISION,           -- 下單到送達的最長時間
    overdue_orders   INTEGER          NOT NULL,  -- 任一站超過 Andon 門檻的訂單數
    edit_rate        DOUBLE PRECISION NOT NULL,  -- 被修改過的訂單占比（%）
    unpaid_orders    INTEGER          NOT NULL,
    top_drinks       JSONB            NOT NULL,  -- [{"name": ..., "qty": n}, ...] 由多到少
    created_at       TIMESTAMPTZ      NOT NULL DEFAULT NOW(),
    -- 營業額（元）。和後台「今日營業額」同一個算法（backend/revenue.py）。
    -- 這個欄位出現之前結算的日子是 NULL，不回頭重算
    revenue          INTEGER
);

-- 每日結算時另存一份當日訂單原始紀錄，供事後自行計算指標
-- （平均／90 百分位等待時間、每小時訂單量等）。
-- 與 daily_summary 同步保留 90 個營業日。
CREATE TABLE IF NOT EXISTS historical_orders (
    business_date        DATE        NOT NULL,
    order_id             INTEGER     NOT NULL,  -- order_groups.id
    table_number         TEXT        NOT NULL,
    items                TEXT        NOT NULL,  -- 例: "Negroni x2 | Gin Tonic x1"
    -- 各品項的備註，例: "Negroni:少冰 | 苡銨特調:偏酸"。沒有備註的品項不列入，
    -- 整張都沒備註就是 NULL。這個欄位加進來之前結算的日子一律是 NULL。
    notes                TEXT,
    item_count           INTEGER     NOT NULL,  -- 品項數
    quantity             INTEGER     NOT NULL,  -- 總杯數
    status               TEXT        NOT NULL,  -- 需要它才能區分已取消與未完成的訂單
    placed_at            TIMESTAMPTZ NOT NULL,
    started_at           TIMESTAMPTZ,
    completed_at         TIMESTAMPTZ,
    delivered_at         TIMESTAMPTZ,
    payment_status       TEXT        NOT NULL,
    payment_completed_at TIMESTAMPTZ,
    is_modified          BOOLEAN     NOT NULL,
    modify_count         INTEGER     NOT NULL,
    PRIMARY KEY (business_date, order_id)
);

-- 後台「刪除營業日」的紀錄：誰也看得到哪一天被刪過、選了哪個選項。
-- 沒有外鍵：被刪的那一天的資料已經不在了，紀錄本身要留著
CREATE TABLE IF NOT EXISTS business_day_deletions (
    id             SERIAL      PRIMARY KEY,
    deleted_at     TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    business_date  DATE        NOT NULL,
    restocked      BOOLEAN     NOT NULL,  -- TRUE：測試資料，庫存已加回；FALSE：只刪紀錄
    orders_deleted INTEGER     NOT NULL,
    cups_deleted   INTEGER     NOT NULL,  -- 不含已取消的杯
    revenue        INTEGER                -- 刪除當下這天的營業額（元）
);

-- 工作人員名單（吧台頁選「目前：○○」用）。停用的人不出現在選單裡；
-- 刪除名字也不影響歷史紀錄，訂單與事件紀錄存的是名字快照
CREATE TABLE IF NOT EXISTS staff (
    id         SERIAL      PRIMARY KEY,
    name       TEXT        NOT NULL UNIQUE,
    active     BOOLEAN     NOT NULL DEFAULT TRUE,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

-- 延後出酒：每次延後一列。和 order_events 一樣不設外鍵。
-- 延後期間不計逾時；結束（自動恢復或提前結束）的那一刻起，逾時從 0 重新計時。
--   serve_at   預計送酒給客人的時間（畫面上「延後至 21：30 出酒」）
--   resume_at  自動恢復的時間：新訂單是 serve_at 前 20 分鐘，待送達就是 serve_at
--   ended_at   提前結束的時間（按「繼續」、開始製作、送達、取消、再延一次）；
--              自動恢復時由排程補上 = resume_at。實際恢復時間 = COALESCE(ended_at, resume_at)
-- 下單、開始製作、完成、送達的時間戳都不因延後而改動
CREATE TABLE IF NOT EXISTS order_delays (
    id          SERIAL      PRIMARY KEY,
    group_id    INTEGER     NOT NULL,  -- order_groups.id
    stage       TEXT        NOT NULL CHECK (stage IN ('new', 'completed')),
    delayed_at  TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    serve_at    TIMESTAMPTZ NOT NULL,
    resume_at   TIMESTAMPTZ NOT NULL,
    ended_at    TIMESTAMPTZ,
    end_reason  TEXT,                  -- resume／started／delivered／cancelled／replaced／auto
    delayed_by  TEXT,
    ended_by    TEXT
);

CREATE INDEX IF NOT EXISTS idx_delays_group ON order_delays (group_id);

-- 登入資料與名單分開。舊名字在設定個人密碼前不能登入。
CREATE TABLE IF NOT EXISTS staff_credentials (
    staff_id INTEGER PRIMARY KEY REFERENCES staff(id) ON DELETE CASCADE,
    password_hash TEXT NOT NULL,
    is_admin BOOLEAN NOT NULL DEFAULT FALSE,
    failures INTEGER NOT NULL DEFAULT 0,
    locked_until TIMESTAMPTZ
);
CREATE TABLE IF NOT EXISTS staff_sessions (
    digest TEXT PRIMARY KEY,
    staff_id INTEGER NOT NULL REFERENCES staff_credentials(staff_id) ON DELETE CASCADE,
    expires TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS staff_session_owner ON staff_sessions(staff_id);

ALTER TABLE staff_credentials ADD COLUMN IF NOT EXISTS verified_at TIMESTAMPTZ;
CREATE TABLE IF NOT EXISTS admin_transfers (
    id BIGSERIAL PRIMARY KEY,
    previous_id INTEGER NOT NULL,
    previous_name TEXT NOT NULL,
    successor_id INTEGER NOT NULL,
    successor_name TEXT NOT NULL,
    transferred_at TIMESTAMPTZ NOT NULL DEFAULT now()
);
