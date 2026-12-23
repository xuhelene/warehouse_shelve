(() => {
  'use strict';
  const $ = id => document.getElementById(id);
  const status = $('warehouse-config-status');
  let warehouses = [], offline = false;
  if (typeof window !== 'undefined') window.warehouseConfigScope = null;
  function fill(id, rows, key, name, preferred) {
    const options = new Map(rows.map(row => [String(row[key]), row[name]]));
    $(id).replaceChildren(...Array.from(options, ([value, label]) => new Option(label, value)));
    if (options.has(String(preferred))) $(id).value = String(preferred);
    $(id).disabled = !options.size;
  }
  function projects(preferred) {
    fill('erp', warehouses.filter(row => String(row.orgCode) === $('org').value &&
      String(row.warehouseCode) === $('warehouse').value), 'erpId', 'erpName', preferred);
  }
  function locations(preferred) {
    fill('warehouse', warehouses.filter(row => String(row.orgCode) === $('org').value),
      'warehouseCode', 'warehouseName', preferred);
    projects();
  }
  // 选择只保存在本浏览器，并随每个请求提交，不影响其他用户。
  function save() {
    window.warehouseConfigScope = null;
    window.dispatchEvent(new CustomEvent('warehouse-config-loading'));
    const selection = warehouses.find(row => String(row.orgCode) === $('org').value &&
      String(row.warehouseCode) === $('warehouse').value && String(row.erpId) === $('erp').value);
    if (!selection) throw new Error('当前没有受支持的仓库配置');
    const scope = {org_code: String(selection.orgCode),
      warehouse_code: String(selection.warehouseCode), project_code: String(selection.erpId)};
    try { window.localStorage.setItem('whshelve-scope', JSON.stringify(scope)); } catch {}
    status.textContent = offline ? '离线：货位按所选项目显示，规划以订单项目为准。' : '';
    window.warehouseConfigScope = {...scope,
      project_codes: Object.fromEntries(warehouses.filter(row => row.orgCode === selection.orgCode &&
        row.warehouseCode === selection.warehouseCode && row.erpId !== 'ALL').map(row => [row.erpName, String(row.erpId)]))};
    window.dispatchEvent(new CustomEvent('warehouse-config-saved', {detail: selection}));
  }
  // 网址指定的仓库优先（便于嵌入客户系统），其次为本浏览器上次的选择。
  function preferred(data) {
    const keys = ['org_code', 'warehouse_code', 'project_code'], query = new URLSearchParams(window.location?.search || '');
    const find = values => warehouses.find(row => String(row.orgCode) === values.org_code &&
      String(row.warehouseCode) === values.warehouse_code && (!values.project_code || String(row.erpId) === values.project_code));
    if (keys.some(key => query.has(key))) {
      const row = find(Object.fromEntries(keys.map(key => [key, query.get(key)])));
      if (!row) throw new Error('网址指定的仓库或项目不存在');
      return row;
    }
    try { return find(JSON.parse(window.localStorage.getItem('whshelve-scope'))) || data.selected; } catch { return data.selected; }
  }
  function failed(error) { status.textContent = error.message + '，请刷新页面重试。'; }
  function update() { try { save(); } catch (error) { failed(error); } }
  $('org').addEventListener('change', () => { locations(); update(); });
  $('warehouse').addEventListener('change', () => { projects(); update(); });
  $('erp').addEventListener('change', update);
  (async () => {
    try {
      const response = await fetch('/whshelve/api/warehouse/config-options', {cache: 'no-store'});
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || '仓库信息获取失败');
      offline = !!data.offline;
      warehouses = data.warehouses.filter(row => data.supportedOrgCodes.includes(String(row.orgCode)));
      const selected = preferred(data);
      fill('org', warehouses, 'orgCode', 'orgName', selected?.orgCode ?? data.defaultOrgCode);
      locations(selected?.warehouseCode);
      projects(selected?.erpId);
      save();
    } catch (error) { failed(error); }
  })();
})();
