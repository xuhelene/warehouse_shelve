const assert = require('assert');
const fs = require('fs');
const vm = require('vm');

(async () => {
  const elements = new Map();
  const get = id => {
    if (!elements.has(id)) elements.set(id, {value: '', disabled: false, textContent: '',
      setAttribute() {}, reportValidity() { return true; }});
    return elements.get(id);
  };
  const tabs = ['slotting', 'picking_path'].map(module => ({id: module, dataset: {module}, setAttribute() {}}));
  const initial = {backend: 'heuristic', time_limit_s: 60, threads: 8, mip_gap: 0.005, layer_weight: 1};
  const data = {slotting: {...initial}, picking_path: {...initial, heuristic_algorithm: 'VNS'}};
  // settings.js 依赖设置页的组织/仓库/项目上下文（settings-context.js）。
  const window = {addEventListener() {},
    settingsContext: {guards: [], lock() {}, query: () => '', ready: Promise.resolve()}};
  vm.runInNewContext(fs.readFileSync('apps/static/settings.js', 'utf8'), {
    window,
    document: {querySelector: selector => get(selector.split('#').at(-1)), querySelectorAll: () => tabs},
    fetch: async (url, request) => {
      if (request) data[url.split('/').at(-1)] = JSON.parse(request.body);
      return {ok: true, json: async () => ({...data, version: 1, persisted: true})};
    }
  });
  await new Promise(setImmediate);
  tabs[1].onclick();
  assert.equal(get('heuristic-algorithm').value, 'VNS');
  assert.equal(get('heuristic-algorithm-field').hidden, false);
  assert.equal(get('threads-field').hidden, true);
  assert.equal(get('threads').disabled, true);
  assert.equal(get('time-limit').disabled, false);
  get('heuristic-algorithm').value = 'ALNS'; get('settings-form').oninput();
  assert(get('heuristic-algorithm-help').textContent.startsWith('ALNS'));
  await get('settings-form').onsubmit({preventDefault() {}});
  assert.equal(data.picking_path.heuristic_algorithm, 'ALNS');
  get('backend').value = 'copt'; get('backend').onchange();
  assert.equal(get('heuristic-algorithm-field').hidden, true);
  assert.equal(get('threads-field').hidden, false);
  assert.equal(get('threads').disabled, false);
  // 线程数仅COPT可配置；OR-Tools出入库均隐藏。
  get('backend').value = 'ortools'; get('backend').onchange();
  assert.equal(get('threads-field').hidden, true);
  assert.equal(get('threads').disabled, true);
  tabs[0].onclick();
  assert.equal(get('heuristic-algorithm-field').hidden, true);
  get('backend').value = 'ortools'; get('backend').onchange();
  assert.equal(get('threads-field').hidden, true);
  get('backend').value = 'copt'; get('backend').onchange();
  assert.equal(get('threads-field').hidden, false);
  tabs[1].onclick(); get('defaults').onclick();
  assert.equal(get('heuristic-algorithm').value, 'VNS');
  console.log('Picking algorithm selection UI checks passed');
})().catch(error => { console.error(error); process.exitCode = 1; });
