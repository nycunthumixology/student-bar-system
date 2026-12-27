// 服務生頁面：
//  1. 待送達佇列（置頂）：吧台標記完成後出現在這裡，送到桌邊後按鈕切成「已送達」。
//     送酒是服務生的工作，所以「完成後未送達」的 Andon 超時也在這一頁觸發。
//  2. 購物車式點餐（一張訂單可含多種飲料）、選桌號、標記付款
// 訂單在進入「製作中」之前可以修改品項或取消，
// 每次修改後端會把 edit_count +1，作為輸入錯誤率的量測依據

// 服務生頁沒有選名字，事件紀錄一律記成「服務生」
const WAITER = "服務生";

// 待送達的下一步只有「已送達」一種
const DELIVER_NEXT = "delivered";
const DELIVER_LABEL = "已送出 🚚";
// 待送達在角色分工時搬到這一頁，所以「退回製作中」也放在這裡
const REVERT_LABEL = "↩ 退回製作中";

// 購物車的軟上限：超過這個杯數送出前先問一次。
// 一杯一張單，一次會建立 N 張單，誤按的代價比以前高
const CART_WARN_SIZE = 10;

// 本場訂單預設只排這麼多張，其餘點「顯示全部」才展開。
// 一杯一單之後單量變多，整晚幾百張全部渲染會讓手機捲不完
const PAYLIST_PAGE = 20;

// 已完成／已送達區塊的退回按鈕文字。退回已送達只限當日訂單，後端會擋
const DONE_REVERT_LABEL = {
  completed: "↩ 退回製作中",
  delivered: "↩ 退回待送達",
};

document.addEventListener("DOMContentLoaded", () => {
  const tableSelect = document.getElementById("table-number");
  const categorySelect = document.getElementById("category-select");
  const drinkSelect = document.getElementById("drink-select");
  const addForm = document.getElementById("add-item-form");
  const specialInput = document.getElementById("special-request");
  const swapBox = document.getElementById("swap-box");
  const swapToggle = document.getElementById("swap-toggle");
  const swapPicker = document.getElementById("swap-picker");
  const cartList = document.getElementById("cart-list");
  const cartCount = document.getElementById("cart-count");
  const submitBtn = document.getElementById("cart-submit");
  const clearBtn = document.getElementById("cart-clear");
  const orderList = document.getElementById("order-list");
  const deliverList = document.getElementById("queue-completed");
  const deliverCount = document.getElementById("deliver-count");
  const unpaidCount = document.getElementById("unpaid-count");
  const doneList = document.getElementById("queue-done");
  const doneToggle = document.getElementById("done-toggle");
  const doneCaret = document.getElementById("done-caret");
  const doneCount = document.getElementById("done-count");

  let availableDrinks = []; // 供修改表單重建下拉選單
  let cart = []; // 待送出的杯：{drink_id, drink_name, quantity, special_request, substitutions}，一列一張單
  // 各飲品可以換的原料：{drink_id: [{from_ingredient_id, name, unit, quantity,
  //                                 options: [{id, name, in_stock}]}]}
  let swapOptions = {};
  let editingId = null; // 正在編輯中的訂單 id
  let payListExpanded = false; // 付款清單是否已展開全部
  let pendingRefresh = false; // 編輯期間收到的更新，等編輯結束再套用
  const expandedSettled = new Set(); // 已結清訂單被點開的，重繪後要保持
  let doneOpen = false; // 整個區塊預設收合

  // 外場只有操作失敗時才提示。
  // 這一頁畫面本來就滿，左下角的提示會壓到購物車與「已收款並送出」，
  // 所以不呼叫 setupAndonToasts／showActionToast；
  // 超時一律只靠紅色逾時卡片（.overdue）與「已等 N 分」提醒，沒有聲音。
  // 防誤動：重繪會讓卡片往上跳，手指按下去和放開時可能不是同一張單
  const guard = createClickGuard();

  // 按鈕所在那張卡片的「桌號 飲料」，給取消／補標的二次確認用，
  // 讓對話框講清楚要動到的是哪一張單
  function cardLabel(btn) {
    const li = btn.closest("li[data-id], li[data-order]");
    if (!li) return "";
    const table = li.dataset.table ?? li.querySelector("strong")?.textContent ?? "";
    const summary = li.dataset.summary ?? "";
    return `${li.dataset.table ? tableLabel(table) : table.trim()} ${summary}`.trim();
  }
  const deliveryGuard = createClickGuard(deliverList);
  const delivering = new Set();
  const renderDeliverList = createListRenderer(deliverList, {
    markShifted() {
      deliveryGuard.markShifted();
      guard.markShifted();
    },
  });
  function syncDeliveryButtons() {
    for (const list of [deliverList, doneList, orderList]) {
      for (const el of list.querySelectorAll("[data-id], [data-order]")) {
        const pending = delivering.has(el.dataset.id ?? el.dataset.order);
        for (const button of el.querySelectorAll("button")) {
          if (pending && !button.disabled) {
            button.disabled = true;
            button.dataset.deliveryBusy = "1";
          } else if (!pending && button.dataset.deliveryBusy) {
            button.disabled = false;
            delete button.dataset.deliveryBusy;
          }
        }
      }
    }
  }
  const renderDoneList = createListRenderer(doneList, guard);
  const renderOrderList = createListRenderer(orderList, guard, "data-order");

  doneToggle.addEventListener("click", () => {
    doneOpen = !doneOpen;
    doneList.hidden = !doneOpen;
    doneCaret.textContent = doneOpen ? "▾" : "▸";
    doneToggle.setAttribute("aria-expanded", String(doneOpen));
  });

  // 出餐位置：吧台、站位排在桌 1 ~ 13 之前
  tableOptions().forEach((value) =>
    tableSelect.add(new Option(tableLabel(value), value))
  );

  // 兩段式選酒：先選基酒分類，飲料選單只列該分類的酒。
  // 兩個選單都會在重繪時盡量保留原本的選擇（經理改酒單時會透過 WebSocket 重繪）。
  function renderCategories() {
    const keep = categorySelect.value;
    const categories = sortedCategories(availableDrinks);
    categorySelect.innerHTML = "";
    categories.forEach((c) => {
      const count = availableDrinks.filter((d) => d.category === c).length;
      categorySelect.add(new Option(`${c}（${count}）`, c));
    });
    if (categories.includes(keep)) categorySelect.value = keep;
  }

  function drinksInCategory() {
    return availableDrinks.filter((d) => d.category === categorySelect.value);
  }

  function renderDrinks() {
    const keep = drinkSelect.value;
    const list = drinksInCategory();
    drinkSelect.innerHTML = "";
    // 分類已經在上面選過了，這裡不用再重複標分類
    list.forEach((d) => drinkSelect.add(new Option(d.name, d.id)));
    if (list.some((d) => String(d.id) === keep)) drinkSelect.value = keep;
  }

  async function loadDrinks() {
    const drinks = await apiGet("/drinks");
    availableDrinks = drinks.filter((d) => d.is_available);
    renderCategories();
    renderDrinks();
    await loadSwapOptions();
  }

  categorySelect.addEventListener("change", () => {
    renderDrinks();
    renderSwapPicker();
  });
  drinkSelect.addEventListener("change", () => renderSwapPicker());

  // ---------------- 換酒 ----------------
  // 規則全在後端（同群組、同單位、不在這杯配方裡）；這裡只負責畫出選單。
  // 缺貨的牌子照樣列出但不能選，讓服務生知道「有這支，只是現在沒了」。
  async function loadSwapOptions() {
    swapOptions = (await apiGet("/substitutes/options")).drinks ?? {};
    renderSwapPicker(true);
  }

  function swapSlots(drinkId) {
    return swapOptions[drinkId] ?? [];
  }

  // 一個可換的原料一個下拉；value 是換上的原料 id，空字串就是照原酒譜
  function swapSelectsHtml(drinkId, chosen = []) {
    return swapSlots(drinkId)
      .map((slot) => {
        const cur = chosen.find((s) => s.from_ingredient_id === slot.from_ingredient_id);
        const curId = cur?.to_ingredient_id;
        let options = slot.options
          .map(
            (o) => `<option value="${o.id}" data-name="${escapeHtml(o.name)}"
                      ${o.id === curId ? "selected" : ""} ${o.in_stock ? "" : "disabled"}>
                      ${escapeHtml(o.name)}${o.in_stock ? "" : "（缺貨）"}</option>`
          )
          .join("");
        // 已經選的牌子不在選項裡了（被移出群組）：照樣列出來，
        // 不要默默變回原酒譜；送出時後端會擋下並說明，再請服務生改選
        if (curId != null && !slot.options.some((o) => o.id === curId)) {
          options += `<option value="${curId}" data-name="${escapeHtml(cur.to_name)}"
                        selected disabled>${escapeHtml(cur.to_name)}（已不能換）</option>`;
        }
        return `
          <label class="swap-slot">${escapeHtml(slot.name)}
            <select class="swap-select ${curId != null ? "swapped" : ""}"
                    data-swap-from="${slot.from_ingredient_id}"
                    data-swap-name="${escapeHtml(slot.name)}">
              <option value="">原酒譜：${escapeHtml(slot.name)} ${fmtQty(slot.quantity)} ${
                escapeHtml(slot.unit)}</option>
              ${options}
            </select>
          </label>`;
      })
      .join("");
  }

  // 讀回某個容器裡選好的換酒（沒換的原料不列）
  function readSwaps(container) {
    if (!container) return [];
    return [...container.querySelectorAll("select[data-swap-from]")]
      .filter((sel) => sel.value !== "")
      .map((sel) => ({
        from_ingredient_id: Number(sel.dataset.swapFrom),
        to_ingredient_id: Number(sel.value),
        from_name: sel.dataset.swapName,
        to_name: sel.selectedOptions[0]?.dataset.name ?? "",
      }));
  }

  // 送給後端的只要兩個 id，名稱以後端存的快照為準
  function swapPayload(swaps) {
    return (swaps ?? []).map(({ from_ingredient_id, to_ingredient_id }) => ({
      from_ingredient_id,
      to_ingredient_id,
    }));
  }

  // 點餐表單的換酒區。keep=true 是資料重抓（庫存、群組變了）時重畫，
  // 同一杯飲料已經選好的不能被洗掉；換了飲料就從原酒譜重新開始
  function renderSwapPicker(keep = false) {
    const drinkId = Number(drinkSelect.value);
    const sameDrink = swapPicker.dataset.drink === String(drinkId);
    const chosen = keep && sameDrink ? readSwaps(swapPicker) : [];
    const hasSlots = swapSlots(drinkId).length > 0;
    swapBox.hidden = !hasSlots;
    swapPicker.dataset.drink = String(drinkId);
    swapPicker.innerHTML = hasSlots ? swapSelectsHtml(drinkId, chosen) : "";
    if (!(keep && sameDrink)) swapPicker.hidden = true;
    updateSwapToggle();
  }

  function updateSwapToggle() {
    const n = swapPicker.querySelectorAll("select.swapped").length;
    swapToggle.textContent = n ? `🔁 換酒（已換 ${n} 項）` : "🔁 換酒";
    swapToggle.classList.toggle("swap-toggle-on", n > 0);
    swapToggle.setAttribute("aria-expanded", String(!swapPicker.hidden));
  }

  swapToggle.addEventListener("click", () => {
    swapPicker.hidden = !swapPicker.hidden;
    updateSwapToggle();
  });
  // 有換的下拉框標成藍色，一眼看得出哪一項不是原酒譜
  document.addEventListener("change", (e) => {
    if (!e.target.matches("select[data-swap-from]")) return;
    e.target.classList.toggle("swapped", e.target.value !== "");
    if (swapPicker.contains(e.target)) updateSwapToggle();
  });

  // 修改訂單的那一列空間有限，不拆成兩個選單，改用 optgroup 分組
  function drinkOptions(selectedId) {
    return sortedCategories(availableDrinks)
      .map((cat) => {
        const options = availableDrinks
          .filter((d) => d.category === cat)
          .map(
            (d) =>
              `<option value="${d.id}" ${d.id === selectedId ? "selected" : ""}>
                 ${escapeHtml(d.name)}</option>`
          )
          .join("");
        return `<optgroup label="${escapeHtml(cat)}">${options}</optgroup>`;
      })
      .join("");
  }

  // ---------------- 本次訂單（購物車） ----------------
  // 一杯酒就是一張訂單，所以購物車每一列固定一杯，同款點兩次就是兩列。
  // 送出時一列送一張單，不再把同款合併成 quantity=2。
  // 購物車總額。只要有一杯沒定價就回 null——加總出來一定少算，
  // 寧可讓服務生看到「金額未定」自己查，也不要給錯的數字去收錢。
  function cartTotal() {
    if (cart.some((it) => it.price == null)) return null;
    return cart.reduce((sum, it) => sum + it.price, 0);
  }

  const check = document.getElementById("cart-check");
  const recheck = document.getElementById("cart-recheck");
  let submitting = false;
  let checkVersion = 0;
  let checkTimer;

  function cartPayload() {
    return {
      table_number: tableSelect.value,
      items: cart.map(it => ({
        drink_id: it.drink_id, quantity: 1, expected_price: it.price,
        special_request: it.special_request, substitutions: swapPayload(it.substitutions),
      })),
    };
  }

  function preflight() {
    if (submitting) return;
    const version = ++checkVersion;
    clearTimeout(checkTimer);
    submitBtn.disabled = true;
    recheck.disabled = !cart.length;
    check.classList.remove("check-error");
    check.textContent = cart.length ? "正在檢查整車庫存…" : "";
    if (!cart.length) return;
    checkTimer = setTimeout(async () => {
      try {
        await apiSend("POST", "/orders/preflight", cartPayload());
        if (version !== checkVersion) return;
        check.textContent = "庫存足夠，可收款。送出時會再次核對。";
        submitBtn.disabled = false;
      } catch (err) {
        if (version !== checkVersion) return;
        check.textContent = "請先暫停收款 · " + err.message;
        check.classList.add("check-error");
      }
    }, 160);
  }
  recheck.onclick = preflight;

  function renderCart() {
    const total = cartTotal();
    cartCount.textContent = cart.length
      ? `（${cart.length} 杯，將建立 ${cart.length} 張單）`
      : "";
    // 客人已經在櫃檯付過錢，按鈕上寫出金額讓服務生按下去前能核對
    submitBtn.textContent = cart.length
      ? total == null
        ? "已收款（金額未定）並送出"
        : `已收款 $${total} 並送出`
      : "已收款並送出";
    preflight();
    clearBtn.disabled = cart.length === 0;

    cartList.innerHTML = cart.length
      ? cart
          .map(
            (it, idx) => `
            <li class="cart-item">
              <div class="cart-row">
                <span class="cart-seq">${idx + 1}</span>
                <span class="cart-name">${escapeHtml(it.drink_name)}</span>
                <span class="cart-price">${it.price == null ? "—" : `$${it.price}`}</span>
                <button class="btn btn-small btn-ghost" data-remove="${idx}">移除</button>
              </div>
              ${it.substitutions?.length
                ? `<div class="swap-picker cart-swaps" data-cart-swaps="${idx}">
                     ${swapSelectsHtml(it.drink_id, it.substitutions)}
                   </div>`
                : ""}
              <input type="text" class="cart-note" placeholder="特殊需求"
                     value="${escapeHtml(it.special_request ?? "")}" data-note="${idx}">
            </li>`
          )
          .join("")
      : '<li class="placeholder">還沒加入任何品項</li>';
  }

  addForm.addEventListener("submit", (e) => {
    e.preventDefault();
    if (submitting) return;
    const drink = availableDrinks.find((d) => String(d.id) === drinkSelect.value);
    if (!drink) return;

    // 同款不合併：一列就是一杯，也就是之後的一張單
    cart.push({
      drink_id: drink.id,
      drink_name: drink.name,
      quantity: 1,
      price: drink.price ?? null, // 只給畫面核對用，實際金額以後端的快照為準
      special_request: specialInput.value.trim() || null,
      substitutions: readSwaps(swapPicker),
    });

    specialInput.value = "";
    renderSwapPicker(); // 下一杯從原酒譜開始
    renderCart();
  });

  // 車內品項的加減、移除
  cartList.addEventListener("click", (e) => {
    const btn = e.target.closest("button");
    if (!btn) return;
    const { remove } = btn.dataset;
    if (remove === undefined) return;
    cart.splice(Number(remove), 1);
    renderCart();
  });
  cartList.addEventListener("change", (e) => {
    const { note } = e.target.dataset;
    if (note !== undefined) {
      cart[Number(note)].special_request = e.target.value.trim() || null;
    }
    // 購物車裡改換酒（含改回原酒譜）
    const box = e.target.closest("[data-cart-swaps]");
    if (box && e.target.matches("select[data-swap-from]")) {
      cart[Number(box.dataset.cartSwaps)].substitutions = readSwaps(box);
      renderCart();
    }
  });

  clearBtn.addEventListener("click", () => {
    cart = [];
    renderCart();
  });

  submitBtn.addEventListener("click", async () => {
    if (submitting || submitBtn.disabled || !cart.length) return;
    if (cart.length > CART_WARN_SIZE && !confirm(`將建立 ${cart.length} 張單，確定送出？`)) return;
    const payload = cartPayload();
    submitting = true;
    ++checkVersion;
    const panel = submitBtn.closest(".panel-order");
    panel.inert = true;
    submitBtn.disabled = true;
    check.textContent = "整批送出中…";
    let failure;
    try {
      await apiSend("POST", "/orders/batch", payload);
      cart = [];
    } catch (err) {
      failure = err;
    } finally {
      submitting = false;
      panel.inert = false;
    }
    if (failure) {
      // 網路中斷有可能發生在伺服器提交之後，不自動重送。
      check.classList.add("check-error");
      check.textContent = failure.status >= 400 && failure.status < 500
        ? `本批未成立，請核對收款與品項。 ${failure.message}`
        : "送單結果未確認，請先核對本場訂單，避免重複收款或送單。";
      recheck.disabled = false;
    } else {
      renderCart();
      check.textContent = `已送出 ${payload.items.length} 杯 · ${tableLabel(payload.table_number)}`;
    }
    await guardedRefresh(refreshOrders);
  });

  // ---------------- 延後出酒 ----------------
  // 新訂單和待送達可以延後：選「預計送酒給客人的時間」，期間暫停逾時計時。
  // 新訂單會在預計時間前 20 分鐘恢復（所以只能選 20 分鐘以後），待送達時間到就恢復。
  // 規則以後端為準（backend/delays.py），這裡只是先擋掉明顯不行的選擇。
  function delayButton(order) {
    if (isDelayed(order)) {
      return `<button class="btn btn-small btn-resume" data-resume="${order.id}"
                      title="提前結束延後，從現在開始計時">⏩ 繼續</button>`;
    }
    return `<button class="btn btn-small btn-ghost" data-delay="${order.id}"
                    data-delay-status="${order.status}" title="客人暫時離開或還沒喝完，延後出酒">延後</button>`;
  }

  const delayDialog = document.getElementById("delay-dialog");
  const delayTime = document.getElementById("delay-time");
  const delayHint = document.getElementById("delay-hint");
  const delayPreview = document.getElementById("delay-preview");
  const delayError = document.getElementById("delay-error");
  const delayConfirm = document.getElementById("delay-confirm");
  let delayTarget = null; // { id, status }

  const pad = (n) => String(n).padStart(2, "0");
  const hhmm = (d) => `${pad(d.getHours())}:${pad(d.getMinutes())}`;
  // 這個營業日在凌晨 5 點結束
  function businessDayEnd() {
    const now = new Date();
    const end = new Date(now);
    end.setHours(5, 0, 0, 0);
    if (now.getHours() >= 5) end.setDate(end.getDate() + 1);
    return end;
  }
  // 時間選單只有時:分；比現在早的就當成過了午夜的那一天
  function pickedTime() {
    if (!delayTime.value) return null;
    const [h, m] = delayTime.value.split(":").map(Number);
    const t = new Date();
    t.setHours(h, m, 0, 0);
    if (t <= new Date()) t.setDate(t.getDate() + 1);
    return t;
  }
  function checkDelay() {
    const t = pickedTime();
    const now = Date.now();
    let problem = "";
    if (!t) problem = "請選一個時間";
    else if (t > businessDayEnd()) problem = "不能超過這個營業日（凌晨 5 點換日）";
    else if (delayTarget.status === "new" && t.getTime() < now + 20 * 60000 - 30000) {
      problem = "新訂單只能選 20 分鐘以後的時間";
    }
    delayConfirm.disabled = Boolean(problem);
    delayError.textContent = t ? problem : "";
    if (t && !problem) {
      const resume = delayTarget.status === "new" ? new Date(t.getTime() - 20 * 60000) : t;
      delayPreview.textContent = resume.getTime() <= now + 60000
        ? `預計 ${hhmm(t)} 送酒，逾時從現在重新計時。`
        : `預計 ${hhmm(t)} 送酒，${hhmm(resume)} 恢復計時。`;
    } else {
      delayPreview.textContent = "";
    }
  }
  function openDelay(id, status, label) {
    delayTarget = { id, status };
    document.getElementById("delay-order").textContent = label;
    delayHint.textContent = status === "new"
      ? "新訂單會在預計送酒前 20 分鐘恢復計時，所以只能選 20 分鐘以後。"
      : "待送達會在預計送酒時間到時恢復計時。";
    delayTime.value = "";
    checkDelay();
    delayDialog.showModal();
  }
  document.getElementById("delay-quick").addEventListener("click", (e) => {
    const b = e.target.closest("[data-plus]");
    if (!b) return;
    // 無條件進位到下一分鐘，「+20」才一定滿 20 分鐘
    const t = new Date(Date.now() + Number(b.dataset.plus) * 60000 + 59999);
    delayTime.value = hhmm(t);
    checkDelay();
  });
  delayTime.addEventListener("input", checkDelay);
  document.getElementById("delay-cancel").addEventListener("click", () => delayDialog.close());
  document.getElementById("delay-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    checkDelay();
    if (delayConfirm.disabled) return;
    delayConfirm.disabled = true;
    try {
      await apiSend("POST", `/orders/${delayTarget.id}/delay`,
                    { serve_at: pickedTime().toISOString(), actor: WAITER });
      delayDialog.close();
      await refreshOrders();
    } catch (err) {
      delayError.textContent = `沒有延後：${err.message}`;
      delayConfirm.disabled = false;
    }
  });

  // 延後／繼續兩顆按鈕在待送達卡片與本場訂單都有，統一在這裡處理
  document.body.addEventListener("click", async (e) => {
    const btn = e.target.closest("button[data-delay], button[data-resume]");
    if (!btn || !guard.allow(btn)) return;
    if (btn.dataset.delay) {
      openDelay(btn.dataset.delay, btn.dataset.delayStatus, cardLabel(btn));
      return;
    }
    try {
      await guard.lock(async () => {
        await apiSend("POST", `/orders/${btn.dataset.resume}/resume`, { actor: WAITER });
        await refreshOrders();
      });
    } catch (err) {
      alert(`操作失敗：${err.message}`);
      await refreshOrders();
    }
  });

  // ---------------- 待送達佇列 ----------------
  // 卡片與操作方式沿用原本吧台頁的待送達欄位：整張切換，或展開逐項切換。
  // 狀態切換打的是同一組既有 API，後端邏輯（含寫入 delivered_at）完全沒變。
  function deliverCard(order) {
    const ref = order.completed_at ?? order.placed_at;
    const mixed = new Set(order.items.map((i) => i.status)).size > 1;
    // 坐吧台的單提示一下，免得吧台已經遞出去了服務生又跑一趟。
    // 只是標示，按鈕照樣留著：吧台漏按時服務生仍然要能把它結掉。
    const barHint = barDeliveryHint(order.table_number);
    return `
      <li data-id="${order.id}" data-status="${order.status}" data-ref="${ref}"
          data-restart="${escapeHtml(order.andon_restart_at ?? "")}"
          data-table="${escapeHtml(order.table_number)}"
          data-placed="${escapeHtml(order.placed_at)}"
          data-summary="${escapeHtml(order.summary)}">
        <div class="order-row card-head">
          <strong>${escapeHtml(tableLabel(order.table_number))}</strong>
          <span class="card-count">${order.item_count} 品項 / ${order.total_quantity} 杯</span>
          ${mixed ? '<span class="badge badge-preparing">品項進度不一</span>' : ""}
          ${barHint
            ? `<span class="badge badge-bar-deliver"
                     title="這個位置吧台搆得到，可能已經直接遞給客人了">${barHint}</span>`
            : ""}
          ${order.revert_count > 0
            ? `<span class="badge badge-reverted" title="這張訂單曾經被退回上一步">↩ 已退回</span>`
            : ""}
          <span class="order-time">${formatTime(order.placed_at)}</span>
        </div>
        ${claimBadge(order) || delayLabel(order)
          ? `<div class="card-flags">${claimBadge(order)}${delayLabel(order)}</div>`
          : ""}
        <div class="card-items">
          ${order.items
            .map(
              (i) => `<div class="card-item-brief">${escapeHtml(i.drink_name)} × ${i.quantity}${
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
          <button class="btn btn-revert" data-group-revert="${order.id}"
                  title="退回上一個狀態">${REVERT_LABEL}</button>
          ${delayButton(order)}
          <button class="btn btn-small btn-primary" data-group-next="${order.id}"
                  data-next-status="${DELIVER_NEXT}">${DELIVER_LABEL}</button>
        </div>
      </li>`;
  }

  function renderDeliver(orders) {
    const pending = orders.filter((o) => o.status === "completed");
    deliverCount.textContent = pending.length;
    deliverCount.hidden = pending.length === 0;
    renderDeliverList(
      pending.length
        ? pending.map(deliverCard).join("") // API 已依 placed_at 排序，先完成的先送
        : '<li class="placeholder">目前沒有待送達的訂單</li>',
      new Set(pending.map((o) => String(o.id)))
    );
    updateAndon();
    updateTotalWait();
  }

  // ---------------- 已完成／已送達（當日，回頭核對用） ----------------
  // 這一區只負責「看」和「退回」，不再有往前推進的按鈕——
  // 還沒送出的單在上面的待送達區處理，不要有兩個地方都按得到「已送出」。

  function stageTimes(order) {
    const rows = [
      ["點單", order.placed_at],
      ["開始", order.started_at],
      ["完成", order.completed_at],
      ["送達", order.delivered_at],
    ];
    return `<div class="stage-times">${rows
      .map(([label, ts]) =>
        `<span><b>${label}</b> ${ts ? formatTime(ts) : "—"}</span>`)
      .join("")}</div>`;
  }

  function doneCard(order) {
    const mixed = new Set(order.items.map((i) => i.status)).size > 1;
    // 用 waitAttrs：已送達的總等待時間凍結在送達當下，
    // 和下面付款清單同一張單顯示的數字才會一致
    return `
      <li data-id="${order.id}" data-status="${order.status}" ${waitAttrs(order)}>
        <div class="order-row card-head">
          <strong>${escapeHtml(tableLabel(order.table_number))}</strong>
          <span class="card-count">${order.item_count} 品項 / ${order.total_quantity} 杯</span>
          ${statusBadge(order.status)}
          ${mixed ? '<span class="badge badge-preparing">品項進度不一</span>' : ""}
          ${order.revert_count > 0
            ? `<span class="badge badge-reverted" title="這張訂單曾經被退回上一步">↩ 已退回</span>`
            : ""}
          <span class="order-time">${formatTime(order.placed_at)}</span>
          ${totalLabel(order)}
        </div>
        <div class="card-items">
          ${order.items
            .map(
              (i) => `<div class="card-item-brief">${escapeHtml(i.drink_name)} × ${i.quantity}${
                swapLine(i)
              }${
                i.special_request ? `<span class="order-note">備註：${escapeHtml(i.special_request)}</span>` : ""
              }</div>`
            )
            .join("")}
        </div>
        <div class="card-action">
          <span class="total-wait"></span>
          ${DONE_REVERT_LABEL[order.status]
            ? `<button class="btn btn-revert" data-group-revert="${order.id}"
                  title="退回上一個狀態">${DONE_REVERT_LABEL[order.status]}</button>`
            : ""}
        </div>
        ${stageTimes(order)}
      </li>`;
  }

  function renderDone(orders) {
    // 只列本營業日做完的；前一晚殘留的未結單留在下面的付款清單處理，
    // 不要混進這一區，不然「今天做了幾杯」會看不準
    const done = orders
      .filter(
        (o) =>
          o.is_current_business_day &&
          (o.status === "completed" || o.status === "delivered")
      )
      .reverse(); // 新的在前
    doneCount.textContent = done.length;
    doneCount.hidden = done.length === 0;
    renderDoneList(
      done.length
        ? done.map(doneCard).join("")
        : '<li class="placeholder">本日還沒有完成的訂單</li>',
      new Set(done.map((o) => String(o.id)))
    );
    doneList
      .querySelectorAll("li[data-id]:not(.card-leaving)")
      .forEach(renderTotalWait);
  }

  doneList.addEventListener("click", async (e) => {
    const btn = e.target.closest("button");
    if (!btn) return;
    const { groupRevert } = btn.dataset;
    if (groupRevert === undefined) return;
    if (!guard.allow(btn)) return; // 卡片剛位移過，這一次不算數

    try {
      await guard.lock(async () => {
        // 誤觸要能快速修正，所以不做二次確認
        await apiSend("PATCH", `/orders/${groupRevert}/revert`, { actor: WAITER });
        await refreshOrders();
      });
    } catch (err) {
      alert(`退回失敗：${err.message}`);
      await refreshOrders(); // 可能被別台裝置先更新了，重抓一次
    }
  });

  // Andon：待送達停留超過門檻就整張變紅（浮動提示只在吧台頁，也沒有聲音）。
  // 門檻與計時基準都沿用 common.js，和原本吧台頁的那一類完全相同。
  function updateAndon() {
    // 灰卡只是殘影，不計時也不變紅
    deliverList.querySelectorAll("li[data-id]:not(.card-leaving)").forEach((li) => {
      const state = andonState(li.dataset.status, li.dataset.ref, li.dataset.restart);
      if (!state) return;
      const { minutes, limit, overdue } = state;
      li.querySelector(".elapsed").textContent = state.paused
        ? "延後中，暫停計時"
        : `已等 ${Math.floor(minutes)} / ${limit} 分`;
      li.classList.toggle("overdue", overdue);
    });
  }

  // 總等待時間（下單到現在）。純顯示，不碰上面的超時判斷。
  function updateTotalWait() {
    deliverList
      .querySelectorAll("li[data-id]:not(.card-leaving)")
      .forEach(renderTotalWait);
    orderList
      .querySelectorAll("li[data-order]:not(.card-leaving)")
      .forEach(renderTotalWait);
  }

  deliverList.addEventListener("click", async (e) => {
    const btn = e.target.closest("button");
    if (!btn) return;
    const { groupNext, nextStatus, groupRevert } = btn.dataset;
    if (groupNext === undefined && groupRevert === undefined) return;
    const id = groupNext ?? groupRevert;
    if (delivering.has(id) || btn.closest(".card-leaving") || !deliveryGuard.allow(btn)) return;
    delivering.add(id);
    syncDeliveryButtons();
    try {
      if (groupRevert) {
        await apiSend("PATCH", `/orders/${id}/revert`, { actor: WAITER });
      } else {
        await apiSend("PATCH", `/orders/${id}/status`, { status: nextStatus, actor: WAITER });
      }
    } catch (err) {
      showActionToast(`${cardLabel(btn)} 更新失敗：${err.message}`);
    } finally {
      await guardedRefresh(refreshOrders);
      delivering.delete(id);
      syncDeliveryButtons();
    }
  });

  // ---------------- 已送出的訂單 ----------------
  // 訂單總額 = Σ(unit_price × 數量)。
  // 只要有任何一個品項沒有價格，整筆就顯示「—」——這時候加總出來的數字
  // 一定少算，寧可不顯示也不要給錯的金額。已取消的品項不計入。
  function orderTotal(order) {
    const billable = order.items.filter((i) => i.status !== "cancelled");
    if (!billable.length) return null;
    if (billable.some((i) => i.unit_price == null)) return null;
    return billable.reduce((sum, i) => sum + i.unit_price * i.quantity, 0);
  }

  function totalLabel(order) {
    const total = orderTotal(order);
    return `<span class="order-total">${total == null ? "—" : `NT$ ${total}`}</span>`;
  }

  function itemLines(order) {
    return order.items
      .map(
        (i) => `
        <div class="order-item-line">
          <span>${escapeHtml(i.drink_name)} × ${i.quantity}</span>
          ${statusBadge(i.status)}
          ${swapLine(i)}
          ${i.special_request
            ? `<span class="order-note">備註：${escapeHtml(i.special_request)}</span>`
            : ""}
        </div>`
      )
      .join("");
  }

  // 收完錢又送達的訂單已經沒有要處理的事，縮成一行，點一下才展開品項，
  // 把版面留給還需要注意的訂單
  function isSettled(o) {
    return o.payment_status === "paid" && o.status === "delivered";
  }

  // 已送達的訂單等待已經結束，帶上 data-ended 讓總等待時間凍結在送達當下
  function waitAttrs(o) {
    return `data-placed="${escapeHtml(o.placed_at)}"` +
      (o.delivered_at ? ` data-ended="${escapeHtml(o.delivered_at)}"` : "");
  }

  function settledRow(o) {
    const open = expandedSettled.has(o.id);
    return `
      <li data-order="${o.id}" class="order-settled ${open ? "open" : ""}"
          ${waitAttrs(o)}>
        <button class="settled-row" data-toggle-settled="${o.id}"
                aria-expanded="${open}">
          <span class="settled-caret">${open ? "▴" : "▾"}</span>
          <strong>${escapeHtml(tableLabel(o.table_number))}</strong>
          <span class="order-summary">${o.total_quantity} 杯</span>
          <span class="badge badge-paid">已付款</span>
          <span class="order-time">${formatTime(o.placed_at)}</span>
          <span class="total-wait"></span>
          ${totalLabel(o)}
        </button>
        ${open ? itemLines(o) : ""}
      </li>`;
  }

  function orderRow(o) {
    if (isSettled(o)) return settledRow(o);
    // 品項進入製作後就不能改了；桌號到送達前都還能改（客人換位子）
    const editable = o.status === "new";
    const canEditTable = o.status !== "delivered";
    // 前一營業日殘留的未結單：標出來，並給一個直接結掉的按鈕，
    // 不然它會一直掛在清單上，誰也不知道該不該動它
    const stale = !o.is_current_business_day;
    const classes = [
      o.payment_status === "unpaid" ? "order-unpaid" : "",
      stale ? "order-stale" : "",
    ].filter(Boolean).join(" ");
    return `
      <li data-order="${o.id}" class="${classes}" ${waitAttrs(o)}
          data-table="${escapeHtml(o.table_number)}"
          data-summary="${escapeHtml(o.summary)}">
        <div class="order-row">
          <strong>${escapeHtml(tableLabel(o.table_number))}</strong>
          <span class="order-summary">${o.item_count} 品項 / ${o.total_quantity} 杯</span>
          ${stale
            ? `<span class="badge badge-stale"
                     title="${escapeHtml(o.business_date)} 的單，還沒結清">前一營業日</span>`
            : ""}
          ${statusBadge(o.status)}
          <span class="badge ${o.payment_status === "paid" ? "badge-paid" : "badge-unpaid"}">
            ${o.payment_status === "paid" ? "已付款" : "未付款"}
          </span>
          ${o.edit_count > 0 ? `<span class="badge badge-edited">已改 ${o.edit_count} 次</span>` : ""}
          ${claimBadge(o)}
          ${o.status === "new" ? delayLabel(o) : ""}
          <span class="order-time">${formatTime(o.placed_at)}</span>
          <span class="total-wait"></span>
          ${totalLabel(o)}
          ${o.payment_status === "unpaid"
            ? `<button class="btn btn-small btn-primary" data-pay="${o.id}">標記付款</button>`
            : ""}
          ${o.status === "new" ? delayButton(o) : ""}
          ${canEditTable
            ? `<button class="btn btn-small btn-ghost" data-edit="${o.id}">${
                editable ? "修改" : "改桌號"
              }</button>`
            : ""}
          ${stale && o.status !== "delivered"
            ? `<button class="btn btn-small btn-primary" data-finish="${o.id}"
                       data-from="${o.status}">補標為已送達</button>`
            : ""}
          ${editable || stale
            ? `<button class="btn btn-small btn-danger" data-cancel="${o.id}">取消訂單</button>`
            : ""}
        </div>
        ${itemLines(o)}
      </li>`;
  }

  function tableSelectOptions(selected) {
    return tableOptions()
      .map(
        (v) => `<option value="${escapeHtml(v)}" ${v === selected ? "selected" : ""}>${
          escapeHtml(tableLabel(v))
        }</option>`
      )
      .join("");
  }

  // 編輯模式：整張訂單的品項就地變成可編輯清單。
  // 不提供「＋ 新增品項」：一杯一張單，要加飲料就另開一張新單。
  // 已經開始製作的訂單只開放改桌號，品項區塊整個不渲染。
  function editRow(o) {
    const canEditItems = o.status === "new";
    return `
      <li data-order="${o.id}" class="editing">
        <div class="edit-form">
          <strong>${canEditItems ? "修改訂單" : "改桌號"} #${o.id}</strong>
          <label class="field">桌號
            <select id="edit-table">${tableSelectOptions(o.table_number)}</select>
          </label>
          ${canEditItems
            ? `<div id="edit-items" data-paid-total="${orderTotal(o) ?? ""}">
                 ${o.items.map((i) => editItemRow(i)).join("")}
               </div>
               <p id="edit-money" class="edit-hint"></p>`
            : '<p class="edit-hint">已經開始製作，只能改桌號。</p>'}
          <div class="edit-actions">
            <button class="btn btn-small btn-primary" data-save="${o.id}">儲存修改</button>
            <button class="btn btn-small btn-ghost" data-discard="${o.id}">放棄</button>
          </div>
        </div>
      </li>`;
  }

  // 錢已經在建單時收過了，改成不同價格的酒就會跟收到的金額對不上。
  // 這裡即時算出差額提醒服務生補收或找零，系統本身不碰錢。
  function updateEditMoney() {
    const box = document.getElementById("edit-items");
    const hint = document.getElementById("edit-money");
    if (!box || !hint) return;

    const paid = box.dataset.paidTotal === "" ? null : Number(box.dataset.paidTotal);
    const rows = [...box.querySelectorAll("[data-edit-item]")];
    const prices = rows.map((row) => {
      const id = Number(row.querySelector('[data-field="drink"]').value);
      const qty = Number(row.querySelector('[data-field="quantity"]').value) || 1;
      const drink = availableDrinks.find((d) => d.id === id);
      return drink?.price == null ? null : drink.price * qty;
    });

    if (paid == null || prices.some((p) => p == null)) {
      hint.textContent = "有品項沒有定價，金額差額請自行確認。";
      hint.classList.remove("edit-money-warn");
      return;
    }
    const now = prices.reduce((sum, p) => sum + p, 0);
    const diff = now - paid;
    hint.textContent =
      diff === 0
        ? `金額不變：$${now}`
        : diff > 0
          ? `原 $${paid} → 現 $${now}，需補收 $${diff}`
          : `原 $${paid} → 現 $${now}，需找零 $${-diff}`;
    hint.classList.toggle("edit-money-warn", diff !== 0);
  }

  function editItemRow(item) {
    // 新的單一律一杯，數量不給改；但 10/16 之前的舊單可能是多杯，
    // 那就把數字原樣帶回去送出，不要被壓成 1 讓杯數憑空消失。
    const quantity = item?.quantity ?? 1;
    const drinkId = item?.drink_id ?? availableDrinks[0]?.id;
    return `
      <div class="edit-item" data-edit-item>
        <select data-field="drink">${drinkOptions(drinkId)}</select>
        <input type="hidden" value="${quantity}" data-field="quantity">
        ${quantity > 1 ? `<span class="edit-qty" title="舊格式的多杯訂單">× ${quantity}</span>` : ""}
        <input type="text" value="${escapeHtml(item?.special_request ?? "")}"
               data-field="special" placeholder="特殊需求">
        <button class="btn btn-small btn-ghost" data-remove-item>移除</button>
        <div class="swap-picker edit-swaps" data-field="swaps">${
          swapSelectsHtml(drinkId, item?.substitutions ?? [])
        }</div>
      </div>`;
  }

  let requested = 0;
  let rendered = 0;
  const refreshOrders = coalescedRefresh(async () => {
    const version = ++requested;
    // business_day=true：本營業日的單，外加任何還沒結清的。
    // 營業日的切點（凌晨 5 點）由後端算，前端不碰瀏覽器時間——
    // 裝置時鐘跑掉也不會看到錯的清單。
    const orders = await apiGet("/orders?business_day=true");
    if (version < rendered) return;
    rendered = version;
    // 延後到點自動恢復時重畫（標籤拿掉、開始計時、按鈕換回「延後」）
    scheduleResumeRefresh(orders, refreshOrders);
    // 待送達永遠要更新：服務生在改單時，吧台可能正好完成了另一張
    renderDeliver(orders);
    renderDone(orders);
    // 下方清單在編輯中不重繪，避免使用者打到一半的內容被蓋掉
    if (editingId !== null) {
      syncDeliveryButtons();
      pendingRefresh = true;
      return;
    }
    const active = orders.filter((o) => o.status !== "cancelled");
    const unpaidOrders = active.filter((o) => o.payment_status === "unpaid");
    const paidOrders = active
      .filter((o) => o.payment_status !== "unpaid")
      .sort((a, b) => b.id - a.id);

    // 新的單建立時就是已付款，所以未付款只會是舊資料或異常。
    // 數量不是零就講清楚，讓服務生知道有單要補處理。
    unpaidCount.textContent = unpaidOrders.length
      ? `⚠ ${unpaidOrders.length} 筆未付款`
      : "全部已收款 ✓";
    unpaidCount.classList.toggle("pay-count-warn", unpaidOrders.length > 0);

    // 前一營業日殘留的未結單排最前面，接著未付款，其餘新的在前
    const stale = active.filter((o) => !o.is_current_business_day);
    const fresh = active.filter((o) => o.is_current_business_day);
    const ordered = [
      ...stale.sort((a, b) => b.id - a.id),
      ...fresh.filter((o) => o.payment_status === "unpaid").sort((a, b) => b.id - a.id),
      ...fresh.filter((o) => o.payment_status !== "unpaid").sort((a, b) => b.id - a.id),
    ];

    // 一杯一單之後單量變多，只先排前 PAYLIST_PAGE 張，其餘點開才顯示
    const shown = payListExpanded ? ordered : ordered.slice(0, PAYLIST_PAGE);
    const hidden = ordered.length - shown.length;
    renderOrderList(
      ordered.length
        ? shown.map(orderRow).join("") +
          (hidden > 0 || payListExpanded
            ? `<li class="paylist-more">
                 <button class="btn btn-small btn-ghost" data-paylist-toggle>
                   ${payListExpanded ? "收合清單 ▴" : `顯示全部（還有 ${hidden} 張）▾`}
                 </button>
               </li>`
            : "")
        : '<li class="placeholder">尚無訂單</li>',
      new Set(shown.map((o) => String(o.id)))
    );
    syncDeliveryButtons();
    updateTotalWait();
  });

  async function openEditor(id) {
    const order = await apiGet(`/orders/${id}`);
    if (order.status === "delivered" || order.status === "cancelled") {
      alert("這筆訂單已經送達或取消，無法修改");
      return refreshOrders();
    }
    editingId = id;
    const li = orderList.querySelector(`li[data-order="${id}"]`);
    if (li) li.outerHTML = editRow(order);
    // 這一列被換成編輯表單，但 renderOrderList 記著的還是換掉之前的 html。
    // 不作廢的話，按「放棄」而且期間沒有任何資料變動時，重繪會算出一模一樣
    // 的 html 而被當成「沒變化」跳過，編輯表單就留在畫面上清不掉。
    renderOrderList.invalidate();
    updateEditMoney();
  }

  async function closeEditor() {
    editingId = null;
    pendingRefresh = false;
    await refreshOrders();
  }

  // 訂單列上的所有動作（事件委派，清單重繪也不會掉監聽）
  // 編輯表單換飲品時即時重算金額差額
  orderList.addEventListener("change", (e) => {
    if (e.target.matches('[data-field="drink"]')) {
      updateEditMoney();
      // 換了飲料，換酒選單跟著換成新飲料的，從原酒譜開始
      const row = e.target.closest("[data-edit-item]");
      row.querySelector('[data-field="swaps"]').innerHTML =
        swapSelectsHtml(Number(e.target.value), []);
    }
  });

  orderList.addEventListener("click", async (e) => {
    const btn = e.target.closest("button");
    if (!btn) return;
    const { pay, edit, cancel, save, discard, removeItem,
            toggleSettled, paylistToggle, finish, from } = btn.dataset;

    // 清單展開／收合只影響畫面
    if (paylistToggle !== undefined) {
      payListExpanded = !payListExpanded;
      await refreshOrders();
      return;
    }

    // 已結清訂單的展開／收合只影響畫面
    if (toggleSettled !== undefined) {
      const id = Number(toggleSettled);
      expandedSettled.has(id) ? expandedSettled.delete(id) : expandedSettled.add(id);
      await refreshOrders();
      return;
    }

    // 編輯表單內的移除品項只動畫面，不打 API（10/16 以前的舊單才可能有多個品項）
    if (removeItem !== undefined) {
      const rows = document.querySelectorAll("#edit-items [data-edit-item]");
      if (rows.length <= 1) {
        alert("訂單至少要有一個品項；要整張取消請按「放棄」後選取消訂單");
        return;
      }
      btn.closest("[data-edit-item]").remove();
      updateEditMoney();
      return;
    }

    // 這幾個都會改到訂單，要過防誤動那一關。
    // discard（放棄編輯）不打 API、也不動別張單，所以不擋。
    if ((pay || edit || cancel || save || finish !== undefined) && !guard.allow(btn)) {
      return;
    }

    const label = cardLabel(btn);
    try {
      if (pay) {
        await guard.lock(async () => {
          await apiSend("PATCH", `/orders/${pay}/payment`, { payment_status: "paid" });
          await refreshOrders();
        });
      } else if (edit) {
        await openEditor(edit);
      } else if (discard) {
        await closeEditor();
      } else if (cancel) {
        if (!confirm(`確定要取消訂單 #${cancel}（${label}）？食材會退回庫存。`)) return;
        await guard.lock(async () => {
          await apiSend("PATCH", `/orders/${cancel}/status`,
                        { status: "cancelled", actor: WAITER });
          await refreshOrders();
        });
      } else if (finish !== undefined) {
        // 殘留的單補標成已送達。狀態一步一步推，後端的流轉規則不放寬，
        // 每一階段的時間戳也照常蓋上，統計不會出現缺口。
        if (!confirm(`把訂單 #${finish}（${label}）補標為已送達？`)) return;
        await guard.lock(async () => {
          const path = STAGE_ORDER.slice(STAGE_ORDER.indexOf(from) + 1);
          for (const next of path) {
            await apiSend("PATCH", `/orders/${finish}/status`, { status: next, actor: WAITER });
          }
          await refreshOrders();
        });
      } else if (save) {
        const payload = {
          table_number: document.getElementById("edit-table").value,
        };
        // 已開始製作的訂單沒有品項區塊，這時只送桌號
        const rows = [...document.querySelectorAll("#edit-items [data-edit-item]")];
        if (rows.length) {
          const items = rows.map((row) => ({
            drink_id: Number(row.querySelector('[data-field="drink"]').value),
            quantity: Number(row.querySelector('[data-field="quantity"]').value),
            special_request: row.querySelector('[data-field="special"]').value.trim() || null,
            substitutions: swapPayload(readSwaps(row.querySelector('[data-field="swaps"]'))),
          }));
          if (items.some((i) => !(i.quantity >= 1))) {
            alert("每個品項的數量至少為 1");
            return;
          }
          payload.items = items;
        }
        await guard.lock(async () => {
          await apiSend("PATCH", `/orders/${save}`, payload);
        });
        await closeEditor();
      }
    } catch (err) {
      alert(`操作失敗：${err.message}`);
      if (save || cancel) await closeEditor();
    }
  });

  guardedRefresh(loadDrinks);
  renderCart();
  // 即時更新：訂單事件刷新訂單列表；經理端改動酒單時同步更新下拉選單；
  // 重連成功時補抓斷線期間的變化。
  // 一律經過 guardedRefresh：後端出錯時狀態列會轉成「資料更新失敗，重試中」，
  // 不會讓畫面停在舊資料卻還寫著「已連線」。
  //
  // ⚠ 動這個呼叫（或 refreshOrders）之前與之後，請跑：
  //     python -m pytest tests/test_live_update.py -v
  //   三個參數少一個，這一頁就會回到「要按 F5 才看得到新訂單」。規則見 CLAUDE.md。
  connectWebSocket(
    async (msg) => {
      if (msg.event?.startsWith("order_")) await guardedRefresh(refreshOrders);
      if (msg.event?.startsWith("drink_")) await guardedRefresh(loadDrinks);
      if (cart.length && /^(drink_|ingredient_|recipe_|substitute_)/.test(msg.event)) preflight();
      if (["ingredient_", "recipe_", "substitute_"].some((p) => msg.event?.startsWith(p))) {
        await guardedRefresh(loadSwapOptions);
      }
    },
    async () => {
      await guardedRefresh(async () => {
        await loadDrinks();
        await refreshOrders();
      });
    },
    // 保底輪詢只重抓訂單：酒單很少變，而且 drink_ 事件會推播，
    // 不需要每 10 秒重建一次下拉選單
    refreshOrders
  );

  // Andon 每 10 秒重算一次（不用重抓資料，只更新等待時間與變紅）
  setInterval(updateAndon, 10000);
  // 總等待時間同一個節奏更新（10 秒一次，至少每分鐘會跳一次數字）
  setInterval(updateTotalWait, 10000);
});
