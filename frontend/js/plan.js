// 同一筆訂單仍保有原來的狀態、庫存異動及送達位置。建議只影響選取。
function mixPlan(orders, stage = "new") {
  const groups = new Map();
  for (const order of orders) {
    if (order.status !== stage || order.payment_status !== "paid" || isDelayed(order)) continue;
    const clock = orderAndonState(order);
    const waiting = order.items.filter(i => i.status === stage);
    for (const item of waiting) {
      const note = (item.special_request || "").trim();
      const swaps = (item.substitutions || []).map(s =>
        [s.from_ingredient_id, s.to_ingredient_id, s.from_name, s.to_name]).sort();
      const owner = stage === "preparing" ? order.claimed_by || "未認領" : "";
      const key = JSON.stringify([item.drink_id, note, swaps, owner]);
      const group = groups.get(key) || {
        owner, name:item.drink_name, custom:[swapText(item), note].filter(Boolean).join(" · "),
        count:0, tickets:new Map(), minutes:0, limit:clock.limit, mixed:false
      };
      group.minutes = Math.max(group.minutes, clock.minutes);
      group.count += item.quantity;
      const ticket = group.tickets.get(order.id) || {table:tableLabel(order.table_number), count:0};
      ticket.count += item.quantity;
      group.tickets.set(order.id, ticket);
      if (waiting.length > 1) group.mixed = true;
      groups.set(key, group);
    }
  }
  const tier = g => g.minutes >= g.limit ? 0 : g.minutes >= g.limit - 5 ? 1 : 2;
  return [...groups.values()].sort((a,b) => tier(a)-tier(b) ||
    (tier(a) === 2 ? Math.floor(b.minutes/5)-Math.floor(a.minutes/5) ||
      b.tickets.size-a.tickets.size : 0) || b.minutes-a.minutes ||
    a.tickets.keys().next().value-b.tickets.keys().next().value);
}
