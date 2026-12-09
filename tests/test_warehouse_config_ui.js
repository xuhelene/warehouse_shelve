const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

async function check(offline = false, missing = false) {
  const elements = new Map();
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
  const rows = [row('10', 'hidden', '10'), row('12', 'WH01', '12'), row('12', 'WH02', 'other')];
  const saved = [], urls = [], window = {dispatchEvent() {}};
  vm.runInNewContext(fs.readFileSync('apps/static/warehouse-config.js', 'utf8'), {
    document: {getElementById: get},
    window, CustomEvent: function(type, options) { this.type = type; this.detail = options?.detail; },
    Option: function(text, value) { this.text = text; this.value = value; },
    fetch: async (url, request) => ({ok: !missing, json: async () => {
      if (missing) return {detail:'仓库接口不可用，且没有可用的历史配置，无法离线使用'};
      if (!request?.method) assert.equal(request?.cache, 'no-store', '后退时不能读取缓存的项目配置');
      if (request?.method) {
        assert.equal(request.method, 'POST', '仓库配置保存使用可通过平台网关的 POST');
        assert.equal(url.split('?')[0], '/whshelve/api/warehouse/selection');
        urls.push(url); saved.push(JSON.parse(request.body)); return {...saved.at(-1), offline};
      }
      return {warehouses: offline ? [rows[1]] : rows, supportedOrgCodes: ['12'], defaultOrgCode: '12', selected: offline ? rows[1] : null, offline};
    }})
  });
  await new Promise(resolve => setImmediate(resolve));
  if (missing) {
    assert.equal(saved.length, 0);
    assert.equal(window.warehouseConfigScope, null);
    assert(get('warehouse-config-status').textContent.includes('无法离线使用'));
    return;
  }
  assert.deepEqual(get('org').options.map(option => option.value), ['12']);
  assert.equal(get('warehouse').value, 'WH01');
  assert.deepEqual(saved[0], rows[1]);
  assert.equal(window.warehouseConfigScope.warehouse_code, 'WH01');
  assert.deepEqual({...window.warehouseConfigScope.project_codes}, {'12': '12'}, '项目编码映射来自同仓库的下拉选项');
  if (offline) {
    assert(get('warehouse-config-status').textContent.startsWith('离线：'));
    assert(urls[0].endsWith('?offline=true'));
    assert.equal(get('warehouse').options.length, 1);
    return;
  }
  assert(get('warehouse-config-status').textContent.startsWith('在线：'));
  get('warehouse').value = 'WH02';
  get('warehouse').listeners.change();
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(get('erp').value, 'other');
  assert.deepEqual(saved[1], rows[2]);
  assert.equal(saved[1].warehouseId, null);
  console.log('Warehouse configuration UI checks passed');
}
(async () => {
  await check(); await check(true); await check(true, true);
  console.log('Offline warehouse configuration UI checks passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
