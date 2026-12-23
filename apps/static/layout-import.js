(() => {
  'use strict';
  if (document.querySelector('[data-section="layout"]').hidden) return; // 导入未开放
  const $ = id => document.getElementById('layout-' + id), context = window.settingsContext, api = '/whshelve/api/warehouse/layout';
  let draft = null, request = 0, filledOrg = '';
  const say = (id, text, error = false) => { $(id).textContent = text; $(id).className = error ? 'error' : ''; };
  // 设置页其他标签和顶部仓库列表在刷新后读取新布局。
  function done(text, scope) {
    say('result', text + '已打开的推荐页面也需要刷新。');
    const link = document.createElement('a');
    link.href = '/whshelve/settings?' + new URLSearchParams(scope); link.textContent = '刷新设置页';
    $('result').append(' ', link);
  }
  async function read(url, options) {
    const response = await fetch(url, options);
    let data;
    try { data = await response.json(); } catch { throw Error('服务器返回无效响应（HTTP ' + response.status + '）'); }
    if (!response.ok) throw Error(typeof data.detail === 'string' ? data.detail : '请求失败（HTTP ' + response.status + '）');
    return data;
  }
  const preview = () => $('frame').contentWindow?.warehousePreview;
  function reset() {
    draft = null; request++; $('review').hidden = $('confirm').hidden = true; $('agree').checked = false; $('activate').disabled = true;
    say('route', '');
  }
  function showNetwork() {
    request++;
    preview()?.setData({paths: preview().network(), plain: true}); say('route', '');
  }
  async function showRoute(slot) {
    const current = ++request;
    try {
      const data = await read(`${api}/drafts/${draft.draft_id}/route/${encodeURIComponent(slot)}`);
      if (current !== request) return;
      const path = data.path.map(preview().mapPoint);
      preview().setData({targets: [slot], mode: 'outbound', paths: [path.length > 1 ? path : [path[0], path[0]]], pathSlots: [[slot]]});
      say('route', `起点 → ${preview().code(slot)}：地面行走 ${data.distance.toFixed(2)} 米`);
    } catch (error) { if (current === request) say('route', error.message, true); }
  }
  const warehouse = () => ({org_code: context.scope.org_code, warehouse_code: context.scope.warehouse_code});
  const scopeQuery = () => '?' + new URLSearchParams(warehouse());
  const orgName = code => Array.from(document.getElementById('org').options).find(option => option.value === code)?.text;
  function show() {
    // 组织默认取顶部所选，用户改填过则保留。
    if ($('org-code').value === filledOrg) { $('org-code').value = filledOrg = context.scope.org_code; $('org-name').value = orgName(filledOrg); }
    $('current').textContent = '正在读取…'; $('backups').replaceChildren();
    return loadBackups().catch(error => { $('current').textContent = error.message; });
  }
  async function loadBackups() {
    const query = scopeQuery(), data = await read(api + '/backups' + query, {cache: 'no-store'});
    if (query !== scopeQuery()) return;
    $('current').textContent = `当前布局版本 ${data.current.revision}，共 ${data.current.slot_count} 个货位。`;
    $('backups').replaceChildren(...data.backups.map(item => {
      const row = document.createElement('tr');
      for (const text of [item.created_at.replace('T', ' '), item.layout_revision, item.slot_count]) { const cell = document.createElement('td'); cell.textContent = text; row.append(cell); }
      const cell = document.createElement('td'), button = document.createElement('button');
      button.type = 'button'; button.textContent = '恢复';
      button.onclick = async () => {
        const scope = warehouse();
        if (!confirm(`恢复到 ${item.created_at.replace('T', ' ')} 备份的布局？当前布局会先自动备份。`)) return;
        button.disabled = true;
        try { const result = await read(`${api}/backups/${item.id}/restore${query}`, {method: 'POST'}); if (query === scopeQuery()) await loadBackups(); done(`已恢复仓库 ${scope.warehouse_code}，共 ${result.slot_count} 个货位。`, scope); }
        catch (error) { button.disabled = false; say('result', error.message, true); }
      };
      cell.append(button); row.append(cell); return row;
    }));
  }
  $('shelf').onchange = $('aisles').onchange = $('org-code').oninput = $('org-name').oninput = reset;
  $('org-code').onchange = () => {
    const known = orgName($('org-code').value.trim());
    if (known) $('org-name').value = known;
  };
  $('form').onsubmit = async event => {
    event.preventDefault(); reset(); $('check').disabled = true; say('status', '正在校验…');
    const body = new FormData(); body.append('shelf', $('shelf').files[0]); body.append('aisles', $('aisles').files[0]);
    body.append('org_code', $('org-code').value); body.append('org_name', $('org-name').value);
    const current = request;
    try {
      const data = await read(api + '/drafts', {method: 'POST', body});
      if (current !== request) return;
      draft = data;
      say('status', '校验通过，请核对下方布局。');
      $('effect').textContent = data.is_new ? `启用后新增仓库 ${data.warehouse_code}，其他仓库不受影响。` : `启用后会替换仓库 ${data.warehouse_code} 的布局和货位信息，旧布局自动备份。该仓库已上传的库存需要重新上传。`;
      $('summary').textContent = `${data.is_new ? '新增' : '更新'}仓库 ${data.warehouse_code} · ${data.racks.length} 排（${data.racks.join('、')}）· ${data.slot_count} 个货位 · ` +
        Object.entries(data.projects).map(([name, count]) => `${name} ${count} 个`).join('，') + (data.is_new ? '' : ` · 与该仓库当前布局相比新增 ${data.added} 个、减少 ${data.removed} 个货位编号`);
      $('warnings').replaceChildren(...[...data.warnings, ...data.conflicts.map(text => text + '，启用前须在设置页调整或删除')].map(text => { const item = document.createElement('li'); item.textContent = text; return item; }));
      $('review').hidden = $('confirm').hidden = false;
      $('frame').src = `/whshelve/warehouse-layout/drafts/${data.draft_id}/preview?embedded=1`;
    } catch (error) { if (current === request) say('status', error.message, true); }
    finally { $('check').disabled = false; }
  };
  $('frame').onload = () => {
    if (!draft || !preview()) return;
    preview().onSelect = showRoute; showNetwork();
    $('codes').replaceChildren(...preview().codes().map(code => new Option(code)));
  };
  for (const id of ['top', 'perspective']) $(id).onclick = () => $('frame').contentDocument.getElementById(id)?.click();
  $('network').onclick = showNetwork;
  $('find').onclick = () => {
    const slot = preview()?.slotOf($('code').value.trim());
    if (slot) showRoute(slot); else say('route', '货位不存在。', true);
  };
  $('agree').onchange = () => { $('activate').disabled = !$('agree').checked; };
  $('activate').onclick = async () => {
    if (!draft || !confirm(draft.is_new ? `新增仓库 ${draft.warehouse_code}（${draft.slot_count} 个货位）？` : `用新布局（${draft.slot_count} 个货位）替换仓库 ${draft.warehouse_code} 的当前布局？`)) return;
    $('activate').disabled = true;
    try {
      const data = await read(`${api}/drafts/${draft.draft_id}/activate`, {method: 'POST'});
      reset(); say('status', '');
      if (context.scope && data.org_code === context.scope.org_code && data.warehouse_code === context.scope.warehouse_code) await loadBackups();
      done(`已启用仓库 ${data.warehouse_code}，共 ${data.slot_count} 个货位。该仓库的库存需要重新上传。`, {org_code: data.org_code, warehouse_code: data.warehouse_code});
    } catch (error) { $('activate').disabled = false; say('result', error.message, true); }
  };
  let shown = '';
  const changed = () => { if (shown !== scopeQuery()) { shown = scopeQuery(); say('result', ''); show(); } };
  window.addEventListener('settings-scope-changed', changed);
  context.ready.then(changed);
})();
