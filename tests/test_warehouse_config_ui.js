const assert = require('assert');
const fs = require('fs');
const vm = require('vm');
const settle = () => new Promise(resolve => setImmediate(resolve));

async function open({search = '', saved = {}, missing = false} = {}) {
  const elements = new Map(), requests = [], events = [];
  const get = id => {
    if (!elements.has(id)) elements.set(id, {
      value: '', listeners: {}, disabled: true,
      replaceChildren(...options) { this.options = options; this.value = options[0]?.value || ''; },
      addEventListener(event, fn) { this.listeners[event] = fn; }
    });
    return elements.get(id);
  };
  const row = (orgCode, warehouseCode, erpId) => ({orgCode, orgName: orgCode,
    warehouseCode, warehouseName: warehouseCode, warehouseId: null, erpId, erpName: erpId});
  const rows = [row('12', 'WH01', '12'), row('12', 'WH01', 'ALL'), row('12', 'WH02', 'other'), row('30', 'WH01', 'third')];
  const window = {location: {search}, dispatchEvent(event) { events.push(event.type); },
    localStorage: {getItem: key => saved[key] ?? null, setItem(key, value) { saved[key] = value; }}};
  vm.runInNewContext(fs.readFileSync('apps/static/warehouse-config.js', 'utf8'), {
    document: {getElementById: get}, window, URLSearchParams,
    CustomEvent: function(type, options) { this.type = type; this.detail = options?.detail; },
    Option: function(text, value) { this.text = text; this.value = value; },
    fetch: async (url, request) => {
      requests.push(url);
      assert.equal(request?.method, undefined, '选择仓库不能写入服务端的全局配置');
      assert.equal(request?.cache, 'no-store', '后退时不能读取缓存的项目配置');
      return {ok: !missing, json: async () => missing ? {detail: '本地组织或仓库配置无效'} :
        {warehouses: rows, supportedOrgCodes: ['12', '30'], defaultOrgCode: '12', selected: rows[0], offline: true}};
    }
  });
  await settle();
  return {get, window, requests, events, saved};
}
const selected = page => {
  const {org_code, warehouse_code, project_code} = page.window.warehouseConfigScope;
  return [org_code, warehouse_code, project_code];
};

(async () => {
  const first = await open();
  assert.deepEqual(selected(first), ['12', 'WH01', '12']);
  assert.deepEqual(first.get('org').options.map(option => option.value), ['12', '30'], '组织来自仓库清单，不再写死');
  assert.deepEqual({...first.window.warehouseConfigScope.project_codes}, {'12': '12'}, '项目编码映射来自同仓库的下拉选项');
  first.get('warehouse').value = 'WH02'; first.get('warehouse').listeners.change();
  assert.deepEqual(selected(first), ['12', 'WH02', 'other']);
  assert.deepEqual(first.events.slice(-2), ['warehouse-config-loading', 'warehouse-config-saved']);
  assert.equal(first.requests.length, 1);

  assert.deepEqual(selected(await open({saved: first.saved})), ['12', 'WH02', 'other'], '同一浏览器沿用上次选择');
  assert.deepEqual(selected(await open()), ['12', 'WH01', '12'], '其他用户不受影响');
  assert.deepEqual(selected(await open({saved: {'whshelve-scope': '{坏数据'}})), ['12', 'WH01', '12']);
  assert.deepEqual(selected(await open({saved: first.saved, search: '?org_code=30&warehouse_code=WH01'})), ['30', 'WH01', 'third'], '网址指定的仓库优先');
  const unknown = await open({search: '?org_code=12&warehouse_code=WH99'});
  assert.equal(unknown.window.warehouseConfigScope, null, '网址指定的仓库不存在时不能改用其他仓库');
  assert(unknown.get('warehouse-config-status').textContent.includes('网址指定的仓库或项目不存在'));
  const failed = await open({missing: true});
  assert.equal(failed.window.warehouseConfigScope, null);
  assert(failed.get('warehouse-config-status').textContent.includes('配置无效'));
  console.log('Warehouse configuration UI checks passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
