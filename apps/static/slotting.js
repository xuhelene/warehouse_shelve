(() => {
  'use strict';
  const $ = id => document.getElementById(id), state = {inventory:null, orders:null, result:null};
  let busy=false, restoring=true, locationRows=[], borrowableLocations=[], borrowingRequest=0, borrowingError='';
  const fullCode=id=>locationRows.find(row=>row.slot_id===id)?.location_code??id;
  function visibleLocations(){
    const selection=window.warehouseConfigScope;
    const sameProject=row=>!selection||selection.project_code==='ALL'||projectCode(selection,row.project_name)===selection.project_code;
    const borrowed=new Set([...(state.inventory?.rows||[]).filter(row=>sameProject(row)&&Number(row.base_quantity)>0),
      ...(state.result?.assignments||state.result?.picks||[])].map(row=>row.slot_id));
    const allowed=new Set(borrowableLocations.map(row=>row.slot_id));
    return locationRows.filter(row=>(!selection||row.warehouse_code===selection.warehouse_code)&&(sameProject(row)||borrowed.has(row.slot_id)||allowed.has(row.slot_id)));
  }
  // 项目编码以仓库配置下拉框为准（后端 project_scope），这里不再单独维护映射。
  function projectCode(scope,name){return scope?.project_codes?.[name]??name;}
  function syncProjectSlots(preview){
    if(!preview||!locationRows.length)return;
    const scope=selectedScope(),locations=locationRows.filter(row=>!scope||row.warehouse_code===scope.warehouse_code);
    const own=locations.filter(row=>!scope||scope.project_code==='ALL'||projectCode(scope,row.project_name)===scope.project_code);
    preview.setProjectSlots?.([...visibleLocations().map(row=>row.slot_id),'E001'],{own:[...own.map(row=>row.slot_id),'E001'],borrowable:borrowableLocations.map(row=>row.slot_id),locations});
    if($('borrowing-legend'))$('borrowing-legend').hidden=!borrowableLocations.length;
  }
  async function loadBorrowing(){
    const requestId=++borrowingRequest,scope=selectedScope();borrowableLocations=[];borrowingError='';
    if(state.result)syncProjectSlots(frame.contentWindow?.warehousePreview);else syncLayout();
    if(!scope||scope.project_code==='ALL')return;
    try{
      const {org_code,warehouse_code,project_code}=scope;
      const response=await fetch('/whshelve/api/warehouse/locations/borrowing?'+new URLSearchParams({org_code,warehouse_code,project_code}),{cache:'no-store'});
      const data=await readResponse(response);if(requestId!==borrowingRequest)return;
      borrowableLocations=data.enabled?(data.locations||[]).filter(info=>(data.ranges||[]).some(range=>
        ['rack','column','level'].every(key=>{const value=key==='rack'?Number(info.rack.slice(1)):info[key];return range[key+'_start']<=value&&value<=range[key+'_end'];}))):[];
      if(state.result)syncProjectSlots(frame.contentWindow?.warehousePreview);else syncLayout();
    }catch(error){if(requestId===borrowingRequest){borrowingError='可借用范围读取失败：'+error.message;$('layout-status').textContent=borrowingError;}}
  }
  let loadedWarehouse='';
  const warehouseScope=()=>{const s=typeof window!=='undefined'&&window.warehouseConfigScope;return s?{org_code:s.org_code,warehouse_code:s.warehouse_code}:null;};
  // 上传数据按上传时的仓库布局换算货位，切换仓库后不能继续使用。
  function dropOtherWarehouse(){
    const scope=warehouseScope();if(!scope)return;
    for(const kind of ['inventory','orders']){
      const source=state[kind]?.warehouse;
      if(!source||source.org_code===scope.org_code&&source.warehouse_code===scope.warehouse_code)continue;
      state[kind]=null;$(kind+'-status').textContent='仓库已切换，请重新上传';document.querySelector('[data-details="'+kind+'"]').disabled=true;
      saveInputs();
    }
  }
  function showSpecs(data,prefix=''){
    $('specs-status').textContent=prefix+(data.count?'当前规格：'+data.filename+' · '+data.count+' 条'+(data.saved_at?' · '+data.saved_at.replace('T',' ')+' 上传':''):'该仓库尚未上传 SKU 规格');
  }
  function loadWarehouse(){
    const scope=warehouseScope(),key=JSON.stringify(scope);if(!scope||key===loadedWarehouse)return;
    loadedWarehouse=key;locationRows=[];dropOtherWarehouse();
    const query=new URLSearchParams(scope);
    $('specs-status').textContent='正在读取…';
    fetch('/whshelve/api/warehouse/specs?'+query,{cache:'no-store'}).then(readResponse).then(data=>{if(key===loadedWarehouse)showSpecs(data);}).catch(e=>{if(key===loadedWarehouse)$('specs-status').textContent=e.message;});
    frame.src='/whshelve/warehouse-preview?embedded=1&v=20261223&'+query;
    fetch('/whshelve/api/warehouse/locations?'+query).then(readResponse).then(data=>{if(key===loadedWarehouse){locationRows=data.rows;syncLayout();}}).catch(e=>{if(key===loadedWarehouse)$('layout-status').textContent=e.message;});
  }
  function ready(){ $('plan').disabled=busy||restoring||!state.inventory||!state.orders||!selectedScope(); }
  function invalidate(){state.result=null;const tools=document.querySelector('.route-tools');if(tools)tools.hidden=true;$('result').disabled=true;ready();}
  const apiBase = document.body.dataset.apiBase || '/whshelve/api/slotting';
  const ordersTitle = document.body.dataset.ordersTitle || '入库订单信息';
  async function readResponse(response) {
    let data;
    try { data = await response.json(); }
    catch { throw new Error('服务器返回无效响应（HTTP '+response.status+'），请稍后重试'); }
    if(!response.ok)throw new Error(typeof data?.detail==='string'?data.detail:'请求失败（HTTP '+response.status+'）');
    return data;
  }
  const frame = $('layout');
  function syncLayout() {
    const preview = frame.contentWindow?.warehousePreview;
    if (!preview) return;
    const locations=visibleLocations();
    syncProjectSlots(preview);
    const groups = new Map();
    (state.inventory?.rows || []).filter(row => (row.slot_id||row.location_code==='E001') && row.location_code!=='WH0302djhw' && row.slot_id!=='WH0302djhw' && Number(row.base_quantity)>0).forEach(row=>{
      const slot=row.location_code==='E001'?'E001':row.slot_id;
      const scope=selectedScope();
      if(slot==='E001'&&scope&&scope.project_code!=='ALL'&&projectCode(scope,row.project_name)!==scope.project_code)return;
      if(!groups.has(slot))groups.set(slot,[]);
      groups.get(slot).push(row);
    });
    const inventory = Array.from(groups,([slot_id,rows])=>({slot_id, details:rows,
      item_id:rows.map(row=>row.sku_id+' '+row.name).join('；'),
      quantity:rows.map(row=>row.base_quantity+' '+row.base_unit+'（'+row.timestamp.replace('T',' ')+'）').join('；')}));
    preview.setData({inventory,targets:[],paths:[],mode:'inventory'});
    const visible=new Set(locations.map(r=>r.slot_id));
    const blocked=(state.inventory?.rows||[]).filter(row=>row.location_code==='WH0302djhw'||row.slot_id==='WH0302djhw').length;
    $('layout-status').textContent = locations.length+' 个显示货位'+(borrowableLocations.length?'（含 '+borrowableLocations.length+' 个可借用货位）':'')+' · '+new Set(inventory.filter(row=>visible.has(row.slot_id)).map(row=>row.slot_id)).size+' 个已占货位 · E001临时库存 '+(state.inventory?.staging_count || 0)+' 条 · 不动库存 '+blocked+' 条'+(borrowingError?' · '+borrowingError:'');
  }
  frame.onload = () => {
    if(!loadedWarehouse)return;
    syncLayout();
    if(!frame.contentWindow?.warehousePreview){$('layout-status').textContent=frame.contentDocument?.getElementById('error')?.textContent||'货架布局未能加载，请刷新页面重试。';return;}
    $('top-view').setAttribute('aria-pressed','true');$('perspective-view').setAttribute('aria-pressed','false');$('front-view').setAttribute('aria-pressed','false');
    $('view-level').value='5';
    if($('layout-racks')&&frame.contentWindow?.warehousePreview)$('layout-racks').textContent=frame.contentWindow.warehousePreview.racks().join(' · ');
    if($('view-rack'))$('view-rack').value='';
    const summary=frame.contentDocument.getElementById('summary');
    if(summary)new MutationObserver(()=>{if(state.result)$('layout-status').textContent=summary.textContent+(summary.textContent.includes('无目标')?'':' · 绿点可点击查看货位与层号，蓝色短线指向作业货位');}).observe(summary,{childList:true,subtree:true,characterData:true});
  };
  $('perspective-view').onclick=()=>{frame.contentDocument.getElementById('perspective')?.click();$('perspective-view').setAttribute('aria-pressed','true');$('top-view').setAttribute('aria-pressed','false');$('front-view').setAttribute('aria-pressed','false');};
  $('top-view').onclick=()=>{frame.contentDocument.getElementById('top')?.click();$('top-view').setAttribute('aria-pressed','true');$('perspective-view').setAttribute('aria-pressed','false');$('front-view').setAttribute('aria-pressed','false');};
  $('front-view').onclick=()=>{frame.contentDocument.getElementById('front')?.click();$('front-view').setAttribute('aria-pressed','true');$('top-view').setAttribute('aria-pressed','false');$('perspective-view').setAttribute('aria-pressed','false');};
  $('view-level').onchange=()=>{const level=frame.contentDocument.getElementById('level');if(level){level.value=$('view-level').value;level.dispatchEvent(new Event('change'));}};
  if($('view-rack'))$('view-rack').onchange=()=>frame.contentWindow?.warehousePreview?.setRack($('view-rack').value);
  if($('layout-route'))$('layout-route').onchange=()=>{
    frame.contentWindow?.warehousePreview?.setRoute($('layout-route').value);
    const leg=state.result?.legs?.[Number($('layout-route').value)];
    $('route-distance').textContent=leg?'本段 '+Number(leg.distance).toFixed(2)+' 米（含层间距离）':'';
  };
  async function showAlgorithm(settings){
    const scope=planningScope(),link=$('settings-link');
    if(link)link.href='/whshelve/settings'+(scope?'?'+new URLSearchParams(scope):'');
    try {
      if(!settings){if(!scope){$('algorithm').textContent='加载单个项目订单后显示';return;}const query='?'+new URLSearchParams(scope);const response=await fetch('/whshelve/api/settings'+query,{cache:'no-store'});if(!response.ok)throw new Error();settings=await response.json();}
      const picking=apiBase.includes('picking');
      const backend=settings[picking?'picking_path':'slotting'].backend;
      $('algorithm').textContent=({heuristic:'启发式',copt:'COPT（杉数）',ortools:'OR-Tools'})[backend]||backend;
      if(picking&&backend==='heuristic')$('algorithm').textContent+=' · '+(settings.picking_path.heuristic_algorithm||'VNS');
    }catch{$('algorithm').textContent='配置读取失败，请查看算法设置';}
  }
  function selectedScope(){
    const values=[$('org')?.value,$('warehouse')?.value,$('erp')?.value];
    const scope=typeof window!=='undefined'?window.warehouseConfigScope:null;
    return scope&&values[0]===scope.org_code&&values[1]===scope.warehouse_code&&values[2]===scope.project_code?scope:null;
  }
  function planningOrders(){
    const scope=selectedScope(),rows=state.orders?.rows||[];
    return !scope||scope.project_code==='ALL'?rows:rows.filter(r=>projectCode(scope,r.project_name)===scope.project_code);
  }
  function planningScope(){
    const scope=selectedScope();
    if(!scope)return scope;
    const {project_codes,...base}=scope;  // 只向后端提交三项配置范围
    if(base.project_code!=='ALL')return base;
    const projects=[...new Set(planningOrders().map(r=>r.project_name))];
    return projects.length===1?{...base,project_code:projectCode(scope,projects[0])}:null;
  }
  if($('settings-link'))$('settings-link').onclick=event=>{
    if(!planningScope()){
      event.preventDefault();
      $('message').textContent=selectedScope()?'请先选择具体项目，或加载单个项目订单后再进入设置。':'仓库配置尚未加载或保存完成，请稍后再进入设置。';
    }
  };
  if(typeof window!=='undefined')window.addEventListener('warehouse-config-loading',()=>{++borrowingRequest;borrowableLocations=[];invalidate();syncLayout();});
  if(typeof window!=='undefined')window.addEventListener('warehouse-config-saved',()=>{loadWarehouse();showAlgorithm();invalidate();loadBorrowing();});
  showAlgorithm();
  loadWarehouse();
  if(typeof window!=='undefined')loadBorrowing();
  async function load(kind, file, button) {
    const status = $(kind+'-status');
    status.textContent='正在加载…'; if(button)button.disabled=true;
    try {
      await draftReady;
      const scope=warehouseScope();
      if(!scope)throw new Error('仓库配置尚未加载完成，请稍后重试');
      const options = file ? {method:'POST',body:new FormData()} : {};
      if(file)options.body.append('file',file);
      const response=await fetch(apiBase+'/inputs/'+kind+(file?'':'/sample')+'?'+new URLSearchParams(scope),options);
      const data=await readResponse(response);
      if(JSON.stringify(warehouseScope())!==JSON.stringify(scope))throw new Error('仓库已切换，请重新上传');
      state[kind]=data;
      if(kind==='orders')showAlgorithm();
      invalidate();
      status.textContent=data.filename+' · '+data.count+' 条'+(data.warnings.length?' · '+data.warnings.length+' 项提示':'');
      document.querySelector('[data-details="'+kind+'"]').disabled=false;
      syncLayout();
      await saveInputs();
    } catch(error) {status.textContent='加载失败：'+error.message+(state[kind]?'（保留上次有效数据）':'');}
    finally {if(button)button.disabled=false;}
  }
  document.querySelectorAll('[data-sample]').forEach(button=>button.onclick=()=>load(button.dataset.sample,null,button));
  document.querySelectorAll('input[type=file][data-kind]').forEach(input=>input.onchange=()=>{if(input.files[0])load(input.dataset.kind,input.files[0]);input.value='';});
  $('specs-file').onchange=async event=>{
    const file=event.target.files[0];if(!file)return;
    const scope=warehouseScope(),key=JSON.stringify(scope);
    try{
      if(!scope)throw new Error('仓库配置尚未加载完成，请稍后重试');
      $('specs-status').textContent='正在保存…';
      const body=new FormData();body.append('file',file);
      const response=await fetch('/whshelve/api/warehouse/specs?'+new URLSearchParams(scope),{method:'POST',body});const data=await readResponse(response);
      if(key===loadedWarehouse){showSpecs(data,'已保存。');invalidate();}
    }catch(error){if(key===loadedWarehouse||!scope)$('specs-status').textContent='上传失败，原有规格未改变：'+error.message;}
    event.target.value='';
  };
  $('batch').onchange=invalidate;
  $('plan').onclick=async()=>{
    if(busy)return;busy=true;invalidate();
    document.querySelectorAll('input,select,[data-sample]').forEach(el=>el.disabled=true);
    $('message').textContent='正在规划…';
    try{
      const orders=planningOrders();
      if(!orders.length)throw new Error('所选项目没有可规划订单');
      if(!planningScope())throw new Error('订单包含多个项目，请先选择项目后分别规划');
      const payload={inventory:state.inventory.rows,orders,
        storeBatchFlag:$('batch').checked?1:0};
      payload.settings_scope=planningScope();
      if(!payload.settings_scope)throw new Error('仓库配置尚未加载或保存完成，请等待配置成功后重试');
      const response=await fetch(apiBase+'/plan',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify(payload)});
      const data=await readResponse(response);
      state.result=data;$('result').disabled=false;
      const message=data.status==='partial'&&data.shortages?.length?'存在缺货，缺货详细信息请查看结果页面\n已输出可满足部分':data.message;
      $('message').textContent=message+(data.status!=='failed'&&data.total_distance!=null?' · '+Number(data.total_distance).toFixed(2)+' 米':'');
      if(data.status==='failed'||data.shortages?.length||data.unassigned?.length)alert(data.message);
      if(data.status!=='failed'){
        const targets=[...new Set((data.assignments||data.picks||[]).map(row=>row.slot_id))];
        const preview=frame.contentWindow?.warehousePreview;
        syncProjectSlots(preview);
        // 求解节点到绘图坐标的换算由布局决定。
        const mapPoint=preview?.mapPoint??(p=>p);
        const legs=data.legs||[];
        const paths=legs.map(leg=>{const points=leg.path.map(mapPoint);return points.length===1?[points[0],points[0]]:points;});
        const pathSlots=legs.map(leg=>[leg.start,leg.end].filter(id=>targets.includes(id)));
        const route=$('layout-route');
        if(route){
          route.replaceChildren(new Option('全部相关路线','-1'));
          legs.forEach((leg,index)=>route.append(new Option((index+1)+'. '+fullCode(leg.start)+' → '+fullCode(leg.end),String(index))));
          document.querySelector('.route-tools').hidden=!legs.length;$('route-distance').textContent='';
        }
        showAlgorithm(data.settings);
        const grouped=new Map();(data.remaining_inventory||[]).filter(row=>(row.slot_id||row.location_code==='E001')&&row.location_code!=='WH0302djhw'&&row.slot_id!=='WH0302djhw'&&Number(row.base_quantity)>0).forEach(row=>{
          const slot=row.location_code==='E001'?'E001':row.slot_id,scope=selectedScope();
          if(slot==='E001'&&scope&&scope.project_code!=='ALL'&&row.project_name!==data.project_name)return;
          if(!grouped.has(slot))grouped.set(slot,[]);grouped.get(slot).push(row);
        });
        preview?.setData({inventory:Array.from(grouped,([slot_id,details])=>({slot_id,details,item_id:details.map(r=>r.sku_id+' '+r.name).join('；'),quantity:details.map(r=>Number(r.boxes??r.quantity).toFixed(3)+(r.boxes!=null?'箱':r.unit==='件'?'箱':r.unit)+'/'+(Number.isInteger(Number(r.base_quantity))?r.base_quantity:Number(r.base_quantity).toFixed(3))+r.base_unit).join('；')})),targets,paths,pathSlots,targetDetails:data.assignments||data.picks||[],mode:apiBase.includes('picking')?'outbound':'inbound'});
        $('top-view').click();
        $('layout-status').textContent=frame.contentDocument.getElementById('summary').textContent+' · 绿点可点击查看货位与层号，蓝色短线指向作业货位';
      }
    }catch(error){$('message').textContent='规划失败：'+error.message;}
    finally{busy=false;document.querySelectorAll('input,select,[data-sample]').forEach(el=>el.disabled=false);ready();}
  };
  $('result').onclick=()=>{if(state.result)window.open('/whshelve/warehouse-results/'+state.result.run_id,'_blank','noopener');};
  document.querySelectorAll('[data-details]').forEach(button=>button.onclick=()=>{
    const data=state[button.dataset.details];
    const fields=[['project_name','项目'],['project_code','项目编码'],['sku_id','货品编码'],['name','货品名称'],['location_code','货位编码'],['timestamp','时间'],['quantity','订单数量'],['unit','订单单位'],['conversion_ratio','转换比'],['base_quantity','主单位数量'],['base_unit','主单位']];
    const head=document.querySelector('thead'),body=document.querySelector('tbody');head.replaceChildren();body.replaceChildren();
    const header=document.createElement('tr');fields.forEach(([,label])=>{const cell=document.createElement('th');cell.textContent=label;header.append(cell);});head.append(header);
    data.rows.forEach(row=>{const tr=document.createElement('tr');fields.forEach(([key])=>{const td=document.createElement('td');td.textContent=row[key]??'—';tr.append(td);});body.append(tr);});
    $('warnings').textContent=data.warnings.join('\n');$('details-title').textContent=(button.dataset.details==='inventory'?'当前现存量':ordersTitle)+' · '+data.count+' 条';$('details').showModal();
  });
  $('close-details').onclick=()=>$('details').close();
  // 解析后的输入暂存在服务器；sessionStorage 只按标签页和任务记录编号，标签页关闭即清空。
  const draftKey='warehouse-inputs:'+apiBase;
  function saveInputs() {
    try{window.sessionStorage.setItem(draftKey,JSON.stringify(Object.fromEntries(['inventory','orders'].filter(kind=>state[kind]?.upload_id).map(kind=>[kind,state[kind].upload_id]))));}
    catch{$('message').textContent='输入数据已加载，但暂存失败，离开页面后可能需要重新上传。';}
  }
  const draftReady=(async()=>{
    try{
      if(typeof window==='undefined'||!window.sessionStorage)return;
      const ids=JSON.parse(window.sessionStorage.getItem(draftKey)||'{}');
      let expired=false;
      for(const kind of ['inventory','orders']){
        if(!ids[kind])continue;
        const response=await fetch('/whshelve/api/warehouse/uploads/'+ids[kind],{cache:'no-store'});
        if(!response.ok){expired=true;continue;}
        const data=await response.json();
        state[kind]=data;
        $(kind+'-status').textContent=data.filename+' · '+data.count+' 条'+(data.warnings?.length?' · '+data.warnings.length+' 项提示':'');
        document.querySelector('[data-details="'+kind+'"]').disabled=false;
      }
      dropOtherWarehouse();
      if(expired){saveInputs();$('message').textContent='部分暂存数据已过期，请重新上传。';}
      syncLayout();showAlgorithm();
    }catch{$('message').textContent='暂存数据读取失败，请重新上传。';}
    finally{restoring=false;ready();}
  })();
  if(typeof window!=='undefined')window.addEventListener('pageshow',event=>{
    if(event.persisted){showAlgorithm();invalidate();loadBorrowing();}
  });
})();
