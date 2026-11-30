const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

async function check(shortages, operation = 'picking_path') {
  const elements = new Map();
  const line = () => ({cells: [], append(cell) { this.cells.push(cell); },
    insertCell() { const cell = {}; this.cells.push(cell); return cell; }});
  const get = id => {
    if (!elements.has(id)) elements.set(id, {hidden: false,
      createTHead() { return {insertRow: () => (this.head = line())}; },
      createTBody() { this.rows = []; return {insertRow: () => { const row = line(); this.rows.push(row); return row; }}; },
    });
    return elements.get(id);
  };
  const result = {operation, status: shortages.length ? 'partial' : 'feasible', message: '规划完成',
    shortages: operation === 'picking_path' ? shortages : [], unassigned: operation === 'slotting' ? shortages : [], picks: []};
  if(operation==='picking_path'){
    result.picks=[{boxes:'3'},{boxes:'2'},{boxes:'5'}];
    result.pick_summary=[{order_no:'SO1、SO2',owner_code:'O',sku_id:'A',slot_id:'C15-3-1',boxes:'10',trip:'1、2'}];
  }
  await vm.runInNewContext(fs.readFileSync('apps/static/warehouse-result.js', 'utf8'), {
    document: {getElementById: get, createElement: () => ({})},
    location: {pathname: '/warehouse-results/test'},
    fetch: async () => ({ok: true, json: async () => result}),
  });
  assert.equal(get('shortages-card').hidden, !shortages.length);
  assert.equal(get('shortages-link').hidden, !shortages.length);
  if(operation==='picking_path'){
    assert.equal(get('details-table').rows.length,1);
    assert.equal(get('details-table').rows[0].cells[9].textContent,'10');
    assert.equal(get('details-table').rows[0].cells[14].textContent,'1、2');
    assert(get('details-title').textContent.includes('共 1 条'));
  }
  const table = get('shortages-table');
  assert.equal(table.rows.length, shortages.length);
  if (shortages.length && operation === 'picking_path') {
    assert(get('shortages-link').textContent.includes(`${shortages.length} 条`));
    assert.deepEqual(table.rows[0].cells.map(cell => cell.textContent),
      ['老窖城配项目', 'SO-1', 'KH-861', '40016744', '<商品名称>', '24', '0', '24', '瓶']);
    assert(table.head.cells.some(cell => cell.textContent === '缺货主单位数量'));
  }
  if (operation === 'slotting') assert.equal(table.rows[0].cells[2].textContent, 'IN-SKU');
}
(async () => {
  await check([{project_name:'老窖城配项目',order_no: 'SO-1', owner_code: 'KH-861', sku_code: '40016744', sku_name: '<商品名称>',
    requested_quantity: '24', fulfilled_quantity: '0', shortage_quantity: '24', unit: '瓶'}]);
  await check([]);
  await check([{order_no: 'IN-1', owner_code: 'O', sku_id: 'IN-SKU', name: '商品', base_quantity: '5', base_unit: '瓶'}], 'slotting');
  console.log('Warehouse shortage result UI checks passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
