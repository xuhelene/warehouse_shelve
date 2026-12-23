// 业务坐标采用 Z 向上；转换到 Three.js 的 Y 向上坐标。
(function () {
  'use strict';
  let layout, config;
  const colors = {empty:0xd5e1eb,stock:0x488dcc,inbound:0x29bc88,outbound:0x29bc88,clearing:0xee9b32,selected:0xe658ae};
  const el = id => document.getElementById(id);
  const point = p => new THREE.Vector3(p.x,p.z || 0,p.y);
  const slots = new Map(), labels = [], targetMarkers = [], borrowingMarkers = [], borrowingOutlines = new Map();
  let fitTop = true;
  let fitFront = false;
  let data = {inventory:[],targets:[],paths:[],mode:'inventory'}, selected = null, rack = '', routeIndex = -1;
  let projectSlots = null, ownProjectSlots = null, borrowableSlots = new Set();
  const fullCode=id=>slotCodes.get(id)||id;
  const slotCodes = new Map(), slotLanes = new Map();
  let codePrefix = '', extent, viewScale = 1, network = [];
  // 新布局的绘图坐标与路网一致；旧布局按原示意比例换算。
  const mapPoint=p=>layout.visualization.unit==='m'?{x:p.x,y:p.y}:{x:-4.2+(p.x+3.4375)*4.8/5.75,
    y:p.y<=-1.75?(p.y+3.5)/1.75:p.y<.575?1+(p.y+1.75)*1.5/2.325:2+p.y/1.15};
  // 选项 5 表示全部层，不限制层数更多的货架。
  const levelLimit=()=>Number(el('level').value)>=5?Infinity:Number(el('level').value);
  const levelTop=()=>.5+Math.max(...[...slots].filter(([id,mesh])=>id!=='E001'&&mesh.userData.level<=levelLimit()).map(([,mesh])=>mesh.userData.coordinate.z));
  const onEdge=(e,p)=>['x','y'].every(k=>p[k]>=Math.min(e.a[k],e.b[k])-1e-6&&p[k]<=Math.max(e.a[k],e.b[k])+1e-6);
  function onAisle(a,b) {
    const near=(p,q)=>Math.abs(p-q)<1e-6;
    return [['x','y'],['y','x']].some(([axis,other])=>{
      if(!near(a[other],b[other]))return false;
      let position=Math.min(a[axis],b[axis]),found=false;
      const spans=network.filter(e=>near(e.a[other],a[other])&&near(e.b[other],a[other]))
        .map(e=>[Math.min(e.a[axis],e.b[axis]),Math.max(e.a[axis],e.b[axis])]).sort((p,q)=>p[0]-q[0]);
      for(const [low,high] of spans)if(low<=position+1e-6&&high>=position-1e-6){position=Math.max(position,high);found=true;}
      return found&&position>=Math.max(a[axis],b[axis])-1e-6;
    });
  }
  let scene, camera, perspectiveCamera, topCamera, frontCamera, renderer, controls, routeGroup, originMarker;
  const displayQuantity=(value,unit)=>{
    const number=Number(value);
    return Number.isFinite(number)&&(unit==='箱'||unit==='件'||!Number.isInteger(number))?number.toFixed(3):value;
  };
  function relocationClearingText(task,id) {
    const rows=(task.details||[]).filter(row=>row.slot_id===id);
    return '状态：待清空（移库建议，尚未执行）\n目标货位：'+fullCode(task.destination_slot)+
      (task.returns_full_pallet?'\n合并成整托后放回原高层货位':'')+
      rows.map(row=>'\n\n原SKU编号：'+row.sku_id+'\n原货物名称：'+(row.name||'未提供')+
        '\n货主：'+(row.owner_name||row.owner_code||'未提供')+
        '\n原库存数量：'+displayQuantity(row.boxes??Number(row.base_quantity)/Number(row.conversion_ratio),'箱')+'箱 / '+displayQuantity(row.base_quantity,row.base_unit)+row.base_unit+
        '\n批次：'+(row.batch_no||'按入库日期')+'\n入库时间：'+(row.timestamp||'未提供').slice(0,10)).join('');
  }
  function remainingStockText(picks, remaining) {
    const key=row=>JSON.stringify([row.project_name||'',row.owner_code||'',row.sku_id]);
    const stock=new Map();
    for(const row of remaining?.details||[]) {
      const id=key(row),total=stock.get(id)||{...row,base:0,boxes:0};
      total.base+=Number(row.base_quantity);
      total.boxes+=Number(row.boxes??row.quantity);
      stock.set(id,total);
    }
    const requested=new Map(picks.map(row=>[key(row),row]));
    // 本次取走的SKU与剩余SKU的并集还原拣货前是否混放，包括已取空的SKU。
    const mixed=new Set([...requested.values(),...stock.values()].map(row=>row.sku_id)).size>1;
    const line=(row,total)=>
      displayQuantity(total?.base||0,row.base_unit)+row.base_unit+' / '+displayQuantity(total?.boxes||0,'箱')+'箱';
    const own=[...requested].map(([id,row])=>line(row,stock.get(id)));
    const others=[...stock].filter(([id,total])=>!requested.has(id)&&total.base>0).map(([,total])=>line(total,total));
    return '规划后剩余库存：'+own.join('\n')+
      (mixed&&others.length?'\n其余 SKU 剩余库存：'+others.join('\n'):'');
  }
  function showSlotPopup(event, ids=[selected]) {
    const popup=el('slot-popup'),content=el('slot-popup-content');
    const scrollLeft=content.firstElementChild?.className==='target-slot-choices'?content.firstElementChild.scrollLeft:0;
    content.replaceChildren();
    if(ids.length>1){
      const choices=document.createElement('div');choices.className='target-slot-choices';choices.setAttribute('role','group');choices.setAttribute('aria-label','货位切换');
      ids.forEach(id=>{
        const button=document.createElement('button');button.className='target-slot-choice';button.textContent=fullCode(id).slice(codePrefix.length);button.title=fullCode(id);
        button.setAttribute('aria-pressed',String(id===selected));
        button.onclick=()=>{selected=id;refresh();showSlotPopup(event,ids);};choices.append(button);
      });
      content.append(choices);choices.scrollLeft=scrollLeft;
    }
    const title=document.createElement('strong');title.textContent='货位号：'+fullCode(selected);content.append(title);
    const project=document.createElement('div');project.textContent=selected==='E001'?'临时货位：正常货位不足时补足，库存按项目隔离':'所属项目：'+(slots.get(selected)?.userData.project_name||'未维护');content.append(project);
    if(ownProjectSlots&&!ownProjectSlots.has(selected)){
      const badge=document.createElement('div');badge.className='slot-borrowing-label';badge.textContent=borrowableSlots.has(selected)?'可借用货位':'已借用货位';content.append(badge);
    }
    const clearingTasks=(data.relocationTasks||[]).filter(task=>task.freed_slot===selected);
    if(clearingTasks.length){
      clearingTasks.forEach(task=>{const block=document.createElement('div');block.className='slot-popup-item';block.textContent=relocationClearingText(task,selected);content.append(block);});
    } else {
    if((data.relocationTasks||[]).some(task=>task.destination_slot===selected)){
      const status=document.createElement('div');status.textContent='状态：预计合并后货位（尚未执行）';content.append(status);
    }
    const rows=(data.targetDetails||[]).filter(row=>row.slot_id===selected);
    const remaining=data.inventory.find(row=>row.slot_id===selected);
    const quantityLabel=data.mode==='inbound'?'本次入库数量':'本次拣货数量';
    const item=rows.length?{details:rows}:data.inventory.find(row=>row.slot_id===selected);
    const lines=item?.details || [];
    if(lines.length) lines.forEach(row=>{
      const block=document.createElement('div');block.className='slot-popup-item';
      block.textContent='SKU编号：'+row.sku_id+'\n货物名称：'+row.name+
        '\n项目：'+(row.project_name||'未提供')+'\n货主：'+(row.owner_name||row.owner_code||'未提供')+
        '\n'+(rows.length?quantityLabel:'库存数量')+'：'+displayQuantity(row.quantity,row.unit)+(row.unit==='件'?'箱':row.unit)+' / '+displayQuantity(row.base_quantity,row.base_unit)+row.base_unit+
        '\n入库时间：'+(row.timestamp||'未提供').slice(0,10);content.append(block);
    });
    else {
      const block=document.createElement('div');block.className='slot-popup-item';
      block.textContent=item?'货物：'+(item.item_id || '未提供')+'\n'+(data.targets.length?'规划后剩余库存':'库存数量')+'：'+(item.quantity ?? '未提供'):'空货位';content.append(block);
    }
    if(data.targets.includes(selected)) {
      const block=document.createElement('div');block.className='slot-popup-item';
      block.textContent=data.mode==='outbound'&&rows.length?remainingStockText(rows,remaining):
        '规划后剩余库存：'+(remaining?.quantity||'0.000箱/0'+(rows[0]?.base_unit||'瓶'));content.append(block);
    }
    }
    popup.hidden=false;
    const host=el('canvas').getBoundingClientRect();
    popup.style.left=Math.max(8,Math.min(event.clientX-host.left+12,host.width-popup.offsetWidth-8))+'px';
    popup.style.top=Math.max(8,Math.min(event.clientY-host.top+12,host.height-popup.offsetHeight-8))+'px';
  }
  function box(w,h,d,x,y,z,color,opacity=1) {
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(w,h,d),new THREE.MeshPhongMaterial({color,transparent:opacity<1,opacity}));
    mesh.position.copy(point({x,y,z})); scene.add(mesh); return mesh;
  }
  function label(text,x,y,z,size=1) {
    const canvas = document.createElement('canvas'),ctx=canvas.getContext('2d'),lines=text.split('\n');
    ctx.font='48px Microsoft YaHei';
    canvas.width=Math.ceil(Math.max(...lines.map(line=>ctx.measureText(line).width)))+24;canvas.height=72*lines.length;
    ctx.font='48px Microsoft YaHei';ctx.textAlign='center';ctx.textBaseline='middle';
    ctx.fillStyle='#304860';lines.forEach((line,index)=>ctx.fillText(line,canvas.width/2,36+72*index));
    const sprite=new THREE.Sprite(new THREE.SpriteMaterial({map:new THREE.CanvasTexture(canvas),depthTest:false}));
    sprite.position.copy(point({x,y,z}));sprite.renderOrder=10;
    sprite.userData.labelAspect=canvas.width/canvas.height;sprite.userData.labelPixels=(size<.5?10:12)*lines.length;
    labels.push(sprite);scene.add(sprite);return sprite;
  }
  function setView(top, front=false) {
    fitTop=top;
    fitFront=front;
    el('slot-popup').hidden=true;
    const nextCamera=front?frontCamera:top?topCamera:perspectiveCamera;
    if(camera!==nextCamera) {
      controls.dispose();camera=nextCamera;controls=new THREE.OrbitControls(camera,renderer.domElement);
      controls.enableDamping=true;controls.maxDistance=130;controls.minDistance=3;controls.minZoom=.3;controls.maxZoom=10;
      controls.addEventListener('start',()=>{fitTop=false;fitFront=false;el('slot-popup').hidden=true;});
    }
    if(front) {
      const bounds=new THREE.Box3();
      for(const mesh of slots.values())if(mesh.visible)bounds.expandByObject(mesh);
      if(bounds.isEmpty())for(const mesh of slots.values())bounds.expandByObject(mesh);
      const center=bounds.getCenter(new THREE.Vector3()),size=bounds.getSize(new THREE.Vector3());
      const aspect=Math.max(el('canvas').clientWidth,1)/Math.max(el('canvas').clientHeight,1);
      const span=Math.max((size.z+3)/aspect,size.y+2);
      camera.left=-span*aspect/2;camera.right=span*aspect/2;camera.top=span/2;camera.bottom=-span/2;camera.zoom=1;camera.updateProjectionMatrix();
      controls.target.copy(center);
      // 沿货架深度方向平视，货架长边横向、层高竖向，使用正交投影避免透视变形。
      camera.position.copy(center).add(new THREE.Vector3(-80,0,0));camera.up.set(0,1,0);
    } else if(top) {
      const host=el('canvas'),width=Math.max(host.clientWidth,1),height=Math.max(host.clientHeight,1);
      const aspect=width/height;
      // 仓库长边沿画布横向展开，按可用宽高同时适配，并给标注留边距。
      const span=Math.max((extent.y1-extent.y0+5.5)/aspect/(Math.max(width-64,1)/width),(extent.x1-extent.x0+3.9)/(Math.max(height-48,1)/height));
      camera.left=-span*aspect/2;camera.right=span*aspect/2;camera.top=span/2;camera.bottom=-span/2;camera.zoom=1;camera.updateProjectionMatrix();
      const x=(extent.x0+extent.x1)/2,y=(extent.y0+extent.y1)/2-1.25;  // 前端留出标注位置
      controls.target.set(x,1,y);
      camera.position.set(x,80,y);camera.up.set(1,0,0);
    } else {
      camera.aspect=Math.max(el('canvas').clientWidth,1)/Math.max(el('canvas').clientHeight,1);camera.updateProjectionMatrix();
      const embedded=document.documentElement.classList.contains('embedded');
      controls.maxDistance=130*viewScale;
      controls.target.set((extent.x0+extent.x1)/2,1,(extent.y0+extent.y1)/2);
      camera.position.copy(controls.target).add(new THREE.Vector3(embedded?-19.5:-33.5,embedded?19:31,embedded?0:-51).multiplyScalar(viewScale));
      camera.up.set(0,1,0);
    }
    controls.update();
  }
  function refresh() {
    const inventory=new Map(data.inventory.map(item=>[item.slot_id,item]));
    const targets=new Set(data.targets);
    const clearing=new Set(data.clearingSlots||[]);
    const projectRacks=new Set([...slots].filter(([id])=>!projectSlots||projectSlots.has(id)).map(([,mesh])=>mesh.userData.rack));
    const ownRacks=new Set([...slots].filter(([id])=>!ownProjectSlots||ownProjectSlots.has(id)).map(([,mesh])=>mesh.userData.rack));
    for (const [id,mesh] of slots) {
      const state=id===selected?'selected':clearing.has(id)?'clearing':targets.has(id)?data.mode:inventory.has(id)?'stock':'empty';
      const contextOnly=projectSlots&&!projectSlots.has(id),borrowable=borrowableSlots.has(id);
      mesh.material.color.setHex(contextOnly?0x9cacc1:borrowable&&state==='empty'?0xf0bc70:colors[state]);
      mesh.visible=mesh.userData.level<=levelLimit()&&(!rack||mesh.userData.rack===rack)&&projectRacks.has(mesh.userData.rack);
      mesh.material.opacity=contextOnly?.18:state==='empty'?(borrowable?.16:.22):.92;
      mesh.material.depthWrite=!contextOnly;
      if((borrowable||contextOnly)&&!borrowingOutlines.has(id)){
        const outline=new THREE.LineSegments(new THREE.EdgesGeometry(mesh.geometry),new THREE.LineBasicMaterial({color:0xd69a45,transparent:true,opacity:.85,depthWrite:false}));
        mesh.add(outline);borrowingOutlines.set(id,outline);
      }
      if(borrowingOutlines.has(id)){
        const outline=borrowingOutlines.get(id);outline.visible=borrowable||contextOnly;
        outline.material.color.setHex(borrowable?0xd69a45:0xaab8ca);outline.material.opacity=borrowable?.85:.4;
      }
    }
    scene.children.forEach(mesh=>{
      if(mesh.userData.rack&&!mesh.userData.slot_id){
        mesh.visible=projectRacks.has(mesh.userData.rack)&&(!rack||mesh.userData.rack===rack)&&(!mesh.userData.level||mesh.userData.level<=levelLimit());
        if(mesh.material){
          const own=ownRacks.has(mesh.userData.rack);mesh.userData.originalOpacity??=mesh.material.opacity;
          mesh.material.transparent=true;mesh.material.opacity=own?mesh.userData.originalOpacity:mesh.isSprite?.7:.22;
          if(!mesh.isSprite)mesh.material.depthWrite=own;
          if(mesh.material.color&&!mesh.isSprite){mesh.userData.originalColor??=mesh.material.color.getHex();mesh.material.color.setHex(own?mesh.userData.originalColor:0x9cacc1);}
        }
      }
    });
    borrowingMarkers.forEach(marker=>marker.element.remove());borrowingMarkers.length=0;
    const borrowColumns=new Map();
    for(const id of borrowableSlots){
      const mesh=slots.get(id);if(!mesh?.visible)continue;
      const key=id.slice(0,id.lastIndexOf('-'));if(!borrowColumns.has(key))borrowColumns.set(key,[]);borrowColumns.get(key).push(id);
    }
    const borrowGroups=[];
    for(const [key,ids] of [...borrowColumns].sort(([a],[b])=>a.localeCompare(b,undefined,{numeric:true}))){
      ids.sort((a,b)=>slots.get(a).userData.level-slots.get(b).userData.level);
      const [rackName,column]=key.split('-'),levels=ids.map(id=>slots.get(id).userData.level),previous=borrowGroups[borrowGroups.length-1];
      if(previous&&previous.rack===rackName&&previous.end+1===Number(column)&&previous.levels.join()===levels.join()){previous.end=Number(column);previous.ids.push(...ids);}
      else borrowGroups.push({rack:rackName,start:Number(column),end:Number(column),levels,ids:[...ids]});
    }
    for(const group of borrowGroups){
      const levels=group.levels,levelText=levels.length>1&&levels[levels.length-1]-levels[0]+1===levels.length?levels[0]+'—'+levels[levels.length-1]:levels.join('、');
      const element=document.createElement('button');element.className='borrowing-marker';element.textContent='可借 · '+levelText+'层';
      element.title=group.rack+' · '+group.start+(group.end!==group.start?'—'+group.end:'')+'列 · '+levelText+'层可借用';element.setAttribute('aria-label',element.title);
      element.onclick=event=>{selected=group.ids[0];refresh();showSlotPopup(event,group.ids);};el('canvas').parentElement.append(element);
      const a=slots.get(group.ids[0]).userData.coordinate,b=slots.get(group.ids[group.ids.length-1]).userData.coordinate;
      borrowingMarkers.push({element,position:point({x:(a.x+b.x)/2,y:(a.y+b.y)/2,z:levelTop()+.2})});
    }
    if(selected) {
      const task=(data.relocationTasks||[]).find(task=>task.freed_slot===selected);
      if(task)el('detail').textContent=fullCode(selected)+'\n'+relocationClearingText(task,selected);
      else {
      const item=inventory.get(selected),target=targets.has(selected);
      el('detail').textContent=fullCode(selected)+'\n状态：'+(target?data.relocationTasks?.length?'预计合并后货位':(data.mode==='inbound'?'待入库':'待出库'):item?'有库存':'空货位')+
        (target&&!data.relocationTasks?.length?'\n'+(data.mode==='inbound'?'本次入库数量':'本次拣货数量')+'：'+(data.targetDetails||[]).filter(row=>row.slot_id===selected).map(row=>row.base_quantity+row.base_unit).join('；'):'')+
        '\n'+(target&&data.mode==='outbound'?remainingStockText((data.targetDetails||[]).filter(row=>row.slot_id===selected),item):
          (data.targets.length?'规划后剩余库存':'库存数量')+'：'+(item?.quantity??'0'));
      }
    }
    while(routeGroup.children.length) {
      const child=routeGroup.children[0];routeGroup.remove(child);child.geometry.dispose();child.material.dispose();
    }
    targetMarkers.forEach(marker=>{marker.element.remove();marker.leader.remove();});targetMarkers.length=0;
    const columns=new Map();
    for(const id of [...targets,...clearing]) {
      const mesh=slots.get(id);
      if(!mesh.visible)continue;
      const key=(clearing.has(id)?'clearing:':'target:')+id.slice(0,id.lastIndexOf('-'));
      if(!columns.has(key))columns.set(key,[]);
      columns.get(key).push(id);
    }
    for(const ids of columns.values()) {
      ids.sort((a,b)=>slots.get(a).userData.level-slots.get(b).userData.level);
      const mesh=slots.get(ids[0]),element=document.createElement('button');
      const isClearing=clearing.has(ids[0]),column=ids[0].slice(0,ids[0].lastIndexOf('-'));
      element.className='target-marker'+(isClearing?' clearing-marker':'');
      element.setAttribute('aria-label',(isClearing?'待清空货位：':'推荐货位：')+ids.map(fullCode).join('、'));element.title=(isClearing?'待清空：':'')+ids.map(fullCode).join('、');
      element.onclick=event=>{selected=ids[0];refresh();showSlotPopup(event,ids);};
      el('canvas').parentElement.append(element);
      const leader=document.createElementNS('http://www.w3.org/2000/svg','line');
      leader.setAttribute('stroke','#245ecc');leader.setAttribute('stroke-width','2.5');leader.setAttribute('stroke-linecap','round');el('target-leaders').append(leader);
      const offset=columns.has((isClearing?'target:':'clearing:')+column)?(isClearing?1:-1):0;
      targetMarkers.push({element,leader,ids,offset,coordinate:mesh.userData.coordinate,position:point({...mesh.userData.coordinate,z:ids[0]==='E001'?.2:levelTop()-.1})});
    }
    const visibleIds=new Set(Array.from(columns.values()).flat());
    const shownPaths=data.paths.filter((path,index)=>
      (routeIndex<0||index===routeIndex)&&(!data.targets.length||visibleIds.size>0)&&
      (!data.pathSlots?.[index]?.length||data.pathSlots[index].some(id=>visibleIds.has(id))));
    el('summary').textContent=data.relocationTasks?.length?
      '预计合并后货位 '+[...targets].filter(id=>slots.get(id).visible).length+' / '+targets.size+' · 待清空货位 '+[...clearing].filter(id=>slots.get(id).visible).length+' / '+clearing.size:
      data.targets.length?
      (visibleIds.size?'当前显示 '+visibleIds.size+' / '+targets.size+' 个目标货位 · '+shownPaths.length+' 段路线 · 蓝线为当前筛选相关路线':'当前筛选无目标货位，路线已隐藏'):
      '正常货位 '+(projectSlots?[...projectSlots].filter(id=>id!=='E001').length:slots.size-1)+' · 库存货位 '+[...inventory.keys()].filter(id=>!projectSlots||projectSlots.has(id)).length;
    const routeTargets=new Set((data.pathSlots||[]).flatMap((ids,index)=>shownPaths.includes(data.paths[index])?ids:[]));
    for(const marker of targetMarkers) {
      const {coordinate,ids}=marker,lane=slotLanes.get(ids[0])??coordinate.x;
      marker.tickStart=point({x:lane,y:coordinate.y,z:.14});
      marker.tickEnd=point({x:lane+Math.sign(coordinate.x-lane)*.65,y:coordinate.y,z:.14});
      marker.showTick=ids[0]!=='E001'&&shownPaths.length>0&&(!(data.pathSlots||[]).length||ids.some(id=>routeTargets.has(id)));
    }
    shownPaths.forEach(path=>{
      const points=path.map(p=>point({...p,z:.12}));
      let arrowDistance=0;
      for(let i=1;i<points.length;i++) {
        const vector=points[i].clone().sub(points[i-1]),length=vector.length();
        if(length>0) {
          const line=new THREE.Mesh(new THREE.CylinderGeometry(.045,.045,length,6),new THREE.MeshBasicMaterial({color:0x356fdb,depthTest:false,depthWrite:false}));
          line.position.copy(points[i-1]).lerp(points[i],.5);line.quaternion.setFromUnitVectors(new THREE.Vector3(0,1,0),vector.clone().normalize());
          line.renderOrder=2;routeGroup.add(line);
        }
        arrowDistance+=length;
        if(!data.plain&&length>.4&&(arrowDistance>=4||i===points.length-1)) {
          arrowDistance=0;
          const arrow=new THREE.ArrowHelper(vector.normalize(),points[i-1].clone().lerp(points[i],.5),.65,0x4c7cf5,.25,.2);
          // 使用普通线条存入同一组，便于释放绘图资源。
          arrow.updateMatrixWorld(true);
          for(const child of [arrow.line,arrow.cone]) {child.applyMatrix4(arrow.matrixWorld);child.material.depthTest=false;child.material.depthWrite=false;child.renderOrder=2;routeGroup.add(child);}
        }
      }
    });
  }
  // 后续业务页面可调用 setData({inventory:[{slot_id,item_id,quantity}],targets:[编号],mode:'inbound'|'outbound',paths:[[{x,y},...]]})。
  function setData(next) {
    const inventory=next.inventory || [],targets=next.targets || [],paths=next.paths || [],mode=next.mode || 'inventory';
    const clearingSlots=next.clearingSlots||[],relocationTasks=next.relocationTasks||[];
    if(!Array.isArray(clearingSlots)||!Array.isArray(relocationTasks))throw new Error('待清空货位和移库任务须为数组');
    for(const id of clearingSlots)if(!slots.has(id)||targets.includes(id))throw new Error('待清空货位无效或与合并目标重叠：'+id);
    if(!Array.isArray(inventory)||!Array.isArray(targets)||!Array.isArray(paths)) throw new Error('库存、目标货位和路径须为数组');
    if(!['inventory','inbound','outbound'].includes(mode)) throw new Error('未知展示模式');
    for(const item of inventory) if(!item || !slots.has(item.slot_id)) throw new Error('无效库存货位：'+item?.slot_id);
    for(const id of targets) if(!slots.has(id)) throw new Error('无效目标货位：'+id);
    if(targets.length && mode==='inventory') throw new Error('目标货位需指定入库或出库模式');
    for(const path of paths) {
      if(!Array.isArray(path)||path.length<2||path.some(p=>!p||!Number.isFinite(p.x)||!Number.isFinite(p.y))) throw new Error('路径至少包含两个有效坐标点');
      for(let i=1;i<path.length;i++) {
        const a=path[i-1],b=path[i];
        if(a.x!==b.x&&a.y!==b.y) throw new Error('地面路径须沿通道正交行走');
        if(!onAisle(a,b)) throw new Error('路径超出通道或穿过货架');
      }
    }
    originMarker.position.copy(point({...(paths[0]?.[0]||config.origin),z:.2}));
    routeIndex=-1;data={inventory,targets,clearingSlots,relocationTasks,paths,mode,targetDetails:next.targetDetails||[],pathSlots:next.pathSlots||[],plain:Boolean(next.plain)};selected=null;el('slot-popup').hidden=true;el('detail').textContent='点击货位查看编号与状态。';refresh();
  }
  function demo(mode) {
    if(mode==='empty') return setData({});
    const inventory=Array.from(slots.keys()).filter((id,i)=>i%7===0).map((id,i)=>({slot_id:id,item_id:'演示货物-'+(i+1),quantity:10+i%5}));
    const inbound=mode==='inbound',outbound=mode==='outbound';
    const targets=inbound||outbound?[.2,.8].map(ratio=>layout.slots[Math.floor(layout.slots.length*ratio)].slot_id):[];
    const stock=inventory.filter(item=>!targets.includes(item.slot_id));
    if(outbound) targets.forEach(id=>stock.push({slot_id:id,item_id:'演示拣货商品',quantity:12}));
    // 沿路网依次经过示例货位并返回起点；不是路径优化算法。
    const nodeOf=id=>layout.slots.find(slot=>slot.slot_id===id).node,points=new Map(network.flatMap(e=>[[e.from,e.a],[e.to,e.b]]));
    const walk=(from,to)=>{
      const previous=new Map([[from,null]]),queue=[from];
      for(const node of queue)for(const e of network)for(const [a,b] of [[e.from,e.to],[e.to,e.from]])if(a===node&&!previous.has(b)){previous.set(b,node);queue.push(b);}
      const path=[];for(let node=to;node!=null;node=previous.get(node))path.unshift(node);return path;
    };
    const fromOrigin=id=>{const edge=network.find(e=>onEdge(e,config.origin));
      return [edge.from,edge.to].map(node=>walk(node,nodeOf(id))).sort((a,b)=>a.length-b.length)[0];};
    const origin={x:config.origin.x,y:config.origin.y};
    const paths=targets.length?[[origin,...[...fromOrigin(targets[0]),...walk(nodeOf(targets[0]),nodeOf(targets[1])),...fromOrigin(targets[1]).reverse()].map(node=>points.get(node)),origin]]:[];
    setData({inventory:stock,targets,paths,mode:inbound?'inbound':outbound?'outbound':'inventory'});
  }
  try {
    layout=JSON.parse(el('warehouse-layout').textContent);
    if(layout.schema_version!==1||layout.warehouse_type!=='rack'||!Array.isArray(layout.slots)||!layout.visualization)throw new Error('无效的立体库布局 JSON');
    config=layout.visualization.config;
    const nodes=new Map(layout.nodes.map(node=>[node.id,mapPoint(node)]));
    network=layout.aisles.map(e=>({from:e.from,to:e.to,a:nodes.get(e.from),b:nodes.get(e.to)}));
    config.origin={...nodes.get(layout.ports.find(port=>port.id===layout.default_ports.inbound).node),z:0};
    for(const slot of layout.slots){if(slot.location_code)slotCodes.set(slot.slot_id,slot.location_code);slotLanes.set(slot.slot_id,nodes.get(slot.node).x);}
    // 候选按钮省略全部编号共有的前缀，保留最后一段公共部分便于识别库区。
    const codes=[...slotCodes.values()].sort(),first=codes[0]||'',last=codes[codes.length-1]||'';
    let shared=0;while(shared<first.length&&first[shared]===last[shared])shared++;
    codePrefix=first.slice(0,shared).split('-').slice(0,-2).map(part=>part+'-').join('');
    const drawn=[...nodes.values(),...layout.visualization.objects.filter(item=>item.slot_id).map(item=>item.position)];
    const range=key=>drawn.reduce(([low,high],p)=>[Math.min(low,p[key]),Math.max(high,p[key])],[Infinity,-Infinity]);
    const [x0,x1]=range('x'),[y0,y1]=range('y');extent={x0,x1,y0,y1};
    viewScale=Math.max((y1-y0)/46.5,(x1-x0)/20);
    // 兼容浏览器缓存的旧预览 HTML，缺少连线层也不能阻断三维初始化。
    if(!el('target-leaders')) {
      const overlay=document.createElementNS('http://www.w3.org/2000/svg','svg');
      overlay.id='target-leaders';overlay.setAttribute('aria-hidden','true');
      Object.assign(overlay.style,{position:'absolute',inset:'0',width:'100%',height:'100%',pointerEvents:'none',zIndex:'2'});
      el('canvas').parentElement.append(overlay);
    }
    scene=new THREE.Scene();scene.background=new THREE.Color(0xeef2f6);
    perspectiveCamera=new THREE.PerspectiveCamera(42,1,.1,250*viewScale);
    topCamera=new THREE.OrthographicCamera(-30,30,10,-10,.1,250);
    frontCamera=new THREE.OrthographicCamera(-30,30,10,-10,.1,250);camera=perspectiveCamera;
    renderer=new THREE.WebGLRenderer({antialias:true});renderer.setPixelRatio(Math.min(devicePixelRatio,2));el('canvas').appendChild(renderer.domElement);
    controls=new THREE.OrbitControls(camera,renderer.domElement);controls.enableDamping=true;controls.maxDistance=130;controls.minDistance=3;
    controls.addEventListener('start',()=>{fitTop=false;fitFront=false;el('slot-popup').hidden=true;});
    el('close-slot-popup').onclick=()=>{el('slot-popup').hidden=true;};
    document.addEventListener('keydown',event=>{if(event.key==='Escape')el('slot-popup').hidden=true;});
    scene.add(new THREE.AmbientLight(0xffffff,.8));const light=new THREE.DirectionalLight(0xffffff,.6);light.position.set(-10,25,-10);scene.add(light);
    const slotDefinitions=new Map(layout.slots.map(slot=>[slot.slot_id,slot]));
    for(const item of layout.visualization.objects) {
      const p=item.position;
      let object;
      if(item.type==='box') {
        const s=item.size;
        object=box(s.width,s.height,s.depth,p.x,p.y,p.z,item.color,item.opacity??1);
      } else if(item.type==='label') {
        object=label(item.text==='其他项目货架'?'货架区域':item.text,p.x,p.y,p.z,item.scale);
        if(item.center)object.center.set(...item.center);
      } else if(item.type==='arrow') {
        object=new THREE.ArrowHelper(point(item.direction),point(p),item.length,item.color,item.head_length,item.head_width);
        scene.add(object);
      } else throw new Error('未知布局对象：'+item.type);
      Object.assign(object.userData,item.metadata||{});
      if(item.slot_id) {
        const slot=slotDefinitions.get(item.slot_id);
        if(!slot||slots.has(item.slot_id))throw new Error('无效或重复货位：'+item.slot_id);
        object.userData={slot_id:slot.slot_id,level:slot.level,rack:slot.rack,project_name:slot.project_name,coordinate:p};slots.set(slot.slot_id,object);
      }
    }
    if(slots.size!==layout.slots.length)throw new Error('货位数据与布局图不一致');
    const axes=new THREE.AxesHelper(2);scene.add(axes);
    routeGroup=new THREE.Group();scene.add(routeGroup);
    originMarker=new THREE.Mesh(new THREE.SphereGeometry(.18,16,12),new THREE.MeshPhongMaterial({color:0x23364b}));scene.add(originMarker);originMarker.position.copy(point({...config.origin,z:.2}));
    originMarker.userData={slot_id:'E001',level:1,rack:'E001',coordinate:{...config.origin,z:.2}};
    slots.set('E001',originMarker);
    el('slot-count').textContent=layout.slots.length+' 个有效货位';
    el('originX').value=config.origin.x;el('originY').value=config.origin.y;el('slotId').value=first;
    setView(true);demo('empty');
    new ResizeObserver(()=>{const host=el('canvas');camera.aspect=host.clientWidth/host.clientHeight;camera.updateProjectionMatrix();renderer.setSize(host.clientWidth,host.clientHeight);if(fitTop)setView(true);else if(fitFront)setView(false,true);}).observe(el('canvas'));
    function animate(){requestAnimationFrame(animate);controls.update();
      for(const sprite of labels) {
        const scale=(camera.isOrthographicCamera?(camera.top-camera.bottom)/camera.zoom:2*camera.position.distanceTo(sprite.position)*Math.tan(camera.fov*Math.PI/360))/Math.max(el('canvas').clientHeight,1);
        const height=sprite.userData.labelPixels*1.5*scale;
        sprite.scale.set(height*sprite.userData.labelAspect,height,1);
      }
      const host=el('canvas');
      el('target-leaders').style.height=host.clientHeight+'px';
      el('target-leaders').setAttribute('viewBox','0 0 '+host.clientWidth+' '+host.clientHeight);
      const screen=p=>{const v=p.clone().project(camera);return {x:(v.x+1)*host.clientWidth/2,y:(1-v.y)*host.clientHeight/2,z:v.z};};
      for(const marker of borrowingMarkers){
        const p=screen(marker.position);marker.element.hidden=camera!==topCamera||p.z < -1||p.z > 1||p.x<0||p.x>host.clientWidth||p.y<0||p.y>host.clientHeight;
        Object.assign(marker.element.style,{left:p.x+'px',top:p.y+'px'});
      }
      for(const marker of targetMarkers) {
        const p=screen(marker.position);
        marker.element.hidden=p.z < -1||p.z > 1||p.x<0||p.x>host.clientWidth||p.y<0||p.y>host.clientHeight;
        const px=screen(marker.position.clone().add(new THREE.Vector3(.34,0,0)));
        const py=screen(marker.position.clone().add(new THREE.Vector3(0,0,.34)));
        const diameter=2*Math.min(Math.hypot(px.x-p.x,px.y-p.y),Math.hypot(py.x-p.x,py.y-p.y));
        Object.assign(marker.element.style,{left:(p.x+(marker.offset||0)*diameter*.6)+'px',top:p.y+'px',width:diameter+'px',height:diameter+'px'});
        marker.leader.style.display=marker.showTick?'':'none';
        if(marker.showTick) {
          const a=screen(marker.tickStart),b=screen(marker.tickEnd);
          marker.leader.setAttribute('x1',a.x);marker.leader.setAttribute('y1',a.y);
          marker.leader.setAttribute('x2',b.x);marker.leader.setAttribute('y2',b.y);
        }
      }
      renderer.render(scene,camera);}animate();
    const ray=new THREE.Raycaster(),mouse=new THREE.Vector2();let down;
    renderer.domElement.addEventListener('pointerdown',event=>{down={x:event.clientX,y:event.clientY};});
    renderer.domElement.addEventListener('pointerup',event=>{
      if(!down||Math.hypot(event.clientX-down.x,event.clientY-down.y)>5)return;
      const rect=renderer.domElement.getBoundingClientRect();mouse.set((event.clientX-rect.left)/rect.width*2-1,-(event.clientY-rect.top)/rect.height*2+1);
      ray.setFromCamera(mouse,camera);const hit=ray.intersectObjects(Array.from(slots.values()).filter(mesh=>mesh.visible&&(!projectSlots||projectSlots.has(mesh.userData.slot_id))))[0];
      if(hit){selected=hit.object.userData.slot_id;el('slotId').value=fullCode(selected);refresh();showSlotPopup(event);window.warehousePreview.onSelect?.(selected);}
      else el('slot-popup').hidden=true;
    });
    el('mode').onchange=()=>demo(el('mode').value);
    el('level').onchange=()=>{el('slot-popup').hidden=true;refresh();};
    el('perspective').onclick=()=>setView(false);el('top').onclick=()=>setView(true);
    if(el('front'))el('front').onclick=()=>setView(false,true);
    el('locate').onclick=()=>{
      const value=el('slotId').value.trim().toUpperCase(),id=[...slotCodes].find(([,code])=>code.toUpperCase()===value)?.[0]??value,mesh=slots.get(id);
      if(!mesh){el('detail').textContent='货位不存在。';return;}
      selected=id;rack='';el('level').value='5';el('level').onchange();controls.target.copy(mesh.position);camera.position.copy(mesh.position).add(new THREE.Vector3(-5,5,-6));controls.update();
    };
    el('applyOrigin').onclick=()=>{
      const x=el('originX').valueAsNumber,y=el('originY').valueAsNumber;
      if(!Number.isFinite(x)||!Number.isFinite(y)||!network.some(e=>onEdge(e,{x,y}))){el('detail').textContent='起点须在通道上。';return;}
      config.origin={x,y,z:0};originMarker.position.copy(point({x,y,z:.2}));demo(el('mode').value);
    };
    window.warehousePreview={config,mapPoint,network:()=>network.map(e=>[e.a,e.b]),code:fullCode,codes:()=>[...slotCodes.values()],slotOf:code=>[...slotCodes].find(([,value])=>value===code)?.[0],racks:()=>[...new Set(layout.slots.map(slot=>slot.rack))],setData,setProjectSlots:(ids,options={})=>{projectSlots=ids?new Set(ids):null;ownProjectSlots=options.own?new Set(options.own):projectSlots;borrowableSlots=new Set(options.borrowable||[]);for(const row of options.locations||[]){const mesh=slots.get(row.slot_id);if(mesh)mesh.userData.project_name=row.project_name;}selected=null;el('slot-popup').hidden=true;refresh();},setRoute:index=>{routeIndex=Number(index);refresh();},setRack:value=>{rack=value;selected=null;el('slot-popup').hidden=true;el('detail').textContent='点击货位查看编号与状态。';refresh();},getSlots:()=>Array.from(slots.values()).filter(mesh=>mesh!==originMarker).map(mesh=>({...mesh.userData}))};
  } catch(error) {el('error').textContent='三维预览加载失败：'+error.message;}
})();
