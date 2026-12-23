const assert = require('assert'), fs = require('fs'), vm = require('vm');
const source = fs.readFileSync('apps/static/slotting.js', 'utf8');
const start = source.indexOf('  function visibleLocations('), end = source.indexOf('\n  let loadedWarehouse', start);
const old = '老窖城配项目', other = '泸州荆楚项目';
const window = {warehouseConfigScope: {warehouse_code: 'WH01', project_code: '12', project_codes: {[old]: '12', [other]: other}}};
const locationRows = [
  {slot_id: 'C15-1-1', project_name: old, warehouse_code: 'WH01'},
  {slot_id: 'C16-1-1', project_name: other, warehouse_code: 'WH01'},
  {slot_id: 'C16-2-1', project_name: other, warehouse_code: 'WH01'},
  {slot_id: 'C15-1-1', project_name: old, warehouse_code: 'WH02'}
];
const state = {inventory: {rows: [
  {slot_id: 'C16-1-1', project_name: old, base_quantity: '10'},
  {slot_id: 'C16-2-1', project_name: other, base_quantity: '10'}
]}};
const borrowableLocations=[];
const context = vm.createContext({window, locationRows, state, borrowableLocations});
vm.runInContext(source.slice(start, end) + '\nthis.visible=visibleLocations;', context);
assert.deepEqual(Array.from(context.visible(), r => r.slot_id), ['C15-1-1', 'C16-1-1']);
borrowableLocations.push(locationRows[2]);
assert.deepEqual(Array.from(context.visible(), r => r.slot_id), ['C15-1-1', 'C16-1-1', 'C16-2-1'], '允许借用的货位应在规划前显示');
borrowableLocations.length=0;
state.result = {assignments: [{slot_id: 'C16-2-1', project_name: old}]};
assert.deepEqual(Array.from(context.visible(), r => r.slot_id), ['C15-1-1', 'C16-1-1', 'C16-2-1']);
window.warehouseConfigScope.project_code = 'ALL';
assert.equal(context.visible().length, 3);
console.log('Borrowed stock and recommended locations remain visible in the current warehouse preview.');

(async()=>{
  const requests=[],draws=[],elements=new Map();
  Object.assign(context,{borrowingRequest:0,URLSearchParams,
    selectedScope:()=>window.warehouseConfigScope,
    readResponse:async response=>response.json(),
    $:id=>{if(!elements.has(id))elements.set(id,{});return elements.get(id);},
    frame:{contentWindow:{warehousePreview:{setProjectSlots:(ids,options)=>draws.push(options)}}},
    syncLayout:()=>context.syncProjectSlots(context.frame.contentWindow.warehousePreview),
    fetch:(url,options)=>{assert.equal(options.cache,'no-store');return new Promise(resolve=>requests.push({url,resolve}));}
  });
  state.result={};window.warehouseConfigScope.project_code='12';
  const pending=context.loadBorrowing();
  const ranges=[{rack_start:16,rack_end:16,column_start:2,column_end:2,level_start:1,level_end:1}];
  const locations=[1,2].map(column=>({...locationRows[column],rack:'C16',column,level:1}));
  requests[0].resolve({json:async()=>({enabled:true,ranges,locations})});await pending;
  assert.deepEqual(Array.from(draws.at(-1).borrowable),['C16-2-1'],'借用范围须精确匹配列、层');
  const stale=context.loadBorrowing();
  window.warehouseConfigScope.project_code=other;
  const current=context.loadBorrowing();
  requests[2].resolve({json:async()=>({enabled:false})});await current;
  requests[1].resolve({json:async()=>({enabled:true,ranges,locations})});await stale;
  assert.equal(draws.at(-1).borrowable.length,0,'旧项目的异步响应不能覆盖当前项目');
  window.warehouseConfigScope.project_code='ALL';
  await context.loadBorrowing();assert.equal(requests.length,3,'全部项目不读取单项目借用配置');
  console.log('Borrowing permissions load by scope, match exact ranges, and ignore stale responses.');
})().catch(error=>{console.error(error);process.exitCode=1;});
