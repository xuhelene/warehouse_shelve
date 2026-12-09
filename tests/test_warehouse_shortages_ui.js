const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

async function check(shortages, operation = 'picking_path', storeBatchFlag = 1, boxes=null, failed=false, distance=null) {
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
  const result = {operation, storeBatchFlag, status: failed ? 'failed' : shortages.length ? 'partial' : 'feasible', message: failed ? '入库失败：货位不足' : '规划完成', total_distance: distance,
    shortages: operation === 'picking_path' ? shortages : [], unassigned: operation === 'slotting' ? shortages : [], picks: []};
  if(operation==='picking_path'){
    result.picks=[{boxes:'3'},{boxes:'2'},{boxes:'5'}];
    result.pick_summary=[{order_no:'SO1、SO2',owner_code:'O',sku_id:'A',slot_id:'C15-3-1',boxes:'5',trip:'1'},{order_no:'SO1',boxes:'5',trip:'2'}];
    if(!storeBatchFlag)result.pick_summary=[{order_no:'SO10',boxes:'3',trip:'1'},{order_no:'SO2',boxes:'2',trip:'2'},{order_no:'SO1',boxes:'5',trip:'10'}];
    if(boxes!==null)result.pick_summary[0].boxes=boxes;
    Object.assign(result.pick_summary[0],{mixed:true,appended:false,grade:'低'});
  }
  await vm.runInNewContext(fs.readFileSync('apps/static/warehouse-result.js', 'utf8'), {
    document: {getElementById: get, createElement: () => ({})},
    location: {pathname: '/warehouse-results/test'},
    fetch: async () => ({ok: true, json: async () => result}),
  });
  assert.equal(get('shortages-card').hidden, !shortages.length);
  if(failed)assert.equal(get('summary').textContent,result.message,'失败结果页不显示距离');
  else if(distance===0)assert.equal(get('summary').textContent,'规划完成 · 0.00 米');
  else if(distance!=null)assert.equal(get('summary').textContent,'规划完成 · 12.35 米');
  assert.equal(get('shortages-link').hidden, !shortages.length);
  if(operation==='picking_path'){
    assert.equal(get('details-table').rows.length,storeBatchFlag?2:3);
    const headings=get('details-table').head.cells.map(cell=>cell.textContent);
    assert.equal(get('details-table').rows[0].cells[9].textContent,Number(boxes??(storeBatchFlag?'5':'3')).toFixed(3));
    assert.equal(get('details-table').rows[0].cells[headings.indexOf('送出口趟次')].textContent,'1');
    assert(!headings.includes('周转等级'));
    assert.deepEqual(headings.slice(-2),['混托','追加']);
    assert.deepEqual(get('details-table').rows[0].cells.slice(-2).map(cell=>cell.textContent),['是','否']);
    assert.equal(get('details-table').rows[0].cells[0].textContent,storeBatchFlag?'SO1、SO2':'SO10');
    assert(get('details-title').textContent.includes(storeBatchFlag?'波次拣货汇总':'按订单拣货明细'));
    assert(get('details-title').textContent.includes(storeBatchFlag?'共 2 条':'共 3 条'));
  }
  const table = get('shortages-table');
  assert.equal(table.rows.length, shortages.length);
  if (shortages.length && operation === 'picking_path') {
    assert(get('shortages-link').textContent.includes(`${shortages.length} 条`));
    assert.deepEqual(table.rows[0].cells.map(cell => cell.textContent),
      ['老窖城配项目', 'SO-1', 'KH-861', '40016744', '<商品名称>', '24', '0', '24', '瓶']);
    assert(table.head.cells.some(cell => cell.textContent === '缺货主单位数量'));
  }
  if (operation === 'slotting' && shortages.length) assert.equal(table.rows[0].cells[2].textContent, 'IN-SKU');
}
(async () => {
  await check([{project_name:'老窖城配项目',order_no: 'SO-1', owner_code: 'KH-861', sku_code: '40016744', sku_name: '<商品名称>',
    requested_quantity: '24', fulfilled_quantity: '0', shortage_quantity: '24', unit: '瓶'}]);
  await check([]);
  await check([], 'picking_path', 0);
  for(const mode of [0,1])for(const boxes of ['0.1666666666666666666666666667','1.23456789','0'])await check([], 'picking_path', mode, boxes);
  await check([{order_no: 'IN-1', owner_code: 'O', sku_id: 'IN-SKU', name: '商品', base_quantity: '5', base_unit: '瓶'}], 'slotting');
  await check([{order_no: 'IN-1', sku_id: 'IN-SKU'}], 'slotting', 1, null, true, 0);
  await check([], 'slotting', 1, null, false, 0);
  await check([], 'slotting', 1, null, false, 12.345);
  console.log('Warehouse shortage result UI checks passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
