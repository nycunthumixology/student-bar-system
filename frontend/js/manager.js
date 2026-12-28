// 經理頁面：儀表板（今日 KPI、熱門品項、超時訂單）+ 訂單總覽 + 庫存警示

document.addEventListener("DOMContentLoaded", async () => {
  const user = await sessionReady;
  if (!user) return;
  const canManage = user.is_admin === true;
  if (canManage) document.body.classList.add("can-manage");
  else document.querySelector(".topbar h1").append("（唯讀）");
  if (!canManage) {
    document.querySelector("#movement-panel h2").textContent = "庫存異動紀錄";
    document.querySelectorAll(".panel h2").forEach(heading => {
      if (["原料管理", "飲品管理", "配方管理"].includes(heading.textContent))
        heading.textContent = heading.textContent.replace("管理", "查詢");
    });
  }
  const kpiRow = document.getElementById("kpi-row");
  const topDrinks = document.getElementById("top-drinks");
  const overdueList = document.getElementById("overdue-list");
  const statsRow = document.getElementById("order-stats");
  const orderBody = document.getElementById("order-table-body");
  const alertList = document.getElementById("stock-alerts");
  const stockBody = document.getElementById("stock-table-body");
  const drinkBody = document.getElementById("drink-table-body");
  const recipeSelect = document.getElementById("recipe-drink-select");
  const recipeBody = document.getElementById("recipe-table-body");
  const recipeHint = document.getElementById("recipe-hint");

  let editingIngredient = null; // 正在編輯的原料 id
  let pendingStockRefresh = false; // 編輯期間收到的更新，等編輯結束再套用
  let editingDrink = null; // 正在編輯的飲品 id
  let drinks = [];
  let allIngredients = [];
  // 換酒的可替換群組。subReady=false 代表資料庫還沒跑 init_db.py，相關欄位全部藏起來
  let subGroups = [];
  let subReady = false;
  const groupList = document.getElementById("group-list");
  const groupHint = document.getElementById("group-hint");
  const groupAddForm = document.getElementById("group-add-form");
  const newIngredientGroup = document.getElementById("new-ingredient-group");

  function groupName(id) {
    return subGroups.find((g) => g.id === id)?.name ?? "";
  }

  function groupOptions(selectedId) {
    return `<option value="">不屬於換酒群組</option>` + subGroups
      .map((g) => `<option value="${g.id}" ${g.id === selectedId ? "selected" : ""}>${
        escapeHtml(g.name)}</option>`)
      .join("");
  }

  // 群組清單：每個群組列出成員，刪除群組不會刪掉原料
  function renderGroups() {
    groupAddForm.hidden = !subReady;
    newIngredientGroup.hidden = !subReady;
    if (!subReady) {
      groupHint.textContent = "資料庫還沒升級，換酒功能尚未啟用（請執行 python init_db.py）。";
      groupList.innerHTML = "";
      return;
    }
    const keep = newIngredientGroup.value;
    newIngredientGroup.innerHTML = groupOptions(null);
    newIngredientGroup.value = subGroups.some((g) => String(g.id) === keep) ? keep : "";
    groupList.innerHTML = subGroups.length
      ? subGroups
          .map(
            (g) => `
            <li class="group-item">
              <strong>${escapeHtml(g.name)}</strong>
              <span class="group-members">${
                g.members.length
                  ? g.members.map((m) => `${escapeHtml(m.name)}（${escapeHtml(m.unit)}）`).join("、")
                  : "還沒有原料"
              }</span>
              <button class="btn btn-small btn-danger" data-delete-group="${g.id}"
                      data-name="${escapeHtml(g.name)}">刪除</button>
            </li>`
          )
          .join("")
      : '<li class="placeholder">尚無群組</li>';
  }

  groupAddForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await apiSend("POST", "/substitutes/groups", {
        name: document.getElementById("new-group-name").value.trim(),
      });
      e.target.reset();
      await refreshStock();
    } catch (err) {
      alert(`新增群組失敗：${err.message}`);
    }
  });

  groupList.addEventListener("click", async (e) => {
    const btn = e.target.closest("button[data-delete-group]");
    if (!btn) return;
    if (!confirm(`確定刪除群組「${btn.dataset.name}」？裡面的原料會保留，只是不能再互相替換。`)) {
      return;
    }
    try {
      await apiSend("DELETE", `/substitutes/groups/${btn.dataset.deleteGroup}`);
      await refreshStock();
    } catch (err) {
      alert(`刪除群組失敗：${err.message}`);
    }
  });

  function kpiTile(label, value, warn = false) {
    return `
      <div class="stat-tile ${warn ? "stat-warn" : ""}">
        <div class="stat-label">${label}</div>
        <div class="stat-value">${value}</div>
      </div>`;
  }

  async function refreshStats() {
    const s = await apiGet("/stats");

    kpiRow.innerHTML = [
      kpiTile("今日訂單", s.today_orders),
      kpiTile("售出杯數", s.drinks_sold),
      kpiTile("平均製作時間", s.avg_prep_minutes == null ? "－" : `${s.avg_prep_minutes} 分`),
      // 原本的「未付款」格。未付款仍看得到：下方訂單總覽的統計列與每列的付款欄
      kpiTile(
        "今日營業額",
        `NT$ ${s.revenue.toLocaleString("en-US")}` +
          (s.unpriced_cups ? `<small class="stat-note">另有 ${s.unpriced_cups} 杯未定價未計入</small>` : "")
      ),
      kpiTile("超時訂單", s.overdue.length, s.overdue.length > 0),
      kpiTile("訂單修改率", `${s.edit_rate}%`, s.edited_orders > 0),
    ].join("");

    // 熱門品項：單一色相水平長條，值直接標在條尾
    if (s.top_drinks.length === 0) {
      topDrinks.innerHTML = '<span class="placeholder">今日尚無售出</span>';
    } else {
      const max = s.top_drinks[0].qty;
      topDrinks.innerHTML = s.top_drinks
        .map(
          (d) => `
          <div class="bar-row" title="${escapeHtml(d.name)}：${d.qty} 杯">
            <span class="bar-name">${escapeHtml(d.name)}</span>
            <span class="bar-track"><span class="bar-fill" style="width:${(d.qty / max) * 100}%"></span></span>
            <span class="bar-value">${d.qty}</span>
          </div>`
        )
        .join("");
    }

    overdueList.innerHTML = s.overdue.length
      ? s.overdue
          .map(
            (o) => `
            <li class="overdue-item">⏱ <strong>${escapeHtml(tableLabel(o.table_number))}</strong>
              ${escapeHtml(o.drink_name)} × ${o.quantity}
              ・ ${STATUS_LABELS[o.status]} 已卡 ${o.minutes_stuck} 分
              （門檻 ${o.threshold_minutes} 分）</li>`
          )
          .join("")
      : '<li class="placeholder">目前沒有超時訂單 ✓</li>';
  }

  async function refreshOrders() {
    // 只看本營業日：凌晨 5 點換日後，儀表板的訂單總覽就會歸零重新開始
    const orders = await apiGet("/orders?today=true");

    // 各狀態統計 + 未付款數
    const counts = {};
    let unpaid = 0;
    for (const o of orders) {
      counts[o.status] = (counts[o.status] ?? 0) + 1;
      if (o.payment_status === "unpaid" && o.status !== "cancelled") unpaid++;
    }
    statsRow.innerHTML =
      ["new", "preparing", "completed", "delivered"]
        .map(
          (s) =>
            `<div class="stat-card">${STATUS_LABELS[s]}<br><strong>${counts[s] ?? 0}</strong></div>`
        )
        .join("") +
      `<div class="stat-card ${unpaid ? "stat-warn" : ""}">未付款<br><strong>${unpaid}</strong></div>`;

    if (orders.length === 0) {
      orderBody.innerHTML = '<tr><td colspan="10" class="placeholder">尚無資料</td></tr>';
      return;
    }
    orderBody.innerHTML = [...orders]
      .reverse() // 新的在上面
      .map((o) => {
        // 超時的訂單整列標紅（門檻與吧台 Andon 看板相同）
        const andon = orderAndonState(o);
        return `
        <tr class="${andon?.overdue ? "row-overdue" : ""}"
            data-status="${o.status}" data-ref="${o[ANDON_REF_FIELD[o.status]] ?? o.placed_at}"
            data-restart="${escapeHtml(o.andon_restart_at ?? "")}">
          <td>${o.id}</td>
          <td>${escapeHtml(tableLabel(o.table_number))}</td>
          <td>${o.items
            .map((i) => `${escapeHtml(i.drink_name)} × ${i.quantity}${
              swapText(i) ? `<br><small>🔁 換酒：${escapeHtml(swapText(i))}</small>` : ""
            }${
              i.special_request ? `<br><small>📝 ${escapeHtml(i.special_request)}</small>` : ""
            }`)
            .join("<br>")}</td>
          <td>${o.total_quantity}</td>
          <td>${statusBadge(o.status)} ${claimBadge(o)} ${delayLabel(o)}</td>
          <td><span class="badge ${o.payment_status === "paid" ? "badge-paid" : "badge-unpaid"}">
            ${o.payment_status === "paid" ? "已付款" : "未付款"}</span></td>
          <td>${formatTime(o.placed_at)}</td>
          <td>${formatTime(o.completed_at) || "—"}</td>
          <td>${formatTime(o.delivered_at) || "—"}</td>
          <td><button class="btn btn-small btn-ghost" data-events="${o.id}"
                      aria-expanded="${openEvents.has(o.id)}">${
                openEvents.has(o.id) ? "收合 ▴" : "查看 ▾"}</button></td>
        </tr>
        ${openEvents.has(o.id)
          ? `<tr class="events-row"><td colspan="10" data-events-for="${o.id}">
               <span class="placeholder">載入中…</span></td></tr>`
          : ""}`;
      })
      .join("");
    // 重繪後，展開中的操作紀錄重新抓一次（可能剛好多了一筆）
    openEvents.forEach((id) => loadEvents(id));
    // 延後到點自動恢復時，把延後標籤拿掉
    scheduleResumeRefresh(orders, refreshOrders);
  }

  // ---------------- 每張單的操作紀錄 ----------------
  const openEvents = new Set();

  async function loadEvents(id) {
    const cell = orderBody.querySelector(`[data-events-for="${id}"]`);
    if (!cell) return;
    try {
      const events = await apiGet(`/orders/${id}/events`);
      cell.innerHTML = events.length
        ? `<table class="events-table">
             <thead><tr><th>時間</th><th>動作</th><th>誰按的</th><th>說明</th></tr></thead>
             <tbody>${events.map((e) => `
               <tr>
                 <td>${formatTime(e.created_at)}</td>
                 <td>${escapeHtml(e.label)}${
                   e.event_type === "revert" || e.event_type === "start" ||
                   e.event_type === "complete" || e.event_type === "deliver"
                     ? `<small>（${escapeHtml(STATUS_LABELS[e.from_status] ?? e.from_status)} → ${
                         escapeHtml(STATUS_LABELS[e.to_status] ?? e.to_status)}）</small>` : ""}${
                   e.item_id ? "<small>（單一品項）</small>" : ""}</td>
                 <td>${escapeHtml(e.actor)}</td>
                 <td>${escapeHtml(e.detail ?? "")}</td>
               </tr>`).join("")}</tbody>
           </table>`
        : '<span class="placeholder">還沒有任何操作紀錄</span>';
    } catch (err) {
      cell.innerHTML = `<span class="placeholder">讀取失敗：${escapeHtml(err.message)}</span>`;
    }
  }

  orderBody.addEventListener("click", (e) => {
    const btn = e.target.closest("button[data-events]");
    if (!btn) return;
    const id = Number(btn.dataset.events);
    openEvents.has(id) ? openEvents.delete(id) : openEvents.add(id);
    refreshOrders();
  });

  // ---------------- 工作人員名單 ----------------
  const staffList = document.getElementById("staff-list");
  const staffForm = document.getElementById("staff-add-form");

  async function refreshStaff() {
    if (!canManage) return;
    const { ready, staff } = await apiGet("/staff");
    staffForm.hidden = !ready;
    if (!ready) {
      staffList.innerHTML =
        '<li class="placeholder">資料庫還沒升級，請先執行 python init_db.py。</li>';
      return;
    }
    staffList.innerHTML = staff.length
      ? staff.map((s) => `
          <li class="group-item ${s.active ? "" : "staff-inactive"}">
            <strong>${escapeHtml(s.name)}</strong>
            <span class="group-members">${s.active ? "啟用中" : "已停用"}</span>
            ${s.is_admin ? "<strong>管理員</strong>" : `
            ${s.active && s.configured ? s.verified
              ? `<button class="btn btn-small btn-ghost" data-transfer="${s.id}" data-name="${escapeHtml(s.name)}">移交管理員</button>`
              : "<small>請先用目前的密碼登入一次，再重新整理後台</small>" : ""}
            <button class="btn btn-small btn-ghost" data-password="${s.id}" data-name="${escapeHtml(s.name)}"
              ${s.active ? "" : "disabled"}>${s.configured ? "重設密碼" : "設定密碼"}</button>
            <button class="btn btn-small btn-ghost" data-staff-toggle="${s.id}"
                    data-active="${s.active}">${s.active ? "停用" : "重新啟用"}</button>
            <button class="btn btn-small btn-danger" data-staff-delete="${s.id}"
                    data-name="${escapeHtml(s.name)}">刪除</button>`}
          </li>`).join("")
      : '<li class="placeholder">還沒有任何名字</li>';
  }

  const historyBox = document.getElementById("transfer-history");
  historyBox.parentElement.ontoggle = async () => {
    if (!historyBox.parentElement.open) return;
    try {
      const records = await apiGet("/auth/transfers");
      historyBox.textContent = records.length ? "" : "尚無交接紀錄";
      for (const row of records) {
        const li = document.createElement("li");
        li.textContent = new Date(row.transferred_at).toLocaleString("zh-TW", {timeZone:"Asia/Taipei"})
          + "　" + row.previous_name + " → " + row.successor_name;
        historyBox.append(li);
      }
    } catch (err) { historyBox.textContent = err.message; }
  };
  const handover = document.getElementById("transfer-admin");
  const transferForm = handover.querySelector("form");
  const transferError = handover.querySelector('[role="alert"]');
  handover.onclose = () => transferForm.reset();
  handover.querySelector('[type="button"]').onclick = () => handover.close();
  transferForm.onsubmit = async e => {
    e.preventDefault();
    const field = transferForm.querySelector('[type="password"]');
    const buttons = transferForm.querySelectorAll("button");
    buttons.forEach(b => b.disabled = true);
    handover.oncancel = ev => ev.preventDefault();
    try {
      await apiSend("POST", "/auth/transfer/" + handover.dataset.key, {password:field.value});
      handover.close();
      if (sessionChannel) sessionChannel.postMessage("logout");
      alert("移交完成，請接任者重新登入並確認後台。");
      location.replace("/login.html");
    } catch (err) {
      transferError.textContent = err.status ? err.message : "連線中斷，請重新登入核對權限後再操作。";
    } finally {
      field.value = "";
      buttons.forEach(b => b.disabled = false);
      handover.oncancel = null;
    }
  };

  staffForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await apiSend("POST", "/staff", { name: document.getElementById("new-staff-name").value.trim() });
      e.target.reset();
      await refreshStaff();
    } catch (err) {
      alert(`新增失敗：${err.message}`);
    }
  });

  const dialog = document.getElementById("set-password");
  const passForm = dialog.querySelector("form");
  const passError = dialog.querySelector('[role="alert"]');
  dialog.querySelector('button[type="button"]').onclick = () => dialog.close();
  dialog.onclose = () => passForm.reset();
  passForm.onsubmit = async e => {
    e.preventDefault();
    const [first, second] = passForm.querySelectorAll("input");
    if (first.value !== second.value) {
      passError.textContent = "兩次密碼不相同";
      return;
    }
    const submit = passForm.querySelector("button");
    submit.disabled = true;
    try {
      await apiSend("PUT", "/auth/password/" + dialog.dataset.key, {password:first.value});
      dialog.close();
      showActionToast("密碼已更新");
      await refreshStaff();
    } catch (error) { passError.textContent = error.message; }
    finally { submit.disabled = false; }
  };

  staffList.addEventListener("click", async (e) => {
    const btn = e.target.closest("button");
    if (!btn) return;
    try {
      if (btn.dataset.transfer) {
        handover.dataset.key = btn.dataset.transfer;
        document.getElementById("transfer-target").textContent = "接任者　" + btn.dataset.name;
        transferError.textContent = "";
        handover.showModal();
        return;
      }
      if (btn.dataset.password) {
        dialog.dataset.key = btn.dataset.password;
        dialog.querySelector("h2").textContent = "設定密碼 · " + btn.dataset.name;
        passError.textContent = "";
        dialog.showModal();
        return;
      }
      if (btn.dataset.staffToggle) {
        await apiSend("PATCH", `/staff/${btn.dataset.staffToggle}`,
                      { active: btn.dataset.active !== "true" });
      } else if (btn.dataset.staffDelete) {
        if (!confirm(`刪除「${btn.dataset.name}」？歷史紀錄裡的名字會保留。`)) return;
        await apiSend("DELETE", `/staff/${btn.dataset.staffDelete}`);
      } else {
        return;
      }
      await refreshStaff();
    } catch (err) {
      alert(`操作失敗：${err.message}`);
    }
  });

  // 訂單會隨時間走到超時，但那不會產生任何事件，所以定期重算整列標紅
  function updateOverdueRows() {
    orderBody.querySelectorAll("tr[data-status]").forEach((tr) => {
      const state = andonState(tr.dataset.status, tr.dataset.ref, tr.dataset.restart);
      tr.classList.toggle("row-overdue", Boolean(state?.overdue));
    });
  }

  function groupBadge(i) {
    const name = i.substitute_group_id ? groupName(i.substitute_group_id) : "";
    return name
      ? ` <span class="badge badge-group" title="可替換群組（換酒）">🔁 ${escapeHtml(name)}</span>`
      : "";
  }

  // 一般顯示模式的原料列。
  // 無限制供應的原料不扣庫存，庫存數字就沒有意義，顯示「—」
  // （資料庫裡的數字還在，取消勾選後會回來）
  // 補貨點只有補貨建議自動算的那一種，低於補貨點的列用 markLowRows() 標色
  function stockParams(i) {
    if (canManage || !("bottle_ml" in i)) return "";
    const fields = [
      ["每瓶容量", i.bottle_ml, i.unit], ["每瓶單價", i.bottle_price, "元"],
      ["每次訂購成本", i.order_cost, "元"], ["年持有成本率", i.holding_rate, "%"],
      ["前置時間", i.lead_time_nights, "個營業夜"], ["服務水準", i.service_level, "%"]
    ];
    return `<details><summary>補貨參數</summary>${fields.map(([label, value, unit]) =>
      `<div>${label}　${value == null ? "未指定" : fmtQty(value) + escapeHtml(unit)}</div>`
    ).join("")}</details>`;
  }

  function stockRow(i) {
    if (i.is_unlimited) {
      return `
      <tr class="row-unlimited">
        <td>${escapeHtml(i.name)} <span class="badge badge-unlimited">無限制</span>${groupBadge(i)}${stockParams(i)}</td>
        <td class="stock-na">—</td>
        <td>${escapeHtml(i.unit)}</td>
        <td class="stock-actions">
          <button class="btn btn-small btn-ghost" data-edit-stock="${i.id}">編輯</button>
          <button class="btn btn-small btn-danger" data-delete-stock="${i.id}"
                  data-name="${escapeHtml(i.name)}">刪除</button>
        </td>
      </tr>`;
    }
    return `
      <tr data-ingredient="${i.id}">
        <td>${escapeHtml(i.name)}${groupBadge(i)}${stockParams(i)}</td>
        <td>${fmtQty(i.current_stock)}</td>
        <td>${escapeHtml(i.unit)}</td>
        <td class="stock-actions">
          <button class="btn btn-small btn-ghost" data-edit-stock="${i.id}">編輯</button>
          <button class="btn btn-small btn-danger" data-delete-stock="${i.id}"
                  data-name="${escapeHtml(i.name)}">刪除</button>
        </td>
      </tr>`;
  }

  // 編輯模式：名稱、庫存、單位都可以改，另外加「無限制供應」核取方塊。
  // 勾選時停用庫存輸入框，但值留著不清空，取消勾選就接回原本的數字。
  function stockEditRow(i) {
    const off = i.is_unlimited ? "disabled" : "";
    return `
      <tr class="row-editing" data-editing="${i.id}">
        <td>
          <input type="text" value="${escapeHtml(i.name)}" data-field="name" class="stock-input">
          <label class="inline-check unlimited-check">
            <input type="checkbox" data-field="unlimited" ${i.is_unlimited ? "checked" : ""}>
            無限制供應
          </label>
          ${subReady
            ? `<select data-field="group" class="stock-input group-select" title="可替換群組">
                 ${groupOptions(i.substitute_group_id ?? null)}
               </select>`
            : ""}
        </td>
        <td><input type="number" step="0.01" min="0" value="${i.current_stock}"
                   data-field="stock" data-original="${i.current_stock}" class="stock-input" ${off}>
            <select data-field="stock-reason" class="stock-input stock-reason" title="改了庫存數字要選原因" hidden>
              <option value="">改庫存的原因…</option>
              <option value="non_sale_use">非營業使用</option>
              <option value="purchase">進貨</option>
              <option value="stock_adjust">盤點調整</option>
            </select>
            <select data-field="stock-purpose" class="stock-input stock-reason" hidden>
              <option value="">用途…</option>
              <option value="after_service">營業後社員用酒</option>
              <option value="other">社課／其他時段使用</option>
            </select></td>
        <td><input type="text" value="${escapeHtml(i.unit)}" data-field="unit" class="stock-input unit-input"></td>
        <td class="stock-actions">
          <button class="btn btn-small btn-primary" data-save-stock="${i.id}">儲存</button>
          <button class="btn btn-small btn-ghost" data-cancel-stock="1">取消</button>
        </td>
      </tr>
      ${reorderParamsRow(i)}`;
  }

  // 補貨計算的參數，編輯時接在原料那一列下面。全部可以留空：
  // 持有成本率、前置時間、服務水準空白時用預設值；單價、訂購成本、容量空白時
  // 補貨建議只算安全庫存和補貨點。資料庫還沒升級（沒有這些欄位）時不顯示
  function reorderParamsRow(i) {
    if (!("bottle_ml" in i)) return "";
    const num = (field, label, attrs) => `
      <label class="reorder-param">${label}
        <input type="number" class="stock-input" data-field="${field}"
               value="${i[field] ?? ""}" ${attrs}>
      </label>`;
    const level = i.service_level ?? "";
    return `
      <tr class="row-editing row-reorder-params" data-editing-params="${i.id}">
        <td colspan="5">
          <div class="reorder-params">
            <span class="reorder-params-title">補貨計算參數（可留空）</span>
            ${num("bottle_ml", `每瓶容量（${escapeHtml(i.unit)}）`, 'step="any" min="0" placeholder="例：700"')}
            ${num("bottle_price", "每瓶單價（元）", 'step="any" min="0"')}
            ${num("order_cost", "每次訂購成本（元）", 'step="any" min="0" placeholder="運費、跑一趟"')}
            ${num("holding_rate", "年持有成本率（%）", 'step="any" min="0" max="100" placeholder="20"')}
            ${num("lead_time_nights", "前置時間（營業夜）", 'step="1" min="1" placeholder="1"')}
            <label class="reorder-param">服務水準
              <select class="stock-input" data-field="service_level">
                <option value="" ${level === "" ? "selected" : ""}>預設 95%</option>
                ${[[90, "1.28"], [95, "1.65"], [99, "2.33"]]
                  .map(([v, z]) => `<option value="${v}" ${level === v ? "selected" : ""}>${v}%（z = ${z}）</option>`)
                  .join("")}
              </select>
            </label>
          </div>
        </td>
      </tr>`;
  }

  // 勾／取消「無限制供應」時即時切換庫存欄位的可用狀態。
  // 數值不動，所以取消勾選後原本的庫存就直接回來了。
  // 庫存數字一改，就要選原因（沒選不能存）；非營業使用還要選用途
  function syncStockReason(tr) {
    const stock = tr.querySelector('[data-field="stock"]');
    const reason = tr.querySelector('[data-field="stock-reason"]');
    const purpose = tr.querySelector('[data-field="stock-purpose"]');
    if (!stock || !reason) return;
    const changed = stock.value !== "" && Number(stock.value) !== Number(stock.dataset.original);
    reason.hidden = !changed;
    purpose.hidden = !changed || reason.value !== "non_sale_use";
  }
  stockBody.addEventListener("input", (e) => {
    if (e.target.matches('[data-field="stock"]')) syncStockReason(e.target.closest("tr"));
  });
  stockBody.addEventListener("change", (e) => {
    if (e.target.matches('[data-field="stock-reason"]')) syncStockReason(e.target.closest("tr"));
  });

  stockBody.addEventListener("change", (e) => {
    const box = e.target.closest('[data-field="unlimited"]');
    if (!box) return;
    const tr = box.closest("tr");
    tr.querySelector('[data-field="stock"]').disabled = box.checked;
    if (!box.checked) {
      alert("無限制期間沒有記錄扣庫存，請重新盤點");
    }
  });

  async function refreshStock() {
    // 編輯中不重繪，避免輸入到一半被蓋掉
    if (editingIngredient !== null) {
      pendingStockRefresh = true;
      return;
    }
    const [ingredients, groups] = await Promise.all([
      apiGet("/ingredients"),
      apiGet("/substitutes/groups"),
    ]);
    subReady = groups.ready;
    subGroups = groups.groups;
    renderGroups();
    renderMovementIngredients(ingredients);

    // 無限制供應的集中放列表下方，不要和要盯庫存的原料混在一起
    const limited = ingredients.filter((i) => !i.is_unlimited);
    const unlimited = ingredients.filter((i) => i.is_unlimited);
    const group = (label) =>
      `<tr class="stock-group"><td colspan="4">${label}</td></tr>`;
    stockBody.innerHTML = ingredients.length
      ? limited.map(stockRow).join("") +
        (unlimited.length
          ? group(`無限制供應（${unlimited.length} 項，不扣庫存、不進警示）`) +
            unlimited.map(stockRow).join("")
          : "")
      : '<tr><td colspan="4" class="placeholder">尚無資料</td></tr>';
    markLowRows();
  }

  // 原料列的編輯／儲存／取消／刪除（事件委派）
  stockBody.addEventListener("click", async (e) => {
    const btn = e.target.closest("button");
    if (!btn) return;
    const { editStock, saveStock, cancelStock, deleteStock } = btn.dataset;

    try {
      if (editStock) {
        const ingredient = await apiGet(`/ingredients/${editStock}`);
        editingIngredient = Number(editStock);
        btn.closest("tr").outerHTML = stockEditRow(ingredient);
      } else if (cancelStock) {
        await closeStockEditor();
      } else if (deleteStock) {
        if (!confirm(`確定刪除原料「${btn.dataset.name}」？用到它的配方會一併移除。`)) return;
        await apiSend("DELETE", `/ingredients/${deleteStock}`);
        await refreshStock();
        await loadRecipe(); // 配方可能被連帶刪掉，重讀目前選的飲品
      } else if (saveStock) {
        const tr = btn.closest("tr");
        const value = (f) => tr.querySelector(`[data-field="${f}"]`).value;
        const unlimited = tr.querySelector('[data-field="unlimited"]').checked;
        const stock = Number(value("stock"));
        if (!value("name").trim() || !value("unit").trim()) {
          alert("名稱與單位不可空白");
          return;
        }
        // 無限制供應時庫存用不到（但仍照原值存回去，取消勾選才接得回來）
        if (!unlimited && (!Number.isFinite(stock) || stock < 0)) {
          alert("庫存必須是 0 或正數");
          return;
        }
        const payload = {
          name: value("name").trim(),
          unit: value("unit").trim(),
          current_stock: stock,
          is_unlimited: unlimited,
        };
        // 改了庫存數字：一定要選原因，和「庫存異動登錄」寫進同一份異動紀錄
        const stockInput = tr.querySelector('[data-field="stock"]');
        if (Number(stockInput.value) !== Number(stockInput.dataset.original)) {
          payload.stock_reason = value("stock-reason");
          payload.stock_purpose = value("stock-purpose") || null;
          if (!payload.stock_reason) {
            alert("改了庫存數量，請選擇原因（非營業使用／進貨／盤點調整）");
            return;
          }
          if (payload.stock_reason === "non_sale_use" && !payload.stock_purpose) {
            alert("非營業使用請選擇用途（營業後社員用酒／社課／其他時段使用）");
            return;
          }
        }
        // 資料庫還沒升級時沒有群組欄位，不送，免得整筆存不進去
        const groupSel = tr.querySelector('[data-field="group"]');
        if (groupSel) payload.substitute_group_id = groupSel.value ? Number(groupSel.value) : null;
        // 補貨參數在下一列；留空送 null（清空）
        const params = stockBody.querySelector(`[data-editing-params="${saveStock}"]`);
        if (params) {
          for (const f of ["bottle_ml", "bottle_price", "order_cost", "holding_rate",
                           "lead_time_nights", "service_level"]) {
            const raw = params.querySelector(`[data-field="${f}"]`).value.trim();
            payload[f] = raw === "" ? null : Number(raw);
          }
        }
        await apiSend("PATCH", `/ingredients/${saveStock}`, payload);
        await closeStockEditor();
      }
    } catch (err) {
      alert(`原料更新失敗：${err.message}`);
      await closeStockEditor();
    }
  });

  // 新增原料
  document.getElementById("ingredient-add-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await apiSend("POST", "/ingredients", {
        name: document.getElementById("new-ingredient-name").value.trim(),
        unit: document.getElementById("new-ingredient-unit").value.trim(),
        // 庫存可以留白顯示灰字提示；留白時 Number("") 是 0，等於填 0
        current_stock: Number(document.getElementById("new-ingredient-stock").value),
        is_unlimited: document.getElementById("new-ingredient-unlimited").checked,
        // 沒選群組就不帶這個欄位（還沒升級的資料庫也能照常新增原料）
        ...(subReady && newIngredientGroup.value
          ? { substitute_group_id: Number(newIngredientGroup.value) }
          : {}),
      });
      // 兩格沒有預設值，reset() 之後就是空白，灰字提示會重新出現
      e.target.reset();
      await refreshStock();
    } catch (err) {
      alert(`新增原料失敗：${err.message}`);
    }
  });

  // ---------------- 庫存異動登錄 ----------------
  // 非營業使用／進貨／盤點調整。規則在後端 backend/stock_moves.py，這裡只先擋明顯不完整的輸入
  const mvForm = document.getElementById("movement-form");
  const mvIngredient = document.getElementById("mv-ingredient");
  const mvPurposeBox = document.getElementById("mv-purpose");
  const mvAmount = document.getElementById("mv-amount");
  const mvAmountLabel = document.getElementById("mv-amount-label");
  const mvUnit = document.getElementById("mv-unit");
  const mvRemainingField = document.getElementById("mv-remaining-field");
  const mvRemaining = document.getElementById("mv-remaining");
  const mvRemainingUnit = document.getElementById("mv-remaining-unit");
  const mvNote = document.getElementById("mv-note");
  const mvPreview = document.getElementById("mv-preview");
  const mvError = document.getElementById("mv-error");
  const mvSubmit = document.getElementById("mv-submit");
  const mvRecent = document.getElementById("mv-recent");
  let mvIngredients = []; // 可以登記的原料（不含無限制供應）
  let mvLastKind = "";

  const MV_AMOUNT_LABEL = {
    non_sale_use: "用掉多少",
    purchase: "買了多少",
    stock_adjust: "盤點後的實際數量",
  };
  const radio = (name) => mvForm.querySelector(`input[name="${name}"]:checked`)?.value ?? "";
  const signed = (n) => (n > 0 ? `+${fmtQty(n)}` : n < 0 ? `−${fmtQty(-n)}` : "±0");

  function renderMovementIngredients(ingredients) {
    const keep = mvIngredient.value;
    mvIngredients = ingredients.filter((i) => !i.is_unlimited);
    mvIngredient.innerHTML = '<option value="">選擇原料…</option>' + mvIngredients
      .map((i) => `<option value="${i.id}">${escapeHtml(i.name)}（${fmtQty(i.current_stock)} ${
        escapeHtml(i.unit)}）</option>`)
      .join("");
    if (mvIngredients.some((i) => String(i.id) === keep)) mvIngredient.value = keep;
    updateMovement();
  }

  function updateMovement() {
    const ing = mvIngredients.find((i) => String(i.id) === mvIngredient.value);
    const kind = radio("mv-kind");
    mvPurposeBox.hidden = kind !== "non_sale_use";
    mvAmountLabel.textContent = MV_AMOUNT_LABEL[kind] ?? "數量";
    // 單位：原料自己的單位；有填每瓶容量的也可以用「瓶」。
    // 換了類型就回到原料自己的單位，避免上一筆選的「瓶」被帶到下一筆
    const kindChanged = kind !== mvLastKind;
    mvLastKind = kind;
    const unitOptions = `<option value="">${escapeHtml(ing?.unit ?? "ml")}</option>` +
      (ing?.bottle_ml ? `<option value="bottle">瓶（${fmtQty(ing.bottle_ml)} ${escapeHtml(ing.unit)}）</option>` : "");
    for (const sel of [mvUnit, mvRemainingUnit]) {
      const keep = kindChanged ? "" : sel.value;
      sel.innerHTML = unitOptions;
      sel.value = ing?.bottle_ml ? keep : "";
    }

    // 非營業使用：「用掉多少」和「剩下多少」二選一，填了一欄另一欄就鎖住
    const nonSale = kind === "non_sale_use";
    mvRemainingField.hidden = !nonSale;
    if (!nonSale) mvRemaining.value = "";
    const num = (el) => (el.value === "" ? null : Number(el.value));
    const amount = num(mvAmount);
    const remaining = nonSale ? num(mvRemaining) : null;
    mvRemaining.disabled = mvRemainingUnit.disabled = amount != null;
    mvAmount.disabled = mvUnit.disabled = remaining != null;
    const inBase = (n, sel) => (sel.value === "bottle" ? n * ing.bottle_ml : n);

    let preview = "";
    let ok = false;
    if (ing && kind && remaining != null && Number.isFinite(remaining)) {
      // 只是預覽；送出時後端會用當下的系統庫存重新算
      const left = inBase(remaining, mvRemainingUnit);
      const used = Math.round((ing.current_stock - left) * 1000) / 1000;
      const leftText = mvRemainingUnit.value === "bottle"
        ? `${fmtQty(remaining)} 瓶（${fmtQty(left)} ${ing.unit}）` : `${fmtQty(left)} ${ing.unit}`;
      if (left < 0) preview = "剩下的量不可為負數";
      else if (used < 0) preview = "剩下的比系統庫存多，請改用盤點調整或進貨";
      else if (used === 0) preview = "剩下的和系統庫存一樣，等於沒有用掉，不用登記";
      else {
        preview = `系統目前 ${fmtQty(ing.current_stock)} ${ing.unit}，剩 ${leftText} → 記為用掉 ${
          fmtQty(used)} ${ing.unit}`;
        ok = true;
      }
    } else if (ing && kind && amount != null && Number.isFinite(amount)) {
      const base = inBase(amount, mvUnit);
      const delta = nonSale ? -base : kind === "purchase" ? base : base - ing.current_stock;
      preview = `庫存 ${fmtQty(ing.current_stock)} → ${fmtQty(ing.current_stock + delta)} ${
        ing.unit}（${signed(delta)}）`;
      ok = true;
    }
    mvPreview.textContent = preview;
    mvSubmit.disabled = !(ok && (!nonSale || radio("mv-purpose")));
  }

  mvForm.addEventListener("input", updateMovement);
  mvForm.addEventListener("change", updateMovement);

  mvForm.addEventListener("submit", async (e) => {
    e.preventDefault();
    if (mvSubmit.disabled) return;
    mvSubmit.disabled = true;
    mvError.textContent = "";
    try {
      const byRemaining = radio("mv-kind") === "non_sale_use" && mvRemaining.value !== "";
      const r = await apiSend("POST", "/stock-movements", {
        ingredient_id: Number(mvIngredient.value),
        kind: radio("mv-kind"),
        amount: byRemaining ? null : Number(mvAmount.value),
        remaining: byRemaining ? Number(mvRemaining.value) : null,
        unit: (byRemaining ? mvRemainingUnit.value : mvUnit.value) || null,
        purpose: radio("mv-purpose") || null,
        note: mvNote.value.trim() || null,
      });
      // 送出後清掉類型、用途、數量與備註，下一筆一定要重新選，避免手滑重複登記
      mvForm.querySelectorAll('input[type="radio"]').forEach((el) => { el.checked = false; });
      mvAmount.value = "";
      mvRemaining.value = "";
      mvNote.value = "";
      mvUnit.value = "";
      mvRemainingUnit.value = "";
      mvLastKind = "";
      await Promise.all([refreshStock(), refreshMovements(), refreshReorder()]);
      mvPreview.textContent = `✓ 已登記：${r.name} ${signed(r.delta)} ${r.unit}，庫存 ${fmtQty(r.after)} ${r.unit}`;
    } catch (err) {
      mvError.textContent = `沒有登記：${err.message}`;
      updateMovement();
    }
  });

  async function refreshMovements() {
    let rows;
    try {
      rows = await apiGet("/stock-movements?limit=15");
    } catch (err) {
      mvRecent.innerHTML = `<li class="placeholder">讀取失敗：${escapeHtml(err.message)}</li>`;
      return;
    }
    mvRecent.innerHTML = rows.length
      ? rows.map((m) => `
          <li>
            <span class="mv-time">${escapeHtml(m.created_at.slice(5, 16).replace("T", " "))}</span>
            <strong>${escapeHtml(m.ingredient_name)}</strong>
            <span class="badge badge-move">${escapeHtml(m.kind_label)}</span>
            ${m.purpose_label ? `<small>${escapeHtml(m.purpose_label)}</small>` : ""}
            <span class="mv-qty">${signed(m.quantity)} ${escapeHtml(m.unit)}</span>
            ${m.note ? `<small class="mv-note">${escapeHtml(m.note)}</small>` : ""}
          </li>`).join("")
      : '<li class="placeholder">還沒有登記過</li>';
  }

  // ---------------- 補貨建議 ----------------
  const reorderBody = document.getElementById("reorder-body");
  const reorderIntro = document.getElementById("reorder-intro");
  const reorderWindow = document.getElementById("reorder-window");
  const reorderNpy = document.getElementById("reorder-npy");
  const reorderOnly = document.getElementById("reorder-only");
  let reorderData = null;

  const qty = (v, unit) => (v == null ? "—" : `${fmtQty(Math.round(v * 10) / 10)} ${escapeHtml(unit)}`);

  function reorderRow(r) {
    const stock = `${fmtQty(r.current_stock)} ${escapeHtml(r.unit)}` +
      (r.current_bottles == null ? "" : `<br><small>約 ${fmtQty(Math.round(r.current_bottles * 10) / 10)} 瓶</small>`);
    let status = r.status;
    if (r.status === "資料不足") status = `資料不足（已累積 ${r.nights} 晚，需 ${r.min_nights} 晚）`;
    if (r.status === "缺少參數") status = `缺少參數（${r.missing.map(escapeHtml).join("、")}）`;
    const nodata = r.status === "資料不足";
    return `
      <tr class="${r.should_reorder ? "row-low" : ""}">
        <td>${escapeHtml(r.name)}</td>
        <td>${stock}</td>
        <td>${nodata ? "—" : qty(r.avg_per_night, r.unit)}</td>
        <td>${nodata ? "—" : qty(r.safety_stock, r.unit)}</td>
        <td>${nodata ? "—" : qty(r.reorder_point, r.unit)}</td>
        <td>${r.should_reorder ? '<span class="badge badge-reorder">建議補貨</span>' : nodata ? "—" : "否"}</td>
        <td>${nodata ? "—" : r.suggested_bottles == null ? "缺少參數" : `${r.suggested_bottles} 瓶`}</td>
        <td class="reorder-status reorder-${r.status === "正常" ? "ok" : "warn"}">${status}</td>
      </tr>`;
  }

  // ---------------- 庫存警示 ----------------
  // 補貨點只有一種：補貨建議自動算出來的。目前庫存 ≤ 補貨點就列出來，
  // 只是提醒，不會擋訂單（庫存不夠做這杯酒譜時才會被拒收）。
  // 資料不足、沒有補貨點的原料不警示，下方用一行字說明有幾個。
  // 跟著補貨建議目前的設定（最近幾晚、至少幾晚）算，兩個區塊的數字一致
  const alertNote = document.getElementById("stock-alert-note");
  let lowIds = new Set();

  function markLowRows() {
    stockBody.querySelectorAll("tr[data-ingredient]").forEach((tr) => {
      tr.classList.toggle("row-low", lowIds.has(Number(tr.dataset.ingredient)));
    });
  }

  function renderStockAlerts(d) {
    if (!d.ready) {
      lowIds = new Set();
      alertList.innerHTML = '<li class="placeholder">補貨建議還沒啟用，暫時沒有庫存警示</li>';
      alertNote.textContent = "";
      markLowRows();
      return;
    }
    const low = d.rows.filter((r) => r.should_reorder);
    lowIds = new Set(low.map((r) => r.ingredient_id));
    alertList.innerHTML = low.length
      ? low.map((r) => `
          <li class="low-stock">⚠️ <strong>${escapeHtml(r.name)}</strong>
            剩 ${fmtQty(r.current_stock)} ${escapeHtml(r.unit)}（補貨點 ${
              fmtQty(Math.round(r.reorder_point * 10) / 10)} ${escapeHtml(r.unit)}）</li>`).join("")
      : '<li class="placeholder">庫存充足 ✓</li>';
    const noData = d.rows.filter((r) => r.reorder_point == null).length;
    alertNote.textContent = noData
      ? `另有 ${noData} 個原料資料不足（累積不到 ${d.min_nights} 個營業夜），還算不出補貨點，不會出現在庫存警示。`
      : "";
    markLowRows();
  }

  function renderReorder() {
    if (!reorderData) return;
    const d = reorderData;
    renderStockAlerts(d);
    if (!d.ready) {
      reorderIntro.textContent = "資料庫還沒升級，補貨建議尚未啟用（請執行 python init_db.py）。";
      reorderBody.innerHTML = "";
      return;
    }
    reorderIntro.textContent =
      "每晚用量 = 營業扣除 − 取消加回 + 非營業使用，依營業夜（凌晨 5 點換日）歸類；進貨和盤點調整不算。" +
      `取最近 ${d.window} 個有營業的晚上（目前累積 ${d.logged_nights} 晚），少於 ${d.min_nights} 晚顯示資料不足。` +
      "營業後社員用酒算進當晚；兩次營業之間的社課等非營業用量，會算進下一個營業夜。" +
      "沒在「庫存異動登錄」登記的非營業用量算不到，數字會偏低。建議每次營業前兩三天查看一次。";
    const rows = reorderOnly.checked ? d.rows.filter((r) => r.should_reorder) : d.rows;
    reorderBody.innerHTML = rows.length
      ? rows.map(reorderRow).join("")
      : `<tr><td colspan="8" class="placeholder">${
          reorderOnly.checked ? "目前沒有建議補貨的原料" : "尚無資料"}</td></tr>`;
  }

  const reorderMin = document.getElementById("reorder-min");

  async function refreshReorder() {
    const win = Math.max(1, Math.min(90, Math.round(Number(reorderWindow.value) || 12)));
    const npy = Math.max(1, Math.min(366, Number(reorderNpy.value) || 16));
    // 「至少幾晚」不能比「最近幾晚」多，自動壓下來
    const min = Math.max(1, Math.min(win, Math.round(Number(reorderMin.value) || 6)));
    reorderMin.value = min;
    reorderData = await apiGet(`/reorder?window=${win}&nights_per_year=${npy}&min_nights=${min}`);
    renderReorder();
  }

  reorderMin.addEventListener("change", refreshReorder);
  reorderWindow.addEventListener("change", refreshReorder);
  reorderNpy.addEventListener("change", refreshReorder);
  reorderOnly.addEventListener("change", renderReorder);

  async function closeStockEditor() {
    editingIngredient = null;
    pendingStockRefresh = false;
    await refreshStock();
  }

  // ---------------- 飲品管理 ----------------
  // 售價顯示：未定價顯示「—」而不是 0
  function fmtPrice(price) {
    return price == null ? "—" : `NT$ ${price}`;
  }

  // 新增表單的售價：留空代表未定價，送 null
  function priceInput(id) {
    const raw = document.getElementById(id).value.trim();
    return raw === "" ? null : Math.round(Number(raw));
  }

  function drinkRow(d) {
    return `
      <tr>
        <td>${escapeHtml(d.name)}</td>
        <td>${escapeHtml(d.category)}</td>
        <td class="drink-price">${fmtPrice(d.price)}</td>
        <td>${d.is_available
          ? '<span class="badge badge-paid">供應中</span>'
          : '<span class="badge badge-delivered">已停售</span>'}</td>
        <td class="stock-actions">
          <button class="btn btn-small btn-ghost" data-edit-drink="${d.id}">編輯</button>
          <button class="btn btn-small btn-danger" data-delete-drink="${d.id}"
                  data-name="${escapeHtml(d.name)}">刪除</button>
        </td>
      </tr>`;
  }

  function drinkEditRow(d) {
    return `
      <tr class="row-editing" data-editing-drink="${d.id}">
        <td><input type="text" value="${escapeHtml(d.name)}" data-field="name" class="stock-input"></td>
        <td><input type="text" value="${escapeHtml(d.category)}" data-field="category" class="stock-input"></td>
        <td><input type="number" step="1" min="0" value="${d.price ?? ""}"
                   data-field="price" class="stock-input" placeholder="未定價"></td>
        <td><label class="inline-check">
          <input type="checkbox" data-field="available" ${d.is_available ? "checked" : ""}> 供應中
        </label></td>
        <td class="stock-actions">
          <button class="btn btn-small btn-primary" data-save-drink="${d.id}">儲存</button>
          <button class="btn btn-small btn-ghost" data-cancel-drink="1">取消</button>
        </td>
      </tr>`;
  }

  async function refreshDrinks() {
    if (editingDrink !== null) return; // 編輯中不重繪
    drinks = await apiGet("/drinks");
    drinkBody.innerHTML = drinks.length
      ? drinks.map(drinkRow).join("")
      : '<tr><td colspan="5" class="placeholder">尚無飲品</td></tr>';

    // 同步配方管理的飲品下拉選單，盡量保留目前選擇
    const keep = recipeSelect.value;
    recipeSelect.innerHTML = drinks
      .map((d) => `<option value="${d.id}">${escapeHtml(d.name)}</option>`)
      .join("");
    if (drinks.some((d) => String(d.id) === keep)) recipeSelect.value = keep;

    // 選中的飲品被刪掉時，選單會自動跳到別杯；程式改動 value 不會觸發 change，
    // 這裡要手動重載，否則畫面上留著前一杯的配方，按下儲存就會寫錯對象
    if (recipeSelect.value !== keep) await loadRecipe();
  }

  drinkBody.addEventListener("click", async (e) => {
    const btn = e.target.closest("button");
    if (!btn) return;
    const { editDrink, saveDrink, cancelDrink, deleteDrink } = btn.dataset;

    try {
      if (editDrink) {
        const drink = await apiGet(`/drinks/${editDrink}`);
        editingDrink = Number(editDrink);
        btn.closest("tr").outerHTML = drinkEditRow(drink);
      } else if (cancelDrink) {
        editingDrink = null;
        await refreshDrinks();
      } else if (deleteDrink) {
        if (!confirm(`確定刪除飲品「${btn.dataset.name}」？它的配方會一併移除。`)) return;
        await apiSend("DELETE", `/drinks/${deleteDrink}`);
        await refreshDrinks();
        await loadRecipe();
      } else if (saveDrink) {
        const tr = btn.closest("tr");
        const name = tr.querySelector('[data-field="name"]').value.trim();
        const category = tr.querySelector('[data-field="category"]').value.trim();
        if (!name || !category) {
          alert("名稱與分類不可空白");
          return;
        }
        const rawPrice = tr.querySelector('[data-field="price"]').value.trim();
        if (rawPrice !== "" && !(Number(rawPrice) >= 0)) {
          alert("售價必須是 0 或正整數，留空代表未定價");
          return;
        }
        await apiSend("PATCH", `/drinks/${saveDrink}`, {
          name,
          category,
          price: rawPrice === "" ? null : Math.round(Number(rawPrice)),
          is_available: tr.querySelector('[data-field="available"]').checked,
        });
        editingDrink = null;
        await refreshDrinks();
      }
    } catch (err) {
      alert(`飲品更新失敗：${err.message}`);
      editingDrink = null;
      await refreshDrinks();
    }
  });

  document.getElementById("drink-add-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    try {
      await apiSend("POST", "/drinks", {
        name: document.getElementById("new-drink-name").value.trim(),
        category: document.getElementById("new-drink-category").value.trim(),
        price: priceInput("new-drink-price"),
        is_available: document.getElementById("new-drink-available").checked,
      });
      e.target.reset();
      document.getElementById("new-drink-available").checked = true;
      await refreshDrinks();
    } catch (err) {
      alert(`新增飲品失敗：${err.message}`);
    }
  });

  // ---------------- 配方管理 ----------------
  // 每列一個原料 + 用量；儲存時整組送出（PUT 會覆蓋該飲品的配方）
  function recipeRow(item, ingredients) {
    if (!canManage) {
      return `<tr><td>${escapeHtml(item.ingredient_name)}</td>
        <td>${fmtQty(item.quantity_needed)}</td><td>${escapeHtml(item.unit)}</td>
        <td class="recipe-note">${escapeHtml(item.note || "")}</td></tr>`;
    }
    const unit = ingredients.find((i) => i.id === item.ingredient_id)?.unit ?? "";
    return `
      <tr data-recipe-row>
        <td>
          <select data-field="ingredient" class="stock-input">
            ${ingredients
              .map(
                (i) =>
                  `<option value="${i.id}" ${i.id === item.ingredient_id ? "selected" : ""}
                           data-unit="${escapeHtml(i.unit)}">${escapeHtml(i.name)}</option>`
              )
              .join("")}
          </select>
        </td>
        <td><input type="number" step="0.01" min="0" value="${item.quantity_needed}"
                   data-field="qty" class="stock-input qty-input"></td>
        <td class="recipe-unit">${escapeHtml(unit)}</td>
        <td class="recipe-note">${item.note ? escapeHtml(item.note) : ""}</td>
        <td><button class="btn btn-small btn-ghost" data-remove-row="1">移除</button></td>
      </tr>`;
  }

  async function loadRecipe() {
    const drinkId = recipeSelect.value;
    if (!drinkId) {
      recipeBody.innerHTML = '<tr><td colspan="5" class="placeholder">請先選擇飲品</td></tr>';
      return;
    }
    const [items, ingredients] = await Promise.all([
      apiGet(`/recipes/${drinkId}`),
      apiGet("/ingredients"),
    ]);
    allIngredients = ingredients;
    if (ingredients.length === 0) {
      recipeBody.innerHTML = '<tr><td colspan="5" class="placeholder">請先建立原料</td></tr>';
      return;
    }
    recipeBody.innerHTML = items.length
      ? items.map((it) => recipeRow(it, ingredients)).join("")
      : '<tr><td colspan="5" class="placeholder">這杯飲品目前不需要原料</td></tr>';
    recipeHint.textContent = "";
  }

  recipeSelect.addEventListener("change", loadRecipe);

  document.getElementById("recipe-add-row").addEventListener("click", () => {
    if (allIngredients.length === 0) return;
    const placeholder = recipeBody.querySelector(".placeholder");
    if (placeholder) recipeBody.innerHTML = "";
    recipeBody.insertAdjacentHTML(
      "beforeend",
      recipeRow({ ingredient_id: allIngredients[0].id, quantity_needed: 1 }, allIngredients)
    );
  });

  // 換原料時同步顯示單位
  recipeBody.addEventListener("change", (e) => {
    const select = e.target.closest('[data-field="ingredient"]');
    if (!select) return;
    select.closest("tr").querySelector(".recipe-unit").textContent =
      select.selectedOptions[0].dataset.unit;
  });

  recipeBody.addEventListener("click", (e) => {
    if (!e.target.closest("[data-remove-row]")) return;
    e.target.closest("tr").remove();
    if (!recipeBody.querySelector("[data-recipe-row]")) {
      recipeBody.innerHTML = '<tr><td colspan="5" class="placeholder">這杯飲品目前不需要原料</td></tr>';
    }
  });

  document.getElementById("recipe-save").addEventListener("click", async () => {
    const rows = [...recipeBody.querySelectorAll("[data-recipe-row]")];
    const items = rows.map((tr) => ({
      ingredient_id: Number(tr.querySelector('[data-field="ingredient"]').value),
      quantity_needed: Number(tr.querySelector('[data-field="qty"]').value),
    }));
    if (items.some((it) => !(it.quantity_needed > 0))) {
      alert("每項原料的用量都必須大於 0");
      return;
    }
    const ids = items.map((it) => it.ingredient_id);
    if (new Set(ids).size !== ids.length) {
      alert("同一原料只能出現一次");
      return;
    }
    try {
      await apiSend("PUT", `/recipes/${recipeSelect.value}`, items);
      await loadRecipe();
      recipeHint.textContent = "已儲存 ✓";
    } catch (err) {
      alert(`儲存配方失敗：${err.message}`);
    }
  });

  async function refreshAll() {
    refreshStats();
    refreshOrders();
    refreshStock();
    refreshReorder();
    refreshStaff();
    refreshMovements();
    await refreshDrinks();
    await loadRecipe();
  }

  // 即時更新：訂單事件刷新統計與訂單區；庫存事件刷新庫存區；
  // 飲品／配方事件刷新管理區；重連成功時全部補抓
  connectWebSocket((msg) => {
    if (msg.event?.startsWith("order_")) {
      refreshStats();
      refreshOrders();
    }
    if (msg.event === "stock_alert" || msg.event?.startsWith("ingredient_") ||
        msg.event === "substitute_updated") refreshStock();
    // 下單、取消都會動到庫存（推播 ingredient_updated），補貨建議跟著重算
    if (msg.event?.startsWith("ingredient_")) {
      refreshReorder();
      refreshMovements(); // 別台手機登記的也會出現在「最近的登記」
    }
    if (msg.event?.startsWith("drink_")) refreshDrinks();
    if (msg.event === "staff_updated") refreshStaff();
    if (msg.event === "recipe_updated" && Number(msg.drink_id) === Number(recipeSelect.value)) {
      loadRecipe();
    }
    // 每日結算完成，儀表板的今日數字要重新抓
    if (msg.event === "day_settled") {
      refreshStats();
      refreshOrders();
    }
  }, refreshAll);

  // 超時狀態會隨時間變化而沒有任何事件，定期重算
  setInterval(refreshStats, 30000); // 超時清單與 KPI（需要後端計算）
  setInterval(updateOverdueRows, 10000); // 訂單表格整列標紅（純前端計算）
});
