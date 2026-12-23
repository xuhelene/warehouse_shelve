(() => {
  const get = id => document.getElementById('borrowing-' + id);
  const context = window.settingsContext;
  const fields = [['rack', '货架排号', 14, 16], ['column', '列', 1, 45], ['level', '层', 1, 5]];
  let ranges = [], locations = [], busy = true, dirty = false;
  for (const [key, label, min, max] of fields) {
    const fieldset = document.createElement('fieldset'); fieldset.className = 'rule-range';
    const legend = document.createElement('legend'); legend.textContent = label; fieldset.append(legend);
    for (const [edge, title, value] of [['start', '起始', min], ['end', '结束', max]]) {
      const label = document.createElement('label'); label.textContent = title; label.className = 'range-bound';
      const input = document.createElement('input');
      Object.assign(input, {id: 'borrowing-' + key + '-' + edge, type: 'number', min, max, step: 1, value, required: true});
      label.append(input); fieldset.append(label);
    }
    get('fields').append(fieldset);
  }
  const contains = (range, info) => fields.every(([key]) => {
    const value = key === 'rack' ? Number(info.rack.slice(1)) : info[key];
    return range[key + '_start'] <= value && value <= range[key + '_end'];
  });
  function state(message, error = false) {
    get('status').textContent = message;
    get('status').className = error ? 'rule-form-status' : '';
    get('save').disabled = busy || !dirty;
    get('enabled').disabled = busy;
    get('add').disabled = busy;
    get('ranges-panel').hidden = get('enabled').value !== 'true';
  }
  function render() {
    get('rows').replaceChildren();
    ranges.forEach((range, index) => {
      const tr = document.createElement('tr');
      for (const value of [
        `C${range.rack_start}—C${range.rack_end}`, `${range.column_start}—${range.column_end}`,
        `${range.level_start}—${range.level_end}`, locations.filter(info => contains(range, info)).length
      ]) {
        const td = document.createElement('td'); td.textContent = value; tr.append(td);
      }
      const td = document.createElement('td'), remove = document.createElement('button');
      remove.type = 'button'; remove.textContent = '删除'; remove.disabled = busy; remove.className = 'rule-delete';
      remove.onclick = () => { ranges.splice(index, 1); dirty = true; render(); state('范围修改尚未保存'); };
      td.append(remove); tr.append(td); get('rows').append(tr);
    });
    const count = locations.filter(info => ranges.some(range => contains(range, info))).length;
    get('count').textContent = `已选 ${ranges.length} 段范围，共 ${count} 个其他项目货位（已去重，实际可用量取决于库存占用及存放规则）。`;
  }
  async function request(options) {
    const response = await fetch('/whshelve/api/warehouse/locations/borrowing' + context.query(), options);
    const data = await response.json();
    if (!response.ok) throw Error(typeof data.detail === 'string' ? data.detail : JSON.stringify(data.detail));
    return data;
  }
  get('enabled').onchange = () => { dirty = true; state('开关修改尚未保存'); };
  get('form').onsubmit = event => {
    event.preventDefault();
    if (busy || !get('form').reportValidity()) return;
    const range = {};
    for (const [key] of fields) {
      range[key + '_start'] = Number(get(key + '-start').value);
      range[key + '_end'] = Number(get(key + '-end').value);
      if (range[key + '_start'] > range[key + '_end']) { state('范围起点不能大于终点', true); return; }
    }
    if (!locations.some(info => contains(range, info))) { state('范围内没有当前仓库其他项目的正常货位，请调整范围', true); return; }
    ranges.push(range); dirty = true; render(); state('范围已添加，保存后生效');
  };
  get('save').onclick = async () => {
    if (busy) return;
    const enabled = get('enabled').value === 'true';
    if (enabled && !ranges.length) { state('请选择并添加至少一段允许借用的货位范围', true); return; }
    busy = true; context.lock(true); render(); state('正在保存…');
    try {
      const data = await request({method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify({enabled, ranges})});
      ranges = data.ranges; get('enabled').value = String(data.enabled); dirty = false;
      state('已保存，下次入库推荐生效');
    } catch (error) { state('保存失败：' + error.message, true); }
    finally { busy = false; context.lock(false); render(); state(get('status').textContent, get('status').className === 'rule-form-status'); }
  };
  async function load() {
    busy = true; render(); state('正在读取当前项目借用配置…');
    try {
      const data = await request();
      ranges = data.ranges; locations = data.locations;
      get('enabled').value = String(data.enabled);
      get('project').textContent = `借用方项目：${data.project_name}。本配置仅对当前所选组织、仓库、项目生效。`;
      busy = false; dirty = false; render(); state('借用配置已读取');
    } catch (error) { state('读取失败，请刷新重试：' + error.message, true); }
  }
  context.guards.push(() => !busy && !dirty);
  window.addEventListener('beforeunload', event => { if (dirty) { event.preventDefault(); event.returnValue = ''; } });
  window.addEventListener('settings-scope-changed', load);
  // 货架表重导入后刷新货位归属和范围计数，保留未保存的编辑。
  window.addEventListener('locations-catalog-changed', async () => {
    if (busy) return;
    busy = true; context.lock(true); render(); state('正在刷新货位范围…');
    try { locations = (await request()).locations; state('货位表已更新，请核对借用范围后保存'); }
    catch (error) { state('读取失败，请刷新重试：' + error.message, true); }
    finally { busy = false; context.lock(false); render(); state(get('status').textContent, get('status').className === 'rule-form-status'); }
  });
  context.ready.then(load);
})();
