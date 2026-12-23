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
    // 设置页的项目只记在网址中，不写入全局仓库配置，避免改动推荐页的项目。
    selection = next;
    const algorithmModule=new URLSearchParams(window.location?.search||'').get('module');
    window.history?.replaceState(null, '', context.query()+(algorithmModule==='relocation'?'&module=relocation':''));
    get('warehouse-config-status').textContent = offline ? '离线：按组织、仓库、项目保存设置。' : '';
    if (initial) resolveReady(context.scope);
    else window.dispatchEvent(new CustomEvent('settings-scope-changed', {detail: context.scope}));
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
      const query = new URLSearchParams(window.location?.search || '');
      const scopeKeys = ['org_code', 'warehouse_code', 'project_code'];
      let preferred = data.selected, invalid = false;
      // 未指定时沿用本浏览器在推荐页的选择；“全部”不能用于设置，改用该仓库第一个项目。
      try {
        const last = JSON.parse(window.localStorage.getItem('whshelve-scope'));
        const same = rows.filter(row => String(row.orgCode) === last.org_code && String(row.warehouseCode) === last.warehouse_code);
        preferred = same.find(row => String(row.erpId) === last.project_code) || same[0] || preferred;
      } catch {}
      if (scopeKeys.some(key => query.has(key))) {
        // 网址只指定组织和仓库时，使用该仓库的第一个项目。
        preferred = rows.find(row => [row.orgCode, row.warehouseCode, row.erpId].every((value, index) =>
          String(value) === query.get(scopeKeys[index]) || (index === 2 && !query.has('project_code'))));
        invalid = !preferred;
      }
      fill('org', rows, 'orgCode', 'orgName', invalid ? query.get('org_code') : preferred?.orgCode ?? data.defaultOrgCode);
      warehouses(invalid ? query.get('warehouse_code') : preferred?.warehouseCode); projects(preferred?.erpId);
      // 作业项目无效时不预选、不保存，等用户手动选择项目后再加载设置。
      if (invalid) { get('erp').selectedIndex = -1; get('warehouse-config-status').textContent = '当前作业项目不在支持范围内，请手动选择项目。'; return; }
      await select(true);
    } catch (error) { get('warehouse-config-status').textContent = error.message + '，请刷新重试。'; }
  })();
})();
