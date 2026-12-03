(() => {
  const get = id => document.getElementById(id);
  let rows = [], selection, resolveReady, busy = false, locks = 0, offline = false;
  const guards = [];
  const context = window.settingsContext = {
    ready: new Promise(resolve => { resolveReady = resolve; }),
    guards,
    get projectName() { return selection?.erpName; },
    get scope() { return selection && {org_code: String(selection.orgCode), warehouse_code: String(selection.warehouseCode), project_code: String(selection.erpId)}; },
    query(scope = context.scope) { return '?' + new URLSearchParams(scope); },
    lock(value) { locks += value ? 1 : -1; busy = locks > 0; for (const id of ['org', 'warehouse', 'erp']) get(id).disabled = busy; }
  };
  function fill(id, options, key, label, preferred) {
    const values = new Map(options.map(row => [String(row[key]), row[label]]));
    get(id).replaceChildren(...Array.from(values, ([value, text]) => new Option(text, value)));
    if (values.has(String(preferred))) get(id).value = String(preferred);
  }
  function projects(preferred) {
    fill('erp', rows.filter(row => String(row.orgCode) === get('org').value && String(row.warehouseCode) === get('warehouse').value), 'erpId', 'erpName', preferred);
  }
  function warehouses(preferred) {
    fill('warehouse', rows.filter(row => String(row.orgCode) === get('org').value), 'warehouseCode', 'warehouseName', preferred);
    projects();
  }
  function restore() {
    get('org').value = String(selection.orgCode); warehouses(selection.warehouseCode); projects(selection.erpId);
  }
  async function select(initial = !selection) {
    const blocked = !initial && guards.find(guard => !guard());
    if (!initial && (busy || blocked)) {
      restore(); get('warehouse-config-status').textContent = busy ? '设置正在读取或保存，请等待操作完成后再切换。' :
        (blocked.message?.() || '当前设置有未保存修改，请先保存后再切换。'); return;
    }
    const next = rows.find(row => String(row.orgCode) === get('org').value && String(row.warehouseCode) === get('warehouse').value && String(row.erpId) === get('erp').value);
    if (!next) throw Error('当前没有受支持的仓库配置');
    context.lock(true);
    try {
      const response = await fetch('/whshelve/api/warehouse/config'+(offline?'?offline=true':''), {method: 'PUT', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(next)});
      const data = await response.json();
      if (!response.ok) throw Error(data.detail || '仓库配置保存失败');
      selection = next;
      offline = data.offline ?? offline;
      get('warehouse-config-status').textContent = offline ? '离线：按组织、仓库、项目保存设置。' : '';
      if (initial) resolveReady(context.scope);
      else window.dispatchEvent(new CustomEvent('settings-scope-changed', {detail: context.scope}));
    } catch (error) {
      if (selection) restore();
      get('warehouse-config-status').textContent = error.message + '，请重试。';
    } finally { context.lock(false); }
  }
  get('org').addEventListener('change', () => { warehouses(); select(); });
  get('warehouse').addEventListener('change', () => { projects(); select(); });
  get('erp').addEventListener('change', () => select());
  (async () => {
    try {
      const response = await fetch('/whshelve/api/warehouse/config-options'), data = await response.json();
      if (!response.ok) throw Error(data.detail || '仓库信息获取失败');
      offline = !!data.offline;
      rows = data.warehouses.filter(row => row.erpId!=='ALL'&&data.supportedOrgCodes.includes(String(row.orgCode)));
      fill('org', rows, 'orgCode', 'orgName', data.selected?.orgCode ?? data.defaultOrgCode);
      warehouses(data.selected?.warehouseCode); projects(data.selected?.erpId);
      await select(true);
    } catch (error) { get('warehouse-config-status').textContent = error.message + '，请刷新重试。'; }
  })();
})();
