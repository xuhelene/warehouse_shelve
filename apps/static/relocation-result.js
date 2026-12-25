(() => {
  'use strict';
  const $=id=>document.getElementById(id),num=x=>Number(x||0).toLocaleString('zh-CN',{maximumFractionDigits:3});
  function el(tag,text,parent){const n=document.createElement(tag);if(text!==undefined)n.textContent=text;if(parent)parent.append(n);return n;}
  function flows(t,parent){
    el('h3','货物流转顺序',parent);
    const wrap=el('div',undefined,parent);wrap.className='table-wrap';const table=el('table',undefined,wrap),header=el('tr',undefined,table);
    for(const label of ['步骤','原货位','目标货位','操作'])el('th',label,header);
    const rows=t.flows||[{source_location:t.source_location,destination_location:t.floor_location},...(t.returns_full_pallet?[{source_location:t.floor_location,destination_location:t.destination_location}]:[])];
    for(const [i,f] of rows.entries()){
      const tr=el('tr',undefined,table),last=t.returns_full_pallet&&i===rows.length-1;
      for(const value of [i+1,f.source_location||f.source_slot,f.destination_location||f.destination_slot,last?'合并整托回原高层位':'高层尾托下移至一层作业'])el('td',value,tr);
    }
  }
  async function render(){
    const id=location.pathname.split('/').pop();
    const response=await fetch('/whshelve/api/relocation/runs/'+encodeURIComponent(id));
    const r=await response.json();if(!response.ok)throw Error(r.detail||'结果加载失败');
    const deep=r.mode==='deep';
    $('title').textContent=(r.project_name||'')+(deep?' · 深度移库 · '+(r.algorithm||'VNS'):' · 快速移库');$('summary').textContent=r.message+(r.warehouse?` 仓库：${r.warehouse.warehouse_name}，规划时的布局版本：${r.warehouse.layout_revision}。`:'');
    $('download').href='/whshelve/api/relocation/runs/'+id+'/download';$('download').hidden=false;
    $('warnings').textContent=(r.warnings||[]).join('\n');
    if(r.status==='failed'){$('summary').className='error';return;}
    const s=r.summary;
    const metrics=deep?[['完整下移（托）',s.down_count],['净节省货位',s.net_saved_slots],['人工搬箱（箱）',s.manual_boxes],['重新组托',s.regroupings],['临时中转',s.temporary_transfers],['过道最多托盘数',s.aisle_pallets],['运输距离（米）',s.total_distance],['整托回高层',s.returned_full_pallets]]:[['建议任务',s.task_count],['净节省货位',s.net_saved_slots],['人工搬箱（箱）',s.manual_boxes],['托盘动作',s.pallet_moves],['运输距离（米）',s.total_distance],['整托回高层',s.returned_full_pallets]];
    for(const [label,value] of metrics){
      const n=el('div',undefined,$('metrics'));n.className='metric';el('span',label,n);el('b',num(value),n);
    }
    $('summary').textContent+=`。在架占用 ${s.occupied_before} → ${s.occupied_after}；方案仅反映本次库存快照。`;
    if(r.max_columns!==undefined)$('summary').textContent+=` 搬运范围 ${r.max_columns} 列（水平距离不超过 ${num(r.options.max_distance_m)} 米）。`;
    for(const t of r.tasks){
      const card=el('section',undefined,$('tasks'));card.className='card';
      const head=el('div',undefined,card);head.className='task-head';el('h2','任务 '+t.task_no,head);el('span',t.returns_full_pallet?'合并成整托后回高层':deep?t.repack?'重新组托后留一层':'整体下移或直接追加':t.requires_buffer?'高层底托下移承接少量货物':'追加到一层原托',head).className='badge';
      flows(t,card);
      if(deep){
        el('p',`高层源位：${t.source_locations.join('、')}；一层作业位：${t.floor_location}；最终存放：${t.destination_location}`,card);
        el('p',`预计${t.repack?t.final_layers:t.append_layers}层，最多${t.max_layers}层；人工搬${num(t.manual_boxes)}箱；需${t.aisle_pallets}个过道托盘位。`,card);
      }else{
      el('p',`高层源位：${t.source_location}（${num(t.source_boxes)}箱）\n一层合并位：${t.floor_location}（${num(t.floor_boxes)}箱）`,card).style.whiteSpace='pre-line';
      el('p',`底托：${t.base_location}；最终存放：${t.destination_location}；腾空：${t.freed_location}`,card);
      el('p',`底托${t.base_layers}层＋追加${t.added_layers}层 ≤ 最多${t.max_layers}层；底托剩余${t.remaining_layers}层。人工搬${num(t.manual_boxes)}箱；托盘动作${t.pallet_moves}次；运输${num(t.total_distance)}米。`,card);
      }
      const list=el('ol',undefined,card);for(const step of t.steps)el('li',step,list);
      const details=el('details',undefined,card);el('summary','查看原托库存与批次明细',details);
      const wrap=el('div',undefined,details);wrap.className='table-wrap';const table=el('table',undefined,wrap),header=el('tr',undefined,table);
      for(const label of ['原货位','货主','SKU','名称','批次号','入库时间','箱数','主单位数量'])el('th',label,header);
      for(const row of t.details){const tr=el('tr',undefined,table);for(const v of [row.location_code||row.slot_id,row.owner_code,row.sku_id,row.name,row.batch_no||'按入库日期',row.timestamp,num(row.boxes),row.base_quantity+' '+row.base_unit])el('td',v,tr);}
    }
    for(const row of r.skipped){const tr=el('tr',undefined,$('skipped'));el('td',row.location_code||row.slot_id,tr);el('td',row.reason,tr);}
    $('rejections').textContent=Object.entries(r.pair_rejections||{}).map(([k,v])=>k+'：'+v+'个候选组合').join('；')||'无额外组合限制';
    if(r.full_pallet_count)$('rejections').textContent+=`。另有${r.full_pallet_count}个货位已满托，无需整理，未列入下表。`;
  }
  render().catch(e=>{$('title').textContent='无法读取移库结果';$('summary').textContent=e.message;$('summary').className='error';});
})();
