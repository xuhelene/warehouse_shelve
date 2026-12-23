(() => {
  const prefix = document.currentScript?.dataset.prefix || '';
  const $ = id => document.getElementById(prefix + id);
  const context = globalThis.window?.settingsContext;
  let rows = [], latest = 0;
  function render() {
    const project = context ? context.projectName : $('project').value;
    const visible = rows.filter(row => (!context || row.warehouse_code === context.scope?.warehouse_code)
      && (!project || !row.project_name || row.project_name === project));
    $('rows').replaceChildren(...visible.map(row => {
      const tr = document.createElement('tr');
      for (const key of ['warehouse_code', 'location_code', 'project_name', 'project_code', 'location_type', 'outbound_rule']) {
        const td = document.createElement('td');
        td.textContent = key==='project_name'?(row[key]||'公共（库存按项目隔离）'):key==='location_type'?({normal:'正常货位',temporary:'临时货位',blocked:'不动货位'}[row[key]]||row[key]):key==='outbound_rule'?(row.location_type==='blocked'?'禁止出库':row.location_type==='temporary'?'正常货位不足时补足':'尾板优先，再FIFO'):row[key]||'—';
        tr.append(td);
      }
      return tr;
    }));
    $('status').textContent = `共 ${rows.length} 个货位，当前显示 ${visible.length} 个`;
  }
  function loaded(data) {
    rows = [...data.rows,...(data.special_locations||[])];
    if (!context) $('project').replaceChildren(new Option('全部', ''), ...[...new Set(rows.map(r => r.project_name).filter(Boolean))].map(p => new Option(p, p)));
    render();
  }
  async function request(options) {
    const current = ++latest;
    const response = await fetch('/whshelve/api/warehouse/locations' + (context ? context.query() : ''), options), data = await response.json();
    if (current !== latest) return;
    if (!response.ok) throw Error(data.detail || '货位数据读取失败');
    loaded(data);
  }
  let loadedWarehouse = '';
  const show = () => {
    if (context) loadedWarehouse = JSON.stringify([context.scope?.org_code, context.scope?.warehouse_code]);
    return request().catch(error => { $('status').textContent = error.message; });
  };
  if (context) window.addEventListener('settings-scope-changed', () => {
    const changed = loadedWarehouse !== JSON.stringify([context.scope?.org_code, context.scope?.warehouse_code]);
    if (changed) rows = [];
    render();
    if (changed) show();
  });
  else $('project').onchange = render;
  $('file').onchange = async () => {
    const file = $('file').files[0]; if (!file) return;
    $('file').disabled = true;
    try {
      const body = new FormData(); body.append('file', file);
      await request({method: 'POST', body});
      window.dispatchEvent(new Event('locations-catalog-changed'));
      $('status').textContent += ' · 已保存，请刷新推荐页面以加载新货位信息';
    } catch (error) { $('status').textContent = error.message; }
    finally { $('file').disabled = false; $('file').value = ''; }
  };
  context ? context.ready.then(show) : show();
})();
