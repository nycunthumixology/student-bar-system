// 共用工具：API 呼叫、WebSocket 連線、顯示用小函式（三個角色頁面共用）

const API_BASE = "/api";

// 訂單狀態的中文標籤（class 名同時用於徽章顏色）
const STATUS_LABELS = {
  new: "新訂單",
  preparing: "製作中",
  completed: "待送達",
  delivered: "已送達",
  cancelled: "已取消",
};

// 店內桌數：桌號 1 ~ TABLE_COUNT，全部都是一般桌
const TABLE_COUNT = 13;

// 不是桌子的出餐位置，排在桌 1 之前。桌號在資料庫裡是文字，直接存這些字。
// 吧台分成左／中／右三個位置；舊訂單存的是「吧台」，不在這份清單裡但照常顯示
// （tableLabel 只判斷是不是純數字，不比對這份清單）。
const NON_TABLE_SEATS = ["吧台左邊", "吧台中間", "吧台右邊", "站位", "外帶"];

// 狀態的前後順序，和後端 orders.py 的 STAGE_ORDER 一致。
// 後端的流轉規則一次只准走一步，要把落後的單補到已送達就得逐段推。
const STAGE_ORDER = ["new", "preparing", "completed", "delivered"];

// 坐在吧台的客人：調酒師隔著檯面直接把酒遞過去，不經過服務生。
// 用前綴比對而不是等值比對：舊訂單的桌號只存「吧台」，一樣算在內。
//
// 站位與外帶**不算**：站位的客人不在檯面邊，外帶要走到櫃檯交付，
// 兩者都由服務生送，吧台按「完成」之後進待送達。
function isBarCounterSeat(tableNumber) {
  return String(tableNumber ?? "").startsWith("吧台");
}

// 服務生頁的提示文字：只有坐吧台的單是吧台自己送，標出來免得重複跑一趟。
// null 代表這張單就是服務生負責，不用特別標。
function barDeliveryHint(tableNumber) {
  return isBarCounterSeat(tableNumber) ? "🍸 吧台自送" : null;
}

// 基酒分類的顯示順序（drinks.category）。
// API 是依字母排序，但點單時依基酒排比較好找；不在這份清單裡的
// （例如經理自己新增的分類）照字母接在後面，不會不見
const CATEGORY_ORDER = [
  "GIN BASE",
  "VODKA BASE",
  "RUM BASE",
  "TEQUILA BASE",
  "WHISKEY BASE",
  "OTHERS",
  "SIGNATURE",
];

// 取出這批飲品實際有的分類，依上面的順序排好
function sortedCategories(drinks) {
  const seen = [...new Set(drinks.map((d) => d.category))];
  const known = CATEGORY_ORDER.filter((c) => seen.includes(c));
  const rest = seen.filter((c) => !CATEGORY_ORDER.includes(c)).sort();
  return [...known, ...rest];
}

// 點餐選單用的完整桌號清單
function tableOptions() {
  return [
    ...NON_TABLE_SEATS,
    ...Array.from({ length: TABLE_COUNT }, (_, i) => String(i + 1)),
  ];
}

// 桌號顯示：數字要加「桌」字，吧台／站位本身就是名稱，不加
function tableLabel(value) {
  const text = String(value ?? "");
  return /^\d+$/.test(text) ? `桌 ${text}` : text;
}

// 三段式 Andon 超時門檻（分鐘）——與後端 stats.py 的 ANDON_THRESHOLDS 一致
const ANDON_THRESHOLDS = {
  new: 20, // 未開始製作
  preparing: 10, // 製作中
  completed: 10, // 完成後未送達
};

// 總等待時間（placed_at 到現在）變警示色的門檻，單位分鐘。
// 這是純顯示用的，和 ANDON_THRESHOLDS 無關，不會觸發紅底或彈窗。
const TOTAL_WAIT_WARN = 20;

// 從下單到現在（或到 endedAt）的總分鐘數。
// 已送達的訂單等待已經結束，要凍結在送達當下，不能繼續往上跳。
function totalWaitMinutes(placedAt, endedAt) {
  if (!placedAt) return null;
  const end = endedAt ? new Date(endedAt).getTime() : Date.now();
  return Math.max(0, (end - new Date(placedAt).getTime()) / 60000);
}

// 把一張卡片上的「總等 N 分」更新好。
// 卡片上要有 data-placed 與 .total-wait；已結束的另外帶 data-ended。
function renderTotalWait(li) {
  const el = li.querySelector(".total-wait");
  const minutes = totalWaitMinutes(li.dataset.placed, li.dataset.ended);
  if (!el || minutes == null) return;
  el.textContent = `總等 ${Math.floor(minutes)} 分`;
  el.classList.toggle("total-wait-warn", minutes >= TOTAL_WAIT_WARN);
}

// Andon 計時基準：各狀態從「進入該狀態」的時間開始算
const ANDON_REF_FIELD = {
  new: "placed_at",
  preparing: "started_at",
  completed: "completed_at",
};

// 算出在目前狀態停留幾分鐘、是否超時；不列入計時的狀態（已送達／已取消）回 null。
//
// restartAt 是延後出酒的恢復時間（後端的 andon_restart_at）：
//   - 還在未來：延後中，暫停計時，回 { paused: true }，不會超時
//   - 已經過了：從恢復的那一刻重新計時（延後期間、延後前等的時間都不算）
function andonState(status, refTimestamp, restartAt) {
  const limit = ANDON_THRESHOLDS[status];
  if (limit == null || !refTimestamp) return null;
  let ref = new Date(refTimestamp.replace(" ", "T")).getTime();
  if (restartAt) {
    const restart = new Date(restartAt).getTime();
    if (restart > Date.now()) return { minutes: 0, limit, overdue: false, paused: true };
    ref = Math.max(ref, restart);
  }
  const minutes = Math.max(0, (Date.now() - ref) / 60000);
  return { minutes, limit, overdue: minutes >= limit, paused: false };
}

// 同上，但直接吃一筆訂單物件
function orderAndonState(order) {
  const field = ANDON_REF_FIELD[order.status];
  if (!field) return null;
  return andonState(order.status, order[field] ?? order.placed_at, order.andon_restart_at);
}

// ---------------------------------------------------------------------------
// 延後出酒與認領的調酒師：吧台、服務生、後台三頁共用的顯示
// ---------------------------------------------------------------------------

// 正在延後中嗎（恢復時間還沒到）
function isDelayed(order) {
  return Boolean(order.delay && new Date(order.delay.resume_at).getTime() > Date.now());
}

// 「⏸ 延後至 21:30 出酒」標籤；沒在延後就是空字串
function delayLabel(order) {
  if (!isDelayed(order)) return "";
  return `<span class="badge badge-delay" title="延後期間暫停逾時計時">⏸ 延後至 ${
    formatTime(order.delay.serve_at)} 出酒</span>`;
}

// 「👤 ○○」：誰認領（製作）這張單。旁邊的狀態標籤已經寫了製作中／待送達，
// 這裡不再重複寫狀態
function claimBadge(order) {
  if (!order.claimed_by) return "";
  return `<span class="badge badge-claim">👤 ${escapeHtml(order.claimed_by)}</span>`;
}

// 延後到點自動恢復時要重畫畫面（標籤拿掉、計時開始、吧台重新排序）。
// 在最早的恢復時間排一次重畫；每次重抓資料都重新排，不會累積多個計時器。
const _resumeTimers = new WeakMap();
function scheduleResumeRefresh(orders, refresh, key = refresh) {
  clearTimeout(_resumeTimers.get(key));
  const next = Math.min(
    ...orders.filter(isDelayed).map((o) => new Date(o.delay.resume_at).getTime())
  );
  if (!Number.isFinite(next)) return;
  // 多等 1 秒，避免剛好在恢復那一刻之前重畫
  _resumeTimers.set(key, setTimeout(() => guardedRefresh(refresh), next - Date.now() + 1000));
}

// 超時只用畫面提醒（卡片變紅、計時字樣、吧台頁的小提示卡），不發出任何聲音。
// 以前這裡有用 Web Audio 產生嗶聲的程式，和「點畫面任一處以啟用警示音」的
// 解鎖監聽，已經整段拿掉；不要再加回來。

// ---------------------------------------------------------------------------
// 防誤動：避免「手指按下去的那張單」和「放開時真正按到的那張單」不是同一張。
//
// 訂單清單是整批 innerHTML 重繪的，WebSocket 一有推播就重排。吧台按下去的
// 瞬間，上面那張單可能剛被別人處理掉，卡片整排往上跳一格，手指放開時就按到
// 下一張——結果動到完全不相干的訂單。現場很難察覺，事後也查不出來。
//
// 四道防線：
//   1. 點擊鎖：上一個動作還沒回來之前，不接受新的點擊
//   2. 重繪後 300ms 內的點擊一律忽略（畫面剛跳動，手指還沒反應過來）
//   3. pointerdown 記下當時的重繪版本，放開時版本不同就不算數
//   4. 剛離開這一區的卡片留 1 秒並標灰，後面的卡片不會瞬間往上補位
// ---------------------------------------------------------------------------
const GUARD_SETTLE_MS = 300; // 卡片位移後多久內忽略點擊
// 離開的卡片先留多久。灰卡與到期後的補位、冷卻都由這一個常數決定，
// 不要在別處另外寫死毫秒數，不然兩邊會對不起來。
// 原本是 2000，現場反映太久：卡片已經處理完了還佔著位置，
// 後面的單要等兩秒才上來，尖峰時很卡。
const CARD_LEAVING_MS = 1000;

function createClickGuard(root = document) {
  let version = 0; // 只有「卡片真的位移」時才加一
  let shiftedAt = 0;
  let busy = false;
  let pressVersion = null;

  // 用捕獲階段：不管點到哪個元素都先記下按下去當時的版本
  root.addEventListener(
    "pointerdown",
    () => {
      pressVersion = version;
    },
    true
  );

  // 被擋下來時要讓人看得出來。無聲吃掉的話，按的人會以為按鈕壞了，
  // 再按一次反而更亂。
  function flash(btn) {
    if (!btn) return;
    btn.classList.remove("btn-blocked");
    void btn.offsetWidth; // 強制重算，同一顆按鈕連續被擋才會重播動畫
    btn.classList.add("btn-blocked");
    setTimeout(() => btn.classList.remove("btn-blocked"), 500);
  }

  return {
    /** 卡片位置有變動時才呼叫：只有這種時候手指才可能按錯張。 */
    markShifted() {
      version += 1;
      shiftedAt = Date.now();
    },
    /**
     * 這一次點擊可不可以執行。擋下來時會閃一下按鈕並說明原因，
     * 不會無聲吃掉。btn 傳進來只是為了給回饋。
     */
    allow(btn) {
      const pressed = pressVersion;
      pressVersion = null;
      if (busy) {
        flash(btn); // 上一個動作還沒回來，不另外跳字，避免連點時洗版
        return false;
      }
      if (Date.now() - shiftedAt < GUARD_SETTLE_MS) {
        flash(btn);
        showActionToast("清單剛更新，請再按一次");
        return false;
      }
      // 鍵盤觸發的 click 沒有 pointerdown，pressed 會是 null，那就不擋
      if (pressed !== null && pressed !== version) {
        flash(btn);
        showActionToast("清單剛更新，請再按一次");
        return false;
      }
      return true;
    },
    /** 包住會打 API 的動作，期間擋掉其他點擊。 */
    async lock(fn) {
      busy = true;
      try {
        return await fn();
      } finally {
        busy = false;
      }
    },
  };
}

/**
 * 整批重繪一個清單，並讓「這次消失的卡片」先留 1 秒（CARD_LEAVING_MS）、
 * 標灰、不吃點擊。
 * 回傳 render(html, ids)，ids 是這次還在的卡片 id 字串集合。
 *
 * 三種情況分開處理，因為「重繪」和「卡片位移」不是同一件事：
 *   1. html 一模一樣     → 什麼都不做。尖峰時每幾秒一次推播，多數都是這種，
 *                          不碰 DOM 就不會打斷正在按的人（計時紅字是另外更新的）
 *   2. 重繪了但沒人移動   → 不冷卻。手指底下還是同一張單的按鈕。
 *                          上面那張剛變成灰卡也算這一種——灰卡用原本的 outerHTML
 *                          插回原本的位置，後面的卡片一步也沒動
 *   3. 真的有卡片換位置   → 冷卻。只有這時候才可能按錯張
 *
 * 判斷一律以「重繪前後各量一次實際位置」為準，不看 id 順序：
 *   - 只看 id 順序會漏掉「卡片變矮」——付款清單裡一張單收完錢又送達之後，
 *     會從一般卡片（69–125px）縮成已結清的一行（35px），id 順序完全沒變，
 *     但它底下每一張都位移了 30–80px
 *   - 只看 id 順序也會誤判「卡片離開」——灰卡頂著位置，其實沒人移動
 */
function createListRenderer(listEl, guard, idAttr = "data-id") {
  const leaving = new Map(); // id -> {html, index, expires}
  let lastHtml = null;
  const sources = new WeakMap();

  // 這個清單裡的「卡片」。placeholder 與「顯示全部」那一列沒有 idAttr，
  // 算位置時不能把它們算進去，插回去也不能壓到它們。
  const cards = () => [...listEl.querySelectorAll(`[${idAttr}]`)];

  // 量一次：每張卡片的上緣，外加整個清單的高度。
  // 一次把該讀的讀完再去動 DOM，整個重繪只會觸發兩次 layout，
  // 不要邊讀邊寫（layout thrashing）。
  //
  // 灰卡不列入：它存在的目的就是佔住位置，佔著的時候等於沒有人移動。
  // 清單高度也要記——這一區變矮，頁面上排在它後面的東西（例如右欄的
  // 待送達縮短時，下面的付款清單）會整塊往上跳，光看卡片看不出來。
  function snapshot() {
    const tops = new Map();
    for (const el of cards()) {
      if (el.classList.contains("card-leaving")) continue;
      tops.set(el.getAttribute(idAttr), el.getBoundingClientRect().top);
    }
    return { tops, height: listEl.getBoundingClientRect().height };
  }

  // 同一張卡片（同 id）的上緣移動超過 1px 就算位移；1px 以內當捨入誤差。
  // 只有一邊才有的 id 不在這裡判斷：卡片離開時有灰卡頂著就沒人位移，
  // 真的造成位移的話，下面那些同 id 的卡片自己會被量出來。
  function hasMoved(before, after) {
    if (Math.abs(after.height - before.height) > 1) return true;
    for (const [id, top] of after.tops) {
      const was = before.tops.get(id);
      if (was !== undefined && Math.abs(top - was) > 1) return true;
    }
    return false;
  }

  function render(html, ids) {
    if (html === lastHtml) return; // 情況 1
    const before = snapshot(); // 動 DOM 之前先量
    lastHtml = html;

    // 先記下這一輪不見的卡片：長相，還有它原本排在第幾張。
    // 要連 index 一起記，灰卡才能留在原位；只 append 到最後面的話，
    // 它後面的卡片照樣立刻往上補位，等於沒擋到。
    cards().forEach((el, index) => {
      if (el.classList.contains("card-leaving")) return;
      const id = el.getAttribute(idAttr);
      if (!ids.has(id)) {
        leaving.set(id, {
          html: el.outerHTML,
          index,
          expires: Date.now() + CARD_LEAVING_MS,
        });
      }
    });

    // 以訂單 ID 對照原始卡片，保留沒有變動的節點、焦點、選取與計時狀態。
    // 先移除已離開的節點，避免前一張消失時把後面每一張都重新插入。
    const existing = new Map();
    for (const el of [...listEl.children]) {
      const key = el.getAttribute(idAttr);
      if (ids.has(key) && !el.classList.contains("card-leaving")) existing.set(key, el);
      else el.remove();
    }
    const template = document.createElement("template");
    template.innerHTML = html;
    let cursor = listEl.firstElementChild;
    for (const fresh of [...template.content.children]) {
      const key = fresh.getAttribute(idAttr);
      const old = existing.get(key);
      const source = fresh.outerHTML;
      let node = old;
      if (!old || sources.get(old) !== source) {
        node = fresh;
        sources.set(node, source);
        if (old) {
          if (cursor === old) cursor = node;
          old.replaceWith(node);
        }
      }
      if (node !== cursor) listEl.insertBefore(node, cursor);
      cursor = node.nextElementSibling;
    }

    // 由小到大插回去：先插前面的，後面的 index 才不會被自己擠掉
    const now = Date.now();
    const back = [...leaving.entries()]
      .filter(([id, item]) => {
        if (item.expires <= now || ids.has(id)) {
          leaving.delete(id); // 過期了，或是它又回來了（例如被退回上一步）
          return false;
        }
        return true;
      })
      .sort((a, b) => a[1].index - b[1].index);

    for (const [id, item] of back) {
      const here = cards();
      const ghost = document.createElement("template");
      ghost.innerHTML = item.html.trim();
      const node = ghost.content.firstElementChild;
      if (!node) {
        leaving.delete(id);
        continue;
      }
      node.classList.add("card-leaving");
      node.inert = true;
      // 插在原本那個位置的卡片前面；超過長度就接在最後一張卡片後面。
      // 用卡片當定位點，placeholder 與「顯示全部」那一列不會被插到中間。
      if (item.index < here.length) here[item.index].before(node);
      else if (here.length) here[here.length - 1].after(node);
      else listEl.prepend(node);

      setTimeout(() => {
        if (leaving.get(id) === item) leaving.delete(id);
        if (!node.isConnected) return; // 已經被後來的重繪換掉了，位置沒有變動
        node.remove();
        // 灰卡消失的這一刻，後面的卡片才真的往上補位——和重繪造成的位移
        // 一樣危險，所以同樣要冷卻並更新版本號
        guard.markShifted();
      }, item.expires - now);
    }

    // 情況 3 才冷卻，而且只看「有沒有人真的動了」。
    //
    // 以前這裡還會因為 id 順序改變就冷卻，但卡片離開時灰卡用原本的 outerHTML
    // 插回原本的 index，後面的卡片一步也沒移動——只是上面那張變灰而已，
    // 卻讓所有按鈕冷卻 300ms，按的人會以為按鈕壞了。
    // 真正會讓人按錯張的是「位置變了」，所以一律以量測為準：
    //   - 新單插在前面／中間 → 下面同 id 的卡片 top 會動
    //   - 新單插在最後、或最後一張變高變矮 → 清單總高度會變
    //   - 灰卡到期補位 → 由上面 setTimeout 裡的 markShifted() 負責，不走這裡
    if (hasMoved(before, snapshot())) guard.markShifted();
  }

  // 有人從外面直接動了這個清單的 DOM（例如服務生頁把某一列換成編輯表單）時，
  // 要呼叫這個。不然 lastHtml 還停在被改之前的樣子，下一次重繪如果算出
  // 一模一樣的 html，就會走「情況 1：什麼都不做」的捷徑——外面改的東西
  // 留在畫面上清不掉。
  render.reset = () => {
    leaving.clear();
    listEl.replaceChildren();
    lastHtml = null;
    guard.markShifted();
  };
  render.invalidate = () => {
    lastHtml = null;
  };
  return render;
}

// Andon 超時提示：右下角的小卡片，不是全螢幕視窗。
// 以前用 modal，整頁會變黑、調酒師手上在調酒還得先去點掉它才能操作。
// 現在只佔右下角一小塊，而且整張卡片都不吃點擊（CSS 的 pointer-events:none），
// 只有那顆 X 例外。提示就算正好蓋在「完成」按鈕上，手指點下去還是按到按鈕。
// 提示裡的階段名稱。和 STATUS_LABELS 分開：那是訂單徽章上的字（「新訂單」），
// 這裡講的是「誰該動了」，用和門檻設定一致的講法（待接單 20 分、待送達 10 分）。
const ANDON_STAGE_LABELS = {
  new: "待接單",
  preparing: "製作中",
  completed: "待送達",
};

const ANDON_TOAST_MAX = 4; // 同時最多顯示幾張，其餘排隊
const ANDON_TOAST_TTL = 15000; // 每張顯示多久（毫秒）後自動消失

// 回傳 showAndon(items)，items 為 {table, summary, stage, minutes}
function toastStack(containerId = "andon-toasts") {
  let box = document.getElementById(containerId);
  if (!box) {
    box = document.createElement("div");
    box.id = containerId;
    box.className = "toast-stack";
    // polite 而不是 assertive：讀螢幕的人不會被打斷，但還是會唸到
    box.setAttribute("role", "status");
    box.setAttribute("aria-live", "polite");
    document.body.appendChild(box);
  }
  return box;
}

// 操作成功的回報：「桌 5 Negroni → 製作中」。
// 畫面上同一張單可能已經跳到別區了，這行字是唯一能確認「我剛剛動到的是哪一張」
// 的依據，所以一定要帶桌號與飲料名，不能只說「已更新」。
const ACTION_TOAST_TTL = 4000;

// 任何一張提示消失後都要回頭看看有沒有警報在排隊。操作提示和警報共用同一疊，
// 操作提示到期卻不通知的話，排隊中的警報會一直卡著不出來。
const toastDrains = new Set();

function drainToasts() {
  for (const drain of toastDrains) drain();
}

function showActionToast(text) {
  const box = toastStack();
  const card = document.createElement("div");
  card.className = "toast toast-action";
  card.textContent = text;
  box.appendChild(card);
  setTimeout(() => {
    card.remove();
    drainToasts();
  }, ACTION_TOAST_TTL);
}

function setupAndonToasts(containerId = "andon-toasts") {
  const box = toastStack(containerId);

  const pending = []; // 超過上限時排隊，前面的消失後再補上
  let moreEl = null;

  // 同時最多幾張只算「警報」。操作提示（.toast-action）和「還有 N 則」
  // 都不佔名額——連按幾下產生幾張操作提示，不該把超時警報擠掉。
  const andonCount = () => box.querySelectorAll(".toast-andon").length;

  function drain() {
    while (pending.length && andonCount() < ANDON_TOAST_MAX) show(pending.shift());
    renderMore();
  }
  toastDrains.add(drain);

  function renderMore() {
    if (!pending.length) {
      moreEl?.remove();
      moreEl = null;
      return;
    }
    if (!moreEl) {
      moreEl = document.createElement("div");
      moreEl.className = "toast toast-more";
      box.appendChild(moreEl);
    }
    moreEl.textContent = `還有 ${pending.length} 則`;
    box.appendChild(moreEl); // 一直保持在最下面
  }

  function dismiss(card) {
    if (!card.isConnected) return; // X 按過了就不要再被計時器關一次
    card.remove();
    drain();
  }

  function show(item) {
    const card = document.createElement("div");
    card.className = "toast toast-andon";
    card.innerHTML = `
      <button class="toast-close" aria-label="關閉提示">✕</button>
      <div class="toast-title">⚠️ ${escapeHtml(tableLabel(item.table))}</div>
      <div class="toast-drink">${escapeHtml(item.summary)}</div>
      <div class="toast-meta">${escapeHtml(item.stage)}・已等 ${Math.floor(item.minutes)} 分</div>`;
    card.querySelector(".toast-close").addEventListener("click", () => dismiss(card));
    box.appendChild(card);
    renderMore(); // 把「還有 N 則」推回最下面
    setTimeout(() => dismiss(card), ANDON_TOAST_TTL);
  }

  return (items) => {
    for (const item of items) {
      if (andonCount() >= ANDON_TOAST_MAX) {
        pending.push(item);
        renderMore();
      } else {
        show(item);
      }
    }
  };
}

async function apiGet(path) {
  const res = await fetch(`${API_BASE}${path}`);
  if (res.status === 401) location.replace("/login.html");
  if (!res.ok) throw new Error(`GET ${path} 失敗: ${res.status}`);
  return res.json();
}

// 同一小段時間內的推播與操作回覆共用一次 GET。請求送出之後的新事件另抓。
function coalescedRefresh(load) {
  let waiting;
  return () => {
    if (!waiting) {
      waiting = new Promise((resolve) => setTimeout(resolve, 25)).then(() => {
        waiting = null;
        return load();
      });
    }
    return waiting;
  };
}

async function apiSend(method, path, body) {
  const res = await fetch(`${API_BASE}${path}`, {
    method,
    headers: { "Content-Type": "application/json" },
    body: body !== undefined ? JSON.stringify(body) : undefined,
  });
  if (res.status === 401) location.replace("/login.html");
  if (!res.ok) {
    let detail = `${res.status}`;
    try { detail = (await res.json()).detail ?? detail; } catch (_) {}
    throw Object.assign(new Error(detail), { status: res.status });
  }
  if (res.status === 204) return null;
  return res.json();
}

// 防止使用者輸入（特殊需求等）被當成 HTML
function escapeHtml(text) {
  const div = document.createElement("div");
  div.textContent = text ?? "";
  return div.innerHTML.replaceAll('"', "&quot;").replaceAll("'", "&#39;");
}

// 數量顯示：去掉浮點誤差與多餘的 0（1.7999999999999998 → 1.8、3.0 → 3）
function fmtQty(n) {
  return String(Number(Number(n).toFixed(3)));
}

// "2026-07-04 18:30:12" → "18:30"
function formatTime(dbTimestamp) {
  if (!dbTimestamp) return "";
  return dbTimestamp.slice(11, 16);
}

function statusBadge(status) {
  return `<span class="badge badge-${status}">${STATUS_LABELS[status] ?? status}</span>`;
}

// 換酒：這一杯換了哪些原料，例如「琴酒 → Bombay」。名稱是下單當下存的快照，
// 之後原料改名或刪掉都照樣顯示。沒換酒就是空字串
function swapText(item) {
  return (item.substitutions ?? [])
    .map((s) => `${s.from_name} → ${s.to_name}`)
    .join("、");
}

// 訂單卡片上的換酒列：和備註一樣獨佔一行、做大，吧台不能漏看
function swapLine(item) {
  const text = swapText(item);
  return text ? `<span class="order-swap">🔁 換酒：${escapeHtml(text)}</span>` : "";
}

// ---------------------------------------------------------------------------
// 右上角的連線狀態列。
//
// 「連線還在」和「資料是新的」是兩回事：後端短暫出錯時 WebSocket 照常連著，
// 但重抓訂單會失敗，畫面就停在舊資料——而狀態列還寫著「已連線」，現場完全
// 看不出有問題。所以狀態由兩個條件一起決定，斷線優先。
// ---------------------------------------------------------------------------
const WS_STATUS = {
  connected: ["● 已連線", "ws-status connected"],
  disconnected: ["● 已斷線，5 秒後重連", "ws-status disconnected"],
  stale: ["● 資料更新失敗，重試中", "ws-status stale"],
};

let wsConnected = false;
let wsDataFresh = true;

function renderWsStatus() {
  const el = document.getElementById("ws-status");
  if (!el) return;
  const key = !wsConnected ? "disconnected" : wsDataFresh ? "connected" : "stale";
  [el.textContent, el.className] = WS_STATUS[key];
}

// ⚠⚠ 從這裡到檔案結尾（guardedRefresh、輪詢、重連、visibilitychange、
//     connectWebSocket）是「畫面不用按 F5 也會自己更新」的全部機制。
//     這個 bug 復發過不只一次，而且壞掉時畫面上看不出來。
//
//     動這一段之前與之後，請跑：
//         python -m pytest tests/test_live_update.py -v
//     全部 passed 才算（skipped 不算），並在 commit message 註明已跑。
//     規則見 CLAUDE.md；第一次跑的準備步驟寫在那份測試檔的開頭。

/**
 * 把一次「重抓資料並重繪」包起來。
 *
 * 不包的話，await 掉的 promise 一旦 reject 就只會變成主控台裡的
 * unhandled rejection，畫面照舊顯示「已連線」卻停在舊資料。
 * 失敗時把狀態列轉成警示，下一次成功（推播或重連都會再試）自動恢復。
 */
async function guardedRefresh(fn) {
  try {
    await fn();
    if (!wsDataFresh) {
      wsDataFresh = true;
      renderWsStatus();
    }
  } catch (err) {
    wsDataFresh = false;
    renderWsStatus();
    console.error("資料更新失敗", err);
  }
}

// ---------------------------------------------------------------------------
// 即時更新的三層保險。
//
// 只靠 WebSocket 會有一種看不出來的壞法：半開連線——中間的網路設備把 TCP
// 收掉了，但瀏覽器這端仍然認為 socket 是 OPEN，onclose 不會觸發，也就不會
// 重連。畫面從此停在舊資料，計時紅字還照常跳，看起來一切正常，現場只能按
// F5。所以再加兩層：
//
//   1. WebSocket 推播  — 正常情況下最即時
//   2. 前景輪詢        — 保底。不管 WebSocket 是否正常都照跑，最多 10 秒
//                        畫面一定會更新一次
//   3. 心跳            — 主動探測半開連線，連續沒回應就關掉走重連
//
// 輪詢走的是和推播完全相同的 refresh，所以一樣經過 createListRenderer，
// 灰卡殘影與防誤觸冷卻都照舊，不會繞過去。
//
// ⚠ 改下面任何一個數字或函式前後都要跑 tests/test_live_update.py（見上方）。
//   測試裡的時限是規格：輪詢 10 秒內、重連 8 秒內、切回前景 2 秒內。
//   把 POLL_MS 調大、或把重連間隔拉長，測試會紅——那是故意的。
// ---------------------------------------------------------------------------
const POLL_MS = 10000; // 前景輪詢間隔
const HEARTBEAT_MS = 25000; // 心跳間隔
const HEARTBEAT_MISS_MAX = 2; // 連續幾次沒回應就重連

let wsCurrent = null; // 目前這條連線，給 visibilitychange 檢查用
let wsPoll = null; // 輪詢與回到前景時要跑的那個 refresh
let wsPollTimer = null; // 輪詢計時器
let wsReconnectPending = false; // 已經排好重連了，不要再排第二條

// 保底輪詢和連線狀態無關，整頁只開一個，斷線等待重連的那幾秒也照跑。
// 綁在 socket 上的話，斷線期間反而是最需要保底的時候卻停掉了。
function wsStartPolling() {
  if (wsPollTimer || !wsPoll) return;
  wsPollTimer = setInterval(() => {
    // 背景分頁不輪詢：瀏覽器本來就會嚴重節流，打了也是白打
    if (document.visibilityState === "visible" && wsPoll) guardedRefresh(wsPoll);
  }, POLL_MS);
}

function wsScheduleReconnect(onMessage, onOpen, onPoll, delay = 5000) {
  if (wsReconnectPending) return; // 同時開兩條連線會收到重複推播
  wsReconnectPending = true;
  setTimeout(() => {
    wsReconnectPending = false;
    connectWebSocket(onMessage, onOpen, onPoll);
  }, delay);
}

// 回到前景：平板休眠醒來後，socket 可能已經被系統收掉卻沒通知這一頁，
// 計時器也可能整段被凍結。所以先無條件補一次完整更新，再確認連線還在。
function wsWireVisibility(onMessage, onOpen, onPoll) {
  if (wsWireVisibility.done) return;
  wsWireVisibility.done = true;
  document.addEventListener("visibilitychange", () => {
    if (document.visibilityState !== "visible") return;
    if (wsPoll) guardedRefresh(wsPoll);
    const state = wsCurrent ? wsCurrent.readyState : WebSocket.CLOSED;
    if (state === WebSocket.OPEN || state === WebSocket.CONNECTING) return;
    // 已經關掉了：onclose 通常已經排好重連，這裡只補「連重連都沒排到」的情況
    wsScheduleReconnect(onMessage, onOpen, onPoll, 0);
  });
}

// 建立 WebSocket 連線
// - onMessage: 收到伺服器廣播的事件物件（{event: "order_created", order: {...}} 等）
// - onOpen: 連上（含斷線重連成功）時呼叫，用來補抓斷線期間錯過的資料
// - onPoll: 前景每 POLL_MS 跑一次的保底更新；不給就不輪詢
//           ⚠ 吧台頁與服務生頁一定要給。漏掉這個參數，保底輪詢和切回前景的
//             補抓會一起失效，而且平常完全看不出來（測試會抓到）
function connectWebSocket(onMessage, onOpen, onPoll) {
  const proto = location.protocol === "https:" ? "wss" : "ws";
  const ws = new WebSocket(`${proto}://${location.host}/ws`);
  wsCurrent = ws;
  wsPoll = onPoll ?? null;
  wsWireVisibility(onMessage, onOpen, onPoll);
  wsStartPolling();

  let beatTimer = null;
  let lastInbound = 0; // 最後一次收到任何訊息（推播或 pong）的時間
  let pingedAt = null; // 最後一次送出心跳的時間
  let misses = 0;
  // 後端目前只收不回，收到過一次 pong 才表示它支援心跳。沒有的話心跳只負責
  // 讓連線保持活動，不拿「沒回應」當成斷線的依據，免得每 50 秒白白重連一次。
  let pongSeen = false;

  // 只停這條連線的心跳；保底輪詢是整頁共用的，斷線期間要繼續跑
  function stopBeat() {
    if (beatTimer) clearInterval(beatTimer);
    beatTimer = null;
  }

  function beat() {
    if (ws.readyState !== WebSocket.OPEN) return;
    if (pingedAt !== null && lastInbound < pingedAt) misses += 1;
    else misses = 0;
    if (pongSeen && misses >= HEARTBEAT_MISS_MAX) {
      console.warn("心跳連續沒有回應，關閉連線重連");
      stopBeat();
      try {
        ws.close();
      } catch (_) {
        /* 已經斷了就關不起來，onclose 仍會把重連排進去 */
      }
      return;
    }
    pingedAt = Date.now();
    try {
      ws.send(JSON.stringify({ type: "ping" }));
    } catch (err) {
      console.error("心跳送不出去", err);
    }
  }

  ws.onopen = async () => {
    wsConnected = true;
    renderWsStatus();
    lastInbound = Date.now();
    beatTimer = setInterval(beat, HEARTBEAT_MS);
    // onOpen 可能是 async：一定要 await 並接住，否則重連後的補抓失敗
    // 同樣會變成沒人看見的 unhandled rejection
    try {
      if (onOpen) await onOpen();
    } catch (err) {
      console.error("重連後補抓資料失敗", err);
    }
  };
  ws.onmessage = async (e) => {
    lastInbound = Date.now(); // 有東西進來就表示這條連線還通
    try {
      const msg = JSON.parse(e.data);
      if (msg?.type === "pong") {
        pongSeen = true;
        return; // 心跳的回應不是業務事件，不要往下送
      }
      await onMessage(msg);
    } catch (err) {
      console.error("處理推播失敗", err);
    }
  };
  // onerror 之後瀏覽器一定會再送 onclose，重連統一由 onclose 負責；
  // 這裡只留個紀錄，方便事後對照是「連不上」還是「連上之後斷掉」
  ws.onerror = () => console.warn("WebSocket 連線發生錯誤");
  ws.onclose = () => {
    stopBeat();
    wsConnected = false;
    renderWsStatus();
    wsScheduleReconnect(onMessage, onOpen, onPoll);
  };
  return ws;
}
