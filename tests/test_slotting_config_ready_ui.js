const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

const settle = () => new Promise(resolve => setImmediate(resolve));
async function check(offline = false, shortage = false, selectedProject = '12', mixed = false, batch = false, failed = false, distance = null) {
  const elements = new Map(), listeners = {}, requests = [];
  const get = id => {
    if (!elements.has(id)) elements.set(id, {
      value: ['org', 'warehouse', 'erp'].includes(id) ? '加载中…' : '',
      disabled: true, dataset: {}, listeners: {}, textContent: '', children: [],
      append(...items) { this.children.push(...items); },
      addEventListener(event, fn) { this.listeners[event] = fn; },
      replaceChildren(...options) { this.children = options; this.options = options; this.value = options[0]?.value || ''; },
      contentWindow: {}, contentDocument: {getElementById: () => ({textContent: '布局'})}, setAttribute() {}, click() {},
    });
    return elements.get(id);
  };
  const samples = ['inventory', 'orders'].map(kind => ({dataset: {sample: kind}}));
  if(batch){
    assert(/<input\b[^>]*id="batch"[^>]*\bchecked\b/.test(fs.readFileSync('apps/static/picking-path.html','utf8')));
    get('batch').checked=true;
  }
  const window = {
    addEventListener(event, fn) { (listeners[event] ||= []).push(fn); },
    dispatchEvent(event) { for (const fn of listeners[event.type] || []) fn(event); },
  };
  const selection = {orgCode: '12', orgName: '武汉', warehouseCode: 'WH01',
    warehouseName: '武汉仓', erpId: selectedProject, erpName: selectedProject === 'ALL' ? '全部' : '老窖城配项目', warehouseId: null};
  let resolveOptions, resolveSave;
  const context = vm.createContext({
    window, URLSearchParams, alert() {},
    document: {
      body: {dataset: {}}, getElementById: get, createElement: () => ({textContent: ''}),
      querySelector: selector => get(selector),
      querySelectorAll: selector => selector === '[data-sample]' ? samples : [],
    },
    Option: function(text, value) { this.text = text; this.value = value; },
    CustomEvent: function(type, options = {}) { this.type = type; this.detail = options.detail; },
    fetch: async (url, request) => {
      if (url.endsWith('/config-options')) return new Promise(resolve => { resolveOptions = resolve; });
      if (url.includes('/warehouse/selection') && request) return new Promise(resolve => { resolveSave = resolve; });
      if (url.includes('/settings')) return {ok: true, json: async () => ({slotting: {backend: 'heuristic'}})};
      if (url.includes('/inputs/')) return {ok: true, json: async () => ({
        filename: 'test.csv', count: mixed?2:1, rows: mixed?[{warehouse_code:'WH01',project_name:'老窖城配项目'},{warehouse_code:'WH01',project_name:'泸州荆楚项目'}]:[{warehouse_code: 'WH01',project_name:'老窖城配项目'}], warnings: [],
      })};
      if (url.endsWith('/plan')) {
        requests.push(JSON.parse(request.body));
        return {ok: true, json: async () => ({status: failed ? 'failed' : shortage ? 'partial' : 'feasible', assignments: [], message: failed ? '入库失败：货位不足' : '完成', total_distance: failed ? 0 : shortage ? 76.1 : distance,
          shortages: shortage ? [{order_no: 'SO-1', owner_code: 'KH-861', sku_code: '40016744', sku_name: '商品', requested_quantity: '24', fulfilled_quantity: '0', shortage_quantity: '24', unit: '瓶'}] : []})};
      }
      throw Error(url);
    },
  });
  vm.runInContext(fs.readFileSync('apps/static/warehouse-config.js', 'utf8'), context);
  vm.runInContext(fs.readFileSync('apps/static/slotting.js', 'utf8'), context);
  for (const sample of samples) await sample.onclick();
  assert.equal(get('plan').disabled, true, '配置仍显示加载中时，即使文件已加载也不能规划');
  resolveOptions({ok: true, json: async () => ({warehouses: [selection, {...selection, erpId: '12', erpName: '老窖城配项目'}], supportedOrgCodes: ['12'], offline})});
  await settle();
  assert.equal(get('warehouse').value, 'WH01');
  assert.equal(get('plan').disabled, true, '候选项已加载但配置尚未保存时不能规划');
  resolveSave({ok: true, json: async () => ({...selection, offline})});
  await settle();
  assert.equal(get('plan').disabled, false);
  assert.equal(get('warehouse-config-status').textContent.startsWith('离线：'), offline);
  await get('plan').onclick();
  if(selectedProject==='ALL'&&mixed){
    assert.equal(requests.length,0);
    assert(get('message').textContent.includes('多个项目'));
    return;
  }
  assert.equal(requests[0].orders.length,1,'选择具体项目时只提交该项目订单');
  assert.equal(requests[0].orders[0].project_name,'老窖城配项目');
  assert.equal(requests[0].storeBatchFlag,batch?1:0);
  if(failed)assert.equal(get('message').textContent,'入库失败：货位不足','失败方案不显示无意义的零距离');
  else if(distance===0)assert.equal(get('message').textContent,'完成 · 0.00 米','成功方案保留有效的零距离');
  if(batch){
    get('batch').checked=false;
    get('batch').onchange();
    await get('plan').onclick();
    assert.equal(requests[1].storeBatchFlag,0);
    assert.deepEqual(requests[1].orders,requests[0].orders,'切换按单/波次不改变订单');
  }
  if (shortage) {
    assert.equal(get('message').textContent, '存在缺货，缺货详细信息请查看结果页面\n已输出可满足部分 · 76.10 米');
    assert.equal(elements.has('shortage-summary'), false, '规划页不再创建缺货清单');
  }
  assert.deepEqual(requests[0].settings_scope, {org_code: '12', warehouse_code: 'WH01', project_code: '12'});
  get('erp').listeners.change();
  await settle();
  assert.equal(get('plan').disabled, true, '重新保存期间不能使用上次配置提交');
  resolveSave({ok: false, json: async () => ({detail: '保存失败'})});
  await settle();
  assert.equal(get('plan').disabled, true, '保存失败时不能提交');
  assert.equal(window.warehouseConfigScope, null);
  console.log('Slotting configuration readiness checks passed');
}
(async () => { await check(); await check(true); await check(false, true); await check(false,false,'ALL'); await check(false,false,'ALL',true); await check(false,false,'12',true); await check(false,false,'12',false,true); await check(false,false,'12',false,false,true); await check(false,false,'12',false,false,false,0); })().catch(error => { console.error(error); process.exitCode = 1; });
