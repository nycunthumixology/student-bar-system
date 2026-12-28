const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const context = vm.createContext({document:{addEventListener(){}},window:{addEventListener(){}}});
for (const file of ["common","plan"])
  vm.runInContext(fs.readFileSync("frontend/js/"+file+".js","utf8"), context);
const order = (id, minutes, item={}, fields={}) => ({
  id, table_number:String(id), placed_at:new Date(Date.now()-minutes*60000).toISOString(),
  status:"new", payment_status:"paid", items:[{drink_id:1,drink_name:"Gimlet",
    quantity:1,status:"new", ...item}], ...fields
});
const swap = {from_ingredient_id:2,to_ingredient_id:4,from_name:"A",to_name:"B"};
const list = context.mixPlan([
  order(1,2),order(2,1,{quantity:2}),order(3,3,{special_request:"少冰"}),
  order(4,4,{substitutions:[swap]}),order(5,19,{drink_id:2}),
  order(6,22,{drink_id:3}),order(7,50,{}, {payment_status:"unpaid"}),
  order(8,51,{}, {delay:{resume_at:new Date(Date.now()+60000)}}),
  order(9,53,{status:"cancelled"}),order(10,54,{}, {status:"preparing"}),
  order(11,45,{drink_id:4},{andon_restart_at:new Date(Date.now()-60000)})
]);
assert.deepEqual(Array.from(list, g=>[...g.tickets.keys()]), [[6],[5],[1,2],[4],[3],[11]]);
assert.equal(list[2].count,3);
assert.equal(list[3].custom,"A → B");
assert.equal(list[4].custom,"少冰");
const active = [1,2,3].map(i=>order(i, 2, {status:"preparing"},
  {status:"preparing", claimed_by:i===3?"乙":"甲"}));
assert.deepEqual(Array.from(context.mixPlan(active,"preparing"),g=>[g.owner,g.count]),[["甲",2],["乙",1]]);
