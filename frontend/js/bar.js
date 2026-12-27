// 吧台頁面：兩欄訂單佇列，一張訂單一張卡片（卡片內列出所有品項）
// new → preparing → completed，推到 completed（待送達）就離開吧台佇列，
// 後面的送酒與「待送達超時」警示由服務生頁負責。
// 點卡片推進整張訂單；展開後可以單獨切換個別品項。
// Andon：超時門檻見 common.js 的 ANDON_THRESHOLDS，
//        超時時卡片變紅，並在角落跳出小提示卡（沒有聲音）

const NEXT_STATUS = { new: "preparing", preparing: "completed" };
const NEXT_LABEL = { new: "開始製作 ▶", preparing: "完成 ✓" };

// 坐在吧台的客人（見 common.js 的 isBarCounterSeat）調完直接隔著檯面遞過去，
// 所以「完成」那一步順手把訂單推到已送達，不用再繞一趟服務生的待送達。
// 站位與外帶不走這條路，按「完成」之後照常進待送達等服務生送。
// 走的是跟服務生頁完全一樣的狀態流程，delivered_at 照常蓋。
const DELIVER_LABEL = "完成並送出 ✓";

// 超時時的說明文字（不含 completed，那一類改在服務生頁觸發）
// 可以退回上一個狀態的，對應按鈕文字。delivered 不在裡面（外場已確認送達）
// delivered 不在裡面：已送達的訂單只出現在服務生頁，退回也在那裡做
const REVERT_LABEL = {
  preparing: "↩ 退回新訂單",
  completed: "↩ 退回製作中",
};

document.addEventListener("DOMContentLoaded", () => {
  const queues = {
    new: document.getElementById("queue-new"),
    preparing: document.getElementById("queue-preparing"),
  };
  const recipeToggle = document.getElementById("recipe-toggle");
  const recipeCaret = document.getElementById("recipe-caret");
  const recipeBody = document.getElementById("recipe-body");
  let recipeOpen = false; // 酒譜預設收合

  const showAndon = setupAndonToasts();
  // 防誤動：重繪會讓卡片往上跳，手指按下去和放開時可能不是同一張單
  const guard = createClickGuard(queues.preparing);
  // 製作中欄位增加卡片，不會移動新訂單，不該擋下一次接單。
  // 反過來新訂單位移時，窄螢幕下方的製作中欄位也可能跟著動。
  const startGuard = createClickGuard(queues.new);
  const busy = new Set();
  const selected = new Set();
  const batchBtn = document.getElementById("start-batch");
  const selectBtn = document.getElementById("select-orders");
  const mineBtn = document.getElementById("only-mine");
  const totals = document.getElementById("drink-totals");
  let mine = false;
  let batchRunning = false;
  let orders = [];
  let eligible = [];

  function syncButtons() {
    for (const queue of Object.values(queues)) {
      for (const li of queue.querySelectorAll("li[data-id]:not(.card-leaving)")) {
        const id = li.dataset.id;
        const pending = busy.has(id);
        const check = li.querySelector("[data-select]");
        if (check) check.checked = selected.has(id);
        li.classList.toggle("picked", !!check && check.checked);
        for (const field of li.querySelectorAll("input, button:not([data-recipe])")) {
          field.disabled = pending;
          if (field.dataset.groupNext) {
            const label = pending ? (check ? "接單中…" : "更新中…")
              : field.hasAttribute("data-also-deliver") ? DELIVER_LABEL : NEXT_LABEL[li.dataset.status];
            if (field.textContent.trim() !== label) field.textContent = label;
          }
        }
      }
    }
    selectBtn.textContent = selected.size ? "取消選取" : "全選未延後";
    selectBtn.disabled = batchRunning || (!selected.size && !eligible.length);
    batchBtn.textContent = batchRunning ? "接單中…" : `接單（${selected.size}）`;
    batchBtn.disabled = batchRunning || !selected.size;
  }

  function renderTotals(items) {
    // 僅計未延後且仍在等待的杯，客製另標，不能直接當成同一份配方。
    const counts = new Map();
    eligible = [];
    for (const order of items) {
      if (isDelayed(order)) continue;
      eligible.push(String(order.id));
      for (const item of order.items) {
        if (item.status !== "new") continue;
        const entry = counts.get(item.drink_id) || { name: item.drink_name, qty: 0, custom: 0 };
        entry.qty += item.quantity;
        if (item.special_request || item.substitutions?.length) entry.custom += item.quantity;
        counts.set(item.drink_id, entry);
      }
    }
    const active = new Set(items.map(o => String(o.id)));
    for (const id of selected) if (!active.has(id)) selected.delete(id);
    const html = [...counts.values()].map(c =>
      `<span>${escapeHtml(c.name)} <b>× ${c.qty}</b>${c.custom ? `（客製 ${c.custom}）` : ""}</span>`
    ).join("") || "目前沒有待製作的飲品";
    if (totals.innerHTML !== html) totals.innerHTML = html;
  }

  selectBtn.onclick = () => {
    if (selected.size) selected.clear();
    else for (const id of eligible) if (!busy.has(id)) selected.add(id);
    syncButtons();
  };
  // 卡片空白處與桌號沿用勾選框的切換流程。標籤會自行觸發勾選，不重複處理。
  queues.new.addEventListener("click", e => {
    if (e.target.closest("label, input, button, a, .card-leaving")) return;
    const card = e.target.closest("li[data-id]");
    if (!card || busy.has(card.dataset.id)) return;
    card.querySelector("input[data-select]:enabled")?.click();
  });
  queues.new.onchange = e => {
    const id = e.target.dataset.select;
    if (!id || busy.has(id)) return;
    if (e.target.checked) selected.add(id);
    else selected.delete(id);
    syncButtons();
  };
  mineBtn.onclick = async () => {
    if (!mine && !await ensureName()) return;
    mine = !mine;
    mineBtn.setAttribute("aria-pressed", String(mine));
    renderQueue.preparing.reset();
    renderOrders();
  };

  const renderQueue = {
    new: createListRenderer(queues.new, {
      markShifted() {
        startGuard.markShifted();
        if (matchMedia("(max-width: 900px)").matches) guard.markShifted();
      },
    }),
    preparing: createListRenderer(queues.preparing, guard),
  };

  // 已經跳過提醒的訂單，key = 訂單id:狀態（換一站會再提醒一次）
  const alerted = new Set();

  // ---------------- 目前是誰（認領人） ----------------
  // 名字存在這台裝置的 localStorage；沒有登入，這只是「這台現在誰在用」
  const STAFF_KEY = "bar_staff_name";
  const staffName = document.getElementById("staff-name");
  const staffDialog = document.getElementById("staff-dialog");
  const staffOptions = document.getElementById("staff-options");
  let pickResolve = null;

  function myName() {
    try {
      return localStorage.getItem(STAFF_KEY) || "";
    } catch {
      return "";
    }
  }
  function renderMyName() {
    staffName.textContent = myName() || "未選";
    staffName.classList.toggle("staff-unset", !myName());
  }

  // 跳出選名字的視窗，回傳選到的名字（按取消回 ""）
  const staffInput = document.getElementById("staff-input");
  const staffError = document.getElementById("staff-error");
  let activeStaff = []; // 選單裡啟用中的名字

  async function pickName() {
    staffOptions.innerHTML = '<p class="placeholder">載入中…</p>';
    staffInput.value = "";
    staffError.textContent = "";
    staffDialog.showModal();
    staffInput.focus();
    try {
      const { ready, staff } = await apiGet("/staff?active_only=true");
      activeStaff = staff.map((s) => s.name);
      staffOptions.innerHTML = staff.length
        ? staff.map((s) => `<button type="button" class="btn staff-option" data-name="${
            escapeHtml(s.name)}">${escapeHtml(s.name)}</button>`).join("")
        : ready
          ? ""
          : '<p class="placeholder">資料庫還沒升級，請先執行 python init_db.py。</p>';
    } catch (err) {
      staffOptions.innerHTML = `<p class="placeholder">讀取失敗：${escapeHtml(err.message)}</p>`;
    }
    return new Promise((resolve) => { pickResolve = resolve; });
  }

  // 直接輸入名字：加進工作人員名單（和後台新增是同一個 API），然後選它。
  // 名單裡已經有的啟用中名字就直接選；已停用的要到後台重新啟用
  document.getElementById("staff-add").addEventListener("submit", async (e) => {
    e.preventDefault();
    const name = staffInput.value.trim();
    staffError.textContent = "";
    if (!name) {
      staffError.textContent = "請輸入名字";
      return;
    }
    if (activeStaff.includes(name)) {
      closePicker(name);
      return;
    }
    try {
      await apiSend("POST", "/staff", { name });
      closePicker(name);
    } catch (err) {
      staffError.textContent = err.message === "名單裡已經有這個名字"
        ? "這個名字已經停用，請到後台「工作人員名單」重新啟用"
        : `沒有加入：${err.message}`;
    }
  });
  function closePicker(name) {
    if (name) {
      try {
        localStorage.setItem(STAFF_KEY, name);
      } catch { /* 無痕模式存不了，這次照樣用 */ }
      renderMyName();
    }
    staffDialog.close();
    pickResolve?.(name || myName());
    pickResolve = null;
  }
  staffOptions.addEventListener("click", (e) => {
    const b = e.target.closest("[data-name]");
    if (b) closePicker(b.dataset.name);
  });
  document.getElementById("staff-cancel").addEventListener("click", () => closePicker(""));
  staffDialog.addEventListener("cancel", () => closePicker(""));
  document.getElementById("staff-change").addEventListener("click", async () => {
    await pickName();
    await refresh(); // 「改由我做」按鈕要跟著目前的人變
  });
  renderMyName();

  // 要記名字的動作（開始製作、改由我做）：還沒選就先選，選完再繼續
  async function ensureName() {
    return myName() || (await pickName());
  }
  // 已完成／已送達的卡片：多列出四個階段的時間，方便事後核對
  function card(order) {
    const ref = order[ANDON_REF_FIELD[order.status]] ?? order.placed_at;
    // 別人在做的單，給一顆「改由我做」
    const takeOver = order.status === "preparing" && order.claimed_by !== myName();
    // 各品項狀態不一致時提示，讓吧台知道還有品項落後
    const mixed = new Set(order.items.map((i) => i.status)).size > 1;
    // 只有「完成」那一步會順手送出；開始製作那一步跟平常一樣
    const selfDeliver =
      order.status === "preparing" && isBarCounterSeat(order.table_number);
    return `
      <li data-id="${order.id}" data-status="${order.status}" data-ref="${ref}"
          data-restart="${escapeHtml(order.andon_restart_at ?? "")}"
          data-table="${escapeHtml(order.table_number)}"
          data-placed="${escapeHtml(order.placed_at)}"
          ${order.delivered_at ? `data-ended="${escapeHtml(order.delivered_at)}"` : ""}
          data-summary="${escapeHtml(order.summary)}">
        <div class="order-row card-head">
          ${order.status === "new" ? `<label class="pick"><input type="checkbox" data-select="${order.id}">選取</label>` : ""}
          <strong>${escapeHtml(tableLabel(order.table_number))}</strong>
          <span class="card-count">${order.item_count} 品項 / ${order.total_quantity} 杯</span>
          ${mixed ? '<span class="badge badge-preparing">品項進度不一</span>' : ""}
          <span class="order-time">${formatTime(order.placed_at)}</span>
        </div>
        ${claimBadge(order) || delayLabel(order)
          ? `<div class="card-flags">${claimBadge(order)}${delayLabel(order)}</div>`
          : ""}
        <div class="card-items">
          ${order.items
            .map(
              (i) => `<div class="card-item-brief"><button class="recipe-link" data-recipe="${i.id}" title="查看酒譜">${escapeHtml(i.drink_name)}</button> × ${i.quantity}${
                swapLine(i)
              }${
                i.special_request ? `<span class="order-note">備註：${escapeHtml(i.special_request)}</span>` : ""
              }</div>`
            )
            .join("")}
        </div>
        <div class="card-action">
          <span class="elapsed"></span>
          <span class="total-wait"></span>
          ${REVERT_LABEL[order.status]
            ? `<button class="btn btn-revert" data-group-revert="${order.id}"
                  title="退回上一個狀態">${REVERT_LABEL[order.status]}</button>`
            : ""}
          ${takeOver
            ? `<button class="btn btn-small btn-ghost" data-take-over="${order.id}"
                  title="把認領人換成這台裝置的人">改由我做</button>`
            : ""}
          ${NEXT_STATUS[order.status]
            ? `<button class="btn btn-small btn-primary" data-group-next="${order.id}"
                    data-next-status="${NEXT_STATUS[order.status]}"
                    ${selfDeliver ? "data-also-deliver" : ""}>
                 ${selfDeliver ? DELIVER_LABEL : NEXT_LABEL[order.status]}
               </button>`
            : ""}
        </div>
      </li>`;
  }

  // Andon：計算每張卡片在目前狀態已停留多久，超時變紅並提醒
  function updateAndon() {
    const fresh = [];
    document.querySelectorAll(
      // 灰卡只是殘影，不計時也不觸發警報
      "#queue-new li[data-id]:not(.card-leaving), " +
        "#queue-preparing li[data-id]:not(.card-leaving)"
    ).forEach((li) => {
      const status = li.dataset.status;
      const state = andonState(status, li.dataset.ref, li.dataset.restart);
      if (!state) return; // 沒有門檻的狀態（已送達）不計時
      const { minutes, limit, overdue } = state;

      // 延後出酒期間暫停計時、不變紅（服務生頁設的，吧台這裡只顯示）
      li.querySelector(".elapsed").textContent = state.paused
        ? "延後中，暫停計時"
        : `已等 ${Math.floor(minutes)} / ${limit} 分`;
      li.classList.toggle("overdue", overdue);

      const key = `${li.dataset.id}:${status}`;
      if (overdue && !alerted.has(key)) {
        alerted.add(key);
        fresh.push({
          table: li.dataset.table,
          summary: li.dataset.summary,
          stage: ANDON_STAGE_LABELS[status],
          minutes,
        });
      }
    });

    if (fresh.length) showAndon(fresh);
  }

  // 總等待時間（下單到現在）。純顯示，不碰上面的超時判斷。
  function updateTotalWait() {
    document
      .querySelectorAll(".order-queue li[data-id]:not(.card-leaving)")
      .forEach(renderTotalWait);
  }

  // 重繪會替換整張卡片。按住下一張的瞬間若收到推播，等 click 後再畫，
  // 避免 pointerdown 和 pointerup 落在兩個 DOM 節點而漏接。長按也不能卡住刷新。
  let press = null;
  document.addEventListener("pointerdown", (event) => {
    if (!event.target.closest("button[data-group-next]")) return;
    const current = new Promise((resolve) => {
      const finish = () => {
        clearTimeout(timer);
        document.removeEventListener("pointerup", finish, true);
        document.removeEventListener("pointercancel", finish, true);
        setTimeout(resolve, 0);
      };
      const timer = setTimeout(finish, 400);
      document.addEventListener("pointerup", finish, true);
      document.addEventListener("pointercancel", finish, true);
    });
    press = current;
    current.then(() => { if (press === current) press = null; });
  });

  let requested = 0;
  let rendered = 0;
  const refresh = coalescedRefresh(async () => {
    const version = ++requested;
    // 新訂單／製作中不加日期條件，跨午夜還沒做完的訂單才不會從佇列消失。
    // 只拿已付款的單：客人在櫃檯付完錢才點單，沒收到錢的不該開始調。
    const result = await apiGet("/orders?payment_status=paid&bar_queue=true");
    if (press) await press;
    // 推播、接單回覆和輪詢可能同時到達，舊回應不能蓋掉已畫出的新清單。
    if (version < rendered) return;
    rendered = version;
    orders = result;
    renderOrders();
    scheduleResumeRefresh(orders, refresh);
  });

  function renderOrders() {
    for (const status of Object.keys(queues)) {
      // 後端已經濾過一次，這裡再濾一次當第二道防線
      const items = orders.filter(
        (o) => o.status === status && o.payment_status === "paid"
      );
      // 延後中的新訂單排到新訂單的最後面（同樣是延後中的，維持原本的先後）
      if (status === "new") {
        items.sort((a, b) => Number(isDelayed(a)) - Number(isDelayed(b)));
        renderTotals(items);
      } else {
        const count = items.length;
        if (mine) {
          const name = myName();
          for (let i = items.length - 1; i >= 0; --i)
            if (!name || items[i].claimed_by !== name) items.splice(i, 1);
        }
        document.getElementById("mine-count").textContent = mine
          ? `${myName()} · ${items.length} / ${count} 張` : `共 ${count} 張`;
      }
      renderQueue[status](
        items.length
          ? items.map(card).join("") // API 已依 placed_at 排序，先進先出
          : '<li class="placeholder">－</li>',
        new Set(items.map((o) => String(o.id)))
      );
    }
    syncButtons();
    updateAndon();
    updateTotalWait();

  }

  // ---------------- 酒譜（只讀） ----------------
  // 沒有配方的飲品（特調、無酒精飲料之類）照樣列出來，只是標成「無固定配方」，
  // 不能讓它們整個從清單消失，不然吧台會以為是漏了。
  function recipeCard(drink) {
    const lines = drink.items.length
      ? drink.items
          .map(
            (i) => `
            <div class="recipe-line">
              <span class="recipe-ing">${escapeHtml(i.ingredient_name)}</span>
              <span class="recipe-amount">${i.quantity_needed} ${escapeHtml(i.unit)}</span>
              ${i.note ? `<span class="recipe-note">${escapeHtml(i.note)}</span>` : ""}
            </div>`
          )
          .join("")
      : '<div class="recipe-line recipe-none">無固定配方</div>';
    return `
      <div class="recipe-card">
        <div class="recipe-name">${escapeHtml(drink.drink_name)}</div>
        ${lines}
      </div>`;
  }

  // 共用短期快取與進行中的請求。失敗不快取，配方異動、重連時立即失效。
  let cache = null;
  let recipeVersion = 0;
  const dialog = document.getElementById("quick-recipe");
  const detail = document.getElementById("quick-recipe-body");
  let openedItem;
  function recipes() {
    if (!cache || Date.now() >= cache.expires) {
      const entry = { expires: Date.now() + 60000 };
      entry.request = apiGet("/recipes").catch(err => {
        if (cache === entry) cache = null;
        throw err;
      });
      cache = entry;
    }
    return cache.request;
  }

  async function quickRecipe(item) {
    openedItem = item;
    const v = recipeVersion;
    detail.textContent = "載入中…";
    if (!dialog.open) dialog.showModal();
    try {
      const drinks = await recipes();
      if (openedItem !== item || v !== recipeVersion) return;
      const drink = drinks.find(d => d.drink_id === item.drink_id);
      detail.innerHTML = (drink ? recipeCard(drink) : "找不到這杯酒譜") +
        "<p>以上為單杯基本配方，請核對本單需求。</p>" + swapLine(item) +
        (item.special_request ? `<p class="order-note">備註：${escapeHtml(item.special_request)}</p>` : "");
    } catch (err) {
      if (openedItem === item && v === recipeVersion) detail.textContent = err.message;
    }
  }

  function clearRecipes() {
    cache = null;
    recipeVersion++;
    if (recipeOpen) renderRecipes();
    if (dialog.open) quickRecipe(openedItem);
  }

  async function renderRecipes() {
    recipeBody.innerHTML = '<p class="placeholder">載入中…</p>';
    const v = recipeVersion;
    let drinks;
    try {
      drinks = await recipes();
      if (v !== recipeVersion) return;
    } catch (err) {
      if (v !== recipeVersion) return;
      recipeBody.innerHTML = `<p class="placeholder">酒譜載入失敗：${escapeHtml(err.message)}</p>`;
      return;
    }
    // 依基酒分類排序，和服務生點餐選單用的是同一份順序
    recipeBody.innerHTML = sortedCategories(drinks)
      .map((category) => {
        const group = drinks.filter((d) => d.category === category);
        return `
          <section class="recipe-group">
            <h3>${escapeHtml(category)} <small>${group.length} 款</small></h3>
            <div class="recipe-grid">${group.map(recipeCard).join("")}</div>
          </section>`;
      })
      .join("");
  }

  recipeToggle.addEventListener("click", async () => {
    recipeOpen = !recipeOpen;
    recipeBody.hidden = !recipeOpen;
    recipeCaret.textContent = recipeOpen ? "▾" : "▸";
    recipeToggle.setAttribute("aria-expanded", String(recipeOpen));
    // 每次點開都重抓，經理剛改過配方也看得到最新的
    if (recipeOpen) await renderRecipes();
  });

  // 每張訂單獨立鎖定，選取批次共用相同的狀態 API 和認領規則。
  async function startOrders(ids) {
    const pending = ids.filter(id => !busy.has(id));
    if (!pending.length) return;
    for (const id of pending) busy.add(id);
    syncButtons();
    try {
      const actor = await ensureName();
      if (!actor) return;
      const failures = [];
      let cursor = 0;
      async function worker() {
        while (cursor < pending.length) {
          const id = pending[cursor++];
          try {
            await apiSend("PATCH", `/orders/${id}/status`, { status: "preparing", actor });
            selected.delete(id);
          } catch (err) {
            failures.push(`#${id} ${err.message}`);
          }
        }
      }
      await Promise.all(Array.from({ length: Math.min(4, pending.length) }, worker));
      const count = pending.length - failures.length;
      if (count) showActionToast(pending.length === 1
        ? `#${pending[0]} → ${STATUS_LABELS.preparing}` : `已接 ${count} 張`);
      if (failures.length) showActionToast("接單失敗：" + failures.join("、"));
      await guardedRefresh(refresh);
    } finally {
      for (const id of pending) busy.delete(id);
      syncButtons();
    }
  }

  batchBtn.onclick = async () => {
    if (batchRunning) return;
    batchRunning = true;
    try {
      await startOrders([...selected]);
    } finally {
      batchRunning = false;
      syncButtons();
    }
  };

  document.body.addEventListener("click", async e => {
    const btn = e.target.closest("button");
    if (!btn || btn.closest(".card-leaving")) return;
    const { recipe, groupNext, nextStatus, groupRevert, takeOver, alsoDeliver } = btn.dataset;
    if (recipe) {
      const item = orders.flatMap(o => o.items).find(i => String(i.id) === recipe);
      if (item) await quickRecipe(item);
      return;
    }
    const id = groupNext ?? groupRevert ?? takeOver;
    if (!id || busy.has(id)) return;
    if (nextStatus === "preparing") {
      if (startGuard.allow(btn)) await startOrders([id]);
      return;
    }
    if (!guard.allow(btn)) return;
    const li = btn.closest("li[data-id]");
    const label = `${tableLabel(li.dataset.table)} ${li.dataset.summary}`;
    busy.add(id);
    syncButtons();
    let completed = false;
    try {
      const actor = takeOver ? await ensureName() : myName() || null;
      if (takeOver && !actor) return;
      const action = takeOver ? "claim" : groupRevert ? "revert" : "status";
      let after = await apiSend("PATCH", `/orders/${id}/${action}`,
                                groupNext ? { status: nextStatus, actor } : { actor });
      // 吧台座位依舊先完成再送出，分開保留時間戳。
      if (alsoDeliver !== undefined) {
        completed = true;
        after = await apiSend("PATCH", `/orders/${id}/status`, { status: "delivered", actor });
      }
      showActionToast(`${label} → ${takeOver ? "改由 " + actor + " 製作" : STATUS_LABELS[after.status]}`);
    } catch (err) {
      showActionToast(`${label} ${completed ? "已完成，請核對送達" : "更新失敗"}：${err.message}`);
    } finally {
      await guardedRefresh(refresh);
      busy.delete(id);
      syncButtons();
    }
  });

  // 即時更新：收到訂單事件就刷新；重連成功時補抓斷線期間的變化。
  // 一律經過 guardedRefresh：後端出錯時狀態列會轉成「資料更新失敗，重試中」，
  // 不會讓畫面停在舊資料卻還寫著「已連線」。
  // 第三個參數是保底輪詢：推播失效（例如半開連線）時，最多 10 秒也會更新。
  // 走的是同一個 refresh，所以一樣經過 createListRenderer 的防誤觸。
  //
  // ⚠ 動這個呼叫（或上面的 refresh）之前與之後，請跑：
  //     python -m pytest tests/test_live_update.py -v
  //   三個參數少一個，吧台就會回到「要按 F5 才看得到新訂單」。規則見 CLAUDE.md。
  connectWebSocket(
    async (msg) => {
      if (/^(recipe_|drink_|ingredient_deleted|ingredient_metadata)/.test(msg.event)) clearRecipes();
      if (msg.event?.startsWith("order_")) await guardedRefresh(refresh);
    },
    async () => { clearRecipes(); await guardedRefresh(refresh); },
    refresh
  );

  // Andon 每 10 秒重算一次（不用重抓資料，只更新等待時間與變紅）
  setInterval(updateAndon, 10000);
  // 總等待時間同一個節奏更新（10 秒一次，至少每分鐘會跳一次數字）
  setInterval(updateTotalWait, 10000);
});
