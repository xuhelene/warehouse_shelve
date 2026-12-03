const assert = require('assert'), fs = require('fs'), vm = require('vm');
const source = fs.readFileSync('apps/static/slotting.js', 'utf8');
const start = source.indexOf('  function visibleLocations('), end = source.indexOf('\n  fetch(', start);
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
const context = vm.createContext({window, locationRows, state});
vm.runInContext(source.slice(start, end) + '\nthis.visible=visibleLocations;', context);
assert.deepEqual(Array.from(context.visible(), r => r.slot_id), ['C15-1-1', 'C16-1-1']);
state.result = {assignments: [{slot_id: 'C16-2-1', project_name: old}]};
assert.deepEqual(Array.from(context.visible(), r => r.slot_id), ['C15-1-1', 'C16-1-1', 'C16-2-1']);
window.warehouseConfigScope.project_code = 'ALL';
assert.equal(context.visible().length, 3);
console.log('Borrowed stock and recommended locations remain visible in the current warehouse preview.');
