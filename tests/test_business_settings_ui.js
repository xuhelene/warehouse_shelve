const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

async function check(failure=false) {
  const elements = new Map();
  function element() {
    return {value: '', children: [], disabled: false, textContent: '', open: false,
      classList: {toggle() {}}, reportValidity() { return true; },
      showModal() { this.open = true; }, close() { this.open = false; },
      append(...items) { this.children.push(...items); },
      replaceChildren(...items) { this.children = items; },
      setAttribute(key, value) { this[key] = value; }};
  }
  const get = id => { if (!elements.has(id)) elements.set(id, element()); return elements.get(id); };
  get('business-kind').value = 'sku';
  const saved = [], listeners = {};
  const context={scope:{org_code:'12',warehouse_code:'WH',project_code:'12'},ready:Promise.resolve(),guards:[],query:()=>'?org_code=12&warehouse_code=WH&project_code=12',lock(){}};
  vm.runInNewContext(fs.readFileSync('apps/static/business-settings.js', 'utf8'), {
    document: {getElementById: get, createElement: element},
    Option: function(text, value) { Object.assign(this, {text, value}); },
    window: {settingsContext:context,addEventListener(name, fn) { listeners[name] = fn; }},
    fetch: async (url, options) => ({ok: !(failure&&url.includes('/catalog?')), json: async () => {
      if(failure&&url.includes('/catalog?'))return {detail:'目录读取失败'};
      if (options) { assert.equal(options.method, 'POST'); const data = JSON.parse(options.body); saved.push(data); return data; }
      return url.includes('/catalog?') ? {skus: [{code: 'A', name: '<SKU>'}],
        owners: [{code: 'O', name: 'Owner', warehouse_code: 'WH'}], warehouses: ['WH']} : {rules: []};
    }})
  });
  assert.equal(context.guards[0](),true,'初次读取期间无修改，应允许切换项目');
  await new Promise(setImmediate);
  if(failure){
    assert.equal(context.guards[0](),true,'读取失败不能永久阻止切换');
    assert(get('business-status').textContent.includes('目录读取失败'));
    assert.equal(get('business-open').disabled,true);
    failure=false;await listeners['settings-scope-changed']();
  }
  assert.equal(get('business-add').disabled, false);
  assert.equal(context.scope.warehouse_code, 'WH');
  assert.equal(get('business-dialog').open, false);
  assert.equal(get('business-empty').hidden, false);
  assert.equal(get('business-prefer-existing-tail').checked, false);
  get('business-prefer-existing-tail').checked = true;
  get('business-prefer-existing-tail').onchange();
  assert.equal(context.guards[0](), false);
  get('business-open').onclick();
  assert.equal(get('business-dialog').open, true);
  get('business-cancel').onclick();
  assert.equal(get('business-dialog').open, false);
  assert.equal(get('business-rows').children.length, 0);
  get('business-open').onclick();
  // 动态创建的字段在此 DOM 替身中手工登记值。
  for (const [key, min, max] of [['rack', 14, 16], ['column', 1, 45], ['level', 1, 5]]) {
    get(`business-${key}-start`).value = min;
    get(`business-${key}-end`).value = max;
  }
  get('business-code').value = 'A';
  get('business-level-start').value = 5; get('business-level-end').value = 1;
  get('business-form').onsubmit({preventDefault() {}});
  assert.equal(get('business-dialog').open, true);
  assert.equal(get('business-form-status').textContent, '范围起点不能大于终点');
  assert.equal(get('business-rows').children.length, 0);
  get('business-level-start').value = 1; get('business-level-end').value = 5;
  get('business-form').onsubmit({preventDefault() {}});
  assert.equal(get('business-dialog').open, false);
  assert.equal(get('business-count').textContent, '1 条');
  assert.equal(get('business-empty').hidden, true);
  assert.equal(get('business-rows').children.length, 1);
  assert.equal(get('business-save').disabled, false);
  assert.equal(context.guards[0](),false,'确有未保存规则时仍须拦截');
  assert.equal(get('business-rows').children[0].children[1].textContent, 'A <SKU>');
  await get('business-save').onclick();
  assert.equal(saved[0].rules[0].code, 'A');
  assert.equal(saved[0].prefer_existing_tail, true);
  assert.equal(get('business-save').disabled, true);
  assert.equal(context.guards[0](),true);
  get('business-rows').children[0].children[5].children[0].onclick();
  await get('business-save').onclick();
  assert.equal(saved[1].rules.length, 0);
  get('business-kind').value = 'owner'; get('business-kind').onchange();
  assert.equal(get('business-codes').children[0].value, 'O');
  context.scope.warehouse_code = 'OTHER';
  await listeners['settings-scope-changed']();
  assert.equal(get('business-codes').children.length, 0);
  assert.equal(get('business-prefer-existing-tail').checked, false);
  const html = fs.readFileSync('apps/static/settings.html', 'utf8');
  assert(html.includes('data-section="business" aria-pressed="true"'));
  assert(html.includes('id="algorithm-settings" hidden'));
  assert(!html.includes('id="business-warehouse"'));
  assert(!html.includes('武汉联众城配项目'));
  assert(html.includes('<dialog id="business-dialog"'));
  assert.equal((html.split('id="business-settings"')[1].split('id="algorithm-settings"')[0].match(/<section /g) || []).length, 1);
  for(const id of ['org','warehouse','erp'])assert(html.includes(`id="${id}"`));
  const buttons = ['business', 'algorithm', 'turnover'].map(section => ({...element(), dataset: {section}}));
  vm.runInNewContext(fs.readFileSync('apps/static/settings-sections.js', 'utf8'), {
    document: {querySelectorAll: () => buttons, getElementById: get}
  });
  for (const button of buttons) {
    button.onclick();
    for (const section of ['business', 'algorithm', 'turnover'])
      assert.equal(get(`${section}-settings`).hidden, section !== button.dataset.section);
  }
  console.log('Business settings UI checks passed');
}
(async()=>{await check();await check(true);})().catch(error => { console.error(error); process.exitCode = 1; });
