// 歷史數據頁：列出每個營業日，點一下展開當天明細

document.addEventListener("DOMContentLoaded", async () => {
  const user = await sessionReady;
  if (!user) return;
  const canManage = user.is_admin === true;
  if (canManage) document.body.classList.add("can-manage");
  else document.querySelector(".topbar h1").append("（唯讀）");
  const list = document.getElementById("history-list");
  const countLabel = document.getElementById("history-count");

  const fmtMinutes = (v) => (v == null ? "－" : `${fmtQty(v)} 分`);
  // 營業額：這個欄位出現之前結算的日子是 null
  const fmtRevenue = (v) => (v == null ? "－" : `NT$ ${Number(v).toLocaleString("en-US")}`);

  // 摘要列：日期、訂單數、售出杯數、平均製作時間
  function summaryRow(day) {
    return `
      <div class="history-row" role="button" tabindex="0">
        <strong class="history-date">${escapeHtml(day.business_date)}</strong>
        <span>訂單 <strong>${day.total_orders}</strong></span>
        <span>售出 <strong>${day.drinks_sold}</strong> 杯</span>
        <span>營業額 <strong>${fmtRevenue(day.revenue)}</strong></span>
        <span class="history-prep">平均製作 ${fmtMinutes(day.avg_prep_minutes)}</span>
        <span class="history-toggle">展開 ▾</span>
      </div>`;
  }

  // 展開後的明細：其餘指標 + 熱門飲品前三名
  function detail(day) {
    const top3 = day.top_drinks.slice(0, 3);
    return `
      <div class="history-detail" hidden>
        <div class="history-stats">
          <div class="stat-tile"><div class="stat-label">總訂單數</div>
            <div class="stat-value">${day.total_orders}</div></div>
          <div class="stat-tile"><div class="stat-label">售出杯數</div>
            <div class="stat-value">${day.drinks_sold}</div></div>
          <div class="stat-tile"><div class="stat-label">營業額</div>
            <div class="stat-value">${fmtRevenue(day.revenue)}</div></div>
          <div class="stat-tile"><div class="stat-label">平均製作時間</div>
            <div class="stat-value">${fmtMinutes(day.avg_prep_minutes)}</div></div>
          <div class="stat-tile"><div class="stat-label">最長等待時間</div>
            <div class="stat-value">${fmtMinutes(day.max_wait_minutes)}</div></div>
          <div class="stat-tile ${day.overdue_orders ? "stat-warn" : ""}">
            <div class="stat-label">超時訂單</div>
            <div class="stat-value">${day.overdue_orders}</div></div>
          <div class="stat-tile ${day.unpaid_orders ? "stat-warn" : ""}">
            <div class="stat-label">未付款</div>
            <div class="stat-value">${day.unpaid_orders}</div></div>
          <div class="stat-tile"><div class="stat-label">訂單修改率</div>
            <div class="stat-value">${fmtQty(day.edit_rate)}%</div></div>
        </div>

        <h3 class="history-subtitle">熱門飲品前三名</h3>
        ${top3.length
          ? `<div class="bar-list">${top3
              .map((d) => {
                const max = top3[0].qty;
                return `
                  <div class="bar-row" title="${escapeHtml(d.name)}：${d.qty} 杯">
                    <span class="bar-name">${escapeHtml(d.name)}</span>
                    <span class="bar-track"><span class="bar-fill"
                      style="width:${(d.qty / max) * 100}%"></span></span>
                    <span class="bar-value">${d.qty}</span>
                  </div>`;
              })
              .join("")}</div>`
          : '<span class="placeholder">當天沒有售出紀錄</span>'}

        <h3 class="history-subtitle">逐筆訂單</h3>
        <div class="order-detail" data-orders="${day.business_date}">
          ${day.raw_orders > 0
            ? '<span class="placeholder">載入中…</span>'
            : '<span class="placeholder">這一天結算時還沒有保留原始訂單</span>'}
        </div>

        <div class="history-actions admin-only">
          ${day.raw_orders > 0
            ? `<a class="btn btn-small btn-primary"
                  href="/api/history/${encodeURIComponent(day.business_date)}/orders.csv"
                  download>下載 CSV</a>
               <span class="history-hint">
                 ${day.raw_orders} 筆原始訂單，每筆含品項清單、各階段時間戳與付款、修改次數
               </span>`
            : `<span class="history-hint">
                 這一天結算時還沒有保留原始訂單，因此無法下載 CSV
               </span>`}
        </div>
      </div>`;
  }

  // 逐筆訂單表格。資料來源 historical_orders，純唯讀，不寫入任何東西。
  const COLS = [
    ["#", (o) => o.order_id],
    ["桌號", (o) => escapeHtml(tableLabel(o.table_number))],
    ["品項", (o) => escapeHtml(o.items || "—").replaceAll(" | ", "<br>")],
    ["備註", (o) => (o.notes ? escapeHtml(o.notes).replaceAll(" | ", "<br>") : "—")],
    ["點單", (o) => formatTime(o.placed_at) || "—"],
    ["開始", (o) => formatTime(o.started_at) || "—"],
    ["完成", (o) => formatTime(o.completed_at) || "—"],
    ["送達", (o) => formatTime(o.delivered_at) || "—"],
    ["付款", (o) => (o.payment_status === "paid" ? "已付款" : "未付款")],
    ["付款時間", (o) => formatTime(o.payment_completed_at) || "—"],
    ["修改次數", (o) => o.modify_count ?? 0],
    ["狀態", (o) =>
      o.status === "cancelled"
        ? '<span class="badge badge-cancelled">已取消</span>'
        : STATUS_LABELS[o.status] ?? o.status],
  ];

  function orderTable(orders) {
    if (!orders.length) return '<span class="placeholder">這一天沒有原始訂單紀錄</span>';
    return `
      <div class="table-scroll">
        <table class="history-table">
          <thead><tr>${COLS.map(([h]) => `<th>${h}</th>`).join("")}</tr></thead>
          <tbody>
            ${orders
              .map((o) => `<tr class="${o.status === "cancelled" ? "row-cancelled" : ""}">
                ${COLS.map(([, get]) => `<td>${get(o)}</td>`).join("")}
              </tr>`)
              .join("")}
          </tbody>
        </table>
      </div>`;
  }

  // 點開才抓，避免一次載入 90 天的明細
  const loadedOrders = new Set();
  async function loadOrders(box) {
    const day = box.dataset.orders;
    if (loadedOrders.has(day)) return;
    loadedOrders.add(day);
    try {
      box.innerHTML = orderTable(await apiGet(`/history/${encodeURIComponent(day)}/orders`));
    } catch (err) {
      loadedOrders.delete(day);
      box.innerHTML = `<span class="placeholder">讀取失敗：${escapeHtml(err.message)}</span>`;
    }
  }

  async function load() {
    let data;
    try {
      data = await apiGet("/history");
    } catch (err) {
      list.innerHTML = `<li class="placeholder">讀取失敗：${escapeHtml(err.message)}</li>`;
      return;
    }

    countLabel.textContent = `（保留最近 ${data.limit} 個營業日，目前 ${data.days.length} 筆）`;
    if (data.days.length === 0) {
      list.innerHTML =
        '<li class="placeholder">尚無歷史資料。每天凌晨 05:01 結算前一個營業夜，有訂單才會留下紀錄。</li>';
      return;
    }
    list.innerHTML = data.days
      .map((day) => `
        <li class="history-item">
          <div class="history-head">
            ${summaryRow(day)}
            <button class="btn btn-small btn-danger admin-only" data-delete-day="${escapeHtml(day.business_date)}"
                    title="刪除這個營業日的全部資料">刪除</button>
          </div>
          ${detail(day)}
        </li>`)
      .join("");
  }

  // ---------------- 刪除營業日 ----------------
  // 防誤刪：先看這天會刪掉什麼、一定要自己選庫存加不加回（沒有預設）、
  // 手動輸入日期才按得下去；未完成的單或正在營業的那天，後端直接拒絕。
  const dialog = document.getElementById("delete-dialog");
  const dialogBody = document.getElementById("delete-body");
  const dialogTitle = document.getElementById("delete-title");
  const dialogError = document.getElementById("delete-error");
  const confirmBtn = document.getElementById("delete-confirm");
  let pending = null; // 目前視窗裡的 delete-preview 結果

  const nt = (v) => `NT$ ${Number(v ?? 0).toLocaleString("en-US")}`;

  function previewHtml(p) {
    const records = [];
    if (p.records.stock_movements != null) records.push(`庫存異動紀錄 ${p.records.stock_movements} 筆`);
    if (p.records.order_item_substitutions != null) records.push(`換酒紀錄 ${p.records.order_item_substitutions} 筆`);
    if (p.settled) records.push("這天的結算紀錄");
    const restock = p.restock.length
      ? `<ul class="delete-restock-list">${p.restock
          .map((r) => `<li>+ ${escapeHtml(r.name)} ${fmtQty(r.back)} ${escapeHtml(r.unit)}${
            r.still_exists ? "" : "（原料已刪除，無法加回）"}</li>`)
          .join("")}</ul>`
      : '<p class="delete-note">庫存異動紀錄上，這天沒有需要加回的料。</p>';
    return `
      <p class="delete-summary">這天會刪掉：訂單 <strong>${p.orders}</strong> 張、
        <strong>${p.cups}</strong> 杯，營業額 <strong>${nt(p.revenue)}</strong>。</p>
      ${records.length ? `<p class="delete-note">連同 ${records.join("、")}一起刪除。</p>` : ""}
      ${p.blockers.length
        ? `<div class="delete-blockers">${p.blockers.map((b) => `<p>⛔ ${escapeHtml(b)}</p>`).join("")}</div>`
        : `
        <div class="delete-backup">
          ${p.raw_orders > 0
            ? `<a class="btn btn-small btn-ghost"
                  href="/api/history/${encodeURIComponent(p.business_date)}/orders.csv" download>
                 下載這天的資料（CSV）</a>
               <span class="delete-note">刪除前建議先下載備份。</span>`
            : '<span class="delete-note">這天結算時沒有保留原始訂單，沒有 CSV 可以下載。</span>'}
        </div>
        <fieldset class="delete-options">
          <legend>庫存要不要加回？（一定要選一個）</legend>
          <label class="delete-option">
            <input type="radio" name="restock" value="1">
            <span><strong>測試資料：刪除並把這些訂單用掉的庫存加回</strong>
              <small>依庫存異動紀錄，把這天實際扣掉的量加回庫存；適合誤下或測試用的單。</small></span>
          </label>
          <label class="delete-option">
            <input type="radio" name="restock" value="0">
            <span><strong>真實營業資料：只刪紀錄，庫存不變</strong>
              <small>酒真的用掉了，庫存維持現在的數字，只把這天的紀錄刪掉。</small></span>
          </label>
        </fieldset>
        <div id="delete-restock" class="delete-restock" hidden>
          <p>會加回這些原料：</p>
          ${restock}
          ${p.legacy_cups
            ? `<p class="delete-note">其中 ${p.legacy_cups} 杯是升級前的舊訂單，沒有扣料紀錄，這些杯的料不會加回。</p>`
            : ""}
        </div>
        <label class="delete-confirm-label">請手動輸入營業日 <strong>${escapeHtml(p.business_date)}</strong> 以確認刪除
          <input type="text" id="delete-date-input" autocomplete="off" inputmode="numeric"
                 placeholder="YYYY-MM-DD">
        </label>`}`;
  }

  function choice() {
    return dialogBody.querySelector('input[name="restock"]:checked')?.value;
  }

  function updateConfirm() {
    const typed = document.getElementById("delete-date-input")?.value.trim();
    const box = document.getElementById("delete-restock");
    if (box) box.hidden = choice() !== "1";
    confirmBtn.disabled = !pending?.deletable || choice() === undefined ||
      typed !== pending.business_date;
  }

  async function openDelete(day) {
    pending = null;
    dialogTitle.textContent = `刪除營業日 ${day}`;
    dialogBody.innerHTML = '<p class="placeholder">載入中…</p>';
    dialogError.textContent = "";
    confirmBtn.disabled = true;
    dialog.showModal();
    try {
      pending = await apiGet(`/history/${encodeURIComponent(day)}/delete-preview`);
      dialogBody.innerHTML = previewHtml(pending);
    } catch (err) {
      dialogBody.innerHTML = `<p class="delete-error">讀取失敗：${escapeHtml(err.message)}</p>`;
    }
    updateConfirm();
  }

  dialogBody.addEventListener("input", updateConfirm);
  dialogBody.addEventListener("change", updateConfirm);
  document.getElementById("delete-cancel").addEventListener("click", () => dialog.close());

  document.getElementById("delete-form").addEventListener("submit", async (e) => {
    e.preventDefault();
    if (confirmBtn.disabled || !pending) return;
    confirmBtn.disabled = true;
    dialogError.textContent = "";
    try {
      const result = await apiSend("POST", `/history/${encodeURIComponent(pending.business_date)}/delete`, {
        confirm_date: document.getElementById("delete-date-input").value.trim(),
        restock: choice() === "1",
      });
      dialog.close();
      await Promise.all([load(), loadDeletions()]);
      alert(`已刪除 ${result.business_date}：訂單 ${result.deleted.order_groups} 張` +
        (result.restocked ? "，庫存已加回。" : "，庫存不變。"));
    } catch (err) {
      dialogError.textContent = `沒有刪除：${err.message}`;
      updateConfirm();
    }
  });

  // 刪除紀錄
  const logBox = document.getElementById("deletion-log");
  async function loadDeletions() {
    let rows;
    try {
      rows = await apiGet("/history/deletions");
    } catch (err) {
      logBox.innerHTML = `<span class="placeholder">讀取失敗：${escapeHtml(err.message)}</span>`;
      return;
    }
    logBox.innerHTML = rows.length
      ? `<div class="table-scroll"><table class="history-table">
           <thead><tr><th>刪除時間</th><th>營業日</th><th>選項</th><th>訂單</th><th>杯數</th><th>營業額</th></tr></thead>
           <tbody>${rows.map((r) => `
             <tr>
               <td>${escapeHtml(r.deleted_at.slice(0, 16).replace("T", " "))}</td>
               <td>${escapeHtml(r.business_date)}</td>
               <td>${r.restocked ? "測試資料（庫存已加回）" : "真實營業資料（庫存不變）"}</td>
               <td>${r.orders_deleted}</td>
               <td>${r.cups_deleted}</td>
               <td>${r.revenue == null ? "－" : nt(r.revenue)}</td>
             </tr>`).join("")}</tbody>
         </table></div>`
      : '<span class="placeholder">沒有刪除過任何營業日</span>';
  }

  // 點整列展開／收合（鍵盤也可操作）
  function toggle(row) {
    const item = row.closest(".history-item");
    const panel = item.querySelector(".history-detail");
    panel.hidden = !panel.hidden;
    if (!panel.hidden) {
      const box = panel.querySelector("[data-orders]");
      if (box && box.querySelector(".placeholder")?.textContent.includes("載入中")) {
        loadOrders(box);
      }
    }
    row.querySelector(".history-toggle").textContent = panel.hidden ? "展開 ▾" : "收合 ▴";
    item.classList.toggle("open", !panel.hidden);
  }

  list.addEventListener("click", (e) => {
    const del = e.target.closest("[data-delete-day]");
    if (del && canManage) {
      openDelete(del.dataset.deleteDay);
      return;
    }
    const row = e.target.closest(".history-row");
    if (row) toggle(row);
  });
  list.addEventListener("keydown", (e) => {
    if (e.key !== "Enter" && e.key !== " ") return;
    const row = e.target.closest(".history-row");
    if (!row) return;
    e.preventDefault();
    toggle(row);
  });

  load();
  loadDeletions();
  // 結算完成時（每天 05:01）、或別台裝置刪除營業日時，自動更新列表
  connectWebSocket((msg) => {
    if (msg.event === "day_settled") load();
    if (msg.event === "day_deleted") {
      load();
      loadDeletions();
    }
  });
});
