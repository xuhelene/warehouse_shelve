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
  async function save() {
    if (typeof window !== 'undefined') {
      window.warehouseConfigScope = null;
      window.dispatchEvent(new CustomEvent('warehouse-config-loading'));
    }
    const selection = warehouses.find(row => String(row.orgCode) === $('org').value &&
      String(row.warehouseCode) === $('warehouse').value && String(row.erpId) === $('erp').value);
    if (!selection) throw new Error('当前没有受支持的仓库配置');
    status.textContent = '正在保存仓库配置…';
    const response = await fetch('/whshelve/api/warehouse/selection'+(offline?'?offline=true':''), {
      method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(selection)
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.detail || '仓库配置保存失败');
    offline = data.offline ?? offline;
    status.textContent = offline ? '离线：货位按所选项目显示，规划以订单项目为准。' : '在线：仓库配置已保存';
    if (typeof window !== 'undefined' && window.dispatchEvent) {
      window.warehouseConfigScope = {org_code: String(selection.orgCode),
        warehouse_code: String(selection.warehouseCode), project_code: String(selection.erpId),
        project_codes: Object.fromEntries(warehouses.filter(row => row.orgCode === selection.orgCode &&
          row.warehouseCode === selection.warehouseCode && row.erpId !== 'ALL').map(row => [row.erpName, String(row.erpId)]))};
      window.dispatchEvent(new CustomEvent('warehouse-config-saved', {detail: selection}));
    }
  }
  function failed(error) { status.textContent = error.message + '，请刷新页面重试。'; }
  $('org').addEventListener('change', () => { locations(); save().catch(failed); });
  $('warehouse').addEventListener('change', () => { projects(); save().catch(failed); });
  $('erp').addEventListener('change', () => save().catch(failed));
  (async () => {
    try {
      const response = await fetch('/whshelve/api/warehouse/config-options', {cache: 'no-store'});
      const data = await response.json();
      if (!response.ok) throw new Error(data.detail || '仓库信息获取失败');
      offline = !!data.offline;
      warehouses = data.warehouses.filter(row => data.supportedOrgCodes.includes(String(row.orgCode)));
      fill('org', warehouses, 'orgCode', 'orgName', data.selected?.orgCode ?? data.defaultOrgCode);
      locations(data.selected?.warehouseCode);
      projects(data.selected?.erpId);
      await save();
    } catch (error) { failed(error); }
  })();
})();
