(async()=>{
  'use strict';
  const $=id=>document.getElementById(id),run=location.pathname.split('/').pop();
  const fullCode=id=>{const m=/^C(\d+)-(\d+)-(\d+)$/.exec(id);return m?'01406-03-C-'+m[1].padStart(2,'0')+'-'+m[3].padStart(2,'0')+'-'+m[2].padStart(3,'0'):id;};
  const fields=[['order_no','关联单号'],['owner_code','货主'],['sku_id','SKU'],['name','名称'],['location_code','货位'],['level','层'],['timestamp','入库时间'],['base_quantity','主单位数量'],['base_unit','主单位'],['boxes','箱数'],['tail','尾板'],['mixed','混托'],['appended','追加'],['grade','周转等级'],['trip','送出口趟次'],['project_name','项目']];
  function table(id,rows,columns,formatBoxes=false){
    const target=$(id),head=target.createTHead().insertRow();
    columns.forEach(([,label])=>{const cell=document.createElement('th');cell.textContent=label;head.append(cell);});
    const body=target.createTBody();rows.forEach(row=>{const line=body.insertRow();columns.forEach(([key])=>{const value=row[key];line.insertCell().textContent=formatBoxes&&key==='boxes'&&value!=null?Number(value).toFixed(3):typeof value==='boolean'?(value?'是':'否'):value??'—';});});
  }
  try{
    const response=await fetch('/whshelve/api/warehouse/runs/'+run),data=await response.json();if(!response.ok)throw new Error(data.detail||'读取失败');
    for(const row of [...(data.assignments||data.pick_summary||data.picks||[]),...(data.remaining_inventory||[])])if(!row.location_code&&row.slot_id)row.location_code=fullCode(row.slot_id);
    $('title').textContent=data.operation==='slotting'?'入库规划结果':'出库规划结果';
    $('summary').textContent=data.message+(data.status!=='failed'&&data.total_distance!=null?' · '+Number(data.total_distance).toFixed(2)+' 米':'');
    let statusLabel=({feasible:data.operation==='slotting'?'全部分配':'全部满足',partial:data.operation==='slotting'?'部分分配':'部分满足',failed:'失败'}[data.status]||data.status);
    if(data.operation==='slotting'&&data.status!=='failed'){
      const stages=data.solver_stages||[];
      const legacyOptimal=data.solver_method==='min_cost_flow'&&stages.length===3&&stages.every(stage=>stage.status===0&&stage.mip_gap===0);
      const optimality=data.optimality||(legacyOptimal?'optimal':data.backend==='heuristic'?'not_proven':'unknown');
      if(optimality!=='not_proven')statusLabel+='（'+({optimal:'已证明最优',unknown:'最优性未知'}[optimality]||'最优性未知')+'）';
    }
    $('meta').textContent='状态：'+statusLabel;
    const warnings=(data.warnings||[]).filter(warning=>warning!=='启发式为单线程；threads及mip_gap不生效，结果不保证全局最优。'&&!/未采用偏好层，按上架量及距离目标分配|偏好层不足，按距离退让/.test(warning));
    const inventoryWarning=warning=>/^现存混托货位|^货位.+已有库存超过单托容量/.test(warning);
    const otherWarnings=warnings.filter(inventoryWarning);
    $('warnings').textContent=warnings.filter(warning=>!inventoryWarning(warning)).join('\n');
    $('warnings').hidden=!$('warnings').textContent;
    $('other-warnings').textContent=otherWarnings.join('\n');$('other-card').hidden=!otherWarnings.length;
    $('download').textContent='下载 Excel 表格';$('download').href='/whshelve/api/warehouse/runs/'+run+'/excel';$('download').download=run+'.xlsx';
    const details=[...(data.assignments||data.pick_summary||data.picks||[])];
    const outbound=data.operation==='picking_path';
    const detailFields=outbound?[...fields.filter(([key])=>!['grade','mixed','appended'].includes(key)),['mixed','混托'],['appended','追加']]:fields;
    if(data.operation==='picking_path')$('details-title').textContent=(data.storeBatchFlag===1?'波次拣货汇总（按趟次展示，同趟同货主、同货位、同 SKU 合并':'按订单拣货明细（按上传订单顺序、趟次展示')+'，共 '+details.length+' 条）';
    if(data.operation==='picking_path')details.sort((a,b)=>Number(a.trip)-Number(b.trip));
    else details.sort((a,b)=>{
      for(const key of ['order_no','sku_id','slot_id']){
        const comparison=String(a[key]??'').localeCompare(String(b[key]??''),'zh-CN',{numeric:true});
        if(comparison)return comparison;
      }
      return 0;
    });
    table('details-table',details,detailFields,outbound);
    const packing=(data.packing_estimates||[]).flatMap(plan=>plan.positions.map(position=>({
      ...position,location_code:fullCode(plan.slot_id),requires_rearrangement:plan.requires_rearrangement
    })));
    $('packing-card').hidden=!packing.length;
    table('packing-table',packing,[['location_code','货位'],['layer','堆码层（自下而上）'],['side','左右位置（面向通道）'],['sku_id','SKU'],['boxes','预计箱数'],['requires_rearrangement','需同托整理']],true);
    table('inventory-table',data.remaining_inventory||[],[...fields.slice(0,10),['project_name','项目']]);
    const missing=outbound?(data.shortages||[]):(data.unassigned||[]);
    $('shortages-card').hidden=!missing.length;
    $('shortages-title').textContent=(outbound?'缺货明细':'未分配明细')+'（'+missing.length+' 条）';
    $('shortages-link').hidden=!missing.length;
    $('shortages-link').textContent='查看'+(outbound?'缺货':'未分配')+'明细（'+missing.length+' 条）';
    table('shortages-table',missing,outbound?[['project_name','项目'],['order_no','关联单号'],['owner_code','货主'],['sku_code','SKU'],['sku_name','名称'],['requested_quantity','需求主单位数量'],['fulfilled_quantity','已满足主单位数量'],['shortage_quantity','缺货主单位数量'],['unit','主单位']]:[['order_no','关联单号'],['owner_code','货主'],['sku_id','SKU'],['name','名称'],['base_quantity','未分配主单位数量'],['base_unit','主单位'],['reason','原因']]);
  }catch(error){$('summary').textContent=error.message;}
})();
