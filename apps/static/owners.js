(() => {
  const prefix = document.currentScript?.dataset.prefix || '';
  const $ = id => document.getElementById(prefix + id);
  let rows = [];
  function render() {
    const search = $('search').value.trim().toLowerCase();
    const visible = rows.filter(r => (!$('project').value || r.project_name === $('project').value)
      && [r.code, r.name, ...r.aliases, r.sku_id, r.sku_name].some(v => v.toLowerCase().includes(search)));
    $('rows').replaceChildren(...visible.map(row => {
      const tr = document.createElement('tr');
      for (const key of ['warehouse_code', 'project_name', 'project_code', 'code', 'name', 'aliases', 'sku_id', 'sku_name']) {
        const td = document.createElement('td');
        td.textContent = Array.isArray(row[key]) ? row[key].join('、') || '—' : row[key] || '—';
        tr.append(td);
      }
      return tr;
    }));
    const owners = new Set(visible.map(r => JSON.stringify([r.warehouse_code, r.project_name, r.code])));
    $('status').textContent = `当前显示 ${owners.size} 个货主、${visible.length} 条货主货品关系（共 ${rows.length} 条）`;
  }
  async function request(options) {
    const response = await fetch('/whshelve/api/warehouse/owners', options), data = await response.json();
    if (!response.ok) throw Error(data.detail || '货主数据读取失败');
    rows = data.rows;
    $('project').replaceChildren(new Option('全部', ''), ...[...new Set(rows.map(r => r.project_name))].map(p => new Option(p, p)));
    render();
  }
  $('project').onchange = render;
  $('search').oninput = render;
  $('file').onchange = async () => {
    const file = $('file').files[0]; if (!file) return;
    $('file').disabled = true;
    try {
      const body = new FormData(); body.append('file', file);
      await request({method: 'POST', body});
      $('status').textContent += ' · 已保存，下次规划生效';
    } catch (error) { $('status').textContent = error.message; }
    finally { $('file').disabled = false; $('file').value = ''; }
  };
  request().catch(error => { $('status').textContent = error.message; });
})();
