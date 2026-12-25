(() => {
  'use strict';
  const $=id=>document.getElementById(id),state={inventory:null,result:null};
  let busy=false,version=0,uploadVersion=0,settingsVersion=0,settingsReady=false,locations=[];
  const frame=$('layout');
  const deep=()=>$('relocation-mode')?.value==='deep';
  const scope=()=>{const s=window.warehouseConfigScope;return s&&s.project_code!=='ALL'?s:null;};
  const sameProject=(row,s)=>!s||s.project_code==='ALL'||(s.project_codes?.[row.project_name]??row.project_name)===s.project_code;
  function ready(){$('plan').disabled=busy||!state.inventory||!scope()||!settingsReady;}
  function save(){try{sessionStorage.setItem('quick-relocation-input',JSON.stringify({inventory:state.inventory,warehouse:state.warehouse,columns:$('max-columns').value,tasks:$('max-tasks').value,mode:$('relocation-mode')?.value,time:$('deep-time-limit')?.value,backend:$('deep-backend')?.value,threads:$('deep-threads')?.value}));}catch{}}
  function invalidate(){version++;state.result=null;$('result-link').hidden=true;ready();syncLayout();}
  async function read(response){const data=await response.json();if(!response.ok)throw Error(typeof data.detail==='string'?data.detail:'输入无效，请核对所填参数及文件');return data;}
  function syncLayout(){
    const preview=frame.contentWindow?.warehousePreview;if(!preview)return;
    const s=window.warehouseConfigScope,rows=state.result?.remaining_inventory||state.inventory||[],groups=new Map();
    for(const row of rows){
      if(!sameProject(row,s)||s&&row.warehouse_code!==s.warehouse_code||Number(row.base_quantity)<=0)continue;
      const id=row.location_code==='E001'?'E001':row.slot_id;
      if(!id||id==='WH0302djhw')continue;
      if(!groups.has(id))groups.set(id,[]);groups.get(id).push(row);
    }
    const own=locations.filter(r=>(!s||r.warehouse_code===s.warehouse_code)&&sameProject(r,s));
    const tasks=state.result?.tasks||[];
    const related=new Set([...groups.keys(),...tasks.flatMap(t=>[...(t.source_slots||[t.source_slot]),t.floor_slot,t.destination_slot,t.freed_slot])]);
    const visible=locations.filter(r=>(!s||r.warehouse_code===s.warehouse_code)&&(sameProject(r,s)||related.has(r.slot_id)));
    if(locations.length)preview.setProjectSlots?.([...visible.map(r=>r.slot_id),'E001'],{own:[...own.map(r=>r.slot_id),'E001'],locations});
    const inventory=Array.from(groups,([slot_id,details])=>({slot_id,details,item_id:details.map(r=>r.sku_id+' '+r.name).join('；'),quantity:details.map(r=>r.base_quantity+' '+r.base_unit).join('；')}));
    const targets=[...new Set(tasks.map(t=>t.destination_slot))];
    const clearingSlots=state.result?.mode==='deep'?[...new Set((state.inventory||[]).filter(r=>Number(r.base_quantity)>0&&!groups.has(r.slot_id)&&sameProject(r,s)).map(r=>r.slot_id))]:[...new Set(tasks.map(t=>t.freed_slot))];
    const relocationTasks=state.result?.mode==='deep'?tasks.flatMap(t=>(t.source_slots||[]).filter(id=>clearingSlots.includes(id)).map(id=>({...t,freed_slot:id}))):tasks;
    preview.setData({inventory,targets,clearingSlots,relocationTasks,paths:[],mode:targets.length?'inbound':'inventory'});
    $('layout-status').textContent=(state.result?'预计移库后 · ':'当前库存 · ')+groups.size+' 个有库存货位'+(targets.length?' · '+targets.length+' 个合并目标 · '+clearingSlots.length+' 个待清空货位':'');
  }
  async function settings(){
    const token=++settingsVersion,s=scope();settingsReady=false;ready();
    if(!s){$('algorithm').textContent='请选择具体项目';return;}
    if(deep()){const ortools=$('deep-backend')?.value==='ortools';$('algorithm').textContent=ortools?'OR-Tools':'VNS启发式（单线程）';if($('deep-threads'))$('deep-threads').disabled=!ortools;$('settings-link').hidden=true;settingsReady=true;ready();return;}
    $('settings-link').hidden=false;
    const {org_code,warehouse_code,project_code}=s,query=new URLSearchParams({org_code,warehouse_code,project_code});
    $('settings-link').href='/whshelve/settings?'+query+'&module=relocation';
    try{const data=await read(await fetch('/whshelve/api/settings?'+query,{cache:'no-store'}));if(token!==settingsVersion)return;
      if(!data.relocation)throw Error('未获得快速移库配置，请刷新服务后重试');
      $('algorithm').textContent=({heuristic:'启发式',ortools:'OR-Tools',copt:'COPT（杉数）'})[data.relocation.backend];settingsReady=true;ready();
    }catch(e){if(token===settingsVersion){$('algorithm').textContent='配置读取失败';$('message').textContent=e.message;}}
  }
  const warehouseScope=()=>{const s=window.warehouseConfigScope;return s?{org_code:s.org_code,warehouse_code:s.warehouse_code}:null;};
  let loadedWarehouse='';
  function loadWarehouse(){
    const current=warehouseScope(),key=JSON.stringify(current);if(!current||key===loadedWarehouse)return;
    loadedWarehouse=key;locations=[];uploadVersion++;
    // 库存按上传时的仓库布局换算货位，切换仓库后不能继续使用。
    if(state.inventory&&state.warehouse&&JSON.stringify(state.warehouse)!==key){
      state.inventory=state.warehouse=null;$('inventory-status').textContent='仓库已切换，请重新上传';$('inventory-details').disabled=true;save();ready();
    }
    const query=new URLSearchParams(current);
    frame.src='/whshelve/warehouse-preview?embedded=1&v=20261223&'+query;
    fetch('/whshelve/api/warehouse/locations?'+query).then(read).then(data=>{if(key===loadedWarehouse){locations=data.rows;syncLayout();}}).catch(e=>{if(key===loadedWarehouse)$('layout-status').textContent=e.message;});
  }
  async function load(file){
    const current=warehouseScope();if(!current){$('inventory-status').textContent='仓库配置尚未加载完成，请稍后重试';return;}
    invalidate();const token=++uploadVersion;
    try{const body=file?new FormData():null;if(body)body.append('file',file);
      const data=await read(await fetch('/whshelve/api/slotting/inputs/inventory'+(file?'':'/sample')+'?'+new URLSearchParams(current),file?{method:'POST',body}:{}));
      if(token!==uploadVersion)return;state.inventory=data.rows;state.warehouse=data.warehouse;
      $('inventory-status').textContent=data.filename+' · '+data.rows.length+' 条';$('inventory-details').disabled=false;save();invalidate();
    }catch(e){if(token===uploadVersion){$('inventory-status').textContent=e.message;ready();}}
  }
  $('inventory-file').onchange=e=>{if(e.target.files[0])load(e.target.files[0]);e.target.value='';};
  $('sample').onclick=()=>load();
  $('inventory-details').onclick=()=>{
    const headers=['货位','项目','货主','SKU','名称','主单位数量','主单位','批次号','入库时间'];
    const table=$('details').querySelector('table'),head=document.createElement('tr');
    for(const h of headers){const th=document.createElement('th');th.textContent=h;head.append(th);}table.tHead.replaceChildren(head);
    const body=table.tBodies[0];body.replaceChildren();
    for(const r of state.inventory||[]){if(!sameProject(r,window.warehouseConfigScope))continue;const tr=document.createElement('tr');for(const v of [r.location_code,r.project_name,r.owner_code,r.sku_id,r.name,r.base_quantity,r.base_unit,r.batch_no,r.timestamp]){const td=document.createElement('td');td.textContent=v??'';tr.append(td);}body.append(tr);}
    $('details-title').textContent='库存快照明细';$('details').showModal();
  };
  $('close-details').onclick=()=>$('details').close();
  frame.onload=()=>{if(!loadedWarehouse)return;syncLayout();if($('layout-racks')&&frame.contentWindow?.warehousePreview)$('layout-racks').textContent=frame.contentWindow.warehousePreview.racks().join(' · ');if(!frame.contentWindow?.warehousePreview)$('layout-status').textContent='布局加载失败，请刷新重试';};
  for(const [button,inside] of [['perspective-view','perspective'],['top-view','top'],['front-view','front']])$(button).onclick=()=>{
    frame.contentDocument?.getElementById(inside)?.click();for(const name of ['perspective-view','top-view','front-view'])$(name).setAttribute('aria-pressed',String(name===button));
  };
  $('view-level').onchange=()=>{const field=frame.contentDocument?.getElementById('level');if(field){field.value=$('view-level').value;field.dispatchEvent(new Event('change'));}};
  $('view-rack').onchange=()=>frame.contentWindow?.warehousePreview?.setRack($('view-rack').value);
  $('settings-link').onclick=e=>{if(!scope()){e.preventDefault();$('message').textContent='请先选择一个具体项目。';}};
  function modeChanged(){
    const isDeep=deep();
    if($('quick-workload'))$('quick-workload').hidden=isDeep;
    if($('deep-workload'))$('deep-workload').hidden=!isDeep;
    $('max-columns').disabled=$('max-tasks').disabled=isDeep;
    if($('deep-time-limit'))$('deep-time-limit').disabled=!isDeep;
    if($('deep-backend'))$('deep-backend').disabled=!isDeep;
    if($('deep-threads'))$('deep-threads').disabled=!isDeep||$('deep-backend')?.value!=='ortools';
    invalidate();settings();save();
  }
  if($('relocation-mode'))$('relocation-mode').onchange=modeChanged;
  if($('deep-backend'))$('deep-backend').onchange=()=>{invalidate();settings();save();};
  window.addEventListener('warehouse-config-loading',()=>{settingsVersion++;settingsReady=false;invalidate();});
  window.addEventListener('warehouse-config-saved',()=>{loadWarehouse();invalidate();settings();});
  window.addEventListener('focus',()=>{if(!busy)settings();});
  $('plan-form').addEventListener('input',e=>{if(e.target.type!=='file'){invalidate();save();}});
  $('plan-form').onsubmit=async e=>{
    e.preventDefault();if(busy||!scope()||!state.inventory||!settingsReady)return;
    busy=true;ready();$('result-link').hidden=true;const token=version;
    const {org_code,warehouse_code,project_code}=scope();
    const payload={settings_scope:{org_code,warehouse_code,project_code},inventory:state.inventory,
      options:deep()?{backend:$('deep-backend')?.value||'heuristic',time_limit_s:Number($('deep-time-limit').value),threads:$('deep-backend')?.value==='ortools'?Number($('deep-threads').value):1}:{max_columns:Number($('max-columns').value),max_tasks:Number($('max-tasks').value)}};
    $('message').textContent='正在核对库存、批次和整层叠放条件…';
    try{const result=await read(await fetch('/whshelve/api/relocation/'+(deep()?'deep/':'')+'plan',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)}));
      if(token!==version){$('message').textContent='输入已变化，请按当前参数重新生成建议。';return;}
      $('message').textContent=result.message;
      if(result.status!=='failed'){state.result=result;syncLayout();}
      if(result.run_id){$('result-link').href='/whshelve/relocation-results/'+result.run_id;$('result-link').hidden=false;}
    }catch(error){$('message').textContent=error.message;}finally{busy=false;ready();}
  };
  try{const saved=JSON.parse(sessionStorage.getItem('quick-relocation-input')||'null');if(saved){state.inventory=saved.inventory;state.warehouse=saved.warehouse;$('max-columns').value=saved.columns||'';$('max-tasks').value=saved.tasks||'';if($('relocation-mode'))$('relocation-mode').value=saved.mode||'quick';if($('deep-time-limit'))$('deep-time-limit').value=saved.time||'10';if($('deep-backend'))$('deep-backend').value=saved.backend||'heuristic';if($('deep-threads'))$('deep-threads').value=saved.threads||'1';if(state.inventory){$('inventory-status').textContent='已恢复本次会话库存 · '+state.inventory.length+' 条';$('inventory-details').disabled=false;}}}catch{}
  loadWarehouse();
  modeChanged();ready();
})();
