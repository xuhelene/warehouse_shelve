(() => {
  const get = id => document.getElementById(`business-${id}`);
  let rules = [], catalog, busy = true, dirty = false, saving = false, generation = 0;
  const fields = [['rack', '行（货架排号）', 14, 16], ['column', '列', 1, 45], ['level', '层', 1, 5]];
  for (const [key, label, min, max] of fields) {
    const range = document.createElement('fieldset'); range.className = 'rule-range';
    const legend = document.createElement('legend'); legend.textContent = label; range.append(legend);
    for (const [edge, name, value] of [['start', '起', min], ['end', '止', max]]) {
      const wrap = document.createElement('div'); wrap.className = 'range-bound';
      const title = document.createElement('label'); title.htmlFor = `business-${key}-${edge}`;
      title.textContent = name === '起' ? '起始' : '结束';
      const input = document.createElement('input'); input.id = title.htmlFor;
      input.setAttribute('aria-label', `${label} · ${name}`);
      Object.assign(input, {type: 'number', min, max, step: 1, value, required: true});
      wrap.append(title, input); range.append(wrap);
    }
    get('range-fields').append(range);
  }
  function state(message) {
    get('status').textContent = message;
    get('save').disabled = busy || !dirty;
    get('add').disabled = busy;
    get('open').disabled = busy;
    get('prefer-existing-tail').disabled = busy || !catalog;
    get('dirty').textContent = dirty ? '有未保存修改' : '未修改';
    get('dirty').classList.toggle('is-dirty', dirty);
  }
  function choices() {
    return get('kind').value === 'sku' ? catalog.skus : catalog.owners.filter(r => r.warehouse_code === window.settingsContext.scope.warehouse_code);
  }
  function updateChoices() {
    if (!catalog) return;
    get('codes').replaceChildren(...choices().map(r => new Option(`${r.code} ${r.name}`, r.code)));
    get('code').value = '';
  }
  function render() {
    get('rows').replaceChildren();
    get('count').textContent = `${rules.length} 条`;
    get('empty').hidden = rules.length > 0;
    rules.forEach((rule, index) => {
      const tr = document.createElement('tr');
      const source = rule.kind === 'sku' ? catalog.skus : catalog.owners.filter(r => r.warehouse_code === rule.warehouse_code);
      const name = source.find(r => r.code === rule.code)?.name || '';
      for (const value of [rule.kind === 'sku' ? 'SKU' : '货主', `${rule.code} ${name}`,
        `C${rule.rack_start}—C${rule.rack_end}`, `${rule.column_start}—${rule.column_end}`, `${rule.level_start}—${rule.level_end}`]) {
        const td = document.createElement('td'); td.textContent = value; tr.append(td);
      }
      const td = document.createElement('td'), remove = document.createElement('button');
      remove.type = 'button'; remove.textContent = '删除'; remove.disabled = busy;
      remove.className = 'rule-delete'; remove.setAttribute('aria-label', `删除 ${rule.code} 的专属范围`);
      remove.onclick = () => { rules.splice(index, 1); dirty = true; render(); state('删除尚未保存'); };
      td.append(remove); tr.append(td); get('rows').append(tr);
    });
  }
  get('open').onclick = () => {
    if (busy) return;
    get('kind').value = 'sku'; updateChoices(); get('form-status').textContent = '';
    for (const [key, , min, max] of fields) {
      get(`${key}-start`).value = min; get(`${key}-end`).value = max;
    }
    get('dialog').showModal();
  };
  get('cancel').onclick = get('close').onclick = () => get('dialog').close();
  async function request(options) {
    const response = await fetch('/whshelve/api/business-settings' + window.settingsContext.query(), options);
    const data = await response.json();
    if (!response.ok) throw Error(typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail));
    return data;
  }
  get('kind').onchange = updateChoices;
  get('prefer-existing-tail').onchange = () => { dirty = true; state('尾托混放偏好尚未保存'); };
  get('form').onsubmit = event => {
    event.preventDefault();
    if (busy) return;
    get('form-status').textContent = '';
    if (!get('form').reportValidity()) return;
    const code = get('code').value.trim();
    if (!choices().some(r => r.code === code)) { get('form-status').textContent = '请选择离线数据中的对象编码'; return; }
    const rule = {warehouse_code: window.settingsContext.scope.warehouse_code, kind: get('kind').value, code};
    for (const [key] of fields) {
      rule[`${key}_start`] = Number(get(`${key}-start`).value);
      rule[`${key}_end`] = Number(get(`${key}-end`).value);
      if (rule[`${key}_start`] > rule[`${key}_end`]) { get('form-status').textContent = '范围起点不能大于终点'; return; }
    }
    if (rule.column_start >= 20 && rule.column_end <= 22 && rule.level_end <= 2) { get('form-status').textContent = '范围内仅有通道，请调整范围'; return; }
    rules.push(rule); dirty = true; render(); state('已添加范围，保存后参与下一次货位推荐');
    get('dialog').close();
  };
  get('save').onclick = async () => {
    busy = true; saving = true; window.settingsContext.lock(true); render(); state('正在保存…');
    try {
      const data = await request({method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({rules, prefer_existing_tail: get('prefer-existing-tail').checked})});
      get('prefer-existing-tail').checked = data.prefer_existing_tail === true;
      rules = data.rules; dirty = false; state('已保存，下次货位推荐生效');
    } catch (error) { state(`保存失败：${error.message}`); }
    finally { busy = false; saving = false; window.settingsContext.lock(false); render(); state(get('status').textContent); }
  };
  window.addEventListener('beforeunload', event => { if (dirty) { event.preventDefault(); event.returnValue = ''; } });
  async function load() {
    const requestId = ++generation;
    rules=[];catalog=undefined;dirty=false;
    get('prefer-existing-tail').checked = false;
    busy = true; state('正在读取当前组合配置…');
    get('rows').replaceChildren();
    try {
      const [data, response] = await Promise.all([request(), fetch('/whshelve/api/business-settings/catalog' + window.settingsContext.query())]);
      const nextCatalog = await response.json();
      if (requestId !== generation) return;
      if (!response.ok) throw Error(nextCatalog.detail);
      catalog = nextCatalog;
      get('prefer-existing-tail').checked = data.prefer_existing_tail === true;
      rules = data.rules; dirty = false;
      busy = false; updateChoices(); render(); state('配置已读取');
    } catch (error) { if(requestId === generation)state(`读取失败，可切换项目重试：${error.message}`); }
    finally { if(requestId === generation){busy=false;state(get('status').textContent);if(!catalog){get('add').disabled=true;get('open').disabled=true;}} }
  }
  const canSwitch = () => !saving && !dirty;
  canSwitch.message = () => saving ? '业务配置正在保存，请等待完成后再切换。' : '业务配置有未保存修改，请先保存业务配置后再切换。';
  window.settingsContext.guards.push(canSwitch);
  window.addEventListener('settings-scope-changed', load);
  window.settingsContext.ready.then(load);
})();
