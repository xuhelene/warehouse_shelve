const assert = require('assert'), fs = require('fs'), vm = require('vm');
const source = fs.readFileSync('apps/static/slotting.js', 'utf8');
const settle = async () => { for (let i = 0; i < 8; i++) await new Promise(setImmediate); };

function storage() {
  const values = new Map(), controls = {failWrite: false};
  return {values, controls, getItem: key => values.get(key) ?? null,
    setItem: (key, value) => { if (controls.failWrite) throw Error('quota'); values.set(key, value); }};
}
function server() {
  return {uploads: new Map(), specs: {}, keep(data) {
    const id = String(this.uploads.size + 1).padStart(32, '0');
    this.uploads.set(id, structuredClone({...data, upload_id: id}));
    return {...data, upload_id: id};
  }};
}
function page(apiBase, store, sessionStorage, backend = 'heuristic', project = 'P1') {
  const elements = new Map(), events = {}, plans = [], previews = [];
  const get = id => {
    if (!elements.has(id)) elements.set(id, {
      value: ({org: '12', warehouse: 'WH01', erp: project})[id] || '',
      checked: apiBase.includes('picking'), disabled: true, textContent: '', children: [],
      setAttribute() {}, click() {}, showModal() { this.open = true; }, close() {},
      append(...items) { this.children.push(...items); },
      replaceChildren(...items) { this.children = items; },
    });
    return elements.get(id);
  };
  get('layout').contentWindow = {warehousePreview: {
    setData: data => previews.push(data), setProjectSlots() {},
  }};
  get('layout').contentDocument = {getElementById: () => ({textContent: '布局'})};
  const uploads = ['inventory', 'orders'].map(kind => ({dataset: {kind}, files: [], value: ''}));
  const samples = ['inventory', 'orders'].map(kind => ({dataset: {sample: kind}}));
  const details = ['inventory', 'orders'].map(kind => get('[data-details="' + kind + '"]'));
  details.forEach((button, i) => { button.dataset = {details: uploads[i].dataset.kind}; });
  const window = {
    sessionStorage,
    warehouseConfigScope: {org_code: '12', warehouse_code: 'WH01', project_code: project,
      project_codes: {P1: 'P1', '老窖城配项目': '12', '泸州荆楚项目': 'LZ'}},
    addEventListener: (event, handler) => { events[event] = handler; },
  };
  let failUpload = false;
  const data = (kind, filename) => ({filename, count: 1, warnings: kind === 'orders' ? ['提示'] : [],
    warehouse: {org_code: '12', warehouse_code: 'WH01'}, rows: [{sku_id: kind, project_name: 'P1', slot_id: 'C15-1-1', name: '商品',
      base_quantity: '12', base_unit: '瓶', timestamp: '2026-12-04T12:00:00'}]});
  vm.runInNewContext(source, {
    window, URLSearchParams, Option: function(text, value) { this.text = text; this.value = value; },
    FormData: class { append(key, value) { this[key] = value; } }, alert() {},
    document: {
      body: {dataset: {apiBase}}, getElementById: get, createElement: () => ({append() {}}),
      querySelector: get,
      querySelectorAll: selector => ({'[data-sample]': samples, '[data-details]': details,
        'input[type=file][data-kind]': uploads})[selector] || [],
    },
    fetch: async (url, options) => {
      let result;
      if (url.includes('/uploads/')) {
        assert.equal(options?.cache, 'no-store');
        const kept = store.uploads.get(url.split('/uploads/')[1]);
        return kept ? {ok: true, json: async () => structuredClone(kept)} : {ok: false, json: async () => ({detail: '暂存数据已过期'})};
      }
      if (url.includes('/settings')) assert.equal(options?.cache, 'no-store', '后退时不能读取缓存的算法设置');
      if (url.includes('/settings')) result = {slotting: {backend}, picking_path: {backend, heuristic_algorithm: 'ALNS'}};
      else if (url.includes('/locations/borrowing?')) result = {enabled:false,ranges:[],locations:[]};
      else if (url.includes('/warehouse/specs?')) {
        const key = new URL(url, 'http://localhost').searchParams.get('warehouse_code');
        if (options?.method === 'POST') store.specs[key] = {filename: options.body.file.name, count: 1, saved_at: '2026-12-23T10:00:00'};
        result = store.specs[key] || {filename: '', count: 0};
      }
      else if (url.includes('/locations?')) result = {rows: []};
      else if (url.endsWith('/plan')) {
        plans.push(JSON.parse(options.body));
        result = {status: 'failed', message: '测试响应'};
      } else {
        if (failUpload) return {ok: false, json: async () => ({detail: '无效文件'})};
        const kind = url.split('/inputs/')[1].split(/[/?]/)[0];
        result = store.keep(options?.body?.file?.data || data(kind, options?.body?.file?.name || kind + '-sample.csv'));
      }
      return {ok: true, json: async () => result};
    },
  });
  return {get, plans, previews, events, window, samples, details,
    async upload(kind, file) {
      if (kind === 'specs') await get('specs-file').onchange({target: {files: [file]}});
      else { const input = uploads.find(input => input.dataset.kind === kind); input.files = [file]; input.onchange(); }
      await settle();
    },
    failUploads() { failUpload = true; }, data,
  };
}

(async () => {
  const uploads = server(), session = storage();
  for (const task of ['slotting', 'picking-path']) {
    const api = '/whshelve/api/' + task;
    const first = page(api, uploads, session);
    // 上传可与初次恢复并行，恢复过程不能覆盖新数据。
    await first.upload('inventory', {name: task + '-stock.csv'});
    await first.upload('orders', {name: task + '-orders.xlsx'});
    await first.upload('specs', {name: task + '-sku.xlsx'});
    assert(first.get('specs-status').textContent.startsWith('已保存。'));
    await first.get('plan').onclick();
    const original = first.plans[0];
    assert(!Object.hasOwn(original, 'layer_weight'), '规划使用后端保存的距离偏好');
    first.failUploads();
    await first.upload('orders', {name: 'invalid.csv'});
    assert(first.get('orders-status').textContent.includes('保留上次有效数据'));

    // 离开到设置页并返回，模拟页面完全重建，读取修改后的算法。
    const returned = page(api, uploads, session, 'copt');
    assert.equal(returned.get('plan').disabled, true);
    await settle();
    assert.equal(returned.get('inventory-status').textContent, task + '-stock.csv · 1 条');
    assert.equal(returned.get('orders-status').textContent, task + '-orders.xlsx · 1 条 · 1 项提示');
    assert.equal(returned.get('specs-status').textContent, '当前规格：' + task + '-sku.xlsx · 1 条 · 2026-12-23 10:00:00 上传');
    assert(!Object.hasOwn(original, 'specs'), '规划统一使用仓库已保存的规格，不随请求提交旧副本');
    assert.equal(returned.get('algorithm').textContent, 'COPT（杉数）');
    assert.equal(returned.get('plan').disabled, false);
    assert(returned.details.every(button => !button.disabled));
    returned.details[1].onclick();
    assert.equal(returned.get('details').open, true);
    assert.equal(returned.get('tbody').children.length, 1);
    assert.equal(returned.previews.at(-1).inventory[0].details[0].sku_id, 'inventory');
    await returned.get('plan').onclick();
    assert.deepEqual(returned.plans[0], original, '返回后实际提交库存、订单和规格，而非仅恢复文件名');

    returned.get('algorithm').textContent = '旧算法'; returned.get('result').disabled = false;
    returned.events.pageshow({persisted: true});
    await settle();
    assert.equal(returned.get('algorithm').textContent, 'COPT（杉数）');
    assert.equal(returned.get('result').disabled, true);

    await returned.samples[1].onclick();
    const sampled = page(api, uploads, session);
    await settle();
    assert.equal(sampled.get('orders-status').textContent, 'orders-sample.csv · 1 条 · 1 项提示');
    const otherTab = page(api, uploads, storage());
    await settle();
    assert.equal(otherTab.get('plan').disabled, true, '不同标签页独立保存输入');
    assert.equal(otherTab.get('inventory-status').textContent, '');
  }
  const inbound = page('/whshelve/api/slotting', uploads, session);
  const outbound = page('/whshelve/api/picking-path', uploads, session);
  await settle();
  assert.equal(inbound.get('inventory-status').textContent, 'slotting-stock.csv · 1 条');
  assert.equal(outbound.get('inventory-status').textContent, 'picking-path-stock.csv · 1 条', '两个任务的缓存互不覆盖');
  assert.equal(session.values.size, 2, '每个任务一条记录');
  for (const value of session.values.values()) {
    assert(Object.values(JSON.parse(value)).every(id => /^[0-9a-f]{32}$/.test(id)), 'sessionStorage 只保存服务器暂存编号，不保存数据');
  }
  for (const task of ['slotting', 'picking-path']) {
    const api = '/whshelve/api/' + task, jobSession = storage();
    const job = page(api, uploads, jobSession, 'heuristic', 'ALL');
    let blocked = false;
    job.get('settings-link').onclick({preventDefault() { blocked = true; }});
    assert(blocked, '未能识别作业项目时不能默认进入其他项目设置');
    const orders = job.data('orders', '老窖.xlsx');
    orders.rows[0].project_name = '老窖城配项目';
    await job.upload('orders', {data: orders});
    const url = new URL(job.get('settings-link').href, 'http://localhost');
    assert.deepEqual(Object.fromEntries(url.searchParams), {org_code: '12', warehouse_code: 'WH01', project_code: '12'});
    assert.equal(job.get('erp').value, 'ALL', '识别作业项目后仍保留推荐页的全部项目选项');
    job.get('settings-link').onclick({preventDefault() { assert.fail('单个项目应直接进入设置'); }});
    const restored = page(api, uploads, jobSession, 'heuristic', 'ALL');
    await settle();
    assert.equal(restored.get('settings-link').href, job.get('settings-link').href, '恢复上传数据后设置入口仍指向作业项目');
    orders.rows.push({...orders.rows[0], project_name: '泸州荆楚项目'});
    await job.upload('orders', {data: orders});
    blocked = false;
    job.get('settings-link').onclick({preventDefault() { blocked = true; }});
    assert(blocked, '多个项目订单必须先选择具体项目');
    assert(job.get('message').textContent.includes('请先选择具体项目'));
    assert.equal(job.get('settings-link').href, '/whshelve/settings', '多项目订单不能残留上一次作业项目');
    job.get('erp').value = 'LZ'; job.window.warehouseConfigScope.project_code = 'LZ';
    job.events['warehouse-config-saved']();
    assert.equal(new URL(job.get('settings-link').href, 'http://localhost').searchParams.get('project_code'), 'LZ');
  }
  // 切换仓库后布局随之更换，原仓库的上传数据不能继续使用。
  const switchSession = storage(); switchSession.setItem('warehouse-inputs:/whshelve/api/slotting', session.getItem('warehouse-inputs:/whshelve/api/slotting'));
  const switched = page('/whshelve/api/slotting', uploads, switchSession);
  await settle();
  assert(switched.get('layout').src.includes('warehouse_code=WH01'));
  assert.equal(switched.get('plan').disabled, false);
  switched.get('warehouse').value = 'WH02'; switched.window.warehouseConfigScope.warehouse_code = 'WH02';
  switched.events['warehouse-config-saved'](); await settle();
  assert(switched.get('layout').src.includes('warehouse_code=WH02'));
  assert.equal(switched.get('inventory-status').textContent, '仓库已切换，请重新上传');
  assert.equal(switched.get('plan').disabled, true);
  assert(switched.details.every(button => button.disabled));
  assert.equal(switched.get('specs-status').textContent, '该仓库尚未上传 SKU 规格');
  session.controls.failWrite = true;
  const failed = page('/whshelve/api/slotting', uploads, session);
  await settle();
  await failed.upload('orders', {name: 'new.csv'});
  assert(failed.get('message').textContent.includes('暂存失败'));
  assert.equal(failed.get('plan').disabled, false, '记录编号失败仍可使用已上传的数据规划');
  session.controls.failWrite = false;
  const expiredSession = storage(), first = page('/whshelve/api/slotting', uploads, expiredSession);
  await settle();
  await first.upload('inventory', {name: 'stock.csv'});
  await first.upload('orders', {name: 'orders.csv'});
  uploads.uploads.delete(JSON.parse(expiredSession.getItem('warehouse-inputs:/whshelve/api/slotting')).orders);
  const expired = page('/whshelve/api/slotting', uploads, expiredSession);
  await settle();
  assert(expired.get('message').textContent.includes('部分暂存数据已过期'));
  assert.equal(expired.get('inventory-status').textContent, 'stock.csv · 1 条', '未过期的数据仍恢复');
  assert.equal(expired.get('orders-status').textContent, '');
  assert.equal(expired.get('plan').disabled, true);
  assert.deepEqual(Object.keys(JSON.parse(expiredSession.getItem('warehouse-inputs:/whshelve/api/slotting'))), ['inventory'], '过期编号被移除');
  console.log('Planning input restoration checks passed for both tasks, navigation modes, storage failures and expiry');
})().catch(error => { console.error(error); process.exitCode = 1; });
