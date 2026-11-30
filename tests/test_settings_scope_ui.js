const assert = require('assert');
const fs = require('fs');
const vm = require('vm');
const settle = () => new Promise(setImmediate);

function dom() {
  const elements = new Map();
  const get = id => {
    if (!elements.has(id)) elements.set(id, {value: '', listeners: {}, disabled: true, textContent: '', children: [], style: {},
      append(...items) { this.children.push(...items); },
      replaceChildren(...items) { this.children = items; this.value = items[0]?.value || ''; },
      addEventListener(event, fn) { this.listeners[event] = fn; },
      setAttribute() {}, reportValidity() { return true; }});
    return elements.get(id);
  };
  return get;
}

async function selectors(offline = false) {
  const get = dom(), events = [], saves = [];
  const row = (warehouseCode, erpId) => ({orgCode: '12', orgName: '组织', warehouseCode, warehouseName: warehouseCode, erpId, erpName: erpId});
  const rows = [row('WH01', 'P1'), row('WH01', 'P2'), row('WH02', 'P3')];
  const window = {dispatchEvent(event) { events.push(event); }};
  vm.runInNewContext(fs.readFileSync('apps/static/settings-context.js', 'utf8'), {
    document: {getElementById: get}, window, URLSearchParams,
    CustomEvent: function(type, options) { Object.assign(this, {type, ...options}); },
    Option: function(text, value) { Object.assign(this, {text, value}); },
    fetch: async (url, request) => ({ok: true, json: async () => {
      if (request) { const body = JSON.parse(request.body); saves.push(body); if (offline) assert(url.endsWith('?offline=true')); return {...body, offline}; }
      return {warehouses: rows, supportedOrgCodes: ['12'], defaultOrgCode: '12', selected: rows[0], offline};
    }})
  });
  await window.settingsContext.ready;
  const context = window.settingsContext;
  assert.equal(context.scope.project_code, 'P1');
  assert.equal(get('warehouse-config-status').textContent.startsWith('离线：'), offline);
  assert(context.query().includes('warehouse_code=WH01'));
  get('erp').value = 'P2'; get('erp').listeners.change(); await settle();
  assert.equal(context.scope.project_code, 'P2');
  assert.equal(events[0].type, 'settings-scope-changed');
  context.guards.push(() => false);
  get('warehouse').value = 'WH02'; get('warehouse').listeners.change(); await settle();
  assert.equal(context.scope.warehouse_code, 'WH01');
  assert.equal(get('warehouse').value, 'WH01');
  assert.equal(get('erp').value, 'P2');
  assert.equal(saves.length, 2);
  context.guards.pop();
  get('warehouse').value = 'WH02'; get('warehouse').listeners.change(); await settle();
  assert.equal(context.scope.project_code, 'P3');
  context.lock(true); context.lock(true); context.lock(false);
  assert.equal(get('org').disabled, true);
  context.lock(false); assert.equal(get('org').disabled, false);
}

async function algorithms() {
  const get = dom(), listeners = {}, calls = [];
  get('time-limit').disabled = false;
  const tabs = ['slotting', 'picking_path'].map(module => ({id: module, dataset: {module}, setAttribute() {}}));
  const context = {scope: {org_code: '12', warehouse_code: 'WH01', project_code: 'P1'}, guards: [],
    ready: Promise.resolve(), lock() {}, query() { return '?' + new URLSearchParams(this.scope); }};
  const initial = {backend: 'heuristic', time_limit_s: 10, threads: 1, mip_gap: 0.005};
  const documents = {P1: {slotting: {...initial}, picking_path: {...initial}},
    P2: {slotting: {...initial, time_limit_s: 60}, picking_path: {...initial}}};
  vm.runInNewContext(fs.readFileSync('apps/static/settings.js', 'utf8'), {
    document: {querySelector: selector => get(selector.split('#').at(-1)), querySelectorAll: () => tabs},
    window: {settingsContext: context, addEventListener(type, fn) { listeners[type] = fn; }},
    fetch: async (url, request) => {
      calls.push(url);
      const key = new URL(url, 'http://localhost').searchParams.get('project_code');
      if (request) documents[key][url.split('?')[0].split('/').at(-1)] = JSON.parse(request.body);
      return {ok: true, json: async () => ({...documents[key], version: 1, persisted: true})};
    }
  });
  await settle();
  assert.equal(get('time-limit').value, 10);
  get('time-limit').value = 22; get('settings-form').oninput();
  assert.equal(context.guards[0](), false);
  await get('settings-form').onsubmit({preventDefault() {}});
  assert.equal(documents.P1.slotting.time_limit_s, 22);
  assert.equal(context.guards[0](), true);
  context.scope.project_code = 'P2'; await listeners['settings-scope-changed']();
  assert.equal(get('time-limit').value, 60);
  context.scope.project_code = 'P1'; await listeners['settings-scope-changed']();
  assert.equal(get('time-limit').value, 22);
  assert(calls.some(url => url.includes('project_code=P2')));
  tabs[1].onclick();
  assert.equal(get('heuristic-algorithm').value, 'VNS');
  assert.equal(get('heuristic-algorithm-field').hidden, false);
  assert.equal(get('threads-field').hidden, true);
  assert.equal(get('threads').disabled, true);
  assert.equal(get('time-limit').disabled, false);
  get('heuristic-algorithm').value = 'ALNS'; get('settings-form').oninput();
  assert(get('heuristic-algorithm-help').textContent.includes('当前效果待验证'));
  await get('settings-form').onsubmit({preventDefault() {}});
  assert.equal(documents.P1.picking_path.heuristic_algorithm, 'ALNS');
  get('backend').value = 'copt'; get('backend').onchange();
  assert.equal(get('heuristic-algorithm-field').hidden, true);
  assert.equal(get('threads-field').hidden, false);
  assert.equal(get('threads').disabled, false);
  tabs[0].onclick();
  assert.equal(get('heuristic-algorithm-field').hidden, true);
}

async function turnover() {
  const get = dom(), listeners = {}, calls = [], buttons = [get('sample')];
  const context = {scope: {org_code: '12', warehouse_code: 'WH01', project_code: 'P1'}, guards: [],
    ready: Promise.resolve(), lock() {}, query() { return '?' + new URLSearchParams(this.scope); }};
  const result = sku => ({start_date: '2026-10-03', end_date: '2026-11-01', outbound_rows: 1,
    sku_count: 1, filename: 'orders.csv', rows: [{warehouse_code: 'WH01', owner_code: 'O', sku_id: sku, movement_boxes: '40', rank: 1, grade: '高'}]});
  const documents = {P1: result('A'), P2: null};
  const root = {querySelector: selector => get(selector.slice(1)), querySelectorAll: () => buttons};
  let created = 0;
  vm.runInNewContext(fs.readFileSync('apps/static/sku-turnover.js', 'utf8'), {
    document: {getElementById: () => root, createElement: () => get('created-' + created++)},
    window: {settingsContext: context, addEventListener(type, fn) { listeners[type] = fn; }},
    FormData: class { append() {} },
    fetch: async (url, options) => {
      calls.push(url);
      const key = new URL(url, 'http://localhost').searchParams.get('project_code');
      if (options) documents[key] = result('B');
      return {ok: true, json: async () => documents[key]};
    }
  });
  await settle();
  assert.equal(get('rows').children[0].children[2].textContent, 'A');
  context.scope.project_code = 'P2'; await listeners['settings-scope-changed']();
  assert.equal(get('rows').children.length, 0);
  await get('sample').onclick();
  assert.equal(get('rows').children[0].children[2].textContent, 'B');
  context.scope.project_code = 'P1'; await listeners['settings-scope-changed']();
  assert.equal(get('rows').children[0].children[2].textContent, 'A');
  assert(calls.some(url => url.includes('/sample?') && url.includes('project_code=P2')));
}

(async () => {
  await selectors(); await selectors(true); await algorithms(); await turnover();
  console.log('Settings scope selectors, algorithm and turnover switching checks passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
