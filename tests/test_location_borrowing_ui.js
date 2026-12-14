const assert = require('assert'), fs = require('fs'), vm = require('vm');
(async () => {
  const elements = new Map(), events = new Map();
  const element = () => ({value: '', disabled: false, hidden: false, children: [], textContent: '',
    append(...items) { this.children.push(...items); }, replaceChildren(...items) { this.children = items; },
    reportValidity: () => true,
    set id(value) { this._id = value; elements.set(value, this); }, get id() { return this._id; }});
  const get = id => { if (!elements.has(id)) elements.set(id, element()); return elements.get(id); };
  const control = id => get('borrowing-' + id);
  let project = 'old', locks = 0, rejectSave = false, writes = 0;
  const configs = {}, locations = [{rack: 'C16', column: 1, level: 5}, {rack: 'C16', column: 2, level: 5}];
  const context = {ready: Promise.resolve(), guards: [], query: () => '?' + project, lock: value => { locks += value ? 1 : -1; }};
  const window = {settingsContext: context, addEventListener: (name, callback) => events.set(name, callback)};
  vm.runInNewContext(fs.readFileSync('apps/static/location-borrowing.js', 'utf8'), {
    document: {getElementById: get, createElement: element}, window,
    fetch: async (url, options) => {
      assert(url.endsWith('?' + project));
      if (options?.method) {
        assert.equal(options.method, 'POST');
        writes++;
        if (rejectSave) return {ok: false, json: async () => ({detail: '保存被拒绝'})};
        configs[project] = JSON.parse(options.body);
      }
      return {ok: true, json: async () => ({...(configs[project] || {enabled: false, ranges: []}),
        project_name: project, locations})};
    }
  });
  await new Promise(resolve => setImmediate(resolve));
  assert.equal(control('enabled').value, 'false');
  assert(control('ranges-panel').hidden && context.guards[0]());
  control('enabled').value = 'true'; control('enabled').onchange();
  assert(!control('ranges-panel').hidden && !context.guards[0]());
  await control('save').onclick();
  assert.equal(writes, 0);
  assert(control('status').textContent.includes('至少一段'));
  const submit = () => control('form').onsubmit({preventDefault() {}});
  for (const edge of ['start', 'end']) control('rack-' + edge).value = 15;
  submit();
  assert(control('status').textContent.includes('没有当前仓库其他项目'));
  assert.equal(control('rows').children.length, 0);
  for (const edge of ['start', 'end']) control('rack-' + edge).value = 16;
  submit(); submit();
  assert.equal(control('rows').children.length, 2);
  assert(control('count').textContent.includes('共 2 个'));
  rejectSave = true; await control('save').onclick();
  assert(control('status').textContent.includes('保存被拒绝') && !context.guards[0]());
  assert.equal(locks, 0);
  rejectSave = false; await control('save').onclick();
  assert(context.guards[0]() && control('save').disabled);
  assert.equal(configs.old.ranges.length, 2);
  project = 'new'; await events.get('settings-scope-changed')();
  assert.equal(control('rows').children.length, 0);
  assert.equal(control('enabled').value, 'false');
  project = 'old'; await events.get('settings-scope-changed')();
  assert.equal(control('enabled').value, 'true');
  control('rows').children[0].children[4].children[0].onclick();
  assert.equal(control('rows').children.length, 1);
  control('enabled').value = 'false'; control('enabled').onchange(); await control('save').onclick();
  assert(!configs.old.enabled && configs.old.ranges.length === 1);
  assert(control('ranges-panel').hidden && context.guards[0]());
  assert.equal(locks, 0);
  const html = fs.readFileSync('apps/static/settings.html', 'utf8');
  assert(html.includes('id="borrowing-enabled"') && html.includes('location-borrowing.js'));
  console.log('Borrowing UI: range validation, deduplication, save failure, project switch, close and retained ranges passed.');
})().catch(error => { console.error(error); process.exitCode = 1; });
