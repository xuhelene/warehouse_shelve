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

async function selectors(offline = false, search = '', initialProject = 'P1', serverProject = 'P1', last = null) {
  const get = dom(), events = [], saves = [], urls = [];
  const row = (warehouseCode, erpId) => ({orgCode: '12', orgName: '组织', warehouseCode, warehouseName: warehouseCode, erpId, erpName: erpId});
  const rows = [row('WH01', 'P1'), row('WH01', 'P2'), row('WH02', 'P3')];
  const window = {location: {search}, localStorage: {getItem: () => last && JSON.stringify(last)}, history: {replaceState: (state, title, url) => urls.push(url)}, dispatchEvent(event) { events.push(event); }};
  vm.runInNewContext(fs.readFileSync('apps/static/settings-context.js', 'utf8'), {
    document: {getElementById: get}, window, URLSearchParams,
    CustomEvent: function(type, options) { Object.assign(this, {type, ...options}); },
    Option: function(text, value) { Object.assign(this, {text, value}); },
    fetch: async (url, request) => ({ok: true, json: async () => {
      if (request) { saves.push(request); throw Error('设置页不能保存全局仓库配置'); }
      return {warehouses: rows, supportedOrgCodes: ['12'], defaultOrgCode: '12', selected: rows.find(row => row.erpId === serverProject) || row('WH01', serverProject), offline};
    }})
  });
  if (initialProject === null) {
    await settle();
    assert.equal(window.settingsContext.scope, undefined);
    assert.equal(saves.length, 0, '传入范围无效时不能静默保存成列表的第一个项目');
    assert.equal(get('warehouse-config-status').textContent, '当前作业项目不在支持范围内，请手动选择项目。');
    assert.equal(get('erp').selectedIndex, -1, '无效作业项目不能预选列表中的项目');
    const picked = get('erp').children.at(-1).value;
    get('erp').value = picked; get('erp').listeners.change();
    assert.equal((await window.settingsContext.ready).project_code, picked, '手动选择项目后加载设置');
    assert.equal(new URLSearchParams(urls.at(-1)).get('project_code'), picked, '手动选择的项目写入网址');
    assert.equal(saves.length, 0);
    return;
  }
  await window.settingsContext.ready;
  if (last) { assert.equal(window.settingsContext.scope.project_code, initialProject, '沿用推荐页在本浏览器的选择'); return; }
  const context = window.settingsContext;
  assert.equal(context.scope.project_code, initialProject);
  assert.equal(context.projectName, initialProject);
  assert.equal(new URLSearchParams(urls[0]).get('project_code'), initialProject);
  assert.equal(get('warehouse-config-status').textContent.startsWith('离线：'), offline);
  assert(context.query().includes('warehouse_code=WH01'));
  get('erp').value = 'P2'; get('erp').listeners.change(); await settle();
  assert.equal(context.scope.project_code, 'P2');
  assert.equal(context.projectName, 'P2');
  assert.equal(events[0].type, 'settings-scope-changed');
  assert.equal(new URLSearchParams(urls.at(-1)).get('project_code'), 'P2', '切换项目后刷新仍保持');
  context.guards.push(() => false);
  get('warehouse').value = 'WH02'; get('warehouse').listeners.change(); await settle();
  assert.equal(context.scope.warehouse_code, 'WH01');
  assert.equal(get('warehouse').value, 'WH01');
  assert.equal(get('erp').value, 'P2');
  assert.equal(urls.length, 2, '被拦截的切换不改网址');
  context.guards.pop();
  get('warehouse').value = 'WH02'; get('warehouse').listeners.change(); await settle();
  assert.equal(context.scope.project_code, 'P3');
  context.lock(true); context.lock(true); context.lock(false);
  assert.equal(get('org').disabled, true);
  context.lock(false); assert.equal(get('org').disabled, false);
  assert.equal(saves.length, 0, '设置页切换项目不能改动推荐页使用的全局仓库配置');
}

async function algorithms(initialModule = 'slotting') {
  const get = dom(), listeners = {}, calls = [];
  get('time-limit').disabled = false;
  const tabs = ['slotting', 'picking_path', 'relocation'].map(module => ({id: module, dataset: {module}, setAttribute() {}}));
  const context = {scope: {org_code: '12', warehouse_code: 'WH01', project_code: 'P1'}, guards: [],
    ready: Promise.resolve(), lock() {}, query() { return '?' + new URLSearchParams(this.scope); }};
  const initial = {mip_gap: 0.003333333333, threads: 1, time_limit_s: 10, backend: 'heuristic', layer_weight: 1};
  const documents = {P1: {slotting: {...initial}, picking_path: {...initial}},
    P2: {slotting: {...initial, time_limit_s: 60}, picking_path: {...initial}}};
  vm.runInNewContext(fs.readFileSync('apps/static/settings.js', 'utf8'), {
    location: {search: '?module=' + initialModule}, URLSearchParams,
    document: {querySelector: selector => get(selector.split('#').at(-1)), querySelectorAll: () => tabs},
    window: {settingsContext: context, addEventListener(type, fn) { listeners[type] = fn; }},
    fetch: async (url, request) => {
      calls.push(url);
      const key = new URL(url, 'http://localhost').searchParams.get('project_code');
      if (request) {
        assert.equal(request.method, 'POST');
        documents[key][url.split('?')[0].split('/').at(-1)] = JSON.parse(request.body);
      }
      return {ok: true, json: async () => ({...documents[key], version: 1, persisted: true})};
    }
  });
  await settle();
  if (initialModule === 'relocation') {
    assert.equal(get('save').textContent, '保存移库配置');
    assert.equal(get('gap-field').hidden, true);
    assert.equal(get('heuristic-algorithm-field').hidden, true);
    assert(get('backend-help').textContent.includes('移库建议'));
    get('time-limit').value = 17; get('settings-form').oninput();
    await get('settings-form').onsubmit({preventDefault() {}});
    assert.equal(documents.P1.relocation.time_limit_s, 17);
    assert.equal(documents.P1.slotting.time_limit_s, 10);
    tabs[0].onclick();
    tabs[2].onclick();
    assert.equal(get('time-limit').value, 17);
    tabs[0].onclick();
  }
  assert.equal(get('time-limit').value, 10);
  assert.equal(get('layer-weight').value, 1);
  assert.equal(context.guards[0](),true,'字段顺序及间隙显示精度不能产生未保存修改');
  get('time-limit').value = 22; get('settings-form').oninput();
  get('layer-weight').value = '10'; get('settings-form').oninput();
  assert.equal(get('layer-weight-value').textContent, '10');
  assert.equal(context.guards[0](), false);
  await get('settings-form').onsubmit({preventDefault() {}});
  assert.equal(documents.P1.slotting.time_limit_s, 22);
  assert.equal(documents.P1.slotting.layer_weight, 10);
  assert.equal(context.guards[0](), true);
  context.scope.project_code = 'P2'; await listeners['settings-scope-changed']();
  assert.equal(get('time-limit').value, 60);
  assert.equal(get('layer-weight').value, 1);
  context.scope.project_code = 'P1'; await listeners['settings-scope-changed']();
  assert.equal(get('time-limit').value, 22);
  assert.equal(get('layer-weight').value, 10);
  assert(calls.some(url => url.includes('project_code=P2')));
  tabs[1].onclick();
  assert.equal(get('layer-weight').value, 1);
  get('layer-weight').value = '2.5'; get('settings-form').oninput();
  assert.equal(get('heuristic-algorithm').value, 'VNS');
  assert.equal(get('heuristic-algorithm-field').hidden, false);
  assert.equal(get('threads-field').hidden, true);
  assert.equal(get('threads').disabled, true);
  assert.equal(get('time-limit').disabled, false);
  get('heuristic-algorithm').value = 'ALNS'; get('settings-form').oninput();
  assert(get('heuristic-algorithm-help').textContent.includes('当前效果待验证'));
  await get('settings-form').onsubmit({preventDefault() {}});
  assert.equal(documents.P1.picking_path.heuristic_algorithm, 'ALNS');
  assert.equal(documents.P1.picking_path.layer_weight, 2.5);
  assert.equal(documents.P1.slotting.layer_weight, 10);
  get('backend').value = 'copt'; get('backend').onchange();
  assert.equal(get('heuristic-algorithm-field').hidden, true);
  assert.equal(get('threads-field').hidden, false);
  assert.equal(get('threads').disabled, false);
  tabs[0].onclick();
  assert.equal(get('layer-weight').value, 10);
  assert.equal(get('heuristic-algorithm-field').hidden, true);
}

async function turnover() {
  const get = dom(), listeners = {}, calls = [], buttons = [get('sample')];
  const context = {scope: {org_code: '12', warehouse_code: 'WH01', project_code: 'P1'}, guards: [],
    ready: Promise.resolve(), lock() {}, query() { return '?' + new URLSearchParams(this.scope); }};
  const result = sku => ({start_date: '2026-10-03', end_date: '2026-11-01', outbound_rows: 1,
    sku_count: 1, filename: 'orders.csv', rows: [{warehouse_code: 'WH01', owner_code: 'O', sku_id: sku, movement_boxes: '40', rank: 1, grade: '高'}]});
  const documents = {P1: result('A'), P2: null};
  const configs = {P1:{enabled:true,source:'recent'},P2:{enabled:false,source:'recent'}};
  const root = {querySelector: selector => get(selector.slice(1)), querySelectorAll: () => buttons};
  let created = 0;
  vm.runInNewContext(fs.readFileSync('apps/static/sku-turnover.js', 'utf8'), {
    document: {getElementById: () => root, createElement: () => get('created-' + created++)},
    window: {settingsContext: context, addEventListener(type, fn) { listeners[type] = fn; }},
    FormData: class { append(key,value) {this[key]=value;} },
    fetch: async (url, options) => {
      calls.push(url);
      const key = new URL(url, 'http://localhost').searchParams.get('project_code');
      if(new URL(url,'http://localhost').pathname.endsWith('/settings')){
        if(options){assert.equal(options.method,'POST');configs[key]=JSON.parse(options.body);}
        return {ok:true,json:async()=>configs[key]};
      }
      if (options) documents[key] = result('B');
      return {ok: true, json: async () => documents[key]};
    }
  });
  await settle();
  assert.equal(get('rows').children[0].children[2].textContent, 'A');
  context.scope.project_code = 'P2'; await listeners['settings-scope-changed']();
  assert.equal(get('rows').children.length, 0);
  assert.equal(get('turnover-enabled').checked,false);
  assert.equal(get('calculation-options').hidden,true);
  get('turnover-enabled').checked=true;await get('turnover-enabled').onchange();
  assert.equal(get('calculation-options').hidden,false);
  await get('sample').onclick();
  assert.equal(get('rows').children[0].children[2].textContent, 'B');
  context.scope.project_code = 'P1'; await listeners['settings-scope-changed']();
  assert.equal(get('rows').children[0].children[2].textContent, 'A');
  assert(calls.some(url => url.includes('/recent?') && url.includes('project_code=P2')));
  get('turnover-source').value='history';await get('turnover-source').onchange();
  assert.equal(configs.P1.source,'history');
  assert.equal(get('update-form').hidden,false);
  assert.equal(get('recent-fields').hidden,true);
  get('file').files=[{name:'history.csv'}];
  await get('update-form').onsubmit({preventDefault(){}});
  assert(calls.some(url=>url.includes('/update?')&&url.includes('project_code=P1')));
  assert.equal(get('rows').children[0].children[2].textContent,'B');
  get('turnover-enabled').checked=false;await get('turnover-enabled').onchange();
  assert.equal(get('rows').children.length,0);
  await listeners['settings-scope-changed']();
  assert.equal(get('turnover-enabled').checked,false);
}

async function algorithmLoadingAllowsProjectSwitch(){
  const get=dom(),listeners={},pending=[];
  const tabs=['slotting','picking_path'].map(module=>({id:module,dataset:{module},setAttribute(){}}));
  const context={scope:{project_code:'P1'},guards:[],ready:Promise.resolve(),lock(){},query(){return '?project_code='+this.scope.project_code;}};
  vm.runInNewContext(fs.readFileSync('apps/static/settings.js','utf8'),{
    document:{querySelector:selector=>get(selector.split('#').at(-1)),querySelectorAll:()=>tabs},
    window:{settingsContext:context,addEventListener(name,fn){listeners[name]=fn;}},
    fetch:()=>new Promise(resolve=>pending.push(resolve))
  });
  await settle();
  assert.equal(context.guards[0](),true,'读取期间无修改可以切换');
  context.scope.project_code='P2';const loading=listeners['settings-scope-changed']();
  const config=time=>({slotting:{backend:'copt',time_limit_s:time,threads:1,mip_gap:0.005,layer_weight:1},
    picking_path:{backend:'heuristic',time_limit_s:10,threads:1,mip_gap:0.005,layer_weight:1,heuristic_algorithm:'VNS'}});
  pending[1]({ok:true,json:async()=>config(22)});await loading;
  assert.equal(get('time-limit').value,22);
  pending[0]({ok:true,json:async()=>config(11)});await settle();
  assert.equal(get('time-limit').value,22,'旧项目响应不得覆盖新项目配置');
  assert.equal(context.guards[0](),true);
  context.scope.project_code='P3';const failed=listeners['settings-scope-changed']();
  pending[2]({ok:false,json:async()=>({detail:'读取失败'})});await failed;
  assert.equal(context.guards[0](),true,'读取失败后可切换其他项目重试');
}

(async () => {
  await selectors(); await selectors(true); await algorithms(); await algorithms('relocation'); await turnover();await algorithmLoadingAllowsProjectSwitch();
  await selectors(true, '?org_code=12&warehouse_code=WH01&project_code=P2', 'P2', 'ALL');
  await selectors(false, '?org_code=12&warehouse_code=WH01', 'P1', 'P2'); // 未带项目时用该仓库第一个项目
  await selectors(false, '?org_code=12&warehouse_code=WH01&project_code=P1', 'P1', 'P2');
  await selectors(false, '', 'P3', 'P1', {org_code: '12', warehouse_code: 'WH02', project_code: 'ALL'});
  await selectors(false, '', 'P2', 'P1', {org_code: '12', warehouse_code: 'WH01', project_code: 'P2'});
  for (const search of ['?project_code=P1', '?org_code=12&warehouse_code=WH01&project_code=ALL',
    '?org_code=12&warehouse_code=WH02&project_code=P1', '?org_code=99&warehouse_code=WH01&project_code=P1']) {
    await selectors(false, search, null);
  }
  console.log('Settings scope selectors, algorithm and turnover switching checks passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
